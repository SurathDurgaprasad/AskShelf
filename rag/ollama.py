"""Talks to Ollama on this PC only: a direct connection, no proxy or redirects."""
import http.client
import json
import re

import numpy

from . import Problem

QUERY_PREFIX = "Instruct: Retrieve passages that answer this question.\nQuery: "


class Unavailable(Problem):
    pass


class TooLong(Problem):
    """The input does not fit in the model's working memory."""


class Ollama:
    def __init__(self, port: int = 11434):
        self.port = port

    def _call(self, path, body=None, timeout=10):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            raw = json.dumps(body).encode() if body is not None else None
            conn.request("POST" if raw else "GET", "/api/" + path, raw, {"Content-Type": "application/json"})
            response = conn.getresponse()
            payload = response.read()
            if response.status != 200:
                detail = payload.decode("utf-8", "replace")[:200]
                if response.status == 400 and ("context size" in detail or "context length" in detail):
                    raise TooLong("That was too long for the answer model.")
                raise Unavailable(f"Ollama returned HTTP {response.status}: {detail}")
            result = json.loads(payload)
            if not isinstance(result, dict) or "error" in result:
                raise Unavailable("Ollama returned an unexpected response.")
            return result
        except (OSError, http.client.HTTPException, ValueError):
            raise Unavailable(f"Cannot reach Ollama on port {self.port}. Start Ollama and try again.")
        finally:
            conn.close()

    def installed(self) -> set:
        """Names of models stored on this PC."""
        return {m["name"] for m in self._call("tags").get("models", [])
                if m.get("name") and "cloud" not in m["name"].lower()
                and not (m.get("remote_model") or m.get("remote_host"))}

    def _check(self, model):
        if "cloud" in model.lower():
            raise Problem("Choose a local model. Cloud models send your text off this PC.")
        full = model if ":" in model.rsplit("/", 1)[-1] else model + ":latest"
        if full not in self.installed():
            raise Unavailable(f"Missing local model {model}. Run: ollama pull {model}")
        details = self._call("show", {"model": model})
        if details.get("remote_model") or details.get("remote_host"):
            raise Problem("Choose a local model. That one runs on another computer.")

    def embed(self, model, texts, query=False) -> numpy.ndarray:
        self._check(model)
        if query and "qwen3-embedding" in model.lower():
            texts = [QUERY_PREFIX + t for t in texts]
        result = self._call("embed", {"model": model, "input": list(texts)}, timeout=600).get("embeddings")
        if not isinstance(result, list) or len(result) != len(texts):
            raise Unavailable("Ollama returned an incomplete set of vectors.")
        vectors = numpy.asarray(result, dtype=numpy.float32)
        norms = numpy.linalg.norm(vectors, axis=1, keepdims=True)
        if not numpy.all(numpy.isfinite(norms)) or numpy.any(norms == 0):
            raise Unavailable("The search model returned an unusable vector.")
        return vectors / norms

    def chat(self, model, messages, keep_alive=None) -> str:
        self._check(model)
        body = {"model": model, "messages": messages, "stream": False, "truncate": False,  # never cut silently
                "options": {"temperature": 0.1, "num_ctx": 8192, "num_predict": 650}}
        if model.lower().startswith("qwen3"):
            body["think"] = False
        if keep_alive:
            body["keep_alive"] = keep_alive
        answer = (self._call("chat", body, timeout=600).get("message") or {}).get("content")
        answer = re.sub(r"(?s)<think>.*?</think>", "", answer or "").strip()
        if not answer:
            raise Unavailable("The model returned no answer.")
        return answer
