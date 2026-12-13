# Learning harness

This repository holds what Claude has learned, and the loop that learns it.

- `memory/lessons.md` and `learned/skills/` are the learned state. Change them only through the `/learn` skill, which keeps a change only if the eval score holds.
- `data/train.jsonl` are the training tasks; `data/evals.jsonl` is the eval set. Keep them separate, and don't edit them during a learning run.
- `scripts/lh.py` does the bookkeeping; it makes no network calls.
- `/learn` runs one learning step; `/evaluate` scores the current state.

## ICC exam coach

- `icc/` holds the Intercultural Communication C1 exam preparation: theory notes per exam question, critical incidents, grading criteria, the student's own examples, mistake log and progress.
- `/coach` runs a coaching session. Never invent experiences for the student.
