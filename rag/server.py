"""HTTP API and web page, for this PC only. Every /api request needs the access key."""
import secrets
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from . import NotFound, Problem, confirm as confirm_window, mcp_sources, sources
from .answer import ask
from .readers import MAX_BYTES
from .search import PASSAGE_SIMILARITY

WEB = Path(__file__).resolve().parent.parent / "web"
PAGES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "application/javascript"),
         "/style.css": ("style.css", "text/css")}


class Utf8JSON(JSONResponse):
    media_type = "application/json; charset=utf-8"  # Windows PowerShell 5.1 assumes Latin-1 otherwise


def error(message, status):
    return Utf8JSON({"error": message}, status_code=status)


def text_of(body, key):
    value = body.get(key)
    if not isinstance(value, str) or not value.strip():
        raise Problem(f"Enter a value for {key}.")
    return value


def access_key(folder: Path) -> str:
    """The key in the data folder, made on first use."""
    path = Path(folder) / "api-key.txt"
    key = path.read_text(encoding="utf-8").strip() if path.exists() else ""
    if len(key) < 32:
        key = secrets.token_urlsafe(32)
        path.write_text(key + "\n", encoding="utf-8")
    return key


def create_app(lib, search, ollama, indexer, port: int, key: str, confirm=None) -> FastAPI:
    confirm = confirm or confirm_window.ask_user
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, default_response_class=Utf8JSON)
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    expected = f"Bearer {key}".encode()

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # Other websites must not reach this server: check the address and the origin. A website cannot send
        # the Authorization header either, and local programs cannot guess the key.
        host = request.headers.get("host", "").lower()
        origin = request.headers.get("origin")
        if host not in hosts or (origin is not None and origin != f"http://{host}"):
            return error("Request refused.", 403)
        sent = request.headers.get("authorization", "").encode("utf-8", "replace")
        if request.url.path.startswith("/api") and not secrets.compare_digest(sent, expected):
            return error("The access key is missing or wrong.", 401)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'"
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.exception_handler(Problem)
    async def problem(request, exc):
        return error(str(exc), 404 if isinstance(exc, NotFound) else 400)

    @app.exception_handler(Exception)
    async def unexpected(request, exc):
        print(f"Request failed: {type(exc).__name__}", flush=True)
        return error(f"Something went wrong ({type(exc).__name__}). Try again; if it repeats, restart AskShelf.", 500)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return error("Invalid request.", 400)

    @app.exception_handler(OverflowError)
    async def overflow(request, exc):
        return error("Invalid request.", 400)

    def view(base):
        return {**asdict(base), "index_error": indexer.error(base.id)}

    @app.get("/api/bases")
    def bases():
        return {"bases": [view(b) for b in lib.list_bases()]}

    @app.post("/api/bases")
    def create(body: dict):
        return view(lib.get_base(lib.create_base(text_of(body, "name"))))

    @app.patch("/api/bases/{base_id}")
    def update(base_id: int, body: dict):
        base = lib.update_base(base_id, **body)
        indexer.wake()
        return view(base)

    @app.delete("/api/bases/{base_id}")
    def remove(base_id: int):
        lib.delete_base(base_id)
        return {}

    @app.get("/api/bases/{base_id}/documents")
    def documents(base_id: int):
        return {"documents": [asdict(d) for d in lib.documents(base_id)]}

    @app.delete("/api/bases/{base_id}/documents/{doc_id}")
    def remove_document(base_id: int, doc_id: int):
        lib.delete_document(base_id, doc_id, keep_out=True)
        return {}

    @app.get("/api/bases/{base_id}/documents/{doc_id}/passages")
    def passages(base_id: int, doc_id: int, offset: int = 0):
        return {"passages": lib.passages(base_id, doc_id, offset=max(0, offset))}

    @app.post("/api/bases/{base_id}/files")
    async def upload(base_id: int, name: str, request: Request):
        chunks, size = [], 0
        async for chunk in request.stream():
            size += len(chunk)
            if size <= MAX_BYTES:
                chunks.append(chunk)
        if size > MAX_BYTES:
            return error("Choose a file no larger than 50 MB.", 413)
        doc = await run_in_threadpool(lib.add_file, base_id, name, b"".join(chunks))
        indexer.wake()
        return asdict(doc)

    @app.get("/api/bases/{base_id}/sources")
    def source_list(base_id: int):
        return {"sources": [asdict(s) for s in sources.list_sources(lib, base_id)]}

    def added(report):
        indexer.wake()
        return asdict(report)

    @app.post("/api/bases/{base_id}/folders")
    def folder(base_id: int, body: dict):
        return added(sources.add_folder(lib, base_id, text_of(body, "path")))

    @app.post("/api/bases/{base_id}/pages")
    def page(base_id: int, body: dict):
        return added(sources.add_web(lib, base_id, text_of(body, "url")))

    @app.post("/api/bases/{base_id}/sources/{source_id}/refresh")
    def refresh(base_id: int, source_id: int):
        return added(sources.refresh(lib, base_id, source_id))

    @app.delete("/api/bases/{base_id}/sources/{source_id}")
    def remove_source(base_id: int, source_id: int):
        sources.delete_source(lib, base_id, source_id)
        return {}

    @app.get("/api/bases/{base_id}/servers")
    def server_list(base_id: int):
        return {"servers": mcp_sources.list_servers(lib, base_id)}

    @app.post("/api/bases/{base_id}/servers")
    def add_server(base_id: int, body: dict):
        return mcp_sources.add_server(lib, base_id, text_of(body, "name"), confirm, command=body.get("command", ""),
                                      url=body.get("url", ""), env=body.get("env"), token=body.get("token", ""))

    @app.delete("/api/bases/{base_id}/servers/{server_id}")
    def remove_server(base_id: int, server_id: int):
        mcp_sources.delete_server(lib, base_id, server_id)
        return {}

    @app.get("/api/bases/{base_id}/servers/{server_id}/offers")
    def offers(base_id: int, server_id: int):
        return mcp_sources.offers(lib, base_id, server_id)

    @app.post("/api/bases/{base_id}/servers/{server_id}/resources")
    def take_resources(base_id: int, server_id: int, body: dict):
        return added(mcp_sources.add_resources(lib, base_id, server_id, body.get("uris")))

    @app.post("/api/bases/{base_id}/servers/{server_id}/tools")
    def take_tool(base_id: int, server_id: int, body: dict):
        return added(mcp_sources.add_tool(lib, base_id, server_id, body.get("tool"), body.get("arguments"), confirm))

    @app.post("/api/bases/{base_id}/ask")
    def answer(base_id: int, body: dict):
        return asdict(ask(lib, search, ollama, base_id, text_of(body, "question")))

    @app.post("/api/bases/{base_id}/search")
    def find(base_id: int, body: dict):
        base = lib.get_base(base_id)
        question = text_of(body, "question")[:1200]
        try:
            vector, note = ollama.embed(base.embed_model, [question], query=True)[0], ""
        except Problem as e:
            vector, note = None, f"{e} Searched by exact words only."
        hits = search.find(base_id, question, vector, min_similarity=PASSAGE_SIMILARITY)
        return {"sources": [asdict(h) for h in hits], "note": note}

    @app.get("/api/models")
    def models():
        return {"models": sorted(ollama.installed())}

    def static(name, media):
        return lambda: FileResponse(WEB / name, media_type=media)

    for route, (name, media) in PAGES.items():
        app.add_api_route(route, static(name, media), methods=["GET"])
    return app
