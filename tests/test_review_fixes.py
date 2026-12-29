"""One or more regression tests per finding of the stage 1 review."""
import io
import zipfile

import pytest

from conftest import FIX
from rag import Problem, sources
from rag.answer import check_answer
from rag.readers import read
from rag.search import Hit, Search
from rag.sources import add_folder, add_web, delete_source, list_sources, refresh


def hit(text, location="Line 1"):
    return Hit(1, "h.txt", location, "", text, 1.0)


@pytest.fixture
def folder(tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    return root


# I1
def test_broken_emoji_does_not_abort_a_folder(lib, base, folder):
    (folder / "a.json").write_text('{"note": "cut \\ud83d off"}', encoding="ascii")
    (folder / "b.txt").write_text("beta")
    assert add_folder(lib, base, str(folder)).added == 2


def test_unexpected_error_in_one_file_does_not_stop_the_rest(lib, base, folder, monkeypatch):
    (folder / "a.txt").write_text("alpha")
    (folder / "b.txt").write_text("beta")
    real = lib.add_file

    def add(base_id, name, data, **kw):
        if name == "a.txt" and data:
            raise RuntimeError("boom")
        return real(base_id, name, data, **kw)

    monkeypatch.setattr(lib, "add_file", add)
    r = add_folder(lib, base, str(folder))
    assert (r.added, r.unreadable) == (1, 1)
    assert [d.status for d in lib.documents(base)] == ["unreadable", "ready"]


# I2
@pytest.mark.parametrize("question,expected", [
    ("Does the Plus plan have a 4-hour first reply time?", "4 hours"),
    ("How many days of annual leave do employees get in FY2026?", "22 days"),
    ("How many days of annual leave do employees get from the 1st year?", "22 days"),
])
def test_words_with_digits_do_not_hide_answers(lib, base, question, expected):
    for f in sorted((FIX / "handbook").iterdir()):
        lib.add_file(base, f.name, f.read_bytes())
    assert any(expected in h.text for h in Search(lib.store).find(base, question, None))


# I3
@pytest.mark.parametrize("answer", [
    "The hotel limit is Rs. 6,000 per night [1].",
    "Ask Dr. Rao for approval [1].",
    "Leave is 22 days [1, 2].",
    "Orders received before 1 p.m. on weekdays ship the same day [1].",
])
def test_correct_answers_are_accepted(answer):
    evidence = "Hotel limit 6,000 per night. Dr. Rao approves. Leave is 22 days. Orders before 1 pm ship."
    assert check_answer(answer, [hit(evidence), hit(evidence)])


# I4
@pytest.mark.parametrize("answer", [
    "Employees get 12 days [1].",
    "Employees get 45 days of leave, as follows:\n- 22 days [1].",
])
def test_numbers_must_come_from_the_passage_text(answer):
    with pytest.raises(Problem):
        check_answer(answer, [hit("Employees get 22 days.", "Line 12")])


# I5
def docx(body):
    out = io.BytesIO()
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("word/document.xml", f'<w:document xmlns:w="{w}"><w:body>{body}</w:body></w:document>')
    return out.getvalue()


def p(*runs):
    return "<w:p><w:r>" + "".join(runs) + "</w:r></w:p>"


def t(text):
    return f"<w:t>{text}</w:t>"


def cell(*paragraphs):
    return "<w:tc>" + "".join(paragraphs) + "</w:tc>"


def row(*cells):
    return "<w:tr>" + "".join(cells) + "</w:tr>"


def words_of(data, name="a.docx"):
    return " | ".join(text for _, text in read(name, data).passages)


def test_word_content_controls_are_read():
    body = f"<w:sdt><w:sdtContent>{p(t('Inside a control.'))}</w:sdtContent></w:sdt>"
    assert "Inside a control." in words_of(docx(body))


def test_word_tabs_and_breaks_keep_words_apart():
    assert words_of(docx(p(t("Annual leave"), "<w:tab/>", t("22"), "<w:br/>", t("days")))) == "Annual leave 22 days"


def test_word_cell_paragraphs_are_not_glued():
    body = "<w:tbl>" + row(cell(p(t("Days"))), cell(p(t("X")))) \
           + row(cell(p(t("22")), p(t("25"))), cell(p(t("y")))) + "</w:tbl>"
    assert "22 25" in words_of(docx(body))


def test_one_row_table_is_kept():
    assert "Do not enter" in words_of(docx("<w:tbl>" + row(cell(p(t("Do not enter")))) + "</w:tbl>"))
    assert "only,header" not in words_of(b"only,header\n", "a.csv")
    assert "header" in words_of(b"only,header\n", "a.csv")


# I6
def test_deleted_text_leaves_the_database_file(lib, base):
    lib.add_file(base, "a.txt", b"xylophonequartz is the launch word")
    lib.delete_base(base)
    for path in lib.store.folder.iterdir():
        assert b"xylophonequartz" not in path.read_bytes(), path.name


# I7
def test_overlapping_folders_are_refused(lib, base, folder):
    (folder / "HR").mkdir()
    (folder / "HR/a.txt").write_text("alpha")
    first = add_folder(lib, base, str(folder)).source_id
    with pytest.raises(Problem, match="overlaps"):
        add_folder(lib, base, str(folder / "HR"))
    assert len(list_sources(lib, base)) == 1 and len(lib.documents(base)) == 1
    delete_source(lib, base, first)
    add_folder(lib, base, str(folder / "HR"))
    with pytest.raises(Problem, match="overlaps"):
        add_folder(lib, base, str(folder))


# I8
def test_unopenable_file_says_why_and_clears_later(lib, base, folder, monkeypatch):
    (folder / "a.txt").write_text("alpha")
    real = sources.read_bytes

    def locked(path):
        raise PermissionError

    monkeypatch.setattr(sources, "read_bytes", locked)
    s = add_folder(lib, base, str(folder)).source_id
    assert "Could not open" in lib.documents(base)[0].reason
    monkeypatch.setattr(sources, "read_bytes", real)
    refresh(lib, base, s)
    assert lib.documents(base)[0].status == "ready"
    monkeypatch.setattr(sources, "read_bytes", locked)
    refresh(lib, base, s)
    assert "Could not open" in lib.documents(base)[0].notes
    monkeypatch.setattr(sources, "read_bytes", real)
    refresh(lib, base, s)
    assert lib.documents(base)[0].notes == ""


# Minor 2, raised to important: a refresh must not destroy a saved copy
def test_web_refresh_keeps_the_saved_copy_when_the_page_goes_empty(lib, base, monkeypatch):
    page = {"data": b"<p>saved text</p>"}
    monkeypatch.setattr(sources, "fetch", lambda u: ("https://example.com/p", "p.html", page["data"]))
    s = add_web(lib, base, "https://example.com/p").source_id
    page["data"] = b"<script>app()</script>"
    with pytest.raises(Problem, match="kept"):
        refresh(lib, base, s)
    [d] = lib.documents(base)
    assert d.status == "ready" and list_sources(lib, base)[0].last_error
