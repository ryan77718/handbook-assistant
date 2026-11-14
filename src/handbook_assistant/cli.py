"""Command line: uv run handbook <download|build|ask|serve|score|regrade>."""

from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="handbook", description="GitLab handbook assistant")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("download", help="download the handbook sections (pinned version)")
    p.add_argument("--commit", help="handbook commit to download (default: the pinned version)")
    p.add_argument("--latest", action="store_true", help="download today's handbook instead of the pinned version")
    p = sub.add_parser("build", help="split the downloaded pages into passages")
    p.add_argument("--meaning", action="store_true",
                   help="also build the meaning-search index that setup v4 needs (about ten minutes, once)")
    setups = ("answering setup: v1 (first), v2 (clearer instructions), v3 (v2 + smarter search), "
              "v4 (v3 + meaning-based search)")
    p = sub.add_parser("ask", help="ask one question")
    p.add_argument("question", nargs="+")
    p.add_argument("--setup", default=None, help=setups)
    p = sub.add_parser("serve", help="start the chat page on this PC")
    p.add_argument("--port", type=int, default=8770)
    p.add_argument("--setup", default=None, help=setups)
    p = sub.add_parser("score", help="run the scorecard over the test questions")
    p.add_argument("--questions", default="eval/questions.csv")
    p.add_argument("--label", default="", help="short name for this run, e.g. baseline")
    p.add_argument("--limit", type=int, default=0, help="only the first N questions (for a quick check)")
    p.add_argument("--resume", default="", help="finish an interrupted run, e.g. 2026-11-12-1800-baseline")
    p.add_argument("--setup", default="", help=setups)
    p = sub.add_parser("regrade", help="score a finished run again after the test questions were corrected")
    p.add_argument("run_id", help="e.g. 2026-11-12-1710-draft-baseline")
    p.add_argument("--questions", default="eval/questions.csv")

    args = parser.parse_args(argv)
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        sys.stdout.reconfigure(encoding="utf-8")

    if args.command == "download":
        from .download import PINNED_COMMIT, download
        m = download(None if args.latest else (args.commit or PINNED_COMMIT))
        print(f"Downloaded {m['file_count']} pages (handbook version {m['commit'][:10]}, {m['commit_date']}).")
    elif args.command == "build":
        from .passages import build
        ps = build()
        print(f"Built {len(ps)} passages.")
        if args.meaning:
            from . import meaning
            try:
                print(meaning.build_if_needed(ps))
            except OSError as exc:
                print(f"Could not build the meaning-search index ({exc}). Start Ollama, run "
                      f"'ollama pull {meaning.EMBED_MODEL}', then 'uv run handbook build --meaning' again.")
    elif args.command == "ask":
        from .answer import ask
        r = ask(" ".join(args.question), args.setup)
        print(r.answer if not r.error else r.error)
        for c in r.citations:
            print(f"  [{c.number}] {c.page_title}{' > ' + c.section if c.section else ''}\n      {c.url}")
        if r.search_terms:
            print(f"  search words: {', '.join(r.search_terms)}")
        print(f"  ({r.model_seconds:.0f}s, setup {r.setup})")
    elif args.command == "serve":
        from .server import serve
        serve(port=args.port, setup=args.setup)
    elif args.command == "score":
        from .scorecard import run
        run(args.questions, label=args.label, limit=args.limit, resume=args.resume, setup=args.setup)
    elif args.command == "regrade":
        from .scorecard import regrade
        regrade(args.run_id, args.questions)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
