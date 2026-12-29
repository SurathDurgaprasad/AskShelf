"""A server built with the official Python library (older protocol).

Run: python python_server.py resources|tools stdio|http [port]
"""
import sys

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

kind, transport = sys.argv[1], sys.argv[2]
server = FastMCP(f"python-{kind}", host="127.0.0.1", port=int(sys.argv[3]) if len(sys.argv) > 3 else 8000,
                 log_level="ERROR")

if kind == "resources":
    @server.resource("notes://canteen", name="Canteen rules", mime_type="text/plain")
    def canteen() -> str:
        return "The canteen serves lunch from 12:30 to 14:00. A guest meal costs 150 rupees."

    @server.resource("notes://parking", name="Parking rules", mime_type="text/markdown")
    def parking() -> str:
        return "# Parking\n\nStaff parking is on level 2. Visitors use the front lot."
else:
    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    def warehouse_stock(warehouse: str, limit: int | None = None) -> list[dict]:
        """Items held in a warehouse."""
        return [{"warehouse": warehouse, "item": "M8 bolts", "count": 4200},
                {"warehouse": warehouse, "item": "M10 nuts", "count": 135}][:limit]

server.run(transport="stdio" if transport == "stdio" else "streamable-http")
