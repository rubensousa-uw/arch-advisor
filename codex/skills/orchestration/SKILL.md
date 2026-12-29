---
name: orchestration
description: "Coordinate the arch-advisor workflow in Codex: delegate implementation to configured routine or complex Codex CLI lanes, verify the result, and obtain an independent Codex or Claude second opinion. Use when the user requests this workflow or its implementation lanes."
---

# Arch Advisor for Codex

The current Codex session owns architecture, task specifications, verification
and acceptance. Its model and effort remain the user's session choices.

The bundled runner is `../../scripts/advisor.py` relative to this skill directory.
Resolve its absolute path from this SKILL.md location; do not assume a repository
checkout or a particular plugin cache version. Use Python 3.10 or later.

Use `python3 <runner> adaptive catalog` to check discovered models and
supported efforts. Use `adaptive report` for daily benchmark proposals and
verified comparisons. Only explicit acceptance applies a benchmark proposal.

## Route by task

The `UserPromptSubmit` hook adds one line naming the likely route. It is a keyword
guess: the user's instructions and what you know about the task win. Without a line,
decide from this table.

| Task | Where it runs | Why |
|---|---|---|
| Questions, analysis, planning | Current session | The context is already here |
| Small edit, commit | Current session | A lane would first have to read what you already know |
| Simple change repeated in many places | `routine` lane with `--difficulty simple` | A cheaper model is enough |
| Settled implementation | `routine` lane | Clean context at a lower price |
| Hard debugging, wide refactor | `complex` lane | Same model family, more effort |
| Failed twice, or security-sensitive | `complex` lane, then `opinion` | This package has no Claude implementer |
| Final review | `second-opinion` lane; `--difficulty complex` for architecture, security or migrations; `simple` only for small changes | A clean context, and a different model from the writer when one qualifies |
| Running tests | Whoever wrote the code | It already has the context |
| Documents, research, finance, legal and other subjects | Current session, with the `Arch Advisor log:` line the hook asks for | Delegation by subject is in log mode; each subject and difficulty has its own model, see `models --table` |

Models and efforts are not listed here because they change. The first run picks them
from the account catalog and Artificial Analysis; `advisor.py adaptive models` shows them.
Saved user and project settings win.

## Keep the cache

- Never change the session's model or effort halfway, and never ask the user to. It
  discards the cached context. Suggest a new session only for a new subject.
- Send large work to a lane, which starts with a small context. Keep small work here.
- Send a correction back to the lane that did the work: run
  `run <lane> --resume <CODEX_THREAD_ID>` with only the correction and no `--effort`.
  Codex keeps the thread's model, effort and cached context.
- Never use effort `max` or above unless the user asks for it.

Inspect the effective configuration in the intended workspace:

```sh
python3 <runner> show --cd /absolute/path/to/project
```

Use routine for bounded implementation whose design is settled. Use complex
when correctness depends on substantial judgment, or routine fails after a
corrected specification. Models and efforts come from configuration, never from
hardcoded routing metadata. Supply a complete specification through stdin:
objective, absolute workspace, affected files, interfaces, constraints and
verification commands. Include the user's task-specific effort with `--effort`
only when requested or justified; otherwise preserve the saved default.

```sh
python3 <runner> run routine --cd /absolute/path/to/project <<'SPEC'
Objective: ...
Files and interfaces: ...
Constraints: ...
Verification: ...
SPEC
```

`run complex` selects the other implementation lane. Both use Codex CLI with a
workspace-write sandbox. Keep dependent work sequential and preserve unrelated
changes. Do not launch concurrent implementations against the same files.

Read the diff and execute the relevant verification yourself. A zero CLI exit
code and the implementer's claims do not prove implementation success; explain
an unchanged diff against the actual task instead of imposing an empty-diff rule.
Do not silently change a selected model/provider or take over a failed lane.
Report the failure and use an explicitly authorized alternative. When a subscription
is exhausted, the runner itself continues with the next one and prints
`SUBSCRIPTION_EXHAUSTED`, `LANE_RAN` and `PARTIAL_CHANGES`; tell the user what ran.
Claude and OpenCode have no shell in a lane, so run the verification here. They have no
thread to resume. Exit code 75 means no suitable subscription is left.

Before reporting an implementation deliverable complete, use the packaged
[second-opinion skill](../second-opinion/SKILL.md). Give the reviewer the goal,
constraints, workspace, affected paths, diff/base reference and verification
evidence. Evaluate its findings, verify any fixes and re-review material changes.
An unavailable review is not approval; disclose it without fabricating a verdict.

Preferences are changed directly through the terminal menu:
`python3 <runner> configure`. Do not launch the interactive menu through a
headless execution tool or substitute a conversational questionnaire. Give the
user the command when they want the menu. Noninteractive `set` is available for
explicitly requested exact settings; `show` is always read-only. User preferences
live outside the installed package and survive updates.


## Local usage evidence

The CLI runners collect numeric usage and print `ADAPTIVE_TASK_ID`; results remain
unknown until checked. Give comparable tasks an `ARCH_ADVISOR_TASK_CLASS` and
reuse `ARCH_ADVISOR_TASK_ID` only for retries/escalations of the same task. Separate
implementation, review and verification jobs need separate IDs. Clear per-task
environment variables afterward. With collection disabled, skip this workflow.
Where known, set `--difficulty simple|standard|complex` from the specification
before the first run. Keep the same task ID for corrections. Use a short
`test:ID` evidence reference for a checked acceptance test or `review:ID` for
a validated finding. Check `doctor` if measurements are missing.
Before reporting completion, the coordinator records each checked implementation and review automatically. A review is accepted when independently checked findings or its verdict hold up; an implementation test alone does not verify the review. Leave an unverified outcome unknown. Run
`python3 <plugin>/scripts/adaptive.py --cd <workspace> feedback <task-id>
accepted|rejected|unknown --evidence <short-test-or-review-reference>`.
Never infer acceptance from exit code 0 or the implementer's report alone. Correct
feedback when later evidence reveals a regression. The feedback command returns the updated 30-day performance summary. Check the selected model’s `trend` even when there is only one model. Surface a change in verified acceptance or duration with both counts and mean times. Report repeated verified failures even when the trend is inconclusive; describe limited samples as such. Use the chosen reviewer for the next task unless the user selects another. Read `performance.recommendation` for the role and task class. For `recommend_change`, report the recommended model and effort, the current choice, and the verified acceptance counts and mean durations in the matching proposal. Mention the category and comparison window. For `evaluate_alternative`, explain the observed regression and the need for comparative evidence. For `collect` or `keep`, continue using the selected model. Disclose unavailable comparisons. Session and verification suggestions require recorded observations and manual selection. For personal Pareto suggestions
and user-approved changes use `adaptive-models`; do not change models as part of
recording outcomes. Trusted plugin hooks measure ordinary direct turns, including verification requests.
Use `report` for offline category summaries. A test recovery records rework.
Automatic test results never establish user acceptance. Cross-project comparisons
can suggest an evaluation only. Direct turns are separate from delegated
lanes. Never count them again using capture. Standalone external verifiers still
need capture or import.
