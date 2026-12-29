# AskShelf

Ask your own documents and get answers with citations, from AI models that run on your PC (local RAG). Content can come from files,
folders, web pages and MCP servers. Your AI tools and your own programs can use the knowledge bases.
Windows, one user, this PC only.

## Start

You need Windows 10 or 11, [Python 3.14](https://www.python.org/downloads/) and [Ollama](https://ollama.com/download).

1. Once: double-click `Setup.cmd` (needs internet access). It also installs
   [Tesseract](https://github.com/tesseract-ocr/tesseract), which reads scanned pages, if it is missing.
   Windows asks for permission for that.
2. Once: get the two models, with Ollama running:

       ollama pull qwen3-vl:4b-instruct      # writes the answers
       ollama pull qwen3-embedding:0.6b      # finds passages by meaning

3. Double-click `Start.cmd`. It opens the page and gives that browser the access key.
   Afterwards http://127.0.0.1:8766/ works in the same browser.

## Use

Create a knowledge base, then add files, a folder path, a public HTTPS page or content from an MCP server
under **Sources**. Folders, pages and server content are remembered; **Refresh** picks up changes.
A document you delete stays deleted at the next Refresh; remove its source and add it again to get it back.
**Settings** sets the answer language, tone, instructions and models for that knowledge base, and can
refresh its sources on a schedule (off unless you choose it; it runs while AskShelf is running).

Readable: PDF, DOCX, XLSX, PPTX, CSV, TSV, HTML, JSON, TXT, MD, EML with its attachments, other plain
text, and pictures or scanned pages (English; about 1.6 seconds a page on a recent laptop). Scans in another language need that
language's file in Tesseract's `tessdata` folder and `RAG_OCR_LANG`, for example `eng+hin`.
A new format is one new file in `rag/readers/`.

## Content from MCP servers

An MCP server is a program or web service that offers content to other software. Under **Sources**, open
**Add an MCP server** and give it a name and one of:

- **A program on this PC:** the command that starts it, for example
  `npx -y @modelcontextprotocol/server-filesystem C:\Documents\HR`. Keys it needs go in the box below, one
  `NAME=value` per line, not in the command. Running a command like that one downloads the program from the
  internet, so use only publishers you trust.
- **A web address:** `https://...` (or `http://localhost...` for a server on this PC), with its access key if
  it needs one.

A **Windows window** then asks you to allow it, showing what will run or be contacted, with each setting
(keys and passwords are masked). Read it, then press **OK** or **Cancel**. It may open behind the browser.
Settings that could change which code runs (such as `PATH`, `NODE_OPTIONS`, `PYTHONPATH`, proxy or package
source settings) are refused, and so is anything too long to show in full. Then press **Browse**:

- **Resources** are documents the server offers. Tick the ones you want and press **Add chosen**.
- **Tools** are actions. Fill in a tool's inputs and press **Run and save**; you are asked to allow it in the
  same kind of window, and its result is saved as a source. A tool can change or delete data, so run only
  tools that read. **Refresh** calls it again with the same inputs, without asking.

**Remove** on a server also removes everything taken from it. If a server no longer has something at Refresh,
the earlier copy stays and the source shows why.

What works: servers speaking the current protocol (2026-07-28) or the previous ones, over a local program or
Streamable HTTP. Tested against servers built with the official Python and TypeScript libraries. Pictures a
tool returns are read with Tesseract.

What does not: servers that need a sign-in in the browser (OAuth), the old HTTP+SSE transport, resource
templates, prompts and sound returned by tools. See the [roadmap](ROADMAP.md).

A program gets only a basic environment (PATH, your profile and temp folders) plus the keys you enter, so
put anything else it needs in the keys box.

## CAG mode (read everything)

Normally a question is answered from the few passages that match best. Turn on **CAG** in a knowledge base's
**Settings** and the model reads all of its documents instead, which suits "summarise this" or "list every
deadline".

- **Only for small knowledge bases:** up to about 8 pages of text. A larger one is searched as usual, and the
  answer says so.
- **The first question is slow** when Ollama runs the model on the processor: 70 to 100 seconds for
  5 pages of English in testing. Later questions took 7 to 16 seconds, for 30 minutes of use.
- The model loses what it has read when another knowledge base asks a question, or a document changes.
- AI tools connected through MCP are always given the quicker search, because they stop waiting long before
  a first full read can finish. The API uses CAG when it is on.

## Connect an AI tool to AskShelf (MCP)

This is the other direction: an AI tool reads your knowledge bases.

1. In the knowledge base's **Settings**, turn on **AI tools may read this knowledge base**. It is off by default.
2. Print the settings for your tool (Claude Desktop, Cursor):

       .venv\Scripts\python mcp_server.py --config

   Paste it into the tool's MCP configuration. If that file already has an `mcpServers` section, add only
   the `askshelf` entry inside it.

   For Claude Code, print the command and then run it:

       .venv\Scripts\python mcp_server.py --claude

It speaks the 2026-07-28 protocol and the earlier ones. The tool can list knowledge bases, **search** them (it gets passages and writes its own answer) and **ask**
them (the local model answers with citations). It cannot add, change or delete. The web page does not need
to be running, but documents are added and indexed there.

## Use it from your own code

Every request needs the key in `data\api-key.txt`, and `Start.cmd` must be running. In PowerShell:

    $h = @{ Authorization = "Bearer $(Get-Content data\api-key.txt)" }
    Invoke-RestMethod http://127.0.0.1:8766/api/bases -Headers $h
    $q = @{ question = "How many days of annual leave?" } | ConvertTo-Json
    Invoke-RestMethod http://127.0.0.1:8766/api/bases/1/ask -Method Post -Headers $h -ContentType "application/json; charset=utf-8" -Body $q

| Request (under `/api`) | Does |
|---|---|
| `GET /bases`, `POST /bases` `{name}` | List, create |
| `PATCH /bases/{id}` `{name, language, tone, instructions, chat_model, embed_model, ai_access, cag, refresh_hours}` | Change settings |
| `DELETE /bases/{id}` | Delete |
| `POST /bases/{id}/ask` `{question}`, `POST /bases/{id}/search` `{question}` | Cited answer, passages |
| `POST /bases/{id}/files?name=a.pdf` (file as the body) | Add a file |
| `POST /bases/{id}/folders` `{path}`, `POST /bases/{id}/pages` `{url}` | Add a folder or web page |
| `GET /bases/{id}/sources`, `POST .../sources/{n}/refresh`, `DELETE .../sources/{n}` | Manage sources |
| `GET /bases/{id}/documents`, `GET .../documents/{n}/passages`, `DELETE .../documents/{n}` | Manage documents |
| `GET /bases/{id}/servers`, `POST /bases/{id}/servers` `{name, command or url, env, token}` | List, add MCP servers (asks in a window) |
| `GET .../servers/{n}/offers`, `DELETE .../servers/{n}` | What a server offers, remove it |
| `POST .../servers/{n}/resources` `{uris}`, `POST .../servers/{n}/tools` `{tool, arguments}` | Take resources, run a tool (asks in a window) |
| `GET /models` | Installed local models |

## What to know

- Data is in `data/`, **not encrypted**, except MCP server setups and keys. Back up that folder. Your original
  files are never changed.
- MCP server setups are encrypted for your Windows account. On another PC or account, remove the servers and
  add them again; their saved text still works.
- No password to type. The page and programs use the access key. Anyone who can read the `data` folder can
  read that key and your documents, and on some PCs other accounts can. Check with `icacls data`.
  The key alone cannot make AskShelf run a new program or a new tool call: that needs your OK in the Windows
  window. It can repeat what you already allowed (Refresh, and taking resources from a saved server).
- A program you allow runs as you and can do anything you can. Allow only ones you trust.
- Put keys in the key boxes. A key typed into a command or address, or into a tool input named like a key,
  is masked on the page and in saved names when it is recognised; other tool inputs are saved readably. A key
  that a server repeats back is blanked from what is saved.
- A web page or a web MCP server receives what you send it: the address, its key and tool inputs.
- The AI switch limits what the MCP server hands out. An AI tool that can read your files or run programs
  on this PC could still read `data/` itself. Do not point such a tool at confidential documents.
- A citation and number check catches some wrong answers, not all. Verify what matters.
- Limits: 50 MB per file, 10,000 files per folder.
- Measured on a laptop with 32 GB of memory, with Ollama using the processor: answers took 2-7 seconds on
  the small sample documents once the model was loaded, and longer documents take longer (about 15 seconds or
  more for five full passages). At 50,000 passages a search takes under a second.
- One person at a time. There are no accounts, and other computers cannot connect.

Settings by environment variable: `RAG_DATA`, `RAG_PORT`, `RAG_OLLAMA_PORT`, `RAG_TESSERACT`, `RAG_OCR_LANG`.

## If something does not work

| You see | Do this |
|---|---|
| "Cannot reach Ollama" | Start Ollama. Exact-word search still works meanwhile. |
| "This browser does not have the access key" | Close AskShelf and start it again with `Start.cmd`. |
| "Port 8766 is in use" | AskShelf is already running; use the page it opened. |
| The page waits after adding an MCP server or tool | Look for the Windows window behind the browser. |
| "Could not find the program" | Give its full path, for example from `(Get-Command npx).Source`. |
| "... cannot be set here: it can change what gets run" | Set it up outside AskShelf; AskShelf will not pass it on. |
| "That is too long to show in full" | Shorten the command, settings or tool inputs. |
| "Saved on another PC or Windows account" | Remove that server and add it again. |

## Tests

    .venv\Scripts\python -m pytest             # no models needed
    .venv\Scripts\python -m pytest -m live -s  # real Ollama models and official MCP libraries

The live MCP tests use the official Python library (`py -3.14`) and TypeScript library (a `node_modules`
folder named by `RAG_TEST_NODE_MODULES`, or in npm's cache) when they are already on the PC.

## Project

- [Design](docs/DESIGN.md): how it works and why.
- [Roadmap](ROADMAP.md): what is missing.
- [Contributing](CONTRIBUTING.md) and [reporting a security problem](SECURITY.md).
- [MIT licence](LICENSE): use it, change it, share it.
