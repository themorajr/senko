"""STEP 7B: the LLM side of a blackboard mission, Planner and Main.

Both are short, stateless LLM calls. Every call starts a fresh session: the prompt
is rebuilt from the Blackboard each time, so nothing carries over between calls
except what the board holds. That keeps each call small (no growing chat
history) and lets a restarted server pick up where it left off.

* **Planner** wakes when the mission starts, when workers hand off and when a
  decision is answered. It reads the board (tasks, handoffs, facts, findings,
  Main's guidance) and answers with JSON: tasks to add (with prerequisites),
  pending tasks to cancel, an optional escalation to Main, and whether the
  mission is done.
* **Main** speaks only at checkpoints: a fork the Planner escalates, a Critical
  finding, the turn budget running out (it asks the operator to extend, through
  the Thunderline popup), and the final report.

The prompt builders and parsers are plain functions; ``Brain`` only adds the LLM
call. ``Completion`` is injectable so tests run without a model.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from senko.api.llm import engine_env


if TYPE_CHECKING:
    from collections.abc import Callable


logger = logging.getLogger(__name__)

PLANNER_ENV = "SENKO_PLANNER"  # "rules" = no LLM (7A rules), anything else = LLM
BRAIN_MAX_TOKENS = 8000  # reasoning models share this with their answer
BRAIN_TIMEOUT = 240
MAX_NEW_TASKS = 6  # per planner wake
MAX_PENDING = 8  # pending tasks the planner should keep queued at most


def use_llm() -> bool:
    return (os.environ.get(PLANNER_ENV) or "llm").strip().lower() != "rules"


def _in_container() -> bool:
    return os.environ.get("SENKO_LAUNCHER", "").lower() == "docker" or Path("/.dockerenv").exists()


def llm_completion(
    profile: dict[str, Any], model: str
) -> Callable[[list[dict[str, str]]], tuple[str, float]]:
    """A completion function on the run's LLM profile and model (same route as workers)."""
    env = engine_env(profile, model)

    def call(messages: list[dict[str, str]]) -> tuple[str, float]:
        import litellm  # noqa: PLC0415  # heavy import, only when a brain call runs

        kwargs: dict[str, Any] = {
            "model": env["STRIX_LLM"],
            "messages": messages,
            "timeout": BRAIN_TIMEOUT,
            "max_tokens": max(int(env.get("STRIX_LLM_MAX_TOKENS") or 0), BRAIN_MAX_TOKENS),
        }
        base = env.get("LLM_API_BASE")
        if base:
            if _in_container():
                from senko.api.docker_launcher import reach_host  # noqa: PLC0415

                base = reach_host(base)
            kwargs["api_base"] = base
        if env.get("LLM_API_KEY"):
            kwargs["api_key"] = env["LLM_API_KEY"]
        if env.get("LLM_EXTRA_BODY"):
            kwargs["extra_body"] = json.loads(env["LLM_EXTRA_BODY"])
        response = litellm.completion(**kwargs)
        text = str(response.choices[0].message.content or "")
        return text, _cost_of(litellm, response)

    return call


def _cost_of(litellm: Any, response: Any) -> float:
    usage = getattr(response, "usage", None)
    cost = getattr(usage, "cost", None) if usage is not None else None
    if isinstance(cost, int | float) and cost > 0:
        return float(cost)
    hidden = getattr(response, "_hidden_params", None) or {}
    cost = hidden.get("response_cost") if isinstance(hidden, dict) else None
    if isinstance(cost, int | float) and cost > 0:
        return float(cost)
    try:
        return float(litellm.completion_cost(completion_response=response) or 0)
    except Exception:  # noqa: BLE001  # unknown model price: count it as 0
        return 0.0


def parse_json(text: str) -> dict[str, Any] | None:
    """The first JSON object in a model's answer (fenced or bare)."""
    cleaned = re.sub(r"<think>.*?</think>", "", text or "", flags=re.DOTALL)
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, flags=re.DOTALL)
    candidates = [fence.group(1)] if fence else []
    candidates.append(cleaned)
    decoder = json.JSONDecoder()
    for chunk in candidates:
        for match in re.finditer(r"\{", chunk):
            try:
                value, _ = decoder.raw_decode(chunk[match.start() :])
            except ValueError:
                continue
            if isinstance(value, dict):
                return value
    return None


def _clip(text: Any, limit: int) -> str:
    value = str(text or "").strip()
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _strings(value: Any, limit: int = 20, size: int = 300) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return [_clip(v, size) for v in value if str(v or "").strip()][:limit]


# -- mission view (what every brain call reads) ------------------------------------


@dataclass
class MissionView:
    """A compact picture of the mission, rebuilt from the board for each call."""

    charter: str
    budget: str
    tasks: list[dict[str, Any]]
    handoffs: dict[str, dict[str, Any]]  # task id -> its handoff
    new_handoffs: list[dict[str, Any]]
    brief: str
    findings: list[dict[str, Any]]
    guidance: list[str] = field(default_factory=list)
    decisions: list[dict[str, Any]] = field(default_factory=list)
    wake: str = ""  # why the planner woke, when it is not a plain handoff
    memo: str = ""  # the planner's own notes from its last wake
    history: list[str] = field(default_factory=list)  # its last plan summaries, oldest first

    def task_lines(self) -> str:
        lines: list[str] = []
        for task in self.tasks:
            after = ",".join(task.get("prerequisites") or []) or "-"
            used = f"{task.get('turns_used') or 0}/{task.get('turn_budget') or 0}"
            line = (
                f"- {task['id']} [{task['status']}] role={task['role']} after={after} "
                f"turns={used} prio={task['priority']}: {task['title']}"
            )
            handoff = self.handoffs.get(task["id"])
            if handoff is not None:
                line += f"\n    handoff ({handoff['status']}): {_clip(handoff['summary'], 280)}"
            elif task.get("note"):
                line += f"\n    note: {_clip(task['note'], 200)}"
            lines.append(line)
        return "\n".join(lines) or "(no tasks yet)"

    def handoff_blocks(self) -> str:
        blocks: list[str] = []
        for handoff in self.new_handoffs:
            parts = [
                f"### Handoff of {handoff['task_id']} — {handoff['status']}",
                _clip(handoff["summary"], 2500),
            ]
            if handoff.get("tried"):
                parts += ["Tried:", *[f"- {_clip(t, 240)}" for t in handoff["tried"][:12]]]
            if handoff.get("next_steps"):
                parts += ["Suggested next:", *[f"- {_clip(n, 240)}" for n in handoff["next_steps"]]]
            if handoff.get("blocker"):
                parts.append(f"Blocker: {_clip(handoff['blocker'], 600)}")
            blocks.append("\n".join(parts))
        return "\n\n".join(blocks) or "(none)"

    def decision_lines(self) -> str:
        lines = []
        for d in self.decisions:
            by = d.get("answered_by") or "?"
            lines.append(f"- Q: {_clip(d['question'], 400)}\n  A ({by}): {d.get('answer')}")
        return "\n".join(lines) or "(none)"


# -- planner -------------------------------------------------------------------------

PLANNER_SYSTEM = """You are the Planner of an authorized penetration test.
You never test anything yourself. Workers do: each worker is a security agent that \
takes ONE task, works it for its turn budget, records facts and findings on the shared \
Blackboard, and stops with a handoff (done / partial / blocked, what it tried, what \
it suggests next).

Your job on each wake: read the Blackboard and decide the next tasks. You are ONE \
planner across the whole mission: every wake starts a fresh session, so read your memo \
and recent plans first and continue that strategy unless the board shows a reason to \
change it. Main is your lead: its directives are orders, and it reviews your plans.
Rules:
- The OPERATOR INSTRUCTIONS in the charter come first and override everything else. \
Honour every stop condition in them (e.g. "stop after one finding": once a finding is \
reported, set "finished" and "stop_workers" true and add no tasks) and every exclusion \
(e.g. "exclude XSS": never add a task for that class).
- Stay inside the scope and the rules of engagement in the charter. No brute force, \
no denial of service, no destructive actions, nothing outside the scope.
- Each task is one focused objective a worker can finish in its turn budget \
(e.g. "Test the login form at /login for SQL injection"), not a whole phase.
- Use "after" for prerequisites: a task starts only when every task it lists is done \
or partial. Use existing task ids or the "ref" of a task you add in this answer.
- Do not add a task that duplicates one already on the board (open or finished), \
unless you continue it.
- Review the pending tasks on every wake. Cancel any that duplicate or overlap another \
task, that finished work already covers, or that no longer serve the goal. Keep the queue \
short (at most {max_pending} pending tasks); fewer, sharper tasks beat many broad ones.
- A partial handoff whose work is worth finishing: add a task with "continue_from" \
set to that task id; the new worker gets the old handoff.
- A blocked handoff: work around it with a different task, or escalate if only a \
human or Main can unblock it.
- Spend turns where the findings are likely. Prefer verifying and deepening strong \
leads over broad new scanning once the surface is mapped.
- Escalate to Main only for a real fork: a scope question, an action with risk to the \
target, or a choice between costly directions. Not for routine planning.
- Set "finished" true when the goal is met or nothing worth testing is left. Also set \
"stop_workers" true when the running workers should stop now (a stop condition is met).
- At most {max_new} new tasks per answer. Write task text in English.
- Write "memo": your working notes for your next wake (strategy, what is covered, what \
is next and why, open questions), at most 1200 characters. It is all you will remember.

Answer with ONE JSON object and nothing else:
{{
  "summary": "two or three sentences: what you learned and what you decided",
  "new_tasks": [
    {{"ref": "t1", "title": "...", "objective": "what to do and what to record",
      "role": "recon|mapping|vuln|exploit|verify|general", "after": ["<task id or ref>"],
      "priority": 0-100, "turns": 10-120, "continue_from": "<task id or null>"}}
  ],
  "cancel": [{{"task_id": "...", "reason": "..."}}],
  "escalate": null or {{"question": "...", "options": ["...", "..."], "recommended": "..."}},
  "finished": false,
  "stop_workers": false,
  "memo": "..."
}}"""


def planner_messages(view: MissionView, *, first: bool) -> list[dict[str, str]]:
    wake = (
        "The mission starts now. Plan the first tasks (recon / mapping first)."
        if first
        else view.wake or "Workers handed off (below). Decide the next tasks."
    )
    user = "\n\n".join(
        [
            f"# Charter\n{view.charter}",
            f"# Budget\n{view.budget}",
            "# Directives from Main and the operator (you must follow them)\n"
            + ("\n".join(f"- {g}" for g in view.guidance) or "(none)"),
            "# Your memo from your last wake (continue from it)\n" + (view.memo or "(none yet)"),
            "# Your recent plans (oldest first)\n"
            + ("\n".join(f"- {h}" for h in view.history) or "(none yet)"),
            f"# Decisions answered since your last wake\n{view.decision_lines()}",
            f"# Tasks\n{view.task_lines()}",
            f"# New handoffs\n{view.handoff_blocks()}",
            f"# Blackboard facts and findings\n{view.brief or '(empty)'}",
            f"# This wake\n{wake}",
        ]
    )
    return [
        {
            "role": "system",
            "content": PLANNER_SYSTEM.format(max_new=MAX_NEW_TASKS, max_pending=MAX_PENDING),
        },
        {"role": "user", "content": user},
    ]


@dataclass
class PlanTask:
    ref: str
    title: str
    objective: str
    role: str
    after: list[str]
    priority: int
    turns: int | None
    continue_from: str | None


@dataclass
class Plan:
    summary: str
    tasks: list[PlanTask] = field(default_factory=list)
    cancel: list[tuple[str, str]] = field(default_factory=list)
    escalate: dict[str, Any] | None = None
    finished: bool = False
    stop_workers: bool = False
    memo: str = ""
    cost_usd: float = 0.0
    source: str = "llm"  # llm | rules | fallback
    error: str | None = None
    rules_tasks: list[Any] = field(default_factory=list)  # PlannedTask from the rules planner


def _int(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(number, high))


def parse_plan(data: dict[str, Any]) -> Plan:
    tasks: list[PlanTask] = []
    raw_tasks = data.get("new_tasks")
    for i, item in enumerate(raw_tasks if isinstance(raw_tasks, list) else []):
        if not isinstance(item, dict) or not str(item.get("title") or "").strip():
            continue
        cont = item.get("continue_from")
        tasks.append(
            PlanTask(
                ref=_clip(item.get("ref") or f"t{i + 1}", 40),
                title=_clip(item["title"], 160),
                objective=_clip(item.get("objective") or item["title"], 3000),
                role=str(item.get("role") or "").strip().lower(),
                after=_strings(item.get("after"), 8, 60),
                priority=_int(item.get("priority"), 50, 0, 100),
                turns=_int(item.get("turns"), 0, 10, 120) if item.get("turns") else None,
                continue_from=str(cont).strip() if cont else None,
            )
        )
    cancel: list[tuple[str, str]] = []
    raw_cancel = data.get("cancel")
    for item in raw_cancel if isinstance(raw_cancel, list) else []:
        if isinstance(item, dict) and item.get("task_id"):
            cancel.append((str(item["task_id"]), _clip(item.get("reason") or "", 300)))
        elif isinstance(item, str):
            cancel.append((item, ""))
    escalate = data.get("escalate")
    if isinstance(escalate, dict) and str(escalate.get("question") or "").strip():
        options = _strings(escalate.get("options"), 4, 200)
        if len(options) < 2:
            options = ["Go ahead", "Skip it"]
        recommended = str(escalate.get("recommended") or "").strip()
        escalate = {
            "question": _clip(escalate["question"], 1500),
            "options": options,
            "recommended": recommended if recommended in options else options[0],
        }
    else:
        escalate = None
    return Plan(
        summary=_clip(data.get("summary") or "", 1500),
        tasks=tasks[:MAX_NEW_TASKS],
        cancel=cancel,
        escalate=escalate,
        finished=bool(data.get("finished")),
        stop_workers=bool(data.get("stop_workers")) and bool(data.get("finished")),
        memo=_clip(data.get("memo") or "", 1500),
    )


# -- main --------------------------------------------------------------------------

MAIN_SYSTEM = """You are Main, the lead of an authorized penetration test. You set the \
rules and speak only at checkpoints; the Planner runs the day-to-day work through \
workers on a shared Blackboard. Keep to the charter: inside the scope only, no brute \
force, no denial of service, no destructive actions, prove issues with safe PoCs only.
Answer with ONE JSON object and nothing else."""


def main_fork_messages(view: MissionView, escalation: dict[str, Any]) -> list[dict[str, str]]:
    options = "\n".join(f"- {o}" for o in escalation["options"])
    user = "\n\n".join(
        [
            f"# Charter\n{view.charter}",
            f"# Budget\n{view.budget}",
            f"# Tasks\n{view.task_lines()}",
            f"# Findings so far\n{view.brief or '(none)'}",
            "# The Planner asks",
            f"{escalation['question']}\nOptions:\n{options}\n"
            f"Planner recommends: {escalation['recommended']}",
            "Decide. Ask the human operator only when the choice needs them "
            "(scope, risk to the target, a credential or approval only they have). "
            "Answer:\n"
            '{"answer": "<one of the options>", "ask_operator": false, '
            '"guidance": "one or two sentences for the Planner"}',
        ]
    )
    return [{"role": "system", "content": MAIN_SYSTEM}, {"role": "user", "content": user}]


MAIN_REVIEW = """# Your checkpoint
{reason}
You lead this mission. Review the Planner's latest plan and the operator's new \
instructions, then act. You can cancel pending tasks, stop running workers, give a \
directive (the Planner and every worker must follow it), ask the Planner to re-plan, or \
finish the mission. Operator instructions come first: carry them out and answer the \
operator in one or two sentences. If the plan is fine, approve it with no changes. Answer:
{{"reply": "to the operator, or empty when there is no new operator instruction",
 "directive": "an order for the Planner and workers, or empty",
 "cancel": ["<pending task id>"], "stop": ["<running task id>"],
 "replan": false, "finish": false, "note": "one line for the log"}}"""


def main_review_messages(
    view: MissionView, *, plan: dict[str, Any] | None, instructions: list[str]
) -> list[dict[str, str]]:
    parts = [
        f"# Charter\n{view.charter}",
        f"# Budget\n{view.budget}",
        "# Your standing directives\n" + ("\n".join(f"- {g}" for g in view.guidance) or "(none)"),
        f"# Tasks\n{view.task_lines()}",
        f"# Findings and facts\n{view.brief or '(none)'}",
    ]
    reasons = []
    if instructions:
        parts.append(
            "# New operator instructions (Thunderline)\n"
            + "\n".join(f"- {i}" for i in instructions)
        )
        reasons.append("The operator wrote to you.")
    if plan:
        parts.append(
            "# The Planner's latest plan\n"
            + json.dumps(plan, ensure_ascii=False, indent=1, default=str)
        )
        reasons.append("The Planner just planned.")
    parts.append(MAIN_REVIEW.format(reason=" ".join(reasons)))
    return [
        {"role": "system", "content": MAIN_SYSTEM},
        {"role": "user", "content": "\n\n".join(parts)},
    ]


def main_critical_messages(view: MissionView, finding: dict[str, Any]) -> list[dict[str, str]]:
    user = "\n\n".join(
        [
            f"# Charter\n{view.charter}",
            f"# Tasks\n{view.task_lines()}",
            "# Checkpoint: a Critical finding was reported",
            json.dumps(
                {k: finding.get(k) for k in ("title", "endpoint", "parameter", "summary")},
                ensure_ascii=False,
            ),
            "Give the Planner short guidance: how far to take this finding (safe PoC only, "
            "what impact to show, what not to do) and whether to shift focus. Answer:\n"
            '{"guidance": "one to three sentences"}',
        ]
    )
    return [{"role": "system", "content": MAIN_SYSTEM}, {"role": "user", "content": user}]


def main_extend_messages(view: MissionView, extra_turns: int) -> list[dict[str, str]]:
    user = "\n\n".join(
        [
            f"# Charter\n{view.charter}",
            f"# Budget\n{view.budget}",
            f"# Tasks\n{view.task_lines()}",
            f"# Findings so far\n{view.brief or '(none)'}",
            "# Checkpoint: the turn budget is used up but tasks are still open",
            f"The operator will be asked whether to extend the budget by {extra_turns} turns. "
            "Write the question for them: what was done, what is still open and why it "
            "matters, and your recommendation. Answer:\n"
            '{"question": "three or four short sentences", "recommend_extend": true}',
        ]
    )
    return [{"role": "system", "content": MAIN_SYSTEM}, {"role": "user", "content": user}]


REPORT_SYSTEM = """You are Main, the lead of an authorized penetration test. Write the \
final report of the mission in Markdown for the client's security team. Use only what \
the Blackboard shows; do not invent findings. Sections: Summary, Scope and approach, \
Findings (one subsection per finding, most severe first, with severity, status, where, \
what it means and how to fix), Coverage (what was tested and what was not), Next steps."""


def report_messages(view: MissionView, outcome: str) -> list[dict[str, str]]:
    findings = [
        {
            k: f.get(k)
            for k in (
                "title",
                "severity",
                "status",
                "endpoint",
                "parameter",
                "method",
                "cwe",
                "summary",
            )
        }
        for f in view.findings
    ]
    user = "\n\n".join(
        [
            f"# Charter\n{view.charter}",
            f"# Outcome\n{outcome}",
            f"# Budget\n{view.budget}",
            f"# Tasks and handoffs\n{view.task_lines()}",
            "# Findings\n" + json.dumps(findings, ensure_ascii=False, indent=1),
            f"# Facts\n{view.brief or '(none)'}",
            "Write the report now (Markdown only).",
        ]
    )
    return [{"role": "system", "content": REPORT_SYSTEM}, {"role": "user", "content": user}]


_SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}


def plain_report(view: MissionView, outcome: str) -> str:
    """The report without an LLM (rules mode, or when the call fails)."""
    findings = sorted(view.findings, key=lambda f: _SEVERITY_ORDER.get(str(f.get("severity")), 5))
    lines = ["# Mission report", "", "## Summary", outcome, "", "## Scope", view.charter, ""]
    lines += ["## Findings"]
    if not findings:
        lines.append("No findings were recorded.")
    for f in findings:
        where = " ".join(str(f.get(k) or "") for k in ("method", "endpoint")).strip()
        lines += [
            "",
            f"### {f.get('title')}",
            f"- Severity: {f.get('severity')} · Status: {f.get('status')}",
        ]
        if where:
            lines.append(
                f"- Where: `{where}`"
                + (f" (parameter `{f['parameter']}`)" if f.get("parameter") else "")
            )
        if f.get("summary"):
            lines += ["", _clip(f["summary"], 1500)]
    lines += ["", "## Tasks", view.task_lines(), "", "## Budget", view.budget]
    return "\n".join(lines) + "\n"


class BrainError(RuntimeError):
    pass


class Brain:
    """Planner and Main calls on one completion function."""

    def __init__(self, complete: Callable[[list[dict[str, str]]], tuple[str, float]]) -> None:
        self.complete = complete

    def _json(self, messages: list[dict[str, str]]) -> tuple[dict[str, Any], float]:
        text, cost = self.complete(messages)
        data = parse_json(text)
        if data is None:
            # One retry with the bad answer shown: models often fix their own format.
            retry = [
                *messages,
                {"role": "assistant", "content": _clip(text, 4000)},
                {
                    "role": "user",
                    "content": "That was not valid JSON. Answer with the JSON object only.",
                },
            ]
            text, more = self.complete(retry)
            cost += more
            data = parse_json(text)
        if data is None:
            raise BrainError(f"no JSON in the answer: {_clip(text, 300)}")
        return data, cost

    def plan(self, view: MissionView, *, first: bool) -> Plan:
        data, cost = self._json(planner_messages(view, first=first))
        plan = parse_plan(data)
        plan.cost_usd = cost
        return plan

    def fork(self, view: MissionView, escalation: dict[str, Any]) -> tuple[dict[str, Any], float]:
        data, cost = self._json(main_fork_messages(view, escalation))
        answer = str(data.get("answer") or "").strip()
        if answer not in escalation["options"]:
            answer = escalation["recommended"]
        return {
            "answer": answer,
            "ask_operator": bool(data.get("ask_operator")),
            "guidance": _clip(data.get("guidance") or "", 600),
        }, cost

    def review(
        self, view: MissionView, *, plan: dict[str, Any] | None, instructions: list[str]
    ) -> tuple[dict[str, Any], float]:
        data, cost = self._json(main_review_messages(view, plan=plan, instructions=instructions))
        return {
            "reply": _clip(data.get("reply") or "", 1500),
            "directive": _clip(data.get("directive") or "", 1000),
            "cancel": _strings(data.get("cancel"), 40, 60),
            "stop": _strings(data.get("stop"), 16, 60),
            "replan": bool(data.get("replan")),
            "finish": bool(data.get("finish")),
            "note": _clip(data.get("note") or "", 400),
        }, cost

    def critical(self, view: MissionView, finding: dict[str, Any]) -> tuple[str, float]:
        data, cost = self._json(main_critical_messages(view, finding))
        return _clip(data.get("guidance") or "", 600), cost

    def extend(self, view: MissionView, extra_turns: int) -> tuple[dict[str, Any], float]:
        data, cost = self._json(main_extend_messages(view, extra_turns))
        return {
            "question": _clip(data.get("question") or "", 1500),
            "recommend_extend": bool(data.get("recommend_extend", True)),
        }, cost

    def report(self, view: MissionView, outcome: str) -> tuple[str, float]:
        text, cost = self.complete(report_messages(view, outcome))
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
        text = re.sub(r"^```(?:markdown|md)?\s*\n(.*)\n```\s*$", r"\1", text, flags=re.DOTALL)
        if len(text) < 80:
            raise BrainError("the report came back empty")
        return text + "\n", cost


__all__ = [
    "Brain",
    "BrainError",
    "MissionView",
    "Plan",
    "PlanTask",
    "llm_completion",
    "parse_json",
    "parse_plan",
    "plain_report",
    "use_llm",
]
