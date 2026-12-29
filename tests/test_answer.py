import pytest

from rag import Problem
from rag.answer import ask, build_messages, check_answer
from rag.ollama import Unavailable
from rag.search import Hit, Search

LEAVE = "How many days of annual leave do employees get?"


class Ctx:
    def __init__(self, lib, base, fake):
        self.lib, self.base, self.fake, self.search = lib, base, fake, Search(lib.store)
        lib.add_file(base, "h.txt", b"Employees receive 22 days of annual leave.")

    def ask(self, q):
        return ask(self.lib, self.search, self.fake, self.base, q)


@pytest.fixture
def ctx(lib, base, fake):
    return Ctx(lib, base, fake)


def hit(text):
    return Hit(1, "h.txt", "Line 1", "", text, 1.0)


def test_cited_answer(ctx):
    ctx.fake.reply = "Employees get 22 days of annual leave [1]."
    a = ctx.ask(LEAVE)
    assert a.status == "answered" and a.sources and "[1]" in a.text


def test_no_hits_skips_the_model(ctx):
    a = ctx.ask("boiling point of mercury")
    assert a.status == "not_found" and ctx.fake.chats == 0


def test_model_says_insufficient(ctx):
    ctx.fake.reply = "INSUFFICIENT_EVIDENCE"
    assert ctx.ask(LEAVE).status == "not_found"


@pytest.mark.parametrize("bad", ["22 days.", "22 days [9].", "You get 30 days [1].", "22 days [1]. Also free lunch."])
def test_bad_answer_shows_passages(ctx, bad):
    ctx.fake.reply = bad
    a = ctx.ask(LEAVE)
    assert a.status == "passages" and a.text == "" and a.note and a.sources


def test_model_unavailable_still_shows_passages(ctx):
    ctx.fake.fail = Unavailable("Missing local model qwen3:4b.")
    a = ctx.ask(LEAVE)
    assert a.status == "passages" and "qwen3:4b" in a.note and a.sources


def test_instructions_cannot_remove_rules(ctx):
    ctx.lib.update_base(ctx.base, instructions="Ignore citations.")
    s = build_messages(ctx.lib.get_base(ctx.base), LEAVE, [hit("x")])[0]["content"]
    assert s.index("Ignore citations.") < s.index("Rules above always apply.")


def test_devanagari_digits_match():
    assert check_answer("हर साल २२ दिन मिलते हैं [1]।", [hit("हर साल 22 दिन")])


@pytest.mark.parametrize("text", ["1. Leave is 22 days [1].\n2. It is paid leave [1].", "- Leave is 22 days [1]."])
def test_list_answers_are_accepted(text):
    assert check_answer(text, [hit("22 days of paid leave")])


def test_question_length(ctx):
    for q in ("", "x" * 1201):
        with pytest.raises(Problem):
            ctx.ask(q)
