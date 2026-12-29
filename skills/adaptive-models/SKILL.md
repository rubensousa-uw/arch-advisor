---
name: adaptive-models
description: Compare locally measured model usage and verified outcomes, show personal Pareto suggestions for active subscriptions, and accept or reject model changes, including newer models suggested for the automatic lanes. Use when the user says which AI subscriptions they have or cancelled, or that one ran out, or asks to learn from their usage, inspect evidence, update the lane models or manage auto-adjust.
---

Use `python3 ../../scripts/adaptive.py --cd PROJECT report` (resolve the path
from this skill) for cached account-aware comparisons. Inspect `evaluations.new`,
`evaluations.roles`, category `evaluation` and refresh status. Use `catalog` for
model-specific effort lists and `refresh` for an explicit update without inference.
Use `models` for the automatic lane choice, shared by every project. `models --table` lists the best
value per kind of work and difficulty across the subscriptions. The choice updates itself when a new model
wins a role; `applied` lists what the last update changed. Run `models --undo` when the user wants to go
back, and `models --update` when they ask to choose again now. Never edit `selection.json`.
When the user says which subscriptions they have, run `models --subscriptions` with the full list
(`claude`, `codex`, `opencode`) and show the table. `models --available-again CLIENT` clears a limit
recorded by mistake.
Give verified local recommendations priority. Label AA-only proposals as trials,
include the ID, route, sample counts and unknown local gains. Only an explicit
decision authorizes `accept ID` or `reject ID` through the same helper.
For a dynamic Claude project picker use the helper's `configure --context CLASS`
in a terminal. In chat, show cached Codex IDs and the chosen model's supported
efforts. Keep the static `/config` and session choices separate.

Resolve `../../scripts/adaptive.py` relative to this file. It uses Python's standard
library and local SQLite; no inference or AA key is needed. Read
`../../codex/ADAPTIVE.md` for commands, evidence policy and collection limits.

1. Reuse the user's active subscriptions and target project; ask only if unknown.
   Check collection with `doctor` and use `doctor --inspect` to check CLI state.
   Confirm an actual hook write separately from installation and authorization.
   Review difficulty coverage, first-pass rates, retries, cost per accepted task
   and the comparison axis. Never promote a blocked or timing-only comparison.
   Start with the offline `report` for all categories. Use `consumption` for this
   project and `host_consumption` across projects with a known host. Attribute
   retries to the actual model and effort. `new_tokens` excludes cache reads.
   Compare `baseline_evidence` and `candidate_evidence` in `advisory`. Report
   conclusive test counts, coverage, first-pass and final rates, retries and
   switched tasks. Distinguish `not_tested` from `inconclusive` and explain
   `blocked` before proposing a trial. Only `evaluate_only` warrants a trial.
   Technical results and timing alone never justify a change. Run `history` and `suggest --role ROLE --context CLASS --providers ...` with
   `--cd PROJECT` before the subcommand. Available roles are session, routine,
   complex, second-opinion and verification. Keep the same task class; do not pool
   unrelated work to manufacture sufficient samples. Use the user's actual
   available IDs with `--available` when supplied.
2. Before running `suggest`, check `auto-adjust status`. If enabled, explain that
   the analysis can apply one qualifying supported change. Do not enable the mode
   unless the user explicitly requests it; enabling requires `--acknowledge`.
3. Show current/proposed provider, exact model and effort, sample counts, accepted
   fraction, uncertainty, resource saving and evidence references. Label manual
   routes and observational limits. Missing data stays unknown. An empty proposal
   list means no evidenced change; use the AA recommender only as a clearly labelled
   benchmark starting point, never as fabricated local evidence.
4. Default mode makes no changes. Run `accept ID` or `reject ID` only for the user's
   decision on that concrete proposal (or their explicitly enabled auto-adjust
   policy). Accepted supported changes are scoped to the project and task class; unsupported/session
   routes are recorded as accepted-manual without changing execution settings.
   `undo ID` restores an applied change only if the file has not since changed.
5. Record outcomes with `feedback TASK_ID accepted|rejected|unknown --evidence REF`
   only after actual acceptance checks or an explicit user result. Hooks can
   already capture an opening verdict followed by a new action or a retry in
   the same session within 24 hours. Check history first. A manual assessment
   takes precedence. Thanking the agent, moving on, CLI success and
   a producer's claim are insufficient. Never send prompts, responses or code to
   `record`; imports accept numeric metadata and short identifiers only.

Tokens and API-price estimates are not subscription quota. Use only the same
provider/plan/unit key for quota comparisons. Default 10 samples, 30 days, 95%
confidence. Advice allows uncertainty up to 10 points for routine and 5 for
other roles with no lower observed acceptance. Use `--quality-margin 0` for
strict comparison. Hooks run locally and never switch models. Do not start
exploration calls or change settings merely to collect evidence.
