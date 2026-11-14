"""Run the test questions through the assistant and score every answer.

Scoring rules (kept simple so anyone can check them):
- Questions the handbook answers ("answerable" and "tricky"):
    correct          every key fact in `must_include` appears in the answer, and nothing in
                     `must_not_include` does
    wrong answer     it answered, but a key fact is missing or a forbidden one is present
    wrongly refused  it said "Not in the handbook" although the handbook answers it
  Separately: did it cite one of the expected pages, and did the search step even find one?
- Questions the handbook does not cover ("not_covered"):
    correct refusal  it said "Not in the handbook"
    made it up       it answered anyway
A "confident wrong answer" is a wrong answer or a made-up one: the dangerous kind.

Key facts are matched as text after light normalising (case, commas in numbers, dashes).
A fact may list alternatives separated by "|"; facts are separated by ";".
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import answer
from .download import ROOT

RESULTS_DIR = ROOT / "results"
ANSWERED_TYPES = {"answerable", "tricky"}


# ------------------------------------------------------------------ the test set

@dataclass
class TestQuestion:
    id: str
    type: str
    topic: str
    question: str
    expected_answer: str
    must_include: list[list[str]] = field(default_factory=list)
    must_not_include: list[list[str]] = field(default_factory=list)
    expected_pages: list[str] = field(default_factory=list)
    expected_section: str = ""


def parse_facts(cell: str) -> list[list[str]]:
    facts = []
    for fact in (cell or "").split(";"):
        alts = [a.strip() for a in fact.split("|") if a.strip()]
        if alts:
            facts.append(alts)
    return facts


def load_questions(path: Path) -> list[TestQuestion]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    out = []
    for r in rows:
        if not (r.get("id") and r.get("question")):
            continue
        out.append(TestQuestion(
            id=r["id"].strip(),
            type=r["type"].strip().lower(),
            topic=r.get("topic", "").strip(),
            question=r["question"].strip(),
            expected_answer=r.get("expected_answer", "").strip(),
            must_include=parse_facts(r.get("must_include", "")),
            must_not_include=parse_facts(r.get("must_not_include", "")),
            expected_pages=[p.strip() for p in (r.get("expected_pages") or "").split(";") if p.strip()],
            expected_section=r.get("expected_section", "").strip(),
        ))
    return out


# ------------------------------------------------------------------ grading

def normalise(text: str) -> str:
    text = text.lower()
    text = text.replace("–", "-").replace("—", "-").replace("’", "'").replace(" ", " ")
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)      # 1,000 -> 1000
    return re.sub(r"\s+", " ", text).strip()


def fact_found(alternatives: list[str], text: str) -> bool:
    norm = normalise(text)
    for alt in alternatives:
        a = normalise(alt)
        # match whole tokens for short or numeric facts, so "5" doesn't match "15"
        pattern = r"(?<!\w)" + re.escape(a) + r"(?!\w)"
        if re.search(pattern, norm):
            return True
    return False


def page_of(passage_id: str) -> str:
    return passage_id.split("#", 1)[0]


def grade(q: TestQuestion, result: answer.Result) -> dict:
    cited_pages = [page_of(c.passage_id) for c in result.citations]
    retrieved_pages = [page_of(pid) for pid in result.retrieved]
    expected = set(q.expected_pages)
    missing = [alts[0] for alts in q.must_include if not fact_found(alts, result.answer)]
    forbidden = [alts[0] for alts in q.must_not_include if fact_found(alts, result.answer)]
    row = {
        "id": q.id, "type": q.type, "topic": q.topic, "question": q.question,
        "expected_answer": q.expected_answer, "expected_pages": q.expected_pages,
        "status": result.status, "answer": result.answer,
        "cited_pages": cited_pages, "citations": [c.url for c in result.citations],
        "retrieved_pages": retrieved_pages,
        "search_found_page": bool(expected & set(retrieved_pages)) if expected else None,
        "cited_right_page": bool(expected & set(cited_pages)) if expected else None,
        "missing_facts": missing, "forbidden_facts": forbidden,
        "model_seconds": result.model_seconds, "error": result.error,
        "setup": result.setup, "search_terms": result.search_terms,
        "retrieved_ids": list(result.retrieved), "cited_ids": [c.passage_id for c in result.citations],
    }
    if result.status == "error":
        row["outcome"], row["reason"] = "error", result.error or "error"
    elif q.type in ANSWERED_TYPES:
        if result.status == "not_in_handbook":
            row["outcome"] = "wrongly_refused"
            row["reason"] = ("Search didn't find the page" if not row["search_found_page"]
                             else "Found the page but said it wasn't covered")
        elif not missing and not forbidden:
            row["outcome"] = "correct"
            row["reason"] = "" if row["cited_right_page"] else "Right answer, but cited a different page"
        else:
            row["outcome"] = "wrong_answer"
            if not row["search_found_page"]:
                row["reason"] = "Search didn't find the page; answered from the wrong one"
            elif forbidden:
                row["reason"] = "Used a fact that doesn't apply: " + ", ".join(forbidden)
            else:
                row["reason"] = "Answer is missing: " + ", ".join(missing)
    else:  # not_covered
        if result.status == "not_in_handbook":
            row["outcome"], row["reason"] = "correct_refusal", ""
        else:
            row["outcome"], row["reason"] = "made_up", "Answered a question the handbook doesn't cover"
    return row


def pct(n: int, d: int) -> float | None:
    return round(100 * n / d, 1) if d else None


def summarise(rows: list[dict]) -> dict:
    answerable = [r for r in rows if r["type"] in ANSWERED_TYPES]
    not_covered = [r for r in rows if r["type"] == "not_covered"]
    outcomes = Counter(r["outcome"] for r in rows)
    correct = sum(r["outcome"] == "correct" for r in answerable)
    right_page = sum(1 for r in answerable if r["status"] == "answered" and r["cited_right_page"])
    found = sum(1 for r in answerable if r["search_found_page"])
    refusals = sum(r["outcome"] == "correct_refusal" for r in not_covered)
    confident_wrong = outcomes["wrong_answer"] + outcomes["made_up"]
    seconds = [r["model_seconds"] for r in rows if r["model_seconds"]]
    by_topic = {}
    for topic in sorted({r["topic"] for r in answerable}):
        t = [r for r in answerable if r["topic"] == topic]
        by_topic[topic] = {"questions": len(t), "correct": sum(r["outcome"] == "correct" for r in t)}
    by_type = {}
    for typ in ("answerable", "tricky", "not_covered"):
        t = [r for r in rows if r["type"] == typ]
        good = sum(r["outcome"] in ("correct", "correct_refusal") for r in t)
        by_type[typ] = {"questions": len(t), "right": good}
    return {
        "questions": len(rows),
        "answerable": len(answerable),
        "not_covered": len(not_covered),
        "correct": correct, "correct_pct": pct(correct, len(answerable)),
        "right_page": right_page, "right_page_pct": pct(right_page, len(answerable)),
        "search_found": found, "search_found_pct": pct(found, len(answerable)),
        "correct_refusals": refusals, "correct_refusals_pct": pct(refusals, len(not_covered)),
        "wrongly_refused": outcomes["wrongly_refused"],
        "wrong_answers": outcomes["wrong_answer"],
        "made_up": outcomes["made_up"],
        "confident_wrong": confident_wrong,
        "errors": outcomes["error"],
        "outcomes": dict(outcomes),
        "by_topic": by_topic,
        "by_type": by_type,
        "median_seconds": sorted(seconds)[len(seconds) // 2] if seconds else None,
        "total_minutes": round(sum(seconds) / 60, 1) if seconds else 0,
    }


# ------------------------------------------------------------------ running

def _run_id(label: str) -> str:
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M")
    return f"{stamp}-{label}" if label else stamp


def _questions_path(questions_path: str) -> Path:
    return (ROOT / questions_path) if not Path(questions_path).is_absolute() else Path(questions_path)


def _fingerprint(path: Path) -> str:
    """Short fingerprint of the answer key, so every scorecard says which version graded it."""
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def run(questions_path: str, label: str = "", limit: int = 0, resume: str = "", setup: str = "") -> dict:
    s = answer.get_setup(setup or None)
    qpath = _questions_path(questions_path)
    questions = load_questions(qpath)
    if limit:
        questions = questions[:limit]
    run_id = resume or _run_id(label)
    out_dir = RESULTS_DIR / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    answers_file = out_dir / "answers.jsonl"

    done: dict[str, dict] = {}
    if answers_file.exists():
        for line in answers_file.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                if row.get("setup", "v1") != s.name:
                    raise SystemExit(f"Run {run_id} was answered with setup {row.get('setup', 'v1')}; "
                                     f"resume it with --setup {row.get('setup', 'v1')}.")
                if row["outcome"] != "error":
                    done[row["id"]] = row

    started = time.time()
    print(f"Scorecard run {run_id} (setup {s.name}: {s.description}): {len(questions)} questions, "
          f"{len(done)} already done.", flush=True)
    with answers_file.open("a", encoding="utf-8") as f:
        for n, q in enumerate(questions, start=1):
            if q.id in done:
                continue
            row = grade(q, answer.ask(q.question, s))
            done[q.id] = row
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            print(f"[{n:3d}/{len(questions)}] {q.id} {row['outcome']:<16} {row['model_seconds']:>5.0f}s  {q.question[:60]}",
                  flush=True)

    rows = [done[q.id] for q in questions if q.id in done]
    summary = summarise(rows)
    meta = {
        "run_id": run_id, "label": label or run_id,
        "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        **setup_meta(s),
        "handbook_commit": answer.handbook_commit(),
        "questions_file": str(qpath.relative_to(ROOT)) if qpath.is_relative_to(ROOT) else str(qpath),
        "answer_key": _fingerprint(qpath),
        "wall_minutes": round((time.time() - started) / 60, 1),
    }
    save(out_dir, meta, summary, rows, make_latest=True)
    print_summary(summary, out_dir)
    return {"meta": meta, "summary": summary, "rows": rows}


def setup_meta(s: answer.Setup) -> dict:
    return {"model": answer.MODEL, "setup": s.name, "setup_description": s.description, "top_k": s.top_k,
            "search": "keyword (BM25)" + (" + search words from the model" if s.rewrite else "")
                      + (" + meaning (nomic-embed-text), combined by rank" if s.meaning else "")}


def save(out_dir: Path, meta: dict, summary: dict, rows: list[dict], make_latest: bool) -> None:
    report = {"meta": meta, "summary": summary, "rows": rows}
    (out_dir / "scorecard.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    write_misses(rows, out_dir / "misses.csv")
    if make_latest:
        shutil.copyfile(out_dir / "scorecard.json", RESULTS_DIR / "latest.json")
    update_index(meta, summary)


def print_summary(s: dict, out_dir: Path) -> None:
    print(f"\nCorrect answers:         {s['correct']}/{s['answerable']} ({s['correct_pct']}%)")
    print(f"Cited the right page:    {s['right_page']}/{s['answerable']} ({s['right_page_pct']}%)")
    print(f"Search found the page:   {s['search_found']}/{s['answerable']} ({s['search_found_pct']}%)")
    print(f"Correct 'not in the handbook': {s['correct_refusals']}/{s['not_covered']} ({s['correct_refusals_pct']}%)")
    print(f"Confident wrong answers: {s['confident_wrong']}   Wrongly refused: {s['wrongly_refused']}   Errors: {s['errors']}")
    print(f"Saved to {out_dir}")


def result_from_row(row: dict) -> answer.Result:
    """Rebuild what grading needs from a saved answer (older runs saved pages, newer ones passage ids)."""
    cited = row.get("cited_ids") or row.get("cited_pages") or []
    urls = row.get("citations") or [""] * len(cited)
    return answer.Result(
        question=row["question"], status=row["status"], answer=row["answer"],
        citations=[answer.Citation(n, "", "", url, pid) for n, (pid, url) in enumerate(zip(cited, urls), start=1)],
        retrieved=row.get("retrieved_ids") or row.get("retrieved_pages") or [],
        search_terms=row.get("search_terms") or [], model_seconds=row.get("model_seconds") or 0.0,
        setup=row.get("setup", "v1"), error=row.get("error", ""),
    )


def regrade(run_id: str, questions_path: str = "eval/questions.csv") -> dict:
    """Score a finished run's saved answers again against the current answer key.

    The model is not asked again, except for questions that are new or whose wording changed
    (those are asked with the run's own setup). Dropped questions leave the run.
    """
    out_dir = RESULTS_DIR / run_id
    old = json.loads((out_dir / "scorecard.json").read_text(encoding="utf-8"))
    meta = old["meta"]
    s = answer.get_setup(meta.get("setup", "v1"))
    saved = {}
    for line in (out_dir / "answers.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            saved[row["id"]] = row
    qpath = _questions_path(questions_path)
    questions = load_questions(qpath)
    rows, reasked = [], []
    for q in questions:
        row = saved.get(q.id)
        if row is None or row["question"] != q.question or row["outcome"] == "error":
            result = answer.ask(q.question, s)
            reasked.append(q.id)
            print(f"  asked again: {q.id} {q.question[:60]}", flush=True)
        else:
            result = result_from_row(row)
        rows.append(grade(q, result))
    (out_dir / "answers.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                                           encoding="utf-8")
    meta.update(setup_meta(s))
    meta.update({
        "questions_file": str(qpath.relative_to(ROOT)) if qpath.is_relative_to(ROOT) else str(qpath),
        "answer_key": _fingerprint(qpath),
        "regraded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "asked_again": reasked,
        "dropped": sorted(set(saved) - {q.id for q in questions}),
    })
    summary = summarise(rows)
    latest = RESULTS_DIR / "latest.json"
    is_latest = latest.exists() and json.loads(latest.read_text(encoding="utf-8"))["meta"]["run_id"] == run_id
    save(out_dir, meta, summary, rows, make_latest=is_latest)
    print(f"Re-graded {run_id} against {meta['questions_file']} ({meta['answer_key']}); "
          f"asked again: {len(reasked)}, dropped: {len(meta['dropped'])}.")
    print_summary(summary, out_dir)
    return {"meta": meta, "summary": summary, "rows": rows}


def write_misses(rows: list[dict], path: Path) -> None:
    misses = [r for r in rows if r["outcome"] not in ("correct", "correct_refusal") or r.get("reason")]
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "type", "topic", "question", "outcome", "reason", "expected_answer", "it_said",
                    "expected_pages", "cited_pages"])
        for r in misses:
            w.writerow([r["id"], r["type"], r["topic"], r["question"], r["outcome"], r["reason"],
                        r["expected_answer"], r["answer"], "; ".join(r["expected_pages"]),
                        "; ".join(r["cited_pages"])])


def update_index(meta: dict, summary: dict) -> None:
    index_file = RESULTS_DIR / "runs.json"
    runs = json.loads(index_file.read_text(encoding="utf-8")) if index_file.exists() else []
    runs = [r for r in runs if r["run_id"] != meta["run_id"]]
    runs.append({**meta, "summary": {k: v for k, v in summary.items() if not isinstance(v, dict)}})
    index_file.write_text(json.dumps(runs, indent=2), encoding="utf-8")


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else "eval/questions.csv")
