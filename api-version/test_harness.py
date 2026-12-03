"""Offline tests: a fake client stands in for the API, so these cost nothing."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from anthropic.lib.tools import ToolError
from anthropic.types.beta import BetaMemoryTool20250818CreateCommand, BetaMemoryTool20250818ViewCommand

import harness as h


def msg(text: str, stop: str = "end_turn"):
    return NS(content=[NS(type="text", text=text)], stop_reason=stop)


class FakeClient:
    """Answers depend on whether a lesson is in memory, like a model that learned."""

    def __init__(self, reflection: h.Reflection, lesson_helps: bool = True):
        self.reflection = reflection
        self.lesson_helps = lesson_helps
        self.calls: list[str] = []
        self.beta = NS(messages=NS(tool_runner=self._runner, parse=self._parse))

    def _runner(self, *, tools, system, **kw):
        self.calls.append("run")
        memory = tools[0]
        root = Path(memory.memory_root)
        knows = (root / "lessons.md").exists() and "Why:" in (root / "lessons.md").read_text()
        good = "fix(x): do the thing\n\nWhy: it was broken."
        bad = "Fixed the thing."
        answer = good if (knows == self.lesson_helps) else bad
        return iter([msg(answer)])

    def _parse(self, *, output_format, messages, **kw):
        self.calls.append(output_format.__name__)
        if output_format is h.Reflection:
            return NS(parsed_output=self.reflection, stop_reason="end_turn")
        answer = messages[0]["content"].split("<answer>\n")[1].split("\n</answer>")[0]
        ok = answer.startswith("fix(")
        return NS(
            parsed_output=h.JudgeVerdict(passed=ok, score=1.0 if ok else 0.0, feedback="" if ok else "Add a Why: line."),
            stop_reason="end_turn",
        )


ITEM = {"id": "t1", "task": "Write the commit message for this change:\n\nfixed x", "rubric": "house style"}
LESSON = h.Reflection(lessons=["Commit messages end with a 'Why:' line."], skills=[], delete_skills=[])


@pytest.fixture
def cfg(tmp_path: Path) -> h.Config:
    evals = tmp_path / "evals.jsonl"
    evals.write_text(json.dumps(ITEM) + "\n")
    c = h.Config(state_dir=tmp_path / "state", evals_path=evals, workers=1)
    h.ensure_state(c)
    return c


def test_helpful_lesson_is_kept(cfg):
    entry = h.learn(FakeClient(LESSON), cfg, ITEM)
    assert entry["decision"] == "kept"
    assert (entry["baseline"], entry["candidate"]) == (0.0, 1.0)
    assert h.read_lessons(cfg.current) == LESSON.lessons
    assert not cfg.candidate.exists()
    assert json.loads((cfg.current / "score.json").read_text())["score"] == 1.0


def test_harmful_lesson_is_reverted(cfg):
    entry = h.learn(FakeClient(LESSON, lesson_helps=False), cfg, ITEM)
    assert entry["decision"] == "reverted"
    assert h.read_lessons(cfg.current) == []
    assert not cfg.candidate.exists()


def test_no_change_skips_eval(cfg):
    client = FakeClient(h.Reflection(lessons=[], skills=[], delete_skills=[]))
    entry = h.learn(client, cfg, ITEM)
    assert entry["decision"] == "no-change"
    # baseline eval (1 run) + the task (1 run); no candidate eval
    assert client.calls.count("run") == 2


def test_baseline_is_cached(cfg):
    client = FakeClient(h.Reflection(lessons=[], skills=[], delete_skills=[]))
    h.baseline_score(client, cfg)
    h.baseline_score(client, cfg)
    assert client.calls.count("run") == 1


def test_skills_round_trip_and_tool(cfg):
    skills_dir = cfg.current / "skills"
    h.write_skill(skills_dir, h.Skill("commit-style", "Use for commit messages.\nSecond line", "1. Do A\n2. Do B"))
    loaded = h.load_skills(skills_dir)
    assert loaded["commit-style"].description == "Use for commit messages. Second line"
    assert loaded["commit-style"].body == "1. Do A\n2. Do B"
    tool = h.make_skill_tool(skills_dir)
    assert "Do A" in str(tool.call({"name": "commit-style"}))
    assert "commit-style: Use for commit messages." in h.build_system(loaded, writable=True)


@pytest.mark.parametrize("bad", ["../escape", "Upper", "", "a/b"])
def test_bad_skill_names_rejected(cfg, bad):
    with pytest.raises(ValueError):
        h.write_skill(cfg.current / "skills", h.Skill(bad, "d", "b"))


def test_reflection_with_bad_skill_name_is_skipped(cfg):
    refl = h.Reflection(lessons=[], skills=[h.SkillDraft(name="../x", description="d", body="b")], delete_skills=["../.."])
    changes = h.apply_reflection(cfg.current, refl)
    assert any("skipped" in c for c in changes)
    assert (cfg.current / "skills").exists()


def test_read_only_memory(cfg):
    ro = h.ReadOnlyMemoryTool(base_path=str(cfg.current / "memory"))
    with pytest.raises(ToolError):
        ro.create(BetaMemoryTool20250818CreateCommand(command="create", path="/memories/x.md", file_text="hi"))
    assert not (cfg.current / "memory" / "memories" / "x.md").exists()
    assert "memories" in str(ro.view(BetaMemoryTool20250818ViewCommand(command="view", path="/memories")))


def test_lessons_capped(cfg):
    h.write_lessons(cfg.current, [f"lesson {i}" for i in range(40)])
    assert len(h.read_lessons(cfg.current)) == h.MAX_LESSONS


def test_refusal_scores_zero(cfg):
    g = h.grade(FakeClient(LESSON), cfg, ITEM, h.RunResult("", "refusal"))
    assert g is not None and g.score == 0.0
