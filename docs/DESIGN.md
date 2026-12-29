# Design

## What it is for

Ask questions about your own documents and get answers you can check, without sending the documents anywhere.
One program serves any subject: you make a knowledge base, add content and ask. A new business or topic needs
no code.

It would count as failure if it gave a confident answer the documents do not support, or if data left the PC
without the user knowing.

## From a document to an answer

1. **Read.** A reader for the file type turns it into passages, each with its place (page, row, heading).
2. **Store.** Passages go into one SQLite database: the words into a full-text index, and later a vector for
   each passage, made in the background by a local embedding model.
3. **Search.** Exact words (BM25) and meaning (vector similarity) are ranked separately and merged by rank.
   Weak matches are dropped. A code in the question, such as `KD-27`, narrows the result to passages that have it.
4. **Answer.** The local model gets only those passages, as data and not as instructions, and must cite them.
5. **Check.** An answer with a missing or wrong citation, or a number that is not in the cited passage, is
   not shown; the passages are shown instead. If nothing supports an answer, it says so.

With **CAG** on, a small knowledge base is given to the model whole, and Ollama reuses what it has read.

## The parts

| File | Does |
|---|---|
| `rag/readers/` | One module per format; `@reader("ext")` registers it |
| `rag/library.py`, `rag/store.py` | Knowledge bases, documents, the database and its upgrades |
| `rag/sources.py`, `rag/web_fetch.py` | Folders, web pages, refresh and the schedule |
| `rag/indexer.py`, `rag/search.py`, `rag/answer.py` | Vectors, search, cited answers |
| `rag/ollama.py`, `rag/ocr.py` | Local models and Tesseract |
| `rag/server.py`, `web/` | The page and the HTTP API |
| `rag/mcp.py`, `mcp_server.py` | MCP server: AI tools read your knowledge bases |
| `rag/mcp_client.py`, `rag/mcp_sources.py` | MCP client: content from other servers |
| `rag/confirm.py`, `rag/vault.py`, `rag/gate.py` | The confirmation window, encrypted setups, the content gate |

## Safety

- The server listens on this PC only, checks the address and origin of each request, and needs a key.
- Anyone who can read the data folder can read that key, so the key alone cannot make AskShelf run a program or
  make a new tool call. Those need **OK** in a Windows window that the page and the API cannot reach.
- Settings that could change which code runs (`PATH`, `NODE_OPTIONS`, proxies, package sources) are refused.
- A program that AskShelf starts is put in a Windows job, so it and everything it started end together. It gets a
  basic environment and only the keys you entered.
- Saved server setups and keys are encrypted for your Windows account. Keys are masked where they are shown.
- Deleted text is wiped from the database and its search index.
- AI tools see only knowledge bases that are switched on for them, and can only read.
- Web pages are fetched over HTTPS from public addresses only, without cookies or redirects to private hosts.
- Documents are treated as untrusted: the model is told to take no instructions from them, and nothing in a
  document can run a tool.

`rag/gate.py` is the one place content passes before it is stored or sent to a model, ready for a filter or
redaction step.

## Choices

| Choice | Why |
|---|---|
| SQLite full-text search and numpy | One file to back up, nothing to install or run beside it. Enough for tens of thousands of passages. |
| Ollama only | Documents stay on the PC. Cloud models are refused. |
| Plain HTML and JavaScript | No build step; the page is three files. |
| Windows only | The confirmation window, encryption and process control use Windows features. |
| One user | No accounts or roles to get wrong. Reaching it from other machines would need logins and encryption. |

## MCP

Both directions speak the 2026-07-28 protocol, which needs no handshake, and the earlier versions that start
with `initialize`. Over stdio and, as a client, Streamable HTTP.
