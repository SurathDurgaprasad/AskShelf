# Contributing

## Set up

Run `Setup.cmd`, then:

    .venv\Scripts\python -m pytest             # no models or internet needed
    .venv\Scripts\python -m pytest -m live -s  # real Ollama models and official MCP libraries

## Changes

- Write the test first and watch it fail. Every fix comes with a test that would have caught it.
- Keep it small: the standard library or an existing dependency before a new one.
- Messages shown to people say what happened and what to do, in plain words.
- Never add real documents, keys or personal data, including in tests. Sample files are made up; see
  `tests/fixtures/make_samples.py`.

## Add a file format

Add a module in `rag/readers/`:

```python
from . import reader


@reader("log")
def read_log(data, notes):
    for number, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
        yield f"Line {number}", line
```

It yields `(place, text)` pairs. Add to `notes` anything the user should know, and raise `rag.Problem` with a
message for people if the file cannot be read.
