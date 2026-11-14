"""Turn downloaded handbook pages into short passages the search step can find.

Each passage keeps the page title, the section heading it sits under, and a
link straight to that section, so every answer can point at its source.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from .download import HANDBOOK_DIR, ROOT, SITE

PASSAGES_FILE = ROOT / "data" / "passages.jsonl"
MAX_WORDS = 220      # long sections are split into pieces about this size
MIN_WORDS = 12       # shorter scraps are joined to the next piece or dropped


@dataclass
class Passage:
    id: str
    page: str          # handbook path, e.g. finance/expenses.md
    page_title: str
    section: str       # "Heading > Subheading", empty for the page intro
    url: str           # link to the page, with the section anchor when there is one
    text: str

    def for_model(self) -> str:
        where = self.page_title + (f" > {self.section}" if self.section else "")
        return f"{where}\n{self.text}"


# ---------------------------------------------------------------- page parsing

def split_front_matter(raw: str) -> tuple[dict, str]:
    """Read the small header Hugo puts at the top of each page (title, url)."""
    meta: dict[str, str] = {}
    if raw.startswith("---"):
        end = raw.find("\n---", 3)
        if end > 0:
            header, raw = raw[3:end], raw[end + 4:]
            for line in header.splitlines():
                m = re.match(r"^(title|url|description):\s*(.*)$", line.strip())
                if m:
                    meta[m.group(1)] = m.group(2).strip().strip("'\"")
    return meta, raw


def page_url(rel: str, meta: dict) -> str:
    if meta.get("url"):
        path = meta["url"]
        if not path.startswith("/"):
            path = "/" + path
        return SITE + (path if path.endswith("/") else path + "/")
    path = rel[:-3]  # drop .md
    if path.endswith("_index"):
        path = path[: -len("_index")]
    path = path.strip("/")
    return f"{SITE}/handbook/{path}/" if path else f"{SITE}/handbook/"


def anchor_for(heading: str) -> str:
    """The section id Hugo generates for a heading (GitHub style)."""
    explicit = re.search(r"\{#([^}\s]+)\}\s*$", heading)
    if explicit:
        return explicit.group(1)
    text = clean_inline(heading).lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def clean_inline(text: str) -> str:
    text = re.sub(r"\{#[^}]*\}\s*$", "", text)                 # {#custom-id}
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)            # images
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)        # links -> their text
    text = re.sub(r"\[([^\]]+)\]\[[^\]]*\]", r"\1", text)       # reference links
    text = re.sub(r"<[^>]+>", "", text)                          # html tags
    text = re.sub(r"(\*\*|__|`)", "", text)
    return text.strip()


def clean_body(body: str) -> str:
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    body = re.sub(r"\{\{[<%]\s*youtube[^}]*[%>]\}\}", "", body)
    # {{% details summary="Question?" %}} -> the summary becomes a bold line
    body = re.sub(r'\{\{[<%]\s*details\s+summary="([^"]*)"\s*[%>]\}\}', r"\n\1\n", body)
    body = re.sub(r"\{\{[<%][^}]*[%>]\}\}", "", body)        # any other shortcode tag
    return body


@dataclass
class _Section:
    headings: list[str]
    anchor: str
    lines: list[str]


def sections_of(body: str) -> list[_Section]:
    sections = [_Section([], "", [])]
    stack: list[tuple[int, str]] = []
    in_code = False
    for line in body.splitlines():
        if line.strip().startswith("```"):
            in_code = not in_code
            continue
        m = None if in_code else re.match(r"^(#{1,6})\s+(.*?)\s*#*\s*$", line)
        if m:
            level, heading = len(m.group(1)), m.group(2)
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, heading))
            sections.append(_Section([clean_inline(h) for _, h in stack], anchor_for(heading), []))
        else:
            sections[-1].lines.append(line)
    return sections


def _blocks(lines: list[str]) -> list[str]:
    """Group lines into paragraphs, list items and table rows, cleaned."""
    blocks, current = [], []
    for raw in lines:
        line = clean_inline(raw)
        if not line:
            if current:
                blocks.append(" ".join(current))
                current = []
            continue
        if re.match(r"^\|?\s*:?-{3,}", line):       # table divider rows
            continue
        if re.match(r"^([-*+]|\d+\.)\s+", line) or line.startswith("|"):
            if current:
                blocks.append(" ".join(current))
            current = [re.sub(r"\s*\|\s*", " | ", line).strip(" |")]
            continue
        current.append(line)
    if current:
        blocks.append(" ".join(current))
    return [re.sub(r"\s+", " ", b).strip() for b in blocks if b.strip()]


def _chunks(blocks: list[str]) -> list[str]:
    chunks, current, count = [], [], 0
    for block in blocks:
        words = len(block.split())
        if words > MAX_WORDS:                       # one huge paragraph: split by sentences
            pieces = re.split(r"(?<=[.!?])\s+", block)
        else:
            pieces = [block]
        for piece in pieces:
            n = len(piece.split())
            if current and count + n > MAX_WORDS:
                chunks.append("\n".join(current))
                current, count = [], 0
            current.append(piece)
            count += n
    if current:
        chunks.append("\n".join(current))
    return chunks


def passages_for_page(rel: str, raw: str) -> list[Passage]:
    meta, body = split_front_matter(raw)
    title = meta.get("title") or rel
    url = page_url(rel, meta)
    out: list[Passage] = []
    carry = ""
    for sec in sections_of(clean_body(body)):
        section_name = " > ".join(sec.headings)
        for chunk in _chunks(_blocks(sec.lines)):
            if carry:
                chunk, carry = carry + "\n" + chunk, ""
            if len(chunk.split()) < MIN_WORDS:
                carry = chunk if not sec.headings else f"{sec.headings[-1]}: {chunk}"
                continue
            out.append(Passage(
                id=f"{rel}#{len(out) + 1}",
                page=rel,
                page_title=title,
                section=section_name,
                url=url + (f"#{sec.anchor}" if sec.anchor else ""),
                text=chunk,
            ))
    if carry and out:
        out[-1].text += "\n" + carry
    return out


def build(handbook_dir: Path = HANDBOOK_DIR, out_file: Path = PASSAGES_FILE) -> list[Passage]:
    if not (handbook_dir / "manifest.json").exists():
        raise SystemExit("The handbook hasn't been downloaded yet. Run: uv run handbook download")
    passages: list[Passage] = []
    for path in sorted(handbook_dir.rglob("*.md")):
        rel = path.relative_to(handbook_dir).as_posix()
        passages.extend(passages_for_page(rel, path.read_text(encoding="utf-8")))
    out_file.parent.mkdir(parents=True, exist_ok=True)
    with out_file.open("w", encoding="utf-8") as f:
        for p in passages:
            f.write(json.dumps(asdict(p), ensure_ascii=False) + "\n")
    return passages


def load(path: Path = PASSAGES_FILE) -> list[Passage]:
    if not path.exists():
        raise SystemExit("No passages yet. Run: uv run handbook build")
    with path.open(encoding="utf-8") as f:
        return [Passage(**json.loads(line)) for line in f if line.strip()]
