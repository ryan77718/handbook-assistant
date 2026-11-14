"""Download the employee-facing sections of the GitLab handbook, pinned to one version.

The handbook is GitLab's work (each page carries a CC BY-SA 4.0 badge). It is
downloaded onto this PC for searching and is not kept in the repository.
"""

from __future__ import annotations

import io
import json
import shutil
import tarfile
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

PROJECT = "gitlab-com/content-sites/handbook"
API = "https://gitlab.com/api/v4/projects/" + urllib.parse.quote(PROJECT, safe="")
SITE = "https://handbook.gitlab.com"
USER_AGENT = "handbook-assistant/0.1 (portfolio project)"

# The handbook version the test questions were written and checked against (2026-11-12).
# Scorecards are only comparable on the same version; change this on purpose, then recheck
# the test questions.
PINNED_COMMIT = "6817dff65d1178c1156152aed0d880fbe7236e32"

# What an employee would ask about: money, travel, time off, benefits, pay,
# joining and leaving, and the people policies. Paths are under content/handbook/.
# A path ending in ".md" is one page; anything else is a whole folder.
SECTIONS = [
    "finance/expenses.md",
    "finance/spending-company-money.md",
    "finance/travel",
    "finance/payroll.md",
    "finance/growth-and-development",
    "people-group/time-off-and-absence",
    "people-group/general-onboarding",
    "people-group/offboarding",
    "people-group/relocation.md",
    "people-group/visas.md",
    "people-group/promotions-transfers.md",
    "people-group/anti-harassment.md",
    "people-group/acceptable-use-policy.md",
    "people-group/contracts-probation-periods.md",
    "people-group/celebrations.md",
    "people-group/team-member-relations.md",
    "people-policies",
    "total-rewards",
]

ROOT = Path(__file__).resolve().parents[2]
HANDBOOK_DIR = ROOT / "data" / "handbook"


def _get(url: str, timeout: int = 120) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def latest_commit(ref: str = "main") -> dict:
    data = json.loads(_get(f"{API}/repository/commits/{urllib.parse.quote(ref, safe='')}"))
    return {"id": data["id"], "committed_date": data["committed_date"]}


def _wanted(rel: PurePosixPath) -> bool:
    """True if a path under content/handbook/ falls inside one of SECTIONS."""
    text = rel.as_posix()
    for section in SECTIONS:
        if section.endswith(".md"):
            if text == section:
                return True
        elif text == section or text.startswith(section + "/"):
            return True
    return False


def safe_relative(member_name: str) -> PurePosixPath | None:
    """Return the path below content/handbook/ for an archive member, or None.

    Refuses anything that could escape the target folder.
    """
    marker = "content/handbook/"
    idx = member_name.find(marker)
    if idx < 0:
        return None
    rel = PurePosixPath(member_name[idx + len(marker):])
    if not rel.parts or rel.is_absolute() or any(p in ("..", "") for p in rel.parts):
        return None
    if ":" in rel.as_posix() or "\\" in rel.as_posix():
        return None
    return rel


def download(commit: str | None = None, out_dir: Path = HANDBOOK_DIR) -> dict:
    info = latest_commit(commit or "main")
    sha = info["id"]
    top_folders = sorted({s.split("/")[0] for s in SECTIONS})

    staging = out_dir.with_name(out_dir.name + ".partial")
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)

    files = []
    for folder in top_folders:
        url = (f"{API}/repository/archive.tar.gz?sha={sha}"
               f"&path={urllib.parse.quote('content/handbook/' + folder, safe='')}")
        blob = _get(url, timeout=300)
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
            for member in tar.getmembers():
                if not member.isfile() or not member.name.endswith(".md"):
                    continue
                rel = safe_relative(member.name)
                if rel is None or not _wanted(rel):
                    continue
                handle = tar.extractfile(member)
                if handle is None:
                    continue
                target = staging.joinpath(*rel.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(handle.read())
                files.append(rel.as_posix())

    manifest = {
        "source": f"https://gitlab.com/{PROJECT}",
        "site": SITE,
        "commit": sha,
        "commit_date": info["committed_date"],
        "downloaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sections": SECTIONS,
        "file_count": len(files),
        "files": sorted(files),
        "licence": "GitLab handbook pages show a Creative Commons BY-SA 4.0 badge. Credit GitLab and link back.",
    }
    (staging / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    if out_dir.exists():
        shutil.rmtree(out_dir)
    staging.rename(out_dir)
    return manifest


if __name__ == "__main__":
    m = download()
    print(f"Downloaded {m['file_count']} pages from handbook version {m['commit'][:10]} ({m['commit_date']})")
