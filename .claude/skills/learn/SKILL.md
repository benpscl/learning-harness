---
name: learn
description: Run one step of the learning loop - do the next training task, grade it, write lessons and skills from it, and keep them only if the eval score holds. Use when asked to learn, train, or run the learning step.
---

# One learning step

Work from the repository root. Follow the steps in order and do not skip the eval: an unchecked lesson is how memory goes bad.

## 0. Branch

Learned state lives on the `learned-state` branch, so `main` only changes when a person merges it.

```bash
git fetch origin learned-state 2>/dev/null && git checkout -B learned-state origin/learned-state || git checkout -B learned-state
```

## 1. Baseline

`python3 scripts/lh.py baseline`. If it prints `unknown`, score the current state with [evaluate.md](evaluate.md), then `python3 scripts/lh.py set-baseline <mean>` and commit `state/` with the message `learn: baseline <mean>`.

## 2. Do the task

1. `python3 scripts/lh.py next` gives the training task.
2. Start one `solver` subagent with only `Task:\n<task text>` as its prompt.
3. Write `{"<id>": "<reply>"}` to `tmp/train-answers.json`.

## 3. Grade it

```bash
python3 scripts/lh.py judge-input train tmp/train-answers.json > tmp/train-judge-input.json
```

Start one `judge` subagent: `Grade the items in tmp/train-judge-input.json.` Save its JSON reply to `tmp/train-judge.json`, then:

```bash
python3 scripts/lh.py score train tmp/train-answers.json tmp/train-judge.json
```

## 4. Reflect

From the task, the answer and the grader's feedback, decide what a future solver should know. Then edit the state:

- **`memory/lessons.md`**: a heading `# Lessons learned` followed by a `- ` bullet list, at most 25 items. Keep lessons that still hold, merge duplicates, fix ones the feedback contradicts, add what this task taught. Each lesson is one general, actionable sentence for tasks of this kind. Never write the answer to a specific task, and never write secrets or personal data.
- **`learned/skills/<name>/SKILL.md`**: only for a reusable multi-step procedure that a lesson cannot hold. Lowercase-hyphenated `<name>`; front matter with `name` and a one-sentence `description` of when to use it; the steps in the body. Usually there is none to write.
- If the task passed and nothing new was learned, change nothing.

Do not edit anything under `data/` or `scripts/`.

## 5. Check the change

If `git status --porcelain memory learned` prints nothing, run `python3 scripts/lh.py log '{"task": "<id>", "task_score": <score>, "decision": "no-change"}'` and go to step 7.

Otherwise score the candidate with [evaluate.md](evaluate.md), then `python3 scripts/lh.py decide <baseline> <candidate mean>`.

## 6. Keep or revert

- **KEEP**: `python3 scripts/lh.py set-baseline <candidate mean>`, then log `{"task": "<id>", "task_score": <score>, "decision": "kept", "baseline": <b>, "candidate": <c>, "changes": "<one line>"}`.
- **REVERT**: `git checkout -- memory learned && git clean -fdq memory learned`, then log the same fields with `"decision": "reverted"`.

## 7. Save

```bash
python3 scripts/lh.py advance
git add memory learned state
git commit -m "learn: <decision> on <id> (<baseline> -> <candidate>)"
git push -u origin learned-state
```

Retry the push up to 4 times with backoff on network errors. End with a short report: the task, its score, what was proposed, the eval scores and the decision.
