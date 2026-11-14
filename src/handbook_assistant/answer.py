"""Answer a question: search the handbook, then have the local model answer from those passages only.

Every scorecard run records which *setup* answered it, so a before-and-after compares like with like:
- v1  the first setup: keyword search, 5 passages, the original instructions
- v2  v1 with clearer instructions (answer directly with the key detail, or refuse cleanly)
- v3  v2 with smarter search: the model first suggests handbook-style search words, and the
      model reads 8 passages instead of 5
- v4  v3 with meaning-based search added: passages that mean the same as the question, even in
      other words, are combined with the keyword results (see meaning.py)

The chat page and the commands use DEFAULT_SETUP unless told otherwise (--setup).
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from functools import lru_cache

from . import passages as passages_mod
from .download import HANDBOOK_DIR
from .search import Hit, Index

OLLAMA_URL = "http://127.0.0.1:11434/api/chat"
MODEL = "qwen3.5:4b"
NOT_IN_HANDBOOK = "Not in the handbook."

PROMPT_V1 = """You answer questions from GitLab team members using ONLY the handbook passages you are given.

Rules:
1. Use only facts stated in the passages. Do not use outside knowledge and do not guess.
2. If the passages do not answer the question, set "sources" to [] and "answer" to exactly: Not in the handbook.
3. If they do answer it, list the numbers of the passages you used in "sources" and write the answer in plain language, under 80 words.
4. Never mix the two: either answer from the passages, or say Not in the handbook."""

PROMPT_V2 = """You answer questions from GitLab team members using ONLY the handbook passages you are given.

Decide first: do the passages answer this question?
- They answer it when a passage states the answer, or when a rule in a passage clearly covers the person's situation. Example: a rule for "more than 30 days" covers someone asking about 6 weeks.
- They do not answer it when they only touch the topic, or when they describe a different benefit, program, policy or country than the one asked about.

If the passages answer it:
1. Start with the direct answer: Yes, No, the amount, the limit or the deadline.
2. Give the key details exactly as the passage states them: numbers, time limits, conditions, who approves, and who to contact (team names and email addresses).
3. If rules differ by country, give the rule that applies everywhere. Mention a country's own rule only if the question names that country.
4. Use only facts from the passages. No outside knowledge, no guessing. Plain language, under 90 words.
5. List the numbers of the passages you used in "sources".

If the passages do not answer it, set "sources" to [] and "answer" to exactly: Not in the handbook.
Never write that the handbook "does not specify" or "does not mention" something. Either answer, or say exactly: Not in the handbook."""

REWRITE_PROMPT = """You help search a company employee handbook (expenses, travel, pay, benefits, insurance, time off, leave, onboarding, offboarding, relocation, visas, promotions, workplace policies).
Given an employee's question, list 4 to 6 search terms of 1 to 3 words each that the handbook itself is likely to use for this topic: formal policy and benefit names, HR and finance terms, and handbook-style synonyms for the question's everyday words. Do not answer the question."""

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "sources": {"type": "array", "items": {"type": "integer"}},
        "answer": {"type": "string"},
    },
    "required": ["sources", "answer"],
}
REWRITE_SCHEMA = {
    "type": "object",
    "properties": {"terms": {"type": "array", "items": {"type": "string"}}},
    "required": ["terms"],
}


@dataclass(frozen=True)
class Setup:
    name: str
    description: str
    prompt: str
    top_k: int = 5
    rewrite: bool = False          # ask the model for handbook-style search words before searching
    hedge_is_refusal: bool = False  # treat "The handbook does not specify ..." as Not in the handbook
    num_ctx: int = 4096            # one size for every call: changing it makes Ollama reload the model
    meaning: bool = False          # also search by meaning (embedding model) and combine the two rankings


SETUPS = {
    "v1": Setup("v1", "First setup: keyword search, 5 passages, original instructions", PROMPT_V1),
    "v2": Setup("v2", "Clearer instructions", PROMPT_V2, hedge_is_refusal=True),
    "v3": Setup("v3", "Clearer instructions + smarter search (search words from the model, 8 passages)",
                PROMPT_V2, top_k=8, rewrite=True, hedge_is_refusal=True),
    "v4": Setup("v4", "v3 + meaning-based search (nomic-embed-text), combined with keyword search by rank",
                PROMPT_V2, top_k=8, rewrite=True, hedge_is_refusal=True, meaning=True),
}
# Official results (answer key b86fc4738de8, 81 answerable questions): v1 63 correct / 10 confident wrong,
# v3 69 / 3, v4 71 / 5. v3 stays the default: v4's 2 extra correct answers come with 2 extra confident
# wrong ones, and it needs a second model plus a ten-minute index build. v3 is slower than v1
# (median about 43 s vs 15 s per answer on the test laptop).
DEFAULT_SETUP = "v3"
TOP_K = SETUPS[DEFAULT_SETUP].top_k

# An answer that opens by saying the handbook doesn't cover the point is a refusal in disguise.
HEDGE_START = re.compile(
    r"^(based on the (provided |given )?(handbook )?passages,?\s*)?"
    r"(the (handbook|provided passages|passages?)\s+(does not|do not|doesn't|don't)\s+"
    r"(specify|mention|say|state|cover|address|include|provide|contain|explicitly)"
    r"|there (is|are) no (explicit |specific |clear )?(information|mention|statement|policy|guidance|details?))",
    re.IGNORECASE,
)


def get_setup(name: str | None = None) -> Setup:
    key = name or DEFAULT_SETUP
    if key not in SETUPS:
        raise ValueError(f"Unknown setup {key!r}. Choose one of: {', '.join(SETUPS)}")
    return SETUPS[key]


@dataclass
class Citation:
    number: int
    page_title: str
    section: str
    url: str
    passage_id: str


@dataclass
class Result:
    question: str
    status: str                      # "answered", "not_in_handbook" or "error"
    answer: str
    citations: list[Citation] = field(default_factory=list)
    retrieved: list[str] = field(default_factory=list)     # passage ids shown to the model
    search_terms: list[str] = field(default_factory=list)  # extra search words from the model (v3)
    raw_reply: str = ""
    search_ms: float = 0.0
    model_seconds: float = 0.0
    model: str = MODEL
    setup: str = DEFAULT_SETUP
    handbook_commit: str = ""
    error: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@lru_cache(maxsize=1)
def index() -> Index:
    return Index(passages_mod.load())


@lru_cache(maxsize=1)
def handbook_commit() -> str:
    try:
        return json.loads((HANDBOOK_DIR / "manifest.json").read_text(encoding="utf-8"))["commit"]
    except (OSError, KeyError, ValueError):
        return ""


def build_user_message(question: str, hits: list[Hit]) -> str:
    parts = ["HANDBOOK PASSAGES"]
    for n, hit in enumerate(hits, start=1):
        parts.append(f"[{n}] {hit.passage.for_model()}")
    parts.append(f"QUESTION: {question}")
    return "\n\n".join(parts)


def call_model(system: str, user: str, model: str = MODEL, schema: dict = ANSWER_SCHEMA,
               num_ctx: int = 4096, timeout: int = 600) -> str:
    body = json.dumps({
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "stream": False,
        "think": False,
        "format": schema,
        "keep_alive": "30m",
        "options": {"temperature": 0, "seed": 1, "num_ctx": num_ctx},
    }).encode()
    req = urllib.request.Request(OLLAMA_URL, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)["message"]["content"]


def search_terms(question: str, model: str = MODEL, num_ctx: int = 4096) -> list[str]:
    """Handbook-style words for the question ("freelance" -> "outside employment"), used only for search."""
    raw = call_model(REWRITE_PROMPT, question, model=model, schema=REWRITE_SCHEMA, num_ctx=num_ctx, timeout=300)
    terms = json.loads(raw).get("terms") or []
    return [str(t).strip() for t in terms if str(t).strip()][:6]


def is_refusal(text: str, hedge_is_refusal: bool = False) -> bool:
    t = text.strip()
    if t.lower().rstrip(".").startswith("not in the handbook"):
        return True
    return hedge_is_refusal and bool(HEDGE_START.match(t))


def interpret(question: str, hits: list[Hit], raw: str,
              hedge_is_refusal: bool = False) -> tuple[str, str, list[Citation]]:
    """Turn the model's reply into (status, answer, citations), keeping it honest.

    An answer with no valid source is treated as "not in the handbook"; the code
    never invents a citation the model didn't give.
    """
    reply = json.loads(raw)
    answer = str(reply.get("answer", "")).strip()
    numbers = []
    for n in reply.get("sources") or []:
        if isinstance(n, int) and 1 <= n <= len(hits) and n not in numbers:
            numbers.append(n)
    if is_refusal(answer, hedge_is_refusal) or not numbers or not answer:
        return "not_in_handbook", NOT_IN_HANDBOOK, []
    citations = [
        Citation(n, hits[n - 1].passage.page_title, hits[n - 1].passage.section,
                 hits[n - 1].passage.url, hits[n - 1].passage.id)
        for n in numbers
    ]
    return "answered", answer, citations


def ask(question: str, setup: str | Setup | None = None, model: str = MODEL) -> Result:
    s = setup if isinstance(setup, Setup) else get_setup(setup)
    question = question.strip()
    result = Result(question=question, status="error", answer="", model=model, setup=s.name,
                    handbook_commit=handbook_commit())
    t0 = time.perf_counter()
    extra: list[str] = []
    if s.rewrite:
        try:
            extra = search_terms(question, model=model, num_ctx=s.num_ctx)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, AttributeError):
            extra = []   # search still works on the question's own words
    t_search = time.perf_counter()
    if s.meaning:
        from . import meaning
        try:
            hits = meaning.hybrid_search(index(), question, s.top_k, extra=" ".join(extra))
        except meaning.MeaningIndexMissing as exc:
            result.error = str(exc)
            return result
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            result.error = f"Could not reach the local search model ({exc}). Is Ollama running?"
            return result
    else:
        hits = index().search(question, s.top_k, extra=" ".join(extra))
    result.search_ms = round((time.perf_counter() - t_search) * 1000, 1)
    result.search_terms = extra
    result.retrieved = [h.passage.id for h in hits]
    if not hits:
        result.status, result.answer = "not_in_handbook", NOT_IN_HANDBOOK
        result.model_seconds = round(time.perf_counter() - t0, 1)
        return result
    try:
        raw = call_model(s.prompt, build_user_message(question, hits), model=model, num_ctx=s.num_ctx)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        result.error = f"Could not reach the local model ({exc}). Is Ollama running?"
        return result
    result.model_seconds = round(time.perf_counter() - t0, 1)   # includes the search-words step
    result.raw_reply = raw
    try:
        result.status, result.answer, result.citations = interpret(question, hits, raw, s.hedge_is_refusal)
    except (ValueError, TypeError, AttributeError) as exc:
        result.error = f"The model's reply could not be read: {exc}"
    return result
