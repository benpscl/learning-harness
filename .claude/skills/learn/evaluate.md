# Evaluate the state in the working tree

Scores whatever is in `memory/` and `learned/skills/` right now. Nothing in this procedure writes to those folders.

1. `mkdir -p tmp && python3 scripts/lh.py tasks evals` gives the eval tasks (no rubrics).
2. For **every** eval task, start a `solver` subagent, all in parallel in one message. Give each one only this prompt, with the task text pasted in:

   ```
   Task:
   <task text>
   ```

   Do not add hints, lessons or anything else: the solver must rely on what is in memory and skills.
3. Write the solvers' replies, unchanged, to `tmp/eval-answers.json` as `{"<id>": "<reply>", ...}`.
4. `python3 scripts/lh.py judge-input evals tmp/eval-answers.json > tmp/eval-judge-input.json`
5. Start **one** `judge` subagent with the prompt `Grade the items in tmp/eval-judge-input.json.` Save its JSON reply to `tmp/eval-judge.json` (if it is wrapped in a code fence, remove the fence).
6. `python3 scripts/lh.py score evals tmp/eval-answers.json tmp/eval-judge.json`. The `mean` is the score.
