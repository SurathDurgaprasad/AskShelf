// A server built with the official TypeScript library (current protocol).
// Run: node node_server.mjs <node_modules> resources|tools stdio|http <port> [modern-only]
import http from "node:http";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const [modules, kind, transport, port, only] = process.argv.slice(2);
const load = (file) => import(pathToFileURL(join(modules, file)).href);
const { McpServer, createMcpHandler } = await load("@modelcontextprotocol/server/dist/index.mjs");
const { serveStdio } = await load("@modelcontextprotocol/server/dist/stdio.mjs");
const { z } = await load("zod/index.js");
const options = only === "modern-only" ? { legacy: "reject" } : {};

const factory = () => {
  const server = new McpServer({ name: `node-${kind}`, version: "1" });
  if (kind === "resources") {
    server.registerResource("Visitor rules", "notes://visitors", { mimeType: "text/plain" }, async (uri) => ({
      contents: [{ uri: uri.href, mimeType: "text/plain", text: "Visitors must wear a red badge and be met at reception." }],
    }));
  } else {
    server.registerTool("fire_drills", {
      description: "Fire drills held in a year.",
      inputSchema: z.object({ year: z.number().int() }),
      annotations: { readOnlyHint: true },
    }, async ({ year }) => ({
      content: [{ type: "text", text: JSON.stringify([{ year, month: "March", minutes: 4 }, { year, month: "September", minutes: 3 }]) }],
    }));
  }
  return server;
};

if (transport === "stdio") {
  serveStdio(factory, options);
} else {
  const handler = createMcpHandler(factory, options);
  http.createServer(async (req, res) => {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const request = new Request(`http://127.0.0.1:${port}${req.url}`, {
      method: req.method, headers: req.headers, body: chunks.length ? Buffer.concat(chunks) : undefined,
    });
    const response = await handler.fetch(request);
    res.writeHead(response.status, Object.fromEntries(response.headers));
    if (response.body) for await (const chunk of response.body) res.write(chunk);
    res.end();
  }).listen(Number(port), "127.0.0.1", () => console.log("ready"));
}
