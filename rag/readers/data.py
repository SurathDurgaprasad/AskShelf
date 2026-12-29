import json

from . import decode, reader


@reader("json")
def read_json(data, notes):
    obj = json.loads(decode(data))
    for n, row in enumerate(obj if isinstance(obj, list) else [obj], 1):
        yield f"Record {n}", json.dumps(row, ensure_ascii=False)
