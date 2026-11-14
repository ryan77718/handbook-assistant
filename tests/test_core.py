"""Checks for the parts that decide what the assistant shows and how it is scored.

None of these need the internet or the local model.
"""

import json

from handbook_assistant import answer, download, passages, scorecard
from handbook_assistant.passages import Passage
from handbook_assistant.search import Hit, Index, stem


# ---------------------------------------------------------------- download safety

def test_safe_relative_keeps_handbook_paths():
    rel = download.safe_relative("handbook-abc/content/handbook/finance/expenses.md")
    assert rel is not None and rel.as_posix() == "finance/expenses.md"


def test_safe_relative_refuses_escapes():
    assert download.safe_relative("x/content/handbook/../../evil.md") is None
    assert download.safe_relative("x/other/finance/expenses.md") is None


def test_wanted_respects_pages_and_folders():
    from pathlib import PurePosixPath as P
    assert download._wanted(P("finance/expenses.md"))
    assert download._wanted(P("finance/travel/sponsored.md"))
    assert not download._wanted(P("finance/accounting/close.md"))


# ---------------------------------------------------------------- passages

PAGE = """---
title: "Travel Policy"
---

{{% alert title="Note" %}}Read this first, it explains how booking works for every trip.{{% /alert %}}

## Booking flights {#flights}

Book every flight through [Navan](https://example.com) at least 14 days ahead so we get the lowest fare available.

### Over 5 hours

Premium economy is allowed for flights over 5 hours of consecutive flight time on business trips.
"""


def test_passages_keep_title_section_and_anchor():
    ps = passages.passages_for_page("finance/travel/_index.md", PAGE)
    assert ps[0].page_title == "Travel Policy"
    flights = [p for p in ps if p.section == "Booking flights"][0]
    assert flights.url == "https://handbook.gitlab.com/handbook/finance/travel/#flights"
    assert "Navan" in flights.text and "](" not in flights.text      # link text kept, link target dropped
    over5 = [p for p in ps if p.section.endswith("Over 5 hours")][0]
    assert over5.url.endswith("#over-5-hours")
    assert "{{" not in "".join(p.text for p in ps)


def test_anchor_matches_hugo_style():
    assert passages.anchor_for("4.1 TRAVEL RELATED EXPENSES") == "41-travel-related-expenses"
    assert passages.anchor_for("Group Insurance Plan - Medical & Risk Benefits") == \
        "group-insurance-plan---medical--risk-benefits"


# ---------------------------------------------------------------- search

def _p(pid, title, section, text):
    return Passage(pid, pid.split("#")[0], title, section, "https://x/" + pid, text)


def test_search_prefers_matching_heading():
    idx = Index([
        _p("a.md#1", "Expenses", "Flights", "Book through the travel tool and keep the receipt."),
        _p("b.md#1", "Benefits", "Dental", "Dental cover is provided in some countries."),
    ])
    hits = idx.search("how do I expense a flight", 2)
    assert hits[0].passage.id == "a.md#1"


def test_stem_is_conservative():
    assert stem("flights") == "flight"
    assert stem("policies") == "policy"
    assert stem("class") == "class"


# ---------------------------------------------------------------- answer interpretation

def _hits():
    return [Hit(_p(f"p{n}.md#1", f"Page {n}", "Section", "text"), 1.0) for n in range(1, 4)]


def test_answer_with_valid_source_is_kept():
    status, text, cites = answer.interpret("q", _hits(), json.dumps({"sources": [2], "answer": "Use Navan."}))
    assert status == "answered" and text == "Use Navan." and cites[0].passage_id == "p2.md#1"


def test_answer_without_valid_source_becomes_not_in_handbook():
    status, text, cites = answer.interpret("q", _hits(), json.dumps({"sources": [9], "answer": "Use Navan."}))
    assert status == "not_in_handbook" and text == answer.NOT_IN_HANDBOOK and cites == []


def test_refusal_text_wins_even_with_sources():
    status, _, _ = answer.interpret("q", _hits(), json.dumps({"sources": [1], "answer": "Not in the handbook."}))
    assert status == "not_in_handbook"


# ---------------------------------------------------------------- scoring

def test_fact_matching_handles_numbers_and_alternatives():
    assert scorecard.fact_found(["$50", "50 USD"], "Receipts are needed over 50 USD.")
    assert scorecard.fact_found(["1,000"], "up to $1000 a year")
    assert not scorecard.fact_found(["5"], "after 15 days")
    assert scorecard.fact_found(["two weeks", "2 weeks"], "Give 2 weeks notice")


def _result(status, text, cited=(), retrieved=("finance/expenses.md#3",)):
    r = answer.Result(question="q", status=status, answer=text, retrieved=list(retrieved), model_seconds=12.0)
    r.citations = [answer.Citation(1, "t", "s", "u", pid) for pid in cited]
    return r


def _q(typ="answerable", facts="Navan", forbidden=""):
    return scorecard.TestQuestion(id="Q1", type=typ, topic="Expenses and travel", question="q",
                                  expected_answer="Book through Navan.",
                                  must_include=scorecard.parse_facts(facts),
                                  must_not_include=scorecard.parse_facts(forbidden),
                                  expected_pages=["finance/expenses.md"])


def test_grade_correct_and_page():
    row = scorecard.grade(_q(), _result("answered", "Book it in Navan.", cited=["finance/expenses.md#3"]))
    assert row["outcome"] == "correct" and row["cited_right_page"] and row["reason"] == ""


def test_grade_wrong_answer_names_missing_fact():
    row = scorecard.grade(_q(), _result("answered", "Use Concur.", cited=["finance/expenses.md#3"]))
    assert row["outcome"] == "wrong_answer" and "Navan" in row["reason"]


def test_grade_forbidden_fact():
    row = scorecard.grade(_q(forbidden="Concur"),
                          _result("answered", "Use Navan or Concur.", cited=["finance/expenses.md#3"]))
    assert row["outcome"] == "wrong_answer"


def test_grade_refusals():
    wrong = scorecard.grade(_q(), _result("not_in_handbook", answer.NOT_IN_HANDBOOK))
    assert wrong["outcome"] == "wrongly_refused"
    right = scorecard.grade(_q(typ="not_covered", facts=""), _result("not_in_handbook", answer.NOT_IN_HANDBOOK))
    assert right["outcome"] == "correct_refusal"
    made_up = scorecard.grade(_q(typ="not_covered", facts=""), _result("answered", "Yes, every Friday."))
    assert made_up["outcome"] == "made_up"


def test_summary_counts_add_up():
    rows = [
        scorecard.grade(_q(), _result("answered", "Navan", cited=["finance/expenses.md#3"])),
        scorecard.grade(_q(), _result("answered", "Concur", cited=["finance/expenses.md#3"])),
        scorecard.grade(_q(typ="not_covered", facts=""), _result("answered", "Yes.")),
        scorecard.grade(_q(typ="not_covered", facts=""), _result("not_in_handbook", answer.NOT_IN_HANDBOOK)),
    ]
    s = scorecard.summarise(rows)
    assert (s["answerable"], s["not_covered"]) == (2, 2)
    assert s["correct"] == 1 and s["confident_wrong"] == 2 and s["correct_refusals"] == 1
    assert sum(s["outcomes"].values()) == s["questions"]


# ---------------------------------------------------------------- setups and fixes

def test_setups_exist_and_v1_is_unchanged():
    assert set(answer.SETUPS) >= {"v1", "v2", "v3"}
    v1 = answer.get_setup("v1")
    assert v1.prompt == answer.PROMPT_V1 and v1.top_k == 5 and not v1.rewrite and not v1.hedge_is_refusal


def test_hedge_counts_as_refusal_only_when_switched_on():
    reply = json.dumps({"sources": [1], "answer": "The handbook does not specify when the next drill is."})
    assert answer.interpret("q", _hits(), reply)[0] == "answered"                       # v1 behaviour
    assert answer.interpret("q", _hits(), reply, hedge_is_refusal=True)[0] == "not_in_handbook"
    mixed = json.dumps({"sources": [1], "answer": "Book in Navan. The handbook does not specify a deadline."})
    assert answer.interpret("q", _hits(), mixed, hedge_is_refusal=True)[0] == "answered"


def test_extra_search_words_can_find_a_page_the_question_misses():
    idx = Index([
        _p("a.md#1", "Outside activities", "Disclosure", "Disclose any outside employment to your manager."),
        _p("b.md#1", "Travel", "Weekends", "Weekend travel is booked in Navan."),
    ])
    assert idx.search("freelance gigs", 1) == []                 # the question's own words match nothing
    hits = idx.search("freelance gigs", 1, extra="outside employment disclosure")
    assert hits[0].passage.id == "a.md#1"
    # the question's own words still outweigh suggested ones
    assert idx.search("weekend", 1, extra="outside employment")[0].passage.id == "b.md#1"


def test_saved_answers_rebuild_for_regrading():
    row = scorecard.grade(_q(), _result("answered", "Book it in Navan.", cited=["finance/expenses.md#3"]))
    again = scorecard.grade(_q(), scorecard.result_from_row(row))
    assert again["outcome"] == row["outcome"] and again["cited_right_page"] == row["cited_right_page"]
    old_style = {k: v for k, v in row.items() if k not in ("cited_ids", "retrieved_ids", "setup")}
    assert scorecard.grade(_q(), scorecard.result_from_row(old_style))["outcome"] == "correct"


# ---------------------------------------------------------------- meaning-based search (v4)

def test_v4_adds_meaning_search_and_v3_is_unchanged():
    v3, v4 = answer.get_setup("v3"), answer.get_setup("v4")
    assert v3.prompt == answer.PROMPT_V2 and v3.top_k == 8 and v3.rewrite and not v3.meaning
    assert v4.meaning and v4.rewrite and v4.top_k == 8 and v4.prompt == answer.PROMPT_V2


def test_fusing_rankings_rewards_passages_high_in_both():
    from handbook_assistant.search import fuse_rankings
    a, b, c = (_p(f"{x}.md#1", x, "s", "text") for x in "abc")
    keyword = [Hit(a, 9.0), Hit(b, 5.0)]
    by_meaning = [Hit(b, 0.9), Hit(c, 0.8)]
    fused = fuse_rankings([keyword, by_meaning], 3)
    assert [h.passage.id for h in fused][0] == "b.md#1"          # second in one list, first in the other
    assert {h.passage.id for h in fused} == {"a.md#1", "b.md#1", "c.md#1"}
    assert len(fuse_rankings([keyword, by_meaning], 1)) == 1


def _fake_embedder(texts):
    # a toy "meaning": tall/height words point one way, expense words another
    out = []
    for t in texts:
        t = t.lower()
        v = [1.0 if any(w in t for w in ("tall", "foot", "height")) else 0.0,
             1.0 if any(w in t for w in ("expense", "receipt")) else 0.0, 0.1]
        n = sum(x * x for x in v) ** 0.5
        out.append([x / n for x in v])
    return out


def test_meaning_index_saves_loads_and_finds_other_wording():
    import tempfile
    from pathlib import Path
    from handbook_assistant import meaning
    with tempfile.TemporaryDirectory() as tmp:
        _check_meaning_index(meaning, Path(tmp))


def _check_meaning_index(meaning, tmp_path):
    ps = [_p("a.md#1", "Travel", "Seats", "Team members taller than 6'5\" may upgrade one class."),
          _p("b.md#1", "Expenses", "Receipts", "Keep every receipt for an expense over 75 USD.")]
    files = dict(index_file=tmp_path / "m.bin", meta_file=tmp_path / "m.json")
    meaning.build(ps, embedder=_fake_embedder, progress=False, **files)
    mi = meaning.load(ps, **files)
    assert mi is not None and mi.dims == 3
    idx = Index(ps)
    assert idx.search("I'm very tall. Can I get a bigger chair on planes?", 1) == []        # no shared keywords
    hits = meaning.hybrid_search(idx, "I'm very tall. Can I get a bigger chair on planes?", 1, meaning_index=mi, embedder=_fake_embedder)
    assert hits[0].passage.id == "a.md#1"
    changed = [ps[0], _p("b.md#1", "Expenses", "Receipts", "Different text now.")]
    assert meaning.load(changed, **files) is None                    # passages changed: rebuild needed
