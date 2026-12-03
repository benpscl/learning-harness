#!/usr/bin/env python3
"""Bookkeeping for the learning loop. No network access, no API calls, no secrets.

  lh.py tasks <train|evals>               tasks without rubrics (safe to show a solver)
  lh.py next                              the next training task
  lh.py advance                           move to the next training task
  lh.py judge-input <set> <answers.json>  tasks + answers + rubrics, for the judge
  lh.py score <set> <answers.json> <judge.json>
                                          final per-item scores (deterministic checks + judge) and the mean
  lh.py baseline                          cached eval score of the kept state, or "unknown"
  lh.py set-baseline <score>
  lh.py decide <baseline> <candidate>     prints KEEP or REVERT
  lh.py log '<json>'                      append a line to state/history.jsonl
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = {"train": ROOT / "data" / "train.jsonl", "evals": ROOT / "data" / "evals.jsonl"}
PROGRESS = ROOT / "state" / "progress.json"
HISTORY = ROOT / "state" / "history.jsonl"
MIN_GAIN = 0.0  # raise (e.g. 0.02) if the eval is noisy


def load(which: str) -> list[dict]:
    items = []
    for i, line in enumerate(DATA[which].read_text().splitlines()):
        if line.strip():
            item = json.loads(line)
            item.setdefault("id", f"{which}-{i + 1}")
            items.append(item)
    return items


def progress() -> dict:
    return json.loads(PROGRESS.read_text()) if PROGRESS.exists() else {}


def save_progress(p: dict) -> None:
    PROGRESS.parent.mkdir(parents=True, exist_ok=True)
    PROGRESS.write_text(json.dumps(p, indent=2) + "\n")


def evals_key() -> str:
    return hashlib.sha256(DATA["evals"].read_bytes()).hexdigest()[:16]


def deterministic(item: dict, answer: str) -> tuple[float, list[str]]:
    score, notes = 1.0, []
    if "expected" in item and item["expected"].lower() not in answer.lower():
        score, notes = 0.0, notes + [f"Answer should contain {item['expected']!r}."]
    if "regex" in item and not re.search(item["regex"], answer.strip(), re.MULTILINE):
        score, notes = 0.0, notes + ["Answer does not match the required format."]
    return score, notes


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 1
    cmd, args = argv[0], argv[1:]

    if cmd == "tasks":
        print(json.dumps([{"id": i["id"], "task": i["task"]} for i in load(args[0])], indent=2))
    elif cmd == "next":
        items = load("train")
        idx = progress().get("next_train", 0) % len(items)
        print(json.dumps({"id": items[idx]["id"], "task": items[idx]["task"]}, indent=2))
    elif cmd == "advance":
        p = progress()
        p["next_train"] = (p.get("next_train", 0) + 1) % len(load("train"))
        save_progress(p)
    elif cmd == "judge-input":
        answers = json.loads(Path(args[1]).read_text())
        out = [
            {"id": i["id"], "task": i["task"], "rubric": i.get("rubric", ""), "answer": answers.get(i["id"], "")}
            for i in load(args[0])
            if i["id"] in answers
        ]
        print(json.dumps(out, indent=2))
    elif cmd == "score":
        answers = json.loads(Path(args[1]).read_text())
        verdicts = json.loads(Path(args[2]).read_text())
        rows = {}
        for item in load(args[0]):
            if item["id"] not in answers:
                continue
            det, notes = deterministic(item, answers[item["id"]])
            scores = [det]
            if item.get("rubric"):
                v = verdicts.get(item["id"], {"score": 0.0, "feedback": "No verdict from the judge."})
                scores.append(max(0.0, min(1.0, float(v["score"]))))
                notes.append(v.get("feedback", ""))
            rows[item["id"]] = {"score": min(scores), "feedback": " ".join(n for n in notes if n)}
        mean = sum(r["score"] for r in rows.values()) / len(rows) if rows else 0.0
        print(json.dumps({"mean": round(mean, 4), "items": rows}, indent=2))
    elif cmd == "baseline":
        p = progress()
        print(p["baseline"] if p.get("baseline_key") == evals_key() and "baseline" in p else "unknown")
    elif cmd == "set-baseline":
        p = progress()
        p.update(baseline=float(args[0]), baseline_key=evals_key())
        save_progress(p)
    elif cmd == "decide":
        print("KEEP" if float(args[1]) >= float(args[0]) + MIN_GAIN else "REVERT")
    elif cmd == "log":
        HISTORY.parent.mkdir(parents=True, exist_ok=True)
        entry = {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **json.loads(args[0])}
        with HISTORY.open("a") as fh:
            fh.write(json.dumps(entry) + "\n")
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
