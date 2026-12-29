"""Content from other MCP servers: the servers a knowledge base knows, and what was picked from them.

Server setups and tool calls are stored encrypted, so a key is never on disk in the clear and editing the
database cannot change what gets run.
"""
import base64
import ctypes
import hashlib
import json
import re
import shutil
import sqlite3
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

from . import NotFound, Problem, mcp_client, sources, vault
from .library import bump, removing
from .mcp_client import McpError
from .readers import MAX_BYTES, clean

MAX_SHOWN = 2000  # characters: the person must be able to read all of what they are allowing
MAX_LINES = 30  # a taller window would not fit on the screen, and it cannot be scrolled
NOT_ALLOWED = "Not added: it was not allowed in the confirmation window."
TOO_TALL = "That is too long to show in full in the confirmation window. Shorten it."
# Settings that change which code a program loads or where it fetches it from: they cannot be given.
LOADS_CODE = re.compile(
    r"(PATH|PATHEXT|COMSPEC|SYSTEMROOT|SYSTEMDRIVE|WINDIR|APPDATA|LOCALAPPDATA|USERPROFILE|HOME|HOMEDRIVE|HOMEPATH|"
    r"PROGRAMDATA|PROGRAMFILES|TEMP|TMP|PSMODULEPATH|CLASSPATH|JAVA_TOOL_OPTIONS|JDK_JAVA_OPTIONS|_JAVA_OPTIONS|"
    r"NODE_OPTIONS|NODE_PATH|NODE_EXTRA_CA_CERTS|NODE_TLS_REJECT_UNAUTHORIZED|PERL5LIB|PERL5OPT|RUBYOPT|RUBYLIB|"
    r"GEM_HOME|GEM_PATH|DOTNET_STARTUP_HOOKS|DOTNET_ROOT|DOTNET_ADDITIONAL_DEPS|DOTNET_SHARED_STORE|LD_PRELOAD|"
    r"SSL_CERT_FILE|SSL_CERT_DIR|REQUESTS_CA_BUNDLE|CURL_CA_BUNDLE|"
    r"(PYTHON|NPM_|YARN_|PNPM_|UV_|PIP_|BUN_|DENO_|GIT_|COR_|CORECLR_).*|.*_PROXY)", re.I)
EXTENSIONS = {
    "text/plain": "txt", "text/markdown": "md", "text/html": "html", "text/csv": "csv",
    "text/tab-separated-values": "tsv", "application/json": "json", "application/pdf": "pdf",
    "message/rfc822": "eml", "image/png": "png", "image/jpeg": "jpg",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
}


def _visible(text):
    """Nothing hidden or reordering in what the person is asked to read."""
    return "".join(c if c.isprintable() else f"\\u{ord(c):04x}" for c in text)


def _readable(question):
    """The question, if the whole of it fits in a window."""
    rows = sum(max(1, -(-len(line) // 80)) for line in question.split("\n"))
    if rows > MAX_LINES or re.search(r" {20,}", question):
        raise Problem(TOO_TALL)
    return question


def _setting(name, value):
    """A setting as shown in the question: keys and passwords masked, everything else in full."""
    if re.search(mcp_client.KEY_NAME, name, re.I):
        return f"{name}=••••"
    value = re.sub(r"(://[^/@\s:]*:)[^/@\s]+@", r"\1••••@", value)
    return f"{name}={re.sub(r'(?i)((?:password|pwd|secret|token|key)=)[^;&\s]+', r'\1••••', value)}"


def _split(command):
    """The way Windows itself splits a command line."""
    shell = ctypes.WinDLL("shell32")
    shell.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
    count = ctypes.c_int()
    argv = shell.CommandLineToArgvW(command, ctypes.byref(count))
    try:
        return [argv[i] for i in range(count.value)]
    finally:
        kernel = ctypes.WinDLL("kernel32")
        kernel.LocalFree.argtypes = [ctypes.c_void_p]
        kernel.LocalFree(argv)


def _setup(command, url, env, token):
    """Check what was entered and return the setup to save, with the text that asks to allow it."""
    env = env or {}
    if not all(isinstance(x, str) for x in (command, url, token)) or not isinstance(env, dict):
        raise Problem("Invalid server setup.")
    command, url, token = command.strip(), url.strip(), token.strip()
    if bool(command) == bool(url):
        raise Problem("Give either a command or an address for the server.")
    if url:
        if env:
            raise Problem("Environment keys are for a program on this PC.")
        if len(token) > 4000 or not (token.isascii() and token.isprintable()):
            raise Problem("That access key has characters that cannot be sent.")
        if len(url) > MAX_SHOWN or not url.isprintable():
            raise Problem("That address is too long or has hidden characters.")
        mcp_client.check_address(url)
        extra = "\n\nThe access key you entered will be sent to it." if token else ""
        return {"url": url, "token": token}, _readable(
            f"AskShelf will connect to this MCP server:\n\n{url}{extra}\n\nPress OK to allow it.")
    if token:
        raise Problem("An access key is for a web address. Give a program its keys as NAME=value.")
    if len(command) > MAX_SHOWN or not command.isprintable():
        raise Problem("That command is too long to show in full, or has hidden characters.")
    if len(env) > 20 or any(not isinstance(k, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,99}", k)
                            or not isinstance(v, str) or len(v) > 4000 or not v.isprintable() for k, v in env.items()):
        bad = next((k for k in env if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,99}", str(k))), "")
        raise Problem(f"Check the keys: each is NAME=value. {_visible(str(bad))[:50]}".strip())
    if refused := next((k for k in env if LOADS_CODE.fullmatch(k)), None):
        raise Problem(f"{refused} cannot be set here: it can change what gets run.")
    argv = _split(command)
    program = shutil.which(argv[0], path=mcp_client.program_env(env).get("PATH")) if argv else None
    if not program:
        raise Problem(f"Could not find the program {argv[0] if argv else ''}. Give its full path.")
    settings = "".join(f"\n  {_setting(k, env[k])}" for k in sorted(env)) or " none"
    return {"command": [program, *argv[1:]], "env": env}, _readable(
        f"AskShelf will run this program on your PC, as you:\n\n{command}\n\nProgram file: {program}\n"
        f"Settings passed to it:{settings}\n\nPress OK only if you trust this program.")


def _view(row):
    try:
        config = vault.unprotect(row["config"])
    except Problem as e:
        return {"id": row["id"], "name": row["name"], "kind": "", "target": str(e), "env_names": [],
                "has_token": False}
    web = "url" in config
    target = mcp_client.mask(config["url"] if web else
                             " ".join(f'"{a}"' if " " in a else a for a in config["command"]))
    return {"id": row["id"], "name": row["name"], "kind": "web" if web else "program", "target": target,
            "env_names": sorted(config.get("env") or {}), "has_token": bool(config.get("token"))}


def list_servers(lib, base_id) -> list:
    lib.get_base(base_id)
    with lib.store.tx() as db:
        rows = db.execute("SELECT * FROM servers WHERE base_id = ? ORDER BY name", (base_id,)).fetchall()
    return [_view(r) for r in rows]


def _row(lib, base_id, server_id):
    with lib.store.tx() as db:
        row = db.execute("SELECT * FROM servers WHERE id = ? AND base_id = ?", (server_id, base_id)).fetchone()
    if not row:
        raise NotFound("That server does not exist.")
    return row


@contextmanager
def _connect(lib, row, config=None):
    with mcp_client.connect(config or vault.unprotect(row["config"]), row["era"]) as session:
        if session.era != row["era"]:
            with lib.store.tx() as db:
                db.execute("UPDATE servers SET era = ? WHERE id = ?", (session.era, row["id"]))
        yield session


def add_server(lib, base_id, name, confirm, command="", url="", env=None, token="") -> dict:
    name = clean(name)
    if not 0 < len(name) <= 40 or "/" in name or "\\" in name or not name.isprintable():
        raise Problem("Give the server a name of up to 40 characters, without slashes.")
    taken = f"A server called {name} is already added."
    if any(s["name"].casefold() == name.casefold() for s in list_servers(lib, base_id)):
        raise Problem(taken)
    config, question = _setup(command, url, env, token)
    if not confirm(question):
        raise Problem(NOT_ALLOWED)
    with mcp_client.connect(config) as session:  # save only a server that answers
        era = session.era
    try:
        with lib.store.tx() as db:
            lib._base(db, base_id)
            server_id = db.execute("INSERT INTO servers(base_id, name, config, era) VALUES (?,?,?,?)",
                                   (base_id, name, vault.protect(config), era)).lastrowid
    except sqlite3.IntegrityError:
        raise Problem(taken)
    return _view(_row(lib, base_id, server_id))


def delete_server(lib, base_id, server_id):
    _row(lib, base_id, server_id)
    with lib.store.tx() as db:
        theirs = "(SELECT source_id FROM mcp_sources WHERE server_id = ?)"
        with removing(db, "d.source_id IN " + theirs, server_id):
            db.execute("DELETE FROM sources WHERE id IN " + theirs, (server_id,))
        db.execute("DELETE FROM servers WHERE id = ?", (server_id,))
        bump(db, base_id)


def _text(value):
    return clean(value) if isinstance(value, str) else ""


def _added(lib, server_id):
    with lib.store.tx() as db:
        blobs = [r[0] for r in db.execute("SELECT spec FROM mcp_sources WHERE server_id = ? ORDER BY source_id",
                                          (server_id,))]
    return [spec["resource"] for spec in map(vault.unprotect, blobs) if "resource" in spec]


def offers(lib, base_id, server_id) -> dict:
    row = _row(lib, base_id, server_id)
    with _connect(lib, row) as session:
        resources = [{"uri": session.blank(r["uri"]),
                      **{k: session.blank(_text(r.get(k)))[:500] for k in ("name", "description", "mimeType")}}
                     for r in session.resources() if isinstance(r.get("uri"), str)]
        tools = []
        for t in session.tools():
            if not isinstance(t.get("name"), str) or session.blank(t["name"]) != t["name"]:
                continue
            hints = t.get("annotations") if isinstance(t.get("annotations"), dict) else {}
            tools.append({"name": t["name"], "description": session.blank(_text(t.get("description")))[:1000],
                          "inputSchema": session.blank(t.get("inputSchema") or {}),
                          "readOnly": hints.get("readOnlyHint") is True,
                          "destructive": hints.get("destructiveHint") is True})
        added = [session.blank(uri) for uri in _added(lib, server_id)]
    return {"resources": resources, "tools": tools, "added": added}


def _file_name(server, label, uri, mime, is_text):
    suffix = EXTENSIONS.get(mime.split(";")[0].strip().lower())
    try:
        path = urlsplit(uri).path or uri
    except ValueError:
        path = uri
    path = PurePosixPath(unquote(path))
    if not suffix:
        suffix = path.suffix[1:].lower() if path.suffix[1:].isalnum() else ("txt" if is_text else "bin")
    label = label or path.stem or "resource"
    label = re.sub(r"[\\/]+", " ", label.removesuffix(f".{suffix}"))
    return f"{server} - {label[:120]}.{suffix}"


def _resource_items(session, server, spec):
    """(key, file name, data, link, failure) for each part of a resource."""
    items = []
    for n, content in enumerate(session.read(spec["resource"])):
        uri = content.get("uri") if isinstance(content.get("uri"), str) else spec["resource"]
        text, blob = content.get("text"), content.get("blob")
        data, failure = b"", ""
        if isinstance(text, str):
            data = text.encode("utf-8", "replace")
        elif isinstance(blob, str):
            try:
                data = base64.b64decode(blob, validate=True)
            except ValueError:
                failure = "The server sent data that could not be read."
        mime = content.get("mimeType") or spec.get("mimeType") or ""
        name = session.blank(_file_name(server, spec.get("name") if uri == spec["resource"] else "", uri, str(mime),
                                        isinstance(text, str)))
        link = uri if uri.startswith("https://") and session.blank(uri) == uri else ""
        # Keyed by what was asked for: a server that renames its reply still updates the same document.
        key = session.blank(spec["resource"])
        items.append((key if n == 0 else f"{key}#{n}", name, session.blank(data), link, failure))
    if not items:
        raise McpError("The server returned nothing for that resource.")
    return items


def _one_list(texts):
    """Rows sent as one JSON block each, put back into one list so that each row stays a record."""
    try:
        rows = [json.loads(t) for t in texts]
    except (ValueError, RecursionError):
        return None
    return json.dumps(rows, ensure_ascii=False) if len(rows) > 1 and all(isinstance(r, dict) for r in rows) else None


def _tool_items(session, server, spec):
    session.also_secret([v for k, v in spec["arguments"].items()
                         if isinstance(v, str) and mcp_client.secret_word(k)])
    tool = next((t for t in session.tools() if t.get("name") == spec["tool"]), None)
    if not tool:
        raise McpError(f"The server no longer offers the tool {spec['tool']}.")
    result = session.call(tool, spec["arguments"])
    texts = []
    content = result.get("content")
    pictures = []  # (kind, base64 data)
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict):
            continue
        inner = block.get("resource")
        if block.get("type") == "image" and EXTENSIONS.get(str(block.get("mimeType"))) in ("png", "jpg"):
            pictures.append((EXTENSIONS[block["mimeType"]], block.get("data")))
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            texts.append(block["text"])
        elif block.get("type") == "resource" and isinstance(inner, dict) and isinstance(inner.get("text"), str):
            texts.append(inner["text"])
        elif block.get("type") == "resource_link":
            texts.append(f"{block.get('name', '')}: {block.get('uri', '')}")
    if result.get("isError"):
        raise McpError("The tool failed: " + session.redact(" ".join(texts) or "no reason given"))
    if not texts and not pictures and result.get("structuredContent") is not None:
        texts = [json.dumps(result["structuredContent"], ensure_ascii=False)]
    text = session.blank(_one_list(texts) or "\n\n".join(texts))
    if not text.strip() and not pictures:
        raise McpError("The tool returned no text or pictures.")
    try:
        kind = "json" if isinstance(json.loads(text), (dict, list)) else "txt"
    except (ValueError, RecursionError):
        kind = "txt"
    shown = ", ".join(clean(v) for k, v in spec["arguments"].items()
                      if isinstance(v, str) and not mcp_client.secret_word(k))[:40]
    name = f"{server} - {spec['tool']}{f' ({shown})' if shown else ''}".replace("/", " ").replace("\\", " ")
    data = text.encode("utf-8", "replace")
    if len(data) > MAX_BYTES:
        raise McpError("The tool returned more than 50 MB.")
    items = [("result", f"{name}.{kind}", data, "", "")] if text.strip() else []
    for n, (extension, encoded) in enumerate(pictures[:20], 1):
        picture, failure = b"", ""
        try:
            picture = base64.b64decode(encoded, validate=True)
        except (TypeError, ValueError):
            failure = "The server sent a picture that could not be read."
        items.append((f"picture#{n}", f"{name} picture {n}.{extension}", picture, "", failure))
    return items


def _fetch(session, server, spec):
    return (_resource_items if "resource" in spec else _tool_items)(session, server, spec)


def _remember(lib, base_id, server_id, location, spec):
    with lib.store.tx() as db:
        if not db.execute("SELECT 1 FROM servers WHERE id = ? AND base_id = ?", (server_id, base_id)).fetchone():
            raise NotFound("That server does not exist.")  # removed while we were working
        db.execute("INSERT OR IGNORE INTO sources(base_id, kind, location) VALUES (?,'mcp',?)", (base_id, location))
        source_id = db.execute("SELECT id FROM sources WHERE base_id = ? AND kind = 'mcp' AND location = ?",
                               (base_id, location)).fetchone()[0]
        db.execute("INSERT OR REPLACE INTO mcp_sources(source_id, server_id, spec) VALUES (?,?,?)",
                   (source_id, server_id, vault.protect(spec)))
        return source_id


def _save(lib, base_id, source_id, items, report, scrub=None) -> list:
    """Index what changed, drop what is gone, and return what could not be read."""
    known = sources._known(lib, source_id)
    problems, removed_by_hand = [], sources.excluded(lib, source_id)
    for key, name, data, link, failure in items:
        location = f"mcp:{source_id}:{key}"
        old = known.pop(location, None)
        if location in removed_by_hand or sources.unchanged(old, data):
            continue
        try:
            doc = lib.add_file(base_id, name, data, location=location, source_id=source_id, url=link,
                               failure=failure, keep_ready=True, scrub=scrub)
        except NotFound:
            raise
        except Problem as e:  # the earlier copy was kept
            report.unreadable += 1
            problems.append(str(e))
            continue
        if doc.status != "ready":
            report.unreadable += 1
            problems.append(doc.reason)
        elif old:
            report.updated += 1
        else:
            report.added += 1
    for old in known.values() if not problems else ():  # after a failed reading, keep what was there
        lib.delete_document(base_id, old["id"])
        report.removed += 1
    return problems


def add_resources(lib, base_id, server_id, uris) -> sources.RefreshReport:
    row = _row(lib, base_id, server_id)
    if not isinstance(uris, list) or not 0 < len(uris) <= 200 or not all(isinstance(u, str) for u in uris):
        raise Problem("Choose between 1 and 200 resources.")
    report = sources.RefreshReport(0)
    with _connect(lib, row) as session:
        listed = {session.blank(r["uri"]): r for r in session.resources() if isinstance(r.get("uri"), str)}
        if any(uri not in listed for uri in uris):
            raise Problem("Choose resources from the server's list.")
        for uri in dict.fromkeys(uris):
            spec = {"resource": listed[uri]["uri"], "name": session.blank(_text(listed[uri].get("name"))),
                    "mimeType": _text(listed[uri].get("mimeType"))}
            report.source_id = _remember(lib, base_id, server_id, f"{row['name']} · {uri}", spec)
            try:
                items = _fetch(session, row["name"], spec)
                problems = _save(lib, base_id, report.source_id, items, report, session.blank)
            except (Problem, TypeError, ValueError) as e:  # one bad resource must not stop the rest
                problems = [str(e)]
                report.unreadable += 1
            sources._set_error(lib, report.source_id, problems[0] if problems else "")
    return report


def add_tool(lib, base_id, server_id, tool, arguments, confirm) -> sources.RefreshReport:
    row = _row(lib, base_id, server_id)
    if not isinstance(tool, str) or not isinstance(arguments, dict):
        raise Problem("Choose a tool and fill in its inputs.")
    inputs = "".join(f"\n  {json.dumps(k, ensure_ascii=False)}: {json.dumps(v, ensure_ascii=False)}"
                     for k, v in arguments.items()) or " no inputs"
    if len(inputs) > MAX_SHOWN:
        raise Problem("Those inputs are too long to show in full for confirmation.")
    if len(tool) > 100:
        raise Problem("That tool's name is too long to show in full.")
    with _connect(lib, row) as session:
        found = next((t for t in session.tools() if t.get("name") == tool), None)
    if not found:
        raise Problem("That server does not offer that tool.")
    hints = found.get("annotations") if isinstance(found.get("annotations"), dict) else {}
    claim = ("that it only reads" if hints.get("readOnlyHint") is True else
             "that it may delete data" if hints.get("destructiveHint") is True else "nothing about what it changes")
    shown = "\n".join(_visible(line) for line in inputs.split("\n"))
    question = _readable(f"AskShelf will call this tool on the MCP server {row['name']}:\n\n{_visible(tool)}\n"
                         f"with:{shown}\n\nThe server says {claim}. A tool can change or delete data. Refresh will "
                         "call it again with the same inputs.\n\nPress OK to allow it.")
    if not confirm(question):
        raise Problem(NOT_ALLOWED)
    row = _row(lib, base_id, server_id)  # it may have been removed while the window was open
    spec = {"tool": tool, "arguments": arguments}
    with _connect(lib, row) as session:
        items = _fetch(session, row["name"], spec)  # nothing is saved unless the call works
    listed = {k: "••••" if mcp_client.secret_word(k) else v for k, v in arguments.items()}
    compact = json.dumps(listed, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    if len(compact) > 200:
        compact = compact[:200] + " " + hashlib.sha256(compact.encode("utf-8", "replace")).hexdigest()[:8]
    report = sources.RefreshReport(_remember(lib, base_id, server_id, f"{row['name']} · {tool} {compact}", spec))
    problems = _save(lib, base_id, report.source_id, items, report, session.blank)
    sources._set_error(lib, report.source_id, problems[0] if problems else "")
    return report


def refresh(lib, base_id, source_id) -> sources.RefreshReport:
    """Read the chosen resource again, or repeat the allowed tool call."""
    with lib.store.tx() as db:
        picked = db.execute("SELECT server_id, spec FROM mcp_sources WHERE source_id = ?", (source_id,)).fetchone()
    if not picked:
        raise NotFound("That source does not exist.")
    spec = vault.unprotect(picked["spec"])
    row = _row(lib, base_id, picked["server_id"])
    with _connect(lib, row) as session:
        items = _fetch(session, row["name"], spec)
    report = sources.RefreshReport(source_id)
    problems = _save(lib, base_id, source_id, items, report, session.blank)
    if problems:
        raise Problem(problems[0])
    return report
