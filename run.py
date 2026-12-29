"""Start the AskShelf server on this PC: python run.py [--no-browser]"""
import os
import socket
import sys
import threading
import webbrowser
from pathlib import Path

import uvicorn

from rag.indexer import Indexer
from rag.library import Library
from rag.ollama import Ollama
from rag.search import Search
from rag.server import access_key, create_app
from rag.sources import Scheduler
from rag.store import Store


def port_free(port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def main():
    data = Path(os.getenv("RAG_DATA") or Path(__file__).resolve().parent / "data")
    port = int(os.getenv("RAG_PORT", "8766"))
    if not port_free(port):  # never hand the access key to whatever is listening there
        sys.exit(f"Port {port} is in use. If AskShelf is already running, use the page it opened.")
    lib = Library(Store(data))
    ollama = Ollama(int(os.getenv("RAG_OLLAMA_PORT", "11434")))
    indexer = Indexer(lib, ollama)
    indexer.start()
    Scheduler(lib, indexer).start()
    key = access_key(lib.store.folder)
    url = f"http://127.0.0.1:{port}/"
    print(f"AskShelf running at {url}  |  data folder: {data}  |  press Ctrl+C to stop", flush=True)
    print(f"Access key for your own programs: {lib.store.folder / 'api-key.txt'}", flush=True)
    if "--no-browser" not in sys.argv:
        threading.Timer(1.2, webbrowser.open, (f"{url}#key={key}",)).start()  # the part after # is not sent
    uvicorn.run(create_app(lib, Search(lib.store), ollama, indexer, port, key),
                host="127.0.0.1", port=port, access_log=False, proxy_headers=False, log_level="warning")


if __name__ == "__main__":
    main()
