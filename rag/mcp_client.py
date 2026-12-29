"""Talks to another MCP server: a program on this PC (stdio) or a web address (Streamable HTTP).

Speaks the current protocol (2026-07-28: no handshake) and the older one (initialize), one connection per task.
"""
import base64
import ctypes
import json
import math
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from collections import deque
from contextlib import contextmanager
from ctypes import wintypes
from urllib.parse import urlsplit

import httpx

from . import Problem
from .readers import MAX_BYTES, clean

MODERN, LEGACY = "2026-07-28", "2025-11-25"
LEGACY_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MODERN_ERRORS = (-32020, -32021, -32022)  # only a current server sends these
CLIENT = {"name": "askshelf", "version": "3"}
PROBE_TIMEOUT, START_TIMEOUT, TIMEOUT = 20, 90, 120  # seconds, for one request
OPERATION_TIMEOUT = 900  # and for one whole task, such as adding many resources
TOO_LONG = "The server took too long altogether. Try fewer items at a time."
MAX_MESSAGE = MAX_BYTES * 2  # a 50 MB file sent as base64, with room to spare
MAX_QUEUED = MAX_MESSAGE  # bytes of a program's output held until they are read
MAX_ITEMS = 2000
LOOPBACK = ("127.0.0.1", "localhost", "::1")
# What a local program is given, besides the keys entered for it.
INHERITED = ("APPDATA", "COMSPEC", "HOMEDRIVE", "HOMEPATH", "LOCALAPPDATA", "NUMBER_OF_PROCESSORS", "OS", "PATH",
             "PATHEXT", "PROCESSOR_ARCHITECTURE", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "SYSTEMDRIVE",
             "SYSTEMROOT", "TEMP", "TMP", "USERNAME", "USERPROFILE", "WINDIR")
NOT_UNDERSTOOD = "The server sent a reply AskShelf does not understand."
KEY_NAME = r"KEY|TOKEN|SECRET|PASS|PWD|AUTH|CRED|COOKIE|SESSION|PRIVATE|(^|_)(PAT|SAS|PIN|SIG)($|_)"
ADDRESS_NAME = r"URL|URI|DSN|CONN"  # these often carry a password


class McpError(Problem):
    """The other server could not be used."""


class _Stopped(McpError):
    """The program ended."""


class _Remote(Exception):
    """The server answered with an error."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, str(message)


class _Timeout(Exception):
    pass


def program_env(extra):
    return {**{k: os.environ[k] for k in INHERITED if k in os.environ}, **extra}


def is_secret(name, value):
    """Whether a setting given to a program should be kept out of saved content."""
    if re.search(f"{KEY_NAME}|{ADDRESS_NAME}", name, re.I):
        return True
    if os.path.exists(value):  # a file or folder the program is to work with
        return False
    parts = re.split(r"[\s\-_.,;:/\\]+", value)  # words and numbers are ordinary; a long mixture of both is not
    return any(len(p) > 20 or len(p) >= 6 and re.search("[A-Za-z]", p) and re.search("[0-9]", p) for p in parts)


SECRET_WORDS = {"key", "apikey", "token", "secret", "pass", "password", "passwd", "pwd", "auth", "authorization",
                "credential", "credentials", "pat", "sig", "pin"}
# Where a key can be typed into a command or an address: (name)(separator)(value).
_KEY_PLACES = (r'''(--?[\w-]+)(=|\s+(?!-))("[^"]*"|[^\s"]+)''', r'''([\w-]+)(=)("[^"]*"|[^\s&;"#]+)''')
_ALWAYS = (r'''(?i)(bearer)(\s+)([^\s"]+)''', r"(://[^/@\s:]*)(:)([^/@\s]+(?=@))")


def secret_word(name):
    """Whether an option or input of this name holds a key: apiKey and --api-key do, keyboard does not."""
    return any(w.lower() in SECRET_WORDS for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z0-9]+", name))


def _keys(text):
    for pattern in (*_KEY_PLACES, *_ALWAYS):
        for found in re.finditer(pattern, text):
            if pattern in _ALWAYS or secret_word(found[1]):
                yield pattern, found


def mask(text):
    """A command or address with the keys in it hidden."""
    spans = sorted({found.span(3) for _, found in _keys(text)}, reverse=True)
    for start, end in spans:
        if "••••" not in text[start:end]:
            text = text[:start] + "••••" + text[end:]
    return text


def keys_in(text):
    return [found[3].strip('"') for _, found in _keys(text)]


def _sound(value):
    """A reply with nothing in it that cannot be stored or shown: half characters and numbers that are not numbers."""
    if isinstance(value, str):
        return value.encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, list):
        return [_sound(v) for v in value]
    if isinstance(value, dict):
        return {_sound(k): _sound(v) for k, v in value.items()}
    return value


def _part(result, key, kind):
    """result[key] if it is missing or of the right kind."""
    value = result.get(key)
    if value is not None and not isinstance(value, kind):
        raise McpError(NOT_UNDERSTOOD)
    return value or kind()


def _contain(process):
    """Put the program in a Windows job, so that closing the job also ends anything it started."""
    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("Basic", Basic), ("IoInfo", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    kernel = ctypes.WinDLL("kernel32")
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    job = kernel.CreateJobObjectW(None, None)
    limits = Extended()
    limits.Basic.LimitFlags = 0x2000  # kill everything in the job when it is closed
    held = (job and kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
            and kernel.AssignProcessToJobObject(job, int(process._handle)))
    if not held:
        try:
            process.wait(0.5)  # one that has already ended needs no job
        except subprocess.TimeoutExpired:
            process.kill()
            if job:
                kernel.CloseHandle(job)
            raise McpError("The program could not be contained, so it was stopped.")
    return lambda: kernel.CloseHandle(job)


class _Program:
    def __init__(self, command, extra_env):
        env = program_env(extra_env)
        exe = shutil.which(command[0], path=env.get("PATH"))
        if not exe:
            raise McpError(f"Could not find the program {command[0]}.")
        if exe.lower().endswith((".cmd", ".bat")) and any(c in a for a in command[1:] for c in '&|<>^%"\r\n'):
            raise McpError('That command has characters that Windows would treat as more commands: & | < > ^ % "')
        try:
            self.process = subprocess.Popen(
                [exe, *command[1:]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=env, cwd=os.path.expanduser("~"), creationflags=subprocess.CREATE_NO_WINDOW)
        except OSError as e:
            raise McpError(f"Could not start {command[0]}: {e.strerror}.")
        self.end_job = _contain(self.process)
        self.headers, self.closed = {}, False
        self.lines, self.errors = queue.Queue(), deque(maxlen=3)
        self.queued, self.room = 0, threading.Condition()  # bytes waiting in lines
        self.outgoing = queue.Queue(maxsize=100)
        threading.Thread(target=self._write_input, daemon=True).start()
        self.out = threading.Thread(target=self._read_output, daemon=True)
        self.err = threading.Thread(target=self._read_errors, daemon=True)
        self.out.start()
        self.err.start()

    def _read_output(self):
        try:
            while line := self.process.stdout.readline(MAX_MESSAGE):
                with self.room:
                    self.room.wait_for(lambda: self.closed or self.queued < MAX_QUEUED)
                    if self.closed:
                        return
                    self.queued += len(line)
                self.lines.put(line)
                if not line.endswith(b"\n"):
                    break
        finally:
            self.lines.put(None)

    def _read_errors(self):
        while line := self.process.stderr.readline(4000):
            if text := line.decode("utf-8", "replace").strip():
                self.errors.append(text)

    def _write_input(self):
        try:
            while (data := self.outgoing.get()) is not None:
                self.process.stdin.write(data)
                self.process.stdin.flush()
            self.process.stdin.close()
        except (OSError, ValueError):
            pass  # the program is gone; reading its output says so

    def _stopped(self):
        self.err.join(1)
        said = " ".join(self.errors)
        return _Stopped("The program stopped." + (f" It said: {said}" if said else ""))

    def _send(self, message):
        try:
            self.outgoing.put_nowait(json.dumps(message).encode("ascii") + b"\n")
        except queue.Full:
            pass  # it has stopped reading, and the request will run out of time

    def notify(self, message, headers):
        self._send(message)

    def request(self, message, timeout, headers):
        self._send(message)
        deadline = time.monotonic() + timeout
        while True:
            if time.monotonic() > deadline:  # also when it never stops talking
                raise _Timeout
            try:
                line = self.lines.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty:
                raise _Timeout
            if line is None:
                self.lines.put(None)
                raise self._stopped()
            with self.room:
                self.queued -= len(line)
                self.room.notify_all()
            if len(line) >= MAX_MESSAGE:
                raise McpError("The server sent a reply larger than AskShelf accepts.")
            try:
                reply = json.loads(line.decode("utf-8"))
            except (ValueError, RecursionError):
                continue  # something printed by mistake
            if not isinstance(reply, dict):
                continue
            if "method" in reply:
                if "id" in reply:  # an older server asking us something
                    answer = {"result": {}} if reply["method"] == "ping" else {
                        "error": {"code": -32601, "message": "Not supported."}}
                    self._send({"jsonrpc": "2.0", "id": reply["id"], **answer})
                continue
            if reply.get("id") == message["id"]:
                return reply

    def close(self):
        if self.closed:
            return
        with self.room:
            self.closed = True
            self.room.notify_all()
        try:
            self.outgoing.put_nowait(None)  # closes its input, which asks it to finish
            self.process.wait(2)
        except (queue.Full, subprocess.TimeoutExpired):
            pass
        self.end_job()
        try:
            self.process.wait(5)
        except subprocess.TimeoutExpired:
            self.process.kill()


def check_address(url):
    """HTTPS, or plain HTTP to this PC only. Returns the host."""
    try:
        parts = urlsplit(url)
        host, _ = parts.hostname, parts.port
        safe = host and not parts.username and not parts.password and (
            parts.scheme == "https" or parts.scheme == "http" and host in LOOPBACK)
    except ValueError:
        safe = False
    if not safe:
        raise McpError("Use an address starting with https:// (http:// only for a server on this PC).")
    return host


class _Web:
    def __init__(self, url, token):
        host = check_address(url)
        self.url = url
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.client = httpx.Client(follow_redirects=False, trust_env=host not in LOOPBACK)

    def _headers(self, extra):
        return {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
                **self.headers, **extra}

    def notify(self, message, headers):
        try:
            with self.client.stream("POST", self.url, content=json.dumps(message), headers=self._headers(headers),
                                    timeout=30):
                pass
        except httpx.HTTPError:
            raise McpError("Could not reach the server.")

    def request(self, message, timeout, headers):
        deadline = time.monotonic() + timeout
        try:
            with self.client.stream("POST", self.url, content=json.dumps(message), headers=self._headers(headers),
                                    timeout=timeout) as response:
                status = response.status_code
                if status in (401, 403):
                    raise McpError("The server refused the access key.")
                if 300 <= status < 400:
                    raise McpError("The server has moved. Use its new address.")
                if status >= 400:
                    raise self._failure(status, self._body(response, deadline, limit=100_000))
                if session := response.headers.get("mcp-session-id"):
                    self.headers["Mcp-Session-Id"] = session
                if response.headers.get("content-type", "").startswith("text/event-stream"):
                    return self._event(response, message["id"], deadline)
                reply = json.loads(self._body(response, deadline))
        except httpx.TimeoutException:
            raise _Timeout
        except httpx.HTTPError:
            raise McpError("Could not reach the server.")
        except (ValueError, RecursionError):
            raise McpError("That address did not answer like an MCP server.")
        if not isinstance(reply, dict):
            raise McpError("That address did not answer like an MCP server.")
        return reply

    def _body(self, response, deadline, limit=MAX_MESSAGE):
        data = bytearray()
        for chunk in response.iter_bytes():
            data += chunk
            if len(data) > limit:
                raise McpError("The server sent a reply larger than AskShelf accepts.")
            if time.monotonic() > deadline:
                raise _Timeout
        return bytes(data)

    def _event(self, response, request_id, deadline):
        """The reply to our request from an event stream."""
        data = []
        for line in self._lines(response, deadline):
            if line.startswith("data:"):
                data.append(line[5:].removeprefix(" "))
            elif not line and data:
                text, data = "\n".join(data), []
                if text.strip():
                    reply = json.loads(text)
                    if isinstance(reply, dict) and reply.get("id") == request_id and "method" not in reply:
                        return reply
        raise McpError("The server closed the connection without answering.")

    def _lines(self, response, deadline):
        """Lines as they arrive. Unlike iter_lines, an endless line cannot outlast the limits."""
        pending, size = bytearray(), 0
        for chunk in response.iter_bytes():
            size += len(chunk)
            if size > MAX_MESSAGE:
                raise McpError("The server sent a reply larger than AskShelf accepts.")
            if time.monotonic() > deadline:
                raise _Timeout
            pending += chunk
            if b"\n" in chunk or b"\r" in chunk:
                *lines, rest = re.split(rb"\r\n|\n|\r(?!\Z)", bytes(pending))
                pending = bytearray(rest)
                for line in lines:
                    yield line.decode("utf-8", "replace")

    def _failure(self, status, body):
        try:
            error = json.loads(body)["error"]
            return _Remote(error.get("code"), error.get("message"))
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            return _Remote(None, f"HTTP {status}")

    def close(self):
        if "Mcp-Session-Id" in self.headers:
            try:
                with self.client.stream("DELETE", self.url, headers=self.headers, timeout=10):
                    pass
            except httpx.HTTPError:
                pass
        self.client.close()


def _header_value(value):
    text = ("true" if value else "false") if isinstance(value, bool) else str(value)
    plain = all(" " <= c <= "~" for c in text) and text == text.strip() and not text.startswith("=?base64?")
    return text if plain else f"=?base64?{base64.b64encode(text.encode()).decode()}?="


def _mirrored(schema, arguments):
    """Headers a current server asks for, repeating some tool inputs (x-mcp-header)."""
    headers = {}
    properties = schema.get("properties") if isinstance(schema, dict) else None
    for name, spec in (properties if isinstance(properties, dict) else {}).items():
        value = arguments.get(name) if isinstance(arguments, dict) else None
        if value is None or not isinstance(spec, dict):
            continue
        header = spec.get("x-mcp-header")
        if isinstance(header, str) and re.fullmatch(r"[A-Za-z0-9!#$%&'*+.^_`|~-]{1,80}", header) \
                and isinstance(value, (str, int, float, bool)):
            headers[f"Mcp-Param-{header}"] = _header_value(value)
        headers.update(_mirrored(spec, value))
    return headers


def _without(text, secrets):
    for secret in secrets:
        text = text.replace(secret, "•••")
    return text


class Session:
    def __init__(self, transport, secrets, private):
        self.transport, self._secrets, self._private = transport, secrets, private
        self.era, self.capabilities, self._id = "", {}, 0
        self.deadline = time.monotonic() + OPERATION_TIMEOUT

    def also_secret(self, values):
        """Keys given later, such as a tool's inputs."""
        more = [v for v in values if len(v) >= 4]
        self._secrets = sorted({*self._secrets, *more}, key=len, reverse=True)
        self._private = sorted({*self._private, *more}, key=len, reverse=True)

    def redact(self, text):
        """A message from the server, safe to show: short, on one line, and without any value given to it."""
        return clean(_without(str(text), self._secrets))[:300]

    def blank(self, value):
        """Something from the server to be saved or shown, with any key it echoed blanked out."""
        if isinstance(value, str):
            return _without(value, self._private)
        if isinstance(value, bytes):
            for secret in self._private:
                for coding in ("utf-8", "utf-16-le"):
                    value = value.replace(secret.encode(coding), "***".encode(coding))
            return value
        if isinstance(value, list):
            return [self.blank(v) for v in value]
        if isinstance(value, dict):
            return {self.blank(k): self.blank(v) for k, v in value.items()}
        return value

    def _rpc(self, method, params=None, timeout=None, extra=None):
        self._id += 1
        params, headers = dict(params or {}), {}
        if self.era == "modern":
            params["_meta"] = {"io.modelcontextprotocol/protocolVersion": MODERN,
                               "io.modelcontextprotocol/clientInfo": CLIENT,
                               "io.modelcontextprotocol/clientCapabilities": {}}
            headers = {"MCP-Protocol-Version": MODERN, "Mcp-Method": method, **(extra or {})}
            if method in ("tools/call", "resources/read"):
                headers["Mcp-Name"] = _header_value(params.get("name", params.get("uri")))
        message = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise McpError(TOO_LONG)
        try:
            reply = self.transport.request(message, min(timeout or TIMEOUT, left), headers)
        except _Timeout:
            if time.monotonic() >= self.deadline:
                raise McpError(TOO_LONG)
            raise
        if "error" in reply:
            error = reply["error"] if isinstance(reply["error"], dict) else {}
            raise _Remote(error.get("code"), error.get("message", "unknown error"))
        result = reply.get("result")
        if not isinstance(result, dict):
            raise McpError(NOT_UNDERSTOOD)
        result = _sound(result)
        if result.get("resultType") == "input_required":
            raise McpError("The server asked for more information, which AskShelf cannot give.")
        return result

    def _discover(self):
        self.era = "modern"
        try:
            found = self._rpc("server/discover", timeout=PROBE_TIMEOUT)
        except _Remote as e:
            if e.code in MODERN_ERRORS:
                raise McpError(f"The server refused the connection: {self.redact(e.message)}")
            raise
        if MODERN not in _part(found, "supportedVersions", list):
            raise McpError("This server needs a protocol version that AskShelf does not speak.")
        self.capabilities = _part(found, "capabilities", dict)

    def _initialize(self):
        self.era = "legacy"
        result = self._rpc("initialize", {"protocolVersion": LEGACY, "capabilities": {}, "clientInfo": CLIENT},
                           timeout=START_TIMEOUT)
        if result.get("protocolVersion") not in LEGACY_VERSIONS:
            raise McpError("This server needs a protocol version that AskShelf does not speak.")
        self.transport.headers["MCP-Protocol-Version"] = result["protocolVersion"]
        self.capabilities = _part(result, "capabilities", dict)
        self.transport.notify({"jsonrpc": "2.0", "method": "notifications/initialized"}, {})

    def start(self, era=""):
        """era: what this server spoke last time. The other one is tried if that fails."""
        first, second = self._discover, self._initialize
        if era == "legacy":
            first, second = second, first
        try:
            first()
        except (_Remote, _Timeout):
            second()

    def _ask(self, method, params=None, extra=None):
        try:
            return self._rpc(method, params, extra=extra)
        except _Remote as e:
            raise McpError(f"The server said: {self.redact(e.message)}")
        except _Timeout:
            raise McpError("The server did not answer in time.")

    def _list(self, method, key):
        items, cursor = [], None
        for _ in range(100):
            result = self._ask(method, {"cursor": cursor} if cursor else {})
            items += [x for x in _part(result, key, list) if isinstance(x, dict)]
            cursor = _part(result, "nextCursor", str)
            if len(cursor) > 4000:
                raise McpError(NOT_UNDERSTOOD)
            if not cursor or len(items) >= MAX_ITEMS:
                break
        return items[:MAX_ITEMS]

    def resources(self):
        return self._list("resources/list", "resources") if "resources" in self.capabilities else []

    def tools(self):
        return self._list("tools/list", "tools") if "tools" in self.capabilities else []

    def read(self, uri):
        contents = _part(self._ask("resources/read", {"uri": uri}), "contents", list)
        return [c for c in contents if isinstance(c, dict)]

    def call(self, tool, arguments):
        return self._ask("tools/call", {"name": tool["name"], "arguments": arguments},
                         extra=_mirrored(tool.get("inputSchema"), arguments))


@contextmanager
def connect(config, era=""):
    """config: {"command": [...], "env": {...}} for a program, or {"url": ..., "token": ...}."""
    token, env = config.get("token", ""), config.get("env") or {}
    longest_first = lambda values: sorted((v for v in values if len(v) >= 4), key=len, reverse=True)
    typed = keys_in(config.get("url") or " ".join(config.get("command") or []))
    secrets = longest_first([token, *env.values(), *typed])
    # Only what looks like a key is blanked in content: a setting such as LOG_LEVEL=info must not blank words.
    private = longest_first([token, *typed, *(v for k, v in env.items() if is_secret(k, v))])

    def open_transport():
        return _Web(config["url"], token) if "url" in config else _Program(config["command"], env)

    transport = open_transport()
    session = Session(transport, secrets, private)
    try:
        try:
            session.start(era)
        except _Stopped:  # an older program may end on a first message it does not know
            transport.close()
            transport = open_transport()
            session = Session(transport, secrets, private)
            session._initialize()
        yield session
    except _Remote as e:
        raise McpError(f"The server said: {session.redact(e.message)}")
    except _Timeout:
        raise McpError("The server did not answer in time.")
    except McpError as e:
        raise McpError(session.redact(e))
    except Problem:
        raise
    except (AttributeError, KeyError, RecursionError, TypeError, ValueError):
        raise McpError(NOT_UNDERSTOOD)
    finally:
        transport.close()
