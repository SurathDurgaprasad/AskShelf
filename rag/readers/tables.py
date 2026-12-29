import csv
import io

from .. import Problem
from . import clean, decode, reader


def table(rows, sheet=""):
    """Each data row becomes "header = value" pairs."""
    labels, first, data_rows = None, 0, 0
    for i, row in enumerate(rows, 1):
        if i > 200_000 or len(row) > 512:
            raise Problem("Split the table: at most 200,000 rows and 512 columns.")
        values = [clean(v) if v is not None else "" for v in row]
        if not any(values):
            continue
        if labels is None:
            labels, first = values, i
            continue
        pairs = []
        for j, v in enumerate(values):
            if v:
                header = labels[j] if j < len(labels) else ""
                pairs.append(f"{header or 'Column ' + str(j + 1)} = {v}")
        data_rows += 1
        yield f"{sheet}Row {i}", " · ".join(pairs)
    if labels and not data_rows:  # a single row is content, not just a header
        yield f"{sheet}Row {first}", " · ".join(v for v in labels if v)


@reader("csv")
def read_csv(data, notes):
    yield from table(csv.reader(io.StringIO(decode(data), newline="")))


@reader("tsv")
def read_tsv(data, notes):
    yield from table(csv.reader(io.StringIO(decode(data), newline=""), delimiter="\t"))
