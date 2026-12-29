import pytest

from conftest import FIX
from rag import Problem
from rag.readers import read, reader


def test_markdown_passages_carry_heading():
    r = read("h.md", (FIX / "handbook/Staff handbook.md").read_bytes())
    assert any(loc == "Annual leave" and "22 days" in t for loc, t in r.passages)


def test_csv_rows_pair_header_and_value():
    r = read("s.csv", (FIX / "handbook/Support plans.csv").read_bytes())
    assert ("Row 3", "Plan = Plus · First reply = 4 hours · Cover = Every day 08:00 to 20:00 · "
            "Who takes over = Shift lead") in r.passages


def test_html_drops_script_and_nav():
    r = read("p.html", b"<nav>Menu</nav><script>x()</script><h1>T</h1><p>Body text</p>")
    assert [t for _, t in r.passages] == ["Body text"]


def test_json_list_gives_one_record_each():
    r = read("d.json", b'[{"a": 1}, {"a": 2}]')
    assert [loc for loc, _ in r.passages] == ["Record 1", "Record 2"]


def test_email_gives_subject_and_body():
    r = read("m.eml", b"Subject: Leave\r\nFrom: a@b.test\r\n\r\nLeave is 22 days.\r\n")
    assert any("Leave is 22 days." in t for _, t in r.passages)
    assert any("Leave" in loc for loc, _ in r.passages)


def test_unknown_plain_text_is_read():
    assert read("app.log", b"disk full on node 4").passages[0][1] == "disk full on node 4"


@pytest.mark.parametrize("name,data", [("a.bin", b"\x00\x01\x02"), ("a.txt", b""),
                                       ("a.txt", b"x" * (50 * 1024 * 1024 + 1))],
                         ids=["binary", "empty", "oversize"])
def test_refused_files_raise(name, data):
    with pytest.raises(Problem):
        read(name, data)


def test_long_text_is_split():
    r = read("a.txt", ("word " * 1000).encode())
    assert len(r.passages) > 1 and all(len(t) <= 950 for _, t in r.passages)


def test_new_format_needs_only_a_reader():
    @reader("xyz")
    def read_xyz(data, notes):
        yield "Line 1", data.decode()

    assert read("f.xyz", b"hi").passages == [("Line 1", "hi")]
