---
name: orchestration
description: Routing doctrine for the architect-as-orchestrator pattern — how a Claude session delegates routine implementation to the routine codex lane, escalates high-complexity one-offs to the complex lane, picks a reasoning effort per task, and gets every deliverable reviewed independently by the configurable Codex second-opinion advisor before reporting done. Lane models and effort rungs are configuration, not hardcoded. USE WHEN delegating implementation work, choosing between the implementer-routine and implementer-complex lanes, choosing a reasoning effort for a lane, writing a spec for a subagent, deciding whether to request a second opinion, using the Codex plugin's review skills, managing session cost or token spend, or running any multi-task build where the session is the architect.
---

# Orchestration — the architect's routing doctrine

The session is the architect: it owns requirements, architecture, decomposition, specs, routing, and verification. It rarely types implementation code: only small edits whose files are already in context. Every other implementation task gets routed to the cheapest lane and the lowest reasoning effort that is adequate for it — escalation to the complex lane, or to a higher effort, is deliberate, per task, never a fixed binding — and every finished deliverable gets an independent Codex second opinion before the architect reports done.

**Lane models are configuration.** No Codex model slug is hardcoded in an agent. Each lane's codex model, its legal effort rungs and its wall-clock cap live in `lanes.json`, resolved at runtime by `scripts/lane.sh`. Run `lane.sh list` to see what is actually configured before you route — the tables below describe the shipped defaults, and the config is the source of truth.

## Route by task

The `UserPromptSubmit` hook adds one line naming the likely route. It is a keyword
guess: the user's instructions and what you know about the task win. Without a line,
decide from this table.

| Task | Where it runs | Why |
|---|---|---|
| Questions, analysis, planning | Current session | The context is already here |
| Small edit, commit | Current session | A lane would first have to read what you already know |
| Simple change repeated in many places | `routine` lane with `DIFFICULTY: simple` in the spec | A cheaper model is enough |
| Settled implementation | `routine` lane | Clean context at a lower price |
| Hard debugging, wide refactor | `complex` lane | Same model family, more effort |
| Failed twice, or security-sensitive | `implementer-escalation` agent, with the model and effort for the difficulty; failed twice is always complex | Strong coder, without the failed context |
| Final review | `second-opinion` lane; `DIFFICULTY: complex` for architecture, security or migrations; `simple` only for small changes that a Codex lane wrote | A clean context, and a different model from the writer when one qualifies |
| Running tests | Whoever wrote the code | It already has the context |
| Documents, research, finance, legal and other subjects | Current session, with the `Arch Advisor log:` line the hook asks for | Delegation by subject is in log mode; each subject and difficulty has its own model, see `models --table` |

Models and efforts are not listed here because they change. The first run picks them
from the account catalog and Artificial Analysis; `scripts/adaptive.py models` shows them.
Saved user and project settings win.

## Keep the cache

- Never change the session's model or effort halfway, and never ask the user to. It
  discards the cached context. Suggest a new session only for a new subject.
- Send large work to a lane, which starts with a small context. Keep small work here.
- Send a correction back to the lane that did the work: pass
  `RESUME: <CODEX_THREAD_ID>` from its report with only the correction, and no `REASONING:`.
  Codex keeps the thread's model, effort and cached context.
- Never use effort `max` or above unless the user asks for it.

## Cost discipline — the prime directive

The economics of this pattern: the Claude architect orchestrates (judgment-heavy, volume-light), the routine lane does the typing (volume-heavy, cheap, cross-vendor), the complex lane takes the hard one-offs (cross-vendor, expensive, only when judgment decides the outcome), and the second-opinion advisor reviews independently in a clean context before anything ships. Three rules follow.

**Emit judgment, not volume.** The architect's output is decomposition, specs, routing decisions, verdicts on diffs, and short reports. Apart from small edits whose files are already in context, it does not type implementation code, test bodies, boilerplate, or config files. A longer code block is a spec that hasn't been delegated yet — stop and delegate it. Send a lane's bug back to the same lane thread as a correction instead of fixing it by hand.

**Keep the context lean.** Everything in the architect's context is re-read at the architect's price on every turn. Delegate broad exploration, codebase searches, and log-grepping to a cheap read-only agent and keep only the conclusions; read files yourself only when the decision genuinely depends on the exact code. Don't paste long files, full diffs, or verbose command output into the conversation when a path reference or an excerpt will do.

**Reason once, then hand off.** Do the hard thinking — the architecture, the interface design, the debugging hypothesis — in one pass, capture it in the spec, and let the lane carry it from there. Re-deriving decisions across turns burns the premium twice.

What stays with the architect regardless of cost: decomposition, interface design, hypothesis selection when debugging, spec writing, lane and effort routing, and judging verification evidence. Those tokens are what the premium is for — everything else is a candidate for delegation.

## The lanes

| Lane | Ships as | Invoke | Route here when |
|---|---|---|---|
| `routine` | Automatic choice | `implementer-routine` agent | The spec fully determines the outcome: boilerplate, wiring, CRUD, mechanical edits, straightforward features. **Default lane.** Requires the codex CLI. |
| `complex` | Automatic choice | `implementer-complex` agent | The outcome depends heavily on judgment the spec can't capture: subtle concurrency, non-trivial algorithms, hard debugging, wide-blast-radius refactors. Also the second runner when racing two lanes on one spec. One-off escalations, never the default. Requires the codex CLI. |
| `second-opinion` | Automatic choice | `second-opinion` agent | Independent read-only second opinion and mandatory final review; uses Codex CLI, never implements. |
| `escalation` | Automatic Claude choice | `implementer-escalation` agent, with the `model` and `effort` the hook or `adaptive.py models` names | Security-sensitive changes, or a task that failed twice. Not a Codex lane: Claude writes the code in a clean context, and the Codex second opinion stays the cross-vendor check. |

Choose the Claude session model and effort with `/model` and `/effort` inside
Claude Code. The plugin's wrappers inherit that model. Use
native `/config` settings for arch-advisor to choose routine, complex and
second-opinion Codex models/default efforts. Preferences live in Claude Code user settings, outside the plugin
cache. No model call is used to change them. There is no separate Claude reviewer. `arch-advisor:2nd-advisor` remains a
compatibility alias for `arch-advisor:second-opinion`; both use the stored
`2nd-advisor` lane key so existing overrides retain their model and effort.

Deciding rule: how much does the outcome depend on judgment the spec can't capture? Little → the default routine lane; you will verify anyway. A lot, and mistakes are costly → escalate to `implementer-complex`, or keep that piece with the architect. A task that fails once goes back to the same lane thread with a correction. After a second failure it goes to `implementer-escalation` with a clean spec and the failing evidence.

The implementation lanes are the cross-vendor half of the pattern: their output comes from a non-Anthropic family, so the Claude architect's verification and the advisor review are genuine cross-vendor checks, not same-family self-review. That property depends on the config — if you re-point a lane at a Claude model, you have thrown it away, and the doctrine below no longer buys what it claims.

If a lane returns `unavailable` or `timeout`, say so explicitly in your report and decide: re-route to another codex lane, or keep the piece with the architect. Never quietly absorb the substitution or the cost change. A lane fails loudly on a missing or unauthenticated CLI and on an unresolvable config. A spent subscription is different: the runner continues with the next one the user has, and the report's `LANE` and `SUBSCRIPTIONS` lines name what ran. Tell the user when that happens. If the writer was Claude or marked below the quality floor, check the diff more closely, because the cross-vendor check above no longer holds. Exit 75 means nothing suitable is left: say until when, and keep the piece here or wait.

## Choosing the reasoning effort

Each automatic lane already has the effort chosen with its model. Omit `REASONING:`
unless this task clearly needs something else; naming an effort overrides the lane.
Lower it one step for purely mechanical work, or raise it one step for a tricky part.
Do not go above `xhigh` unless the user asks: `max` can cost several times more for a
few points. If neither a lane nor a task effort is set, Codex uses its global default.

Check `scripts/lane.sh list` in the project for effective efforts. The account
catalog updates daily. Use `scripts/adaptive.py catalog` to see discoveries and
`scripts/adaptive.py configure` in a terminal to select project settings.
Never apply a benchmark proposal without an explicit decision.


An explicit or saved default effort is refused when the lane declares
`efforts: null`; it is never silently dropped. Omission uses the saved default
when present, otherwise `~/.codex/config.toml`. Report the effective value.

The architect's model and effort come from Claude Code's `/model` and `/effort`.

## The spec contract

Implementers share none of your conversation context. Every delegation must first name `WORKSPACE: /absolute/path/to/project`; if it is absent, the lane refuses instead of guessing. This workspace is used for override resolution, Codex execution and verification. The prompt then carries these parts:

1. **Objective** — what to build or change, one paragraph
2. **Files** — exact paths to create or modify
3. **Interfaces** — signatures, types, or API shapes the code must match
4. **Constraints** — project conventions, things not to touch
5. **Verification** — the command(s) that prove it works
6. **Reasoning** — normally omitted, so the lane uses its own effort. To override it, one line, `REASONING: <effort>`, legal for the target lane per `lane.sh list`

A spec you can't finish writing is a signal the decision isn't made yet — that's architect work, not a reason to hand the ambiguity to a cheaper model.

## Parallelism

Independent specs (no shared files, no ordering dependency) launch as parallel agents in a single message. Sequential chains and single-file surgery stay serial. For high-stakes work, run both lanes on the same spec — `implementer-routine` against `implementer-complex`, two vendors' generations of the same idea — and let the architect pick the stronger diff. Tell neither lane about the other: independence is the whole point.

## Commitment boundaries and the final review

Consult **arch-advisor:second-opinion** for significant architectural decisions,
migrations, API designs, refactor strategies, or a problem that has resisted two
attempts. It provides independent advice without implementing.

**Always obtain a second-opinion review at the end of a deliverable before
reporting done.** Give it the goal, constraints, exact workspace, affected paths,
diff/base reference and verification evidence. Specify task reasoning effort
when needed; otherwise its saved default applies. Ask for `ship`, `fix-first`,
or `rethink` in under 300 words. Do not provide the Claude session's verdict
before the first pass.

The agent calls `scripts/second-opinion.sh`, which delegates to the compatible
`scripts/second-advisor.sh` helper and shared read-only runner. The Claude wrapper
inherits the session model and only supervises the CLI. The substantive verdict
must come from the configured Codex model. An unchanged diff is expected for
advice. The wrapper never supplies its own substitute opinion on CLI failure.

The Claude session evaluates the findings against the evidence, owns fixes and
verification, and re-consults when a fix materially changes the reviewed
behaviour. Report unavailable, timed-out or refused reviews explicitly; never
pretend they passed. The advisor never delegates implementation.

## The Codex plugin (optional)

If the official OpenAI Codex plugin for Claude Code is installed (`codex@openai-codex` under `enabledPlugins` in the user's Claude Code settings; `/plugin list` shows it), its commands become available in the session. It talks to the local `codex` binary over its app-server protocol, so it shares the same install and login as the lanes. The doctrine uses it three ways:

- **`/codex:adversarial-review`** — run it on the accumulated diff *before* the `second-opinion` final review on any deliverable that touched a security-sensitive path, a migration, or an API shape. It adds a specialized pass to the independent Codex review already provided by `second-opinion`. Give the advisor the findings as evidence. `/codex:review` is the lighter pass for ordinary deliverables when the user wants cross-vendor review.
- **`/codex:rescue --model <slug> --effort <rung>`** — a write-capable delegation the user can drive directly, with `/codex:status`, `/codex:result`, and `/codex:cancel` for background jobs. Use it when the user asks for it, or for a long-running investigation you want off the session's critical path. It caps effort at `xhigh` and returns Codex's output rather than the lane report, so the architect still reads the diff and re-runs verification itself. For `max`/`ultra`, or whenever you want the structured report and the empty-diff check, use the lanes.
- **`/codex:setup`** — point the user here when a lane reports `unavailable`; it verifies the binary, version, and login.

The plugin's optional stop-time review gate (`/codex:setup --enable-review-gate`) runs a Codex review every time the session stops; it overlaps with the mandatory second-opinion review and can loop, so leave it off under this pattern unless the user chooses otherwise. Without the plugin the pattern is unchanged — it adds a reviewer and a manual delegation path, it is not a dependency.

## Verification

Reports are claims, not evidence. Before accepting any lane's work: read the diff, and re-run the verification command (or spot-check its quoted output against the working tree). "Should work", "tests should pass", or a report with no command output means the task is not done. An empty diff with a clean exit is a refusal, not a success — the lanes report it as `refused`; treat it as one. A lane that reports a spec gap gets a corrected spec, not a "use your judgment".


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
