# Learning harness for Claude (no hosting, no API key)

Runs entirely inside Claude Code: on a schedule in Claude Code on the web, or by typing `/learn` in any Claude Code session.
It uses your Claude subscription (it counts against your usage limits), not API billing, and needs no server.

```
next training task -> solver subagent answers -> judge subagent grades
  -> write lessons / skills -> eval set (solvers + judge) -> keep if score >= baseline, else git revert
```

| Part | File | Role |
|---|---|---|
| Memory | `memory/lessons.md` | Curated lessons, at most 25 |
| Skills | `learned/skills/<name>/SKILL.md` | Learned procedures |
| Loop | `.claude/skills/learn/` | The `/learn` step and the eval procedure |
| Solver | `.claude/agents/solver.md` | Answers tasks; tools limited to Read and Glob, so it can't change memory |
| Judge | `.claude/agents/judge.md` | Grades against rubrics; Read only |
| Bookkeeping | `scripts/lh.py` | Regex checks, scores, baseline, history; no network |
| Course | `course/*.md` | Lecture notes the solver answers from |
| Data | `data/train.jsonl`, `data/evals.jsonl` | Tasks with `rubric`, `regex` and/or `expected` |

Learned state is committed to the `learned-state` branch, one commit per step, with every decision logged in
`state/history.jsonl`. `main` changes only when you merge it.

## Course: Denkmalpflege (Prof. Pfeil, BLfD)

- `course/01-inventarisation.md` (06.11.2026) and `course/02-rekonstruktion.md` (20.11.2026): notes from the slides.
- `data/train.jsonl`: 12 practice questions; `data/evals.jsonl`: 8 held-out questions, including transfer
  cases not answered on any slide. Rubrics follow the lecturer's positions and his answer format
  („Denkmalfachliche Einschätzung“ / „Fazit“, Art. 1 Abs. 1 BayDSchG named, at most 250 words).
- The questions double as exam practice: answer them yourself, then compare with the rubric.
- New lecture: add `course/03-....md`, then add questions to both files (keep the eval questions held out).

The earlier commit-message demo is in `examples/commit-style/`.

## Security

- No API key or other secret anywhere: the scheduled sessions run on your Claude account.
- The repository is private; sessions run in Anthropic's isolated cloud containers, one per run.
- The solver and judge cannot write files (their tools are limited), so scoring cannot change memory.
- Lessons must not contain secrets or personal data (rule in `/learn`).
- Every change is a reviewable git commit on its own branch.

`api-version/` is the earlier stand-alone Python version for the Claude API (you host it and pay per token).
