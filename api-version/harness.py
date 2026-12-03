"""A learning harness for Claude.

Three layers, each change gated by an eval:

1. Memory  - the memory tool (`memory_20250818`), stored on disk under
             <state>/current/memory/memories. Facts and lessons.
2. Skills  - <state>/current/skills/<name>/SKILL.md. Reusable procedures,
             listed by name in the system prompt and loaded on demand.
3. Reflection with an eval gate:
             task -> do it -> grade it -> write lessons/skills into a
             *candidate* copy of the state -> run the eval set on the
             candidate -> keep it only if the score holds or improves,
             otherwise throw it away.

The eval runs with memory read-only, so scoring never changes the state.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import anthropic
from anthropic import beta_tool
from anthropic.lib.tools import ToolError
from anthropic.tools.memory import BetaLocalFilesystemMemoryTool
from pydantic import BaseModel

MODEL = "claude-opus-5-5"
# Server-side refusal fallback: if a safety classifier declines, the API
# re-runs the request on a fallback model inside the same call.
FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_LESSONS = 25
SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------


@dataclass
class Config:
    state_dir: Path = Path("state")
    evals_path: Optional[Path] = Path("evals.jsonl")
    model: str = MODEL
    judge_model: str = MODEL
    effort: str = "high"  # Opus 5.5 defaults to medium; set it explicitly.
    judge_effort: str = "low"
    max_iterations: int = 20
    gate: bool = True
    min_gain: float = 0.0  # candidate must score >= baseline + min_gain
    workers: int = 4
    fallbacks: bool = True

    @property
    def current(self) -> Path:
        return self.state_dir / "current"

    @property
    def candidate(self) -> Path:
        return self.state_dir / "candidate"

    @property
    def history(self) -> Path:
        return self.state_dir / "history.jsonl"

    def request_extras(self) -> dict[str, Any]:
        if not self.fallbacks:
            return {}
        return {"betas": [FALLBACK_BETA], "fallbacks": "default"}


def ensure_state(cfg: Config) -> None:
    (cfg.current / "memory" / "memories").mkdir(parents=True, exist_ok=True)
    (cfg.current / "skills").mkdir(parents=True, exist_ok=True)


# --------------------------------------------------------------------------
# Layer 1: memory
# --------------------------------------------------------------------------


class ReadOnlyMemoryTool(BetaLocalFilesystemMemoryTool):
    """Memory tool that can view but not change anything (used by evals)."""

    def _deny(self, *_args: Any) -> str:
        raise ToolError("Memory is read-only in this session. Do not try to write to it.")

    create = _deny  # type: ignore[assignment]
    str_replace = _deny  # type: ignore[assignment]
    insert = _deny  # type: ignore[assignment]
    delete = _deny  # type: ignore[assignment]
    rename = _deny  # type: ignore[assignment]
    clear_all_memory = _deny  # type: ignore[assignment]


def lessons_path(state: Path) -> Path:
    return state / "memory" / "memories" / "lessons.md"


def read_lessons(state: Path) -> list[str]:
    path = lessons_path(state)
    if not path.exists():
        return []
    return [line[2:].strip() for line in path.read_text().splitlines() if line.startswith("- ")]


def write_lessons(state: Path, lessons: list[str]) -> None:
    path = lessons_path(state)
    path.parent.mkdir(parents=True, exist_ok=True)
    cleaned = [" ".join(l.split()) for l in lessons if l.strip()][:MAX_LESSONS]
    body = "# Lessons learned\n\nApply these to every task.\n\n" + "".join(f"- {l}\n" for l in cleaned)
    path.write_text(body)


# --------------------------------------------------------------------------
# Layer 2: skills
# --------------------------------------------------------------------------


@dataclass
class Skill:
    name: str
    description: str
    body: str


def _one_line(text: str) -> str:
    return " ".join(text.split())


def write_skill(skills_dir: Path, skill: Skill) -> None:
    if not SKILL_NAME_RE.match(skill.name):
        raise ValueError(f"invalid skill name: {skill.name!r}")
    d = skills_dir / skill.name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {skill.name}\ndescription: {_one_line(skill.description)}\n---\n\n{skill.body.strip()}\n"
    )


def load_skills(skills_dir: Path) -> dict[str, Skill]:
    skills: dict[str, Skill] = {}
    if not skills_dir.exists():
        return skills
    for f in sorted(skills_dir.glob("*/SKILL.md")):
        text = f.read_text()
        meta: dict[str, str] = {}
        body = text
        if text.startswith("---\n"):
            head, _, body = text[4:].partition("\n---\n")
            for line in head.splitlines():
                key, sep, value = line.partition(":")
                if sep:
                    meta[key.strip()] = value.strip()
        name = meta.get("name", f.parent.name)
        skills[name] = Skill(name=name, description=meta.get("description", ""), body=body.strip())
    return skills


def make_skill_tool(skills_dir: Path):
    @beta_tool
    def load_skill(name: str) -> str:
        """Load the full instructions of a skill listed in the system prompt.

        Args:
            name: The skill's name, exactly as listed.
        """
        skill = load_skills(skills_dir).get(name)
        if skill is None:
            raise ToolError(f"No skill named {name!r}.")
        return skill.body

    return load_skill


# --------------------------------------------------------------------------
# Running a task
# --------------------------------------------------------------------------


@dataclass
class RunResult:
    answer: str
    stop_reason: Optional[str]
    tool_calls: list[str] = field(default_factory=list)


def build_system(skills: dict[str, Skill], writable: bool) -> str:
    lines = [
        "You are an assistant that improves across sessions.",
        "Before you start, view the /memories directory with the memory tool and follow the lessons there.",
    ]
    if not writable:
        lines.append("Memory is read-only in this session: read it, but do not write to it.")
    if skills:
        lines.append("\nSkills you can load with the load_skill tool when one fits the task:")
        lines += [f"- {s.name}: {s.description}" for s in skills.values()]
    lines.append("\nWhen you are done, reply with only the deliverable the task asks for.")
    return "\n".join(lines)


def _text(message: Any) -> str:
    return "".join(b.text for b in message.content if getattr(b, "type", None) == "text").strip()


def run_task(client: anthropic.Anthropic, cfg: Config, state: Path, task: str, writable: bool) -> RunResult:
    mem_cls = BetaLocalFilesystemMemoryTool if writable else ReadOnlyMemoryTool
    memory = mem_cls(base_path=str(state / "memory"))
    skills = load_skills(state / "skills")
    runner = client.beta.messages.tool_runner(
        model=cfg.model,
        max_tokens=16000,
        system=build_system(skills, writable),
        tools=[memory, make_skill_tool(state / "skills")],
        messages=[{"role": "user", "content": task}],
        thinking={"type": "adaptive"},
        output_config={"effort": cfg.effort},
        cache_control={"type": "ephemeral"},
        max_iterations=cfg.max_iterations,
        **cfg.request_extras(),
    )
    calls: list[str] = []
    final = None
    for message in runner:
        final = message
        for b in message.content:
            if getattr(b, "type", None) == "tool_use":
                calls.append(f"{b.name}({json.dumps(b.input)[:200]})")
    if final is None:
        return RunResult("", None, calls)
    if final.stop_reason == "refusal":
        return RunResult("", "refusal", calls)
    return RunResult(_text(final), final.stop_reason, calls)


# --------------------------------------------------------------------------
# Grading
# --------------------------------------------------------------------------


class Grade(BaseModel):
    passed: bool
    score: float
    feedback: str


class JudgeVerdict(BaseModel):
    passed: bool
    score: float
    feedback: str


def grade(client: anthropic.Anthropic, cfg: Config, item: dict, result: RunResult) -> Optional[Grade]:
    """Grade one answer. Deterministic checks first, then an LLM judge for `rubric`."""
    if not any(k in item for k in ("expected", "regex", "rubric")):
        return None
    answer = result.answer
    if result.stop_reason == "refusal":
        return Grade(passed=False, score=0.0, feedback="The request was refused.")
    scores: list[float] = []
    notes: list[str] = []
    if "expected" in item:
        ok = item["expected"].lower() in answer.lower()
        scores.append(1.0 if ok else 0.0)
        if not ok:
            notes.append(f"Answer should contain {item['expected']!r}.")
    if "regex" in item:
        ok = re.search(item["regex"], answer, re.MULTILINE) is not None
        scores.append(1.0 if ok else 0.0)
        if not ok:
            notes.append("Answer does not match the required format.")
    if "rubric" in item:
        v = judge(client, cfg, item["task"], answer, item["rubric"])
        scores.append(v.score)
        notes.append(v.feedback)
    score = min(scores)
    return Grade(passed=score >= 0.999, score=score, feedback=" ".join(n for n in notes if n))


def judge(client: anthropic.Anthropic, cfg: Config, task: str, answer: str, rubric: str) -> JudgeVerdict:
    prompt = (
        "Grade the answer strictly against the rubric.\n\n"
        f"<task>\n{task}\n</task>\n\n<answer>\n{answer}\n</answer>\n\n<rubric>\n{rubric}\n</rubric>\n\n"
        "score is the fraction of rubric criteria met, from 0 to 1. passed is true only if every criterion is met. "
        "feedback names each unmet criterion and states what the rule requires, so the writer can learn the rule."
    )
    resp = client.beta.messages.parse(
        model=cfg.judge_model,
        max_tokens=4000,
        messages=[{"role": "user", "content": prompt}],
        output_format=JudgeVerdict,
        output_config={"effort": cfg.judge_effort},
        **cfg.request_extras(),
    )
    v = resp.parsed_output
    if resp.stop_reason == "refusal" or v is None:
        return JudgeVerdict(passed=False, score=0.0, feedback="Judge could not grade this answer.")
    v.score = max(0.0, min(1.0, v.score))
    return v


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------


def load_jsonl(path: Path) -> list[dict]:
    items = []
    for i, line in enumerate(path.read_text().splitlines()):
        if line.strip():
            item = json.loads(line)
            item.setdefault("id", f"item-{i + 1}")
            items.append(item)
    return items


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def evaluate(client: anthropic.Anthropic, cfg: Config, state: Path, verbose: bool = False) -> float:
    """Mean score of the eval set on `state`, with memory read-only."""
    assert cfg.evals_path is not None
    items = load_jsonl(cfg.evals_path)

    def one(item: dict) -> tuple[dict, RunResult, Grade]:
        r = run_task(client, cfg, state, item["task"], writable=False)
        g = grade(client, cfg, item, r) or Grade(passed=False, score=0.0, feedback="Eval item has no grader.")
        return item, r, g

    with ThreadPoolExecutor(max_workers=cfg.workers) as pool:
        results = list(pool.map(one, items))
    if verbose:
        for item, r, g in results:
            mark = "PASS" if g.passed else "FAIL"
            print(f"  [{mark} {g.score:.2f}] {item['id']}: {g.feedback[:160]}")
    return sum(g.score for _, _, g in results) / len(results) if results else 0.0


def baseline_score(client: anthropic.Anthropic, cfg: Config) -> float:
    """Score of the current state, cached until the eval file or models change."""
    assert cfg.evals_path is not None
    key = {"evals": _file_hash(cfg.evals_path), "model": cfg.model, "judge": cfg.judge_model, "effort": cfg.effort}
    path = cfg.current / "score.json"
    if path.exists():
        saved = json.loads(path.read_text())
        if saved.get("key") == key:
            return saved["score"]
    print("Scoring the current state on the eval set...")
    score = evaluate(client, cfg, cfg.current)
    path.write_text(json.dumps({"key": key, "score": score}))
    return score


# --------------------------------------------------------------------------
# Layer 3: reflection
# --------------------------------------------------------------------------


class SkillDraft(BaseModel):
    name: str
    description: str
    body: str


class Reflection(BaseModel):
    lessons: list[str]
    skills: list[SkillDraft]
    delete_skills: list[str]


def reflect(
    client: anthropic.Anthropic, cfg: Config, state: Path, task: str, result: RunResult, g: Optional[Grade]
) -> Optional[Reflection]:
    skills = load_skills(state / "skills")
    lessons = read_lessons(state)
    grade_text = (
        f"score {g.score:.2f}, {'passed' if g.passed else 'failed'}. Feedback: {g.feedback}" if g else "not graded"
    )
    prompt = f"""You are improving an assistant's long-term memory and skills after it finished a task.

<task>
{task}
</task>

<tool_calls>
{chr(10).join(result.tool_calls) or "(none)"}
</tool_calls>

<answer>
{result.answer or "(empty)"}
</answer>

<grade>
{grade_text}
</grade>

<current_lessons>
{chr(10).join(f"- {l}" for l in lessons) or "(none)"}
</current_lessons>

<current_skills>
{chr(10).join(f"- {s.name}: {s.description}" for s in skills.values()) or "(none)"}
</current_skills>

Return:
- lessons: the complete revised list of lessons (at most {MAX_LESSONS}). Keep lessons that still hold, merge
  duplicates, fix ones the feedback contradicts, and add what this task taught. Each lesson is one general,
  actionable sentence that will help on future tasks of this kind. No answers to this specific task, no secrets
  or personal data. If nothing was learned, return the current list unchanged.
- skills: new or updated skills, only for a reusable multi-step procedure that lessons cannot hold. name is
  lowercase-with-hyphens (reuse an existing name to replace that skill), description says when to use it in one
  sentence, body is the full instructions in markdown. Usually empty.
- delete_skills: names of skills that turned out to be wrong. Usually empty."""
    resp = client.beta.messages.parse(
        model=cfg.model,
        max_tokens=16000,
        messages=[{"role": "user", "content": prompt}],
        output_format=Reflection,
        output_config={"effort": cfg.effort},
        **cfg.request_extras(),
    )
    if resp.stop_reason == "refusal":
        return None
    return resp.parsed_output


def apply_reflection(state: Path, refl: Reflection) -> list[str]:
    """Write a reflection into `state`; return a description of what changed."""
    changes: list[str] = []
    before = read_lessons(state)
    proposed = [" ".join(l.split()) for l in refl.lessons if l.strip()][:MAX_LESSONS]
    if proposed != before:
        write_lessons(state, proposed)
        after = read_lessons(state)
        added = [l for l in after if l not in before]
        removed = [l for l in before if l not in after]
        changes.append(f"lessons: +{len(added)} -{len(removed)}")
    skills_dir = state / "skills"
    for name in refl.delete_skills:
        if SKILL_NAME_RE.match(name) and (skills_dir / name).exists():
            shutil.rmtree(skills_dir / name)
            changes.append(f"deleted skill {name}")
    for draft in refl.skills:
        try:
            write_skill(skills_dir, Skill(draft.name, draft.description, draft.body))
            changes.append(f"wrote skill {draft.name}")
        except ValueError as e:
            changes.append(f"skipped skill ({e})")
    return changes


# --------------------------------------------------------------------------
# The learning step
# --------------------------------------------------------------------------


def tree_digest(root: Path) -> str:
    h = hashlib.sha256()
    for f in sorted(p for p in root.rglob("*") if p.is_file() and p.name != "score.json"):
        h.update(str(f.relative_to(root)).encode())
        h.update(f.read_bytes())
    return h.hexdigest()


def log(cfg: Config, entry: dict) -> None:
    with cfg.history.open("a") as fh:
        fh.write(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), **entry}) + "\n")


def promote(cfg: Config, score: Optional[float]) -> None:
    old = cfg.state_dir / "previous"
    shutil.rmtree(old, ignore_errors=True)
    cfg.current.rename(old)
    cfg.candidate.rename(cfg.current)
    shutil.rmtree(old)
    score_file = cfg.current / "score.json"
    if score is None:
        score_file.unlink(missing_ok=True)
    elif score_file.exists():  # the candidate inherited the old score; replace it
        saved = json.loads(score_file.read_text())
        saved["score"] = score
        score_file.write_text(json.dumps(saved))


def learn(client: anthropic.Anthropic, cfg: Config, item: dict) -> dict:
    """Run one task and keep what it taught only if the eval score holds."""
    ensure_state(cfg)
    gated = cfg.gate and cfg.evals_path is not None
    base = baseline_score(client, cfg) if gated else None

    shutil.rmtree(cfg.candidate, ignore_errors=True)
    shutil.copytree(cfg.current, cfg.candidate)
    try:
        result = run_task(client, cfg, cfg.candidate, item["task"], writable=True)
        g = grade(client, cfg, item, result)
        print(f"\n--- answer ---\n{result.answer}\n--------------")
        if g:
            print(f"grade: {g.score:.2f} ({'pass' if g.passed else 'fail'}) {g.feedback}")
        refl = reflect(client, cfg, cfg.candidate, item["task"], result, g)
        changes = apply_reflection(cfg.candidate, refl) if refl else []

        entry: dict[str, Any] = {"task_id": item.get("id"), "task_score": g.score if g else None}
        if tree_digest(cfg.candidate) == tree_digest(cfg.current):
            print("Nothing new learned.")
            entry["decision"] = "no-change"
            log(cfg, entry)
            return entry
        print("Proposed: " + ("; ".join(changes) or "memory edits made during the task"))

        if not gated:
            promote(cfg, None)
            print("Kept (eval gate is off).")
            entry.update(decision="kept-ungated", changes=changes)
        else:
            assert base is not None
            print("Scoring the candidate on the eval set...")
            cand = evaluate(client, cfg, cfg.candidate)
            keep = cand >= base + cfg.min_gain
            print(f"eval: baseline {base:.3f} -> candidate {cand:.3f}: {'KEPT' if keep else 'REVERTED'}")
            if keep:
                promote(cfg, cand)
            entry.update(decision="kept" if keep else "reverted", baseline=base, candidate=cand, changes=changes)
        log(cfg, entry)
        return entry
    finally:
        shutil.rmtree(cfg.candidate, ignore_errors=True)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def cmd_status(cfg: Config) -> None:
    ensure_state(cfg)
    lessons = read_lessons(cfg.current)
    skills = load_skills(cfg.current / "skills")
    print(f"State: {cfg.current}")
    print(f"\nLessons ({len(lessons)}):")
    for l in lessons:
        print(f"  - {l}")
    print(f"\nSkills ({len(skills)}):")
    for s in skills.values():
        print(f"  - {s.name}: {s.description}")
    other = [p for p in (cfg.current / "memory" / "memories").rglob("*") if p.is_file() and p.name != "lessons.md"]
    if other:
        print("\nOther memory files:")
        for p in other:
            print(f"  - {p.relative_to(cfg.current / 'memory')}")
    score = cfg.current / "score.json"
    if score.exists():
        print(f"\nLast eval score: {json.loads(score.read_text())['score']:.3f}")
    if cfg.history.exists():
        print("\nRecent learning steps:")
        for line in cfg.history.read_text().splitlines()[-10:]:
            e = json.loads(line)
            extra = f" {e['baseline']:.3f}->{e['candidate']:.3f}" if "candidate" in e else ""
            print(f"  {e['time']} {e.get('task_id')}: {e['decision']}{extra}")


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Learning harness for Claude: memory + skills + eval-gated reflection.")
    p.add_argument("--state-dir", type=Path, default=Path("state"))
    p.add_argument("--evals", type=Path, default=Path("evals.jsonl"), help="eval set used as the gate")
    p.add_argument("--model", default=MODEL)
    p.add_argument("--judge-model", default=MODEL)
    p.add_argument("--effort", default="high", choices=["low", "medium", "high", "xhigh", "max"])
    p.add_argument("--no-gate", action="store_true", help="keep every change without running the eval (not advised)")
    p.add_argument("--min-gain", type=float, default=0.0, help="required score gain to keep a change")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--no-fallbacks", action="store_true", help="don't send the server-side refusal fallback")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="do one task and learn from it")
    r.add_argument("task")
    r.add_argument("--rubric", help="grading rubric for this task")
    r.add_argument("--expected", help="text the answer must contain")
    t = sub.add_parser("train", help="learn from every task in a JSONL file")
    t.add_argument("tasks", type=Path)
    t.add_argument("--epochs", type=int, default=1)
    sub.add_parser("eval", help="score the current state on the eval set")
    sub.add_parser("status", help="show lessons, skills, score and history")
    rs = sub.add_parser("reset", help="delete all learned state")
    rs.add_argument("--yes", action="store_true")
    a = p.parse_args(argv)

    cfg = Config(
        state_dir=a.state_dir,
        evals_path=a.evals if a.evals.exists() else None,
        model=a.model,
        judge_model=a.judge_model,
        effort=a.effort,
        gate=not a.no_gate,
        min_gain=a.min_gain,
        workers=a.workers,
        fallbacks=not a.no_fallbacks,
    )

    if a.cmd == "status":
        cmd_status(cfg)
        return 0
    if a.cmd == "reset":
        if not a.yes:
            print(f"This deletes everything under {cfg.state_dir}. Re-run with --yes.")
            return 1
        shutil.rmtree(cfg.state_dir, ignore_errors=True)
        print("State deleted.")
        return 0
    if cfg.gate and cfg.evals_path is None and a.cmd != "eval":
        print(f"No eval set at {a.evals}. Create one, or pass --no-gate to keep changes unchecked.", file=sys.stderr)
        return 1

    client = anthropic.Anthropic()
    ensure_state(cfg)
    if a.cmd == "eval":
        if cfg.evals_path is None:
            print(f"No eval set at {a.evals}.", file=sys.stderr)
            return 1
        score = evaluate(client, cfg, cfg.current, verbose=True)
        print(f"score: {score:.3f}")
        return 0
    if a.cmd == "run":
        item = {"id": "adhoc", "task": a.task}
        if a.rubric:
            item["rubric"] = a.rubric
        if a.expected:
            item["expected"] = a.expected
        learn(client, cfg, item)
        return 0
    if a.cmd == "train":
        items = load_jsonl(a.tasks)
        for epoch in range(a.epochs):
            for item in items:
                print(f"\n=== epoch {epoch + 1}, task {item['id']} ===")
                learn(client, cfg, item)
        cmd_status(cfg)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
