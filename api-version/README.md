# Learning harness for Claude

Claude's weights don't change, so learning happens outside the model and is gated by an eval:

```
task -> do it -> grade it -> write lessons/skills into a candidate copy of the state
     -> run the eval set on the candidate -> keep if score >= baseline, else revert
```

| Layer | Where | What it holds |
|---|---|---|
| Memory | `state/current/memory/memories/` (memory tool `memory_20250818`) | Facts and lessons; `lessons.md` is the curated list (max 25) |
| Skills | `state/current/skills/<name>/SKILL.md` | Reusable procedures, listed in the system prompt, loaded with `load_skill` |
| Gate | `evals.jsonl` | Tasks with `rubric` (LLM judge), `regex` and/or `expected` checks |

During evals, memory is read-only, so scoring never changes the state. Every decision is logged to `state/history.jsonl`.

## Setup

```bash
pip install -r requirements.txt
ant auth login   # or set ANTHROPIC_API_KEY
```

## Use

```bash
python harness.py eval                      # score the current state
python harness.py train train.jsonl         # learn from each training task
python harness.py run "Write the commit message for: ..." --rubric "..."
python harness.py status                    # lessons, skills, score, history
python harness.py reset --yes               # forget everything
```

The sample `train.jsonl` / `evals.jsonl` teach a house commit-message style that is never stated in the
task, only in the grader's rubric. The harness has to learn it from feedback. Keep train and eval tasks
separate, or the eval only measures memorisation.

## Cost

Each `learn` step = 1 task run + 1 judge + 1 reflection, plus one full eval pass (N task runs + N judges)
when something changed. The baseline score is cached in `state/current/score.json` until the eval file
or model settings change.

## Defaults

- Model `claude-opus-5-5`, adaptive thinking, effort `high` (judge: `low`).
- Server-side refusal fallback on (`fallbacks: "default"`); turn off with `--no-fallbacks`.
- `--min-gain 0.02` makes the gate stricter if your eval is noisy.

Tests (`pytest`) use a fake client and make no API calls.
