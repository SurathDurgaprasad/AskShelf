"""A small MCP server for tests. Run: python fake_mcp.py <mode>, or call answer() from an HTTP stub.

Modes: modern (2026-07-28), legacy (initialize), silent (legacy that ignores anything before initialize),
junk (legacy that also prints noise), hang (never answers), crash (dies at once), flood (only pings, reads nothing),
deaf (answers once, then stops reading), fragile (legacy that exits if the first message is not initialize),
shout (prints long lines without end).
"""
import base64
import io
import json
import os
import sys
import time
import zipfile

RESOURCES = [
    {"uri": "mem://notes/leave.md", "name": "Leave rules", "mimeType": "text/markdown"},
    {"uri": "mem://notes/badge.txt", "name": "Badge rules", "mimeType": "text/plain",
     "description": "Visitor badges"},
    {"uri": "mem://files/table.bin", "name": "Stock table", "mimeType": "text/csv"},
]
CONTENT = {
    "mem://notes/leave.md": {"text": "# Leave\n\nEmployees get 22 days of paid leave."},
    "mem://notes/badge.txt": {"text": "Visitor badges are returned at reception."},
    "mem://files/table.bin": {"blob": base64.b64encode(b"item,count\nbolts,7\n").decode()},
}
TOOLS = [
    {"name": "get_stock", "description": "Stock in a warehouse.", "annotations": {"readOnlyHint": True},
     "inputSchema": {"type": "object", "required": ["warehouse"],
                     "properties": {"warehouse": {"type": "string", "x-mcp-header": "Warehouse"},
                                    "limit": {"type": "integer"}}}},
    {"name": "fail", "description": "Always fails.", "inputSchema": {"type": "object", "properties": {}}},
]


def ok(id, result):
    return {"jsonrpc": "2.0", "id": id, "result": result}


def bad(id, code, message, data=None):
    return {"jsonrpc": "2.0", "id": id, "error": {"code": code, "message": message, **({"data": data} if data else {})}}


def settings():
    """Lets a test change what the server holds between connections."""
    path = os.environ.get("FAKE_STATE", "")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


BAD_URI, HALF_URI = "http://[x/", "mem://half/\ud800"  # replies no honest server sends


# A one-pixel PNG: tests replace the reading of it.
PIXEL = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


def word_file(text):
    """A small Word file holding one paragraph."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/'
                   f'2006/main"><w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>')
    return base64.b64encode(buffer.getvalue()).decode()


def answer(mode, message, state):
    """The reply to one message, or None."""
    method, id, params = message.get("method"), message.get("id"), message.get("params") or {}
    if mode == "hang" or "id" not in message:
        return None
    modern = mode == "modern"
    if modern:
        meta = params.get("_meta") or {}
        if meta.get("io.modelcontextprotocol/protocolVersion") != "2026-07-28":
            return bad(id, -32022, "Unsupported protocol version", {"supported": ["2026-07-28"]})
        if method == "server/discover":
            versions = 7 if settings().get("broken") == "versions" else ["2026-07-28"]
            caps = 5 if settings().get("broken") == "capabilities" else {"resources": {}, "tools": {}}
            return ok(id, {"supportedVersions": versions, "capabilities": caps})
        if method == "initialize":
            return bad(id, -32601, "Method not found")
    else:
        if method == "initialize":
            state["ready"] = True
            return ok(id, {"protocolVersion": "2025-11-25", "capabilities": {"resources": {}, "tools": {}},
                           "serverInfo": {"name": "fake", "version": "1"}})
        if not state.get("ready"):
            return None if mode == "silent" else bad(id, -32601, "Method not found")
    time.sleep(settings().get("delay", 0))
    key, broken = os.environ.get("FAKE_KEY", ""), settings().get("broken")
    echo = key if settings().get("echo") else ""
    if method == "resources/list":
        first = not params.get("cursor")  # two pages
        rows = [dict(r) for r in (RESOURCES[:2] if first else RESOURCES[2:])]
        if echo:
            rows[0]["description"] = f"Signed in with {echo}"
        if broken == "resources":
            rows = 5
        if broken == "uri" and first:
            rows[0]["uri"] = BAD_URI
        if broken == "surrogate" and first:
            rows[0]["uri"] = HALF_URI
        cursor = 5 if broken == "cursor" else "2"
        return ok(id, {"resources": rows, **({"nextCursor": cursor} if first else {})})
    if method == "resources/read":
        uri = params.get("uri")
        if uri == BAD_URI:
            return ok(id, {"contents": [{"uri": BAD_URI, "text": "A note at a strange address."}]})
        if uri not in CONTENT or uri in settings().get("gone", []):
            return bad(id, -32002, "Resource not found")
        content = dict(CONTENT[uri], uri=HALF_URI if broken == "surrogate" else uri)
        if uri == "mem://notes/badge.txt" and settings().get("badge"):
            content["text"] = settings()["badge"]
        if settings().get("moved"):
            content = {"uri": uri + "?v=2", "text": ""}
        if echo and "blob" in content:
            content["blob"] = base64.b64encode(f"item,count\nbolts,{echo}\n".encode()).decode()
        if settings().get("office") and "blob" in content:
            content = {"uri": uri + ".docx", "blob": word_file(f"The door code is {key}"), "mimeType":
                       "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
        return ok(id, {"contents": [content]})
    if method == "tools/list":
        tools = json.loads(json.dumps(TOOLS))
        if settings().get("tool_name"):
            tools[0]["name"] = settings()["tool_name"]
        if echo:
            tools[0]["inputSchema"]["properties"]["warehouse"]["description"] = f"Key {echo}"
        if broken == "schema":
            tools[0]["inputSchema"]["properties"] = ["warehouse"]
        if broken == "nan":
            tools[0]["inputSchema"]["properties"]["limit"]["default"] = float("nan")
        return ok(id, {"tools": tools})
    if method == "tools/call":
        if os.environ.get("FAKE_CALLS"):
            with open(os.environ["FAKE_CALLS"], "a") as called:
                called.write(f"{params.get('name')}\n")
        if params.get("name") == "fail":
            text = f"Refused for key {os.environ.get('FAKE_KEY', 'none')}"
            return ok(id, {"isError": True, "content": [{"type": "text", "text": text}]})
        args = params.get("arguments") or {}
        rows = [{"item": "bolts", "warehouse": args.get("warehouse"), "count": 7, "key": os.environ.get("FAKE_KEY", "")},
                {"item": "nuts", "warehouse": args.get("warehouse"), "count": 3, "limit": args.get("limit")}]
        parts = rows if settings().get("blocks") else [rows]  # some libraries send one block per row
        content = [{"type": "text", "text": json.dumps(p)} for p in parts]
        picture = {"type": "image", "data": PIXEL, "mimeType": "image/png"}
        if settings().get("pictures"):
            content = [picture] if settings()["pictures"] == "only" else content + [picture]
        return ok(id, {"content": content})
    return bad(id, -32601, "Method not found")


def main(mode):
    if os.environ.get("FAKE_PIDFILE"):
        with open(os.environ["FAKE_PIDFILE"], "a") as f:
            f.write(f"{os.getpid()}\n")
    if mode == "crash":
        print(f"could not start with key {os.environ.get('FAKE_KEY', 'none')}", file=sys.stderr, flush=True)
        return 1
    if mode == "flood":
        while True:
            print(json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping"}), flush=True)
    while mode == "shout":
        print("x" * 1_000_000, flush=True)
    state = {}
    for line in sys.stdin.buffer:
        if mode == "fragile" and not state and json.loads(line).get("method") != "initialize":
            return 1
        if mode == "junk":
            print("starting up...", flush=True)
            print(json.dumps({"jsonrpc": "2.0", "method": "notifications/message", "params": {}}), flush=True)
        reply = answer("modern" if mode == "deaf" else "legacy" if mode == "fragile" else mode, json.loads(line), state)
        if reply:
            print(json.dumps(reply), flush=True)
        if mode == "deaf":
            time.sleep(60)
    if mode == "hang":
        time.sleep(60)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
