# Handbook Assistant

Ask an employee question, such as "How do I expense a flight?", and get a short answer from the company handbook, with a link to the exact section it came from. When the handbook doesn't cover the question, the assistant says **"Not in the handbook."** instead of guessing.

A **scorecard** of 100 hand-checked test questions measures how often it is right and logs every miss.

Companies want this for their own private policies and procedures. Here GitLab's public handbook stands in for those documents, and everything runs on one laptop with a free local model.

## What it does

1. **Search.** The local model, `qwen3.5:4b` running in Ollama, first suggests a few words the handbook itself would use ("freelance" becomes "outside employment"). The question and those words are matched against 1,517 passages from 64 handbook pages (expenses, travel, time off, benefits, pay, joining and leaving, people policies) using keyword search (BM25). The question's own words count more than the suggested ones.
2. **Answer.** The eight best passages go to the same model. It must answer only from those passages, lead with the direct answer and its key detail, and name the passages it used, or reply "Not in the handbook."
3. **Check.** The code drops any citation that doesn't point at a passage the model was given. An answer with no valid source becomes "Not in the handbook." The code never invents a citation.
4. **Show.** The chat page shows the answer, the linked handbook sections, and the passages the model read, marking the ones it cited.

## The scorecard

The 100 test questions are in `eval/questions.csv`:

| Kind | Count | What a right answer looks like |
|---|---|---|
| Answerable | 70 | The answer contains the question's key facts (amounts, durations, tool or team names) |
| Tricky | 11 | Same, but the question invites a mistake: another country's figure, different wording, an exception, a wrong assumption |
| Not covered | 19 | "Not in the handbook." |

Every expected answer carries an exact quote and a link to the handbook page that supports it. Each run records four things:

- **Correct answers:** all key facts present, and no fact from a neighbouring case.
- **Cited the right page.**
- **Correct "Not in the handbook" replies.**
- **Confident wrong answers:** wrong facts, or an answer made up for a question the handbook doesn't cover. These are the dangerous kind.

It also records whether the search step found the right page at all. That separates "search missed it" from "the model misread it".

## Run it

You need [uv](https://docs.astral.sh/uv/) and [Ollama](https://ollama.com) with `ollama pull qwen3.5:4b`.

Double-click **Start Handbook Assistant.cmd**. The first time, it downloads the handbook sections (about a minute). Then it opens the chat page at http://127.0.0.1:8770. The scorecard is at http://127.0.0.1:8770/scorecard.

From a terminal:

```
uv run handbook ask "How do I expense a flight?" --setup v3
uv run handbook score --label my-run --setup v2   # 30-60 minutes for 100 questions on a 2017 laptop
uv run handbook regrade <run-id>                  # re-score saved answers after the test questions change
uv run pytest                                     # 23 checks, no model or internet needed
```

Each way of answering is a named setup, and every scorecard run records which one it used:

| Setup | What changes |
|---|---|
| v1 | The first version: keyword search, 5 passages, short instructions |
| v2 | Clearer instructions: start with the direct answer and its key detail (amount, deadline, contact), apply a stated rule to the person's case, or say exactly "Not in the handbook." instead of "the handbook does not specify" |
| v3 | v2 plus smarter search: the model first suggests handbook-style search words ("freelance" becomes "outside employment"), and it reads 8 passages instead of 5. **The default.** |
| v4 | v3 plus meaning-based search: a small embedding model (`nomic-embed-text`) finds passages that mean the same as the question in other words ("6 foot 7" and "taller than 6'5\""). Its ranking and the keyword ranking are combined by rank (reciprocal rank fusion). Needs `ollama pull nomic-embed-text`; `uv run handbook build --meaning` makes the meaning index once (about ten minutes) |

Results on the hand-checked test questions (81 answerable, 19 not covered):

| Setup | Correct answers | Correct "Not in the handbook" | Confident wrong answers | Wrongly refused | Cited the right page | Typical time per answer |
|---|---|---|---|---|---|---|
| v1 | 63 of 81 | 17 of 19 | 10 | 10 | 66 | 15 s |
| v2 | 59 of 81 | 19 of 19 | 10 | 12 | 66 | 21 s |
| v3 | 69 of 81 | 19 of 19 | 3 | 9 | 72 | 43 s |
| v4 | 71 of 81 | 19 of 19 | 5 | 5 | 76 | 37 s |

**v3 is the default.** v4 answers 2 more questions correctly and refuses 4 fewer, but it gives 2 more confident wrong answers, and those are the dangerous kind. A 2-question gain out of 81 is small. v4 also needs a second model and a ten-minute index build.

How to read this honestly:

- The fixes in v2 and v3 were designed by reading the misses from this same test set, so these numbers flatter them somewhat. A fresh set of questions would be the fair test.
- The questions were checked by hand after the first runs. That check changed 6 questions: it loosened 4 scoring rules that had marked answers down unfairly (a spelling the scorer missed, or a detail the question didn't ask for), added a second right page for one question, and turned one "not covered" question into an answerable one because the handbook does cover it (for the UAE). It kept 3 strict rules strict. Each change is noted in `eval/questions.csv`.
- The scorer checks for key facts, not tone or framing. One v3 answer counted correct (school fees, Q095) leads with "No" before giving the UAE allowance, and mislabels an Irish health-insurance rule as an education benefit.
- v3 still makes 3 confident mistakes (Q020, Q030, Q070) and refuses 9 questions the handbook answers. Seven of those 9 are search misses: the passage with the answer never reached the model.
- v4 (meaning search) was aimed at those search misses. Its settings were fixed before the run and not tuned on these questions. It fixed 6 of v3's misses (Q007, Q017, Q020, Q027, Q043, Q046) and broke 4 answers v3 got right:
  - Q060 and Q095: the right passage dropped out of the eight the model reads.
  - Q062: the right passage dropped out, so the answer missed the emergency exception.
  - Q014: the right passage was still there, but the other passages changed and the model added the $300 limit for ordinary trips.
  Its 5 confident mistakes are Q009, Q014, Q030, Q062 and Q070.
- Two v4 answers counted correct have flaws the scorer doesn't catch:
  - Q007 (tall traveller) also says you may book business class on flights over 5 hours. The handbook allows one class up, but below business class.
  - Q020 (sick note) opens with "Yes" before correctly saying no note is needed.
- Times are on a 2017 laptop (GTX 1050, 4 GB) and vary with what else the laptop is doing. v4 does slightly more work than v3, yet its run finished faster.

## Built with

Python's standard library only: the download, search, web server and model calls need no extra packages, and `pytest` is the one dev dependency. The local model runs through Ollama. The chat page is plain HTML, CSS and JavaScript.

## Credit and licence

Handbook content © GitLab, from [handbook.gitlab.com](https://handbook.gitlab.com/handbook/), whose pages carry a Creative Commons BY-SA 4.0 badge. This repository does not include the handbook text: `handbook download` fetches the pinned version onto your own machine. Answers quote short passages and link back to the source. This is an independent portfolio project, not affiliated with or endorsed by GitLab.

The Geist typeface is by Vercel, under the SIL Open Font License.
