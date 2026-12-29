"""The MCP server an AI tool starts.

python mcp_server.py --config prints the settings to paste into the tool; --claude prints the Claude Code command."""
import json
import os
import sys
from pathlib import Path

from rag.library import Library
from rag.mcp import McpServer, serve
from rag.ollama import Ollama
from rag.search import Search
from rag.store import Store


def main():
    root = Path(__file__).resolve().parent
    data = Path(os.getenv("RAG_DATA") or root / "data").resolve()
    if "--config" in sys.argv or "--claude" in sys.argv:
        entry = {"command": sys.executable, "args": [str(root / "mcp_server.py")]}
        extra = {k: os.environ[k] for k in ("RAG_DATA", "RAG_OLLAMA_PORT") if os.getenv(k)}
        if "RAG_DATA" in extra:
            extra["RAG_DATA"] = str(data)  # the AI tool starts elsewhere
        if "--claude" in sys.argv:
            settings = "".join(f'-e "{k}={v}" ' for k, v in extra.items())
            print(f'claude mcp add {settings}--scope user askshelf -- "{sys.executable}" "{entry["args"][0]}"')
            return
        if extra:
            entry["env"] = extra
        print(json.dumps({"mcpServers": {"askshelf": entry}}, indent=2))
        return
    out = sys.stdout.buffer
    sys.stdout = sys.stderr  # nothing else may write to the protocol stream
    lib = Library(Store(data))
    ollama = Ollama(int(os.getenv("RAG_OLLAMA_PORT", "11434")))
    serve(McpServer(lib, Search(lib.store), ollama), sys.stdin.buffer, out)


if __name__ == "__main__":
    main()
