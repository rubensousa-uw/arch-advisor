# Personal Pareto recommendations

Use AA to shortlist models before you have local evidence. Use `adaptive` to
compare what actually worked in this project, role and task class. Neither
approach proves an account's entitlement or remaining subscription quota.

## Daily catalog and benchmark decisions

Both hosts share `catalog.json` in the private Arch Advisor state directory.
On ordinary prompt submission or completion a detached worker checks the
saved subscription profile, or tries Codex and Claude if no profile exists.
It runs `codex debug models` and a Claude initialize control request in a
temporary directory without sending a prompt. It stores model IDs and effort
levels, refresh status, timestamps and matched AA metrics. It discards raw CLI
responses. Calls to AA use `ARTIFICIAL_ANALYSIS_API_KEY`, macOS
Keychain or, on other platforms, `~/.config/arch-advisor/aa-api-key`.
The worker sends no personal history to AA. No background key prompt is needed.

An exclusive lock and a 24-hour interval also cover failures. Missing keys or
failed sources leave the last successful data available for inspection.
The `catalog` command reads that cache. `refresh` retries immediately.
`refresh --available ids.json` restricts automatic comparisons to a provider
map such as `{"codex":["gpt-6-luna"]}` until the next explicit refresh. Automatic
choices and `models --update` keep to it too.
OpenCode Go requires a selected subscription and explicit IDs, uses models.dev
to match releases and always requires manual action. Set
`ARCH_ADVISOR_REFRESH=0` before launch to suppress background updates and
benchmark alerts while retaining measurement. `ARCH_ADVISOR_TELEMETRY=0`
stops measurement and benchmark alerts; model checks and model-choice notices continue. Neither changes hook trust.

Read `report --context CLASS` (default `general`) for five role comparisons and
per-category evidence. `evaluations.new` shows additions since the previous
successful discovery, including models without scores. A proposal prefers a
compatible route above the role's AA quality floor. Unknown local improvements
remain null. Verified comparisons take priority. `evaluate_only` proposals from
AA never enter auto-adjust. Alerts contain IDs scoped to the project and host.

Use `accept ID`, `reject ID`, `reopen ID` and `undo ID` with this package's
adaptive helper. Acceptance rechecks the account, evidence, current configuration
and benchmark freshness. Run a fresh report after changes. Direct, session,
verification and unsupported routes record a manual decision without edits.
Only supported lanes write the project's matching category.

## Automatic collection in both hosts

Restart Claude Code after updating. In Codex, review the plugin hooks under
`/hooks` or Settings → Hooks and open a fresh thread. See the
[Codex hook trust rules](https://developers.openai.com/codex/hooks/) and
[Claude Code lifecycle](https://code.claude.com/docs/en/hooks). The plugin
does not edit global trust settings. Set `ARCH_ADVISOR_TELEMETRY=0` before
launch to disable automatic collection.

Run `python3 /path/to/plugin/scripts/adaptive.py report` in a project for a
30-day offline summary by host, role and class. Hooks measure wall time between
UserPromptSubmit and Stop, including waits. They use local transcript metadata
for the effective model, effort and token counts when present. Codex uses the
current turn ID and its last cumulative turn counter. Claude uses new assistant
messages in the same session and counts each message ID once. Unavailable
metrics stay unknown. Mixed-model turns, interruptions and technical failures are counted separately
when the host emits a corresponding event. They cannot establish acceptance.
A missing effort excludes direct turns from model/effort advice. Plugin CLI
workers use their own collector and suppress nested session hooks.

Direct classes use local Portuguese and English rules on the first 2,048
characters, including indirect requests, questions and version control.
A named language can narrow the class. For example, `corrige ... Python` maps to
`routine/direct-implementation-python`. Other requests may fall into
`session/direct-general`. Review the grouping before drawing conclusions.
The collector retains no prompt, answer, transcript path or code. Session IDs
are hashed. It runs offline with no additional inference. Host versions and
transcript delays can affect availability. External CLI work still needs capture.

An explicit opening verdict can assess the preceding completed direct task in
the same application, project and session within 24 hours. For example,
`Funcionou, obrigado! Agora testa em Python.` accepts the task and records
a new test request. `That didn't work. Please try again.` rejects the task
and links a retry. A later `It worked!` can revise that verdict. A standalone
verdict adds no attempt. Manual checks always take precedence.
The rules recognize a limited set of Portuguese and English phrases and actions.
They skip ambiguous confirmations such as `Funcionou?`, `ok`, `thanks` and
`funcionou mas falha`. Silence, passing tests and moving on to a commit do
not establish acceptance. Earlier prompts are never reclassified.

With ten complete turns per option, timing can flag a faster alternative
for evaluation only. The hook checks for a timing notice every ten combined
samples. Verified feedback can surface a change immediately. These offline
comparisons use observed IDs and saved subscriptions. Confirm current access
before switching. Direct suggestions always require manual model selection.

## Reading automatic evidence

Each segment has `signals` counts for test commands, passes, failures,
inconclusive results, edits, reviews and reads. Its `technical_results` count
tasks by last technical state. Codex requires a matching turn and completed
item ID. Claude pairs a tool call and its result by ID in the same session
after submission, excluding sidechains. Duplicate items count once. Missing
or partial evidence remains inconclusive. The reader never runs transcript
commands or stores their arguments, output, file names or tool IDs.

Recognized runners include pytest, Python unittest, Node `--test` (spec and
TAP summaries), npm test, Vitest, Jest, Playwright, Go, Cargo, Swift and Maven.
Only a literal test invocation with a matching completion status and a
recognizable test summary establishes a pass or failure. Compound scripts,
missing results, empty suites and background jobs may be inconclusive. An
edit invalidates earlier passes. A pass after failure or a correction counts
as `recovered`, separately from `passed`. The test may exercise only part
of the requirement. Explicit verification controls acceptance, even when
the tests disagree. Inferred direct retries preserve explicit feedback.

A completed task with signal counters and no recognized test command shows
`not_tested`. A detected test without a reliable result shows `inconclusive`,
as do older tasks without counters. Each segment and each advisory option
(`baseline_evidence`, `candidate_evidence`) reports `conclusive_tests` and
`test_coverage` as a fraction of all tasks. This counts tasks once and excludes
tasks that switched model or effort during a retry. For conclusive tasks,
`test_first_pass_rate` counts passes without recovery and `test_pass_rate`
includes recoveries. Both rates stay null without evidence. `switched_tasks`
counts tasks with a change, while `escalations` counts each change.
`retries_per_task` includes extra attempts even when there were no tests.

`advisory` compares the latest direct option with observed alternatives in
the same application, role, class and known difficulty. It shows matched
task counts, technical outcomes and average time saved. Cross-project
comparisons require at least two local projects, each with both options.
Each project has equal weight after pairing. Projects without an established
host, missing efforts and single-option projects contribute no comparison.
A suggestion to evaluate requires at least ten conclusive technical results
per option across the matched projects, both sides tested in each, no
slower project, loss of test coverage, increased retries, technical regression,
candidate switch, explicit candidate rejection or reversal of the savings
direction. A gain in time, first-pass rate, final pass rate or retries per
task can prompt an evaluation only. Deltas for rates and retries are candidate
minus baseline, averaged across matched projects. A positive time saving
means the candidate was faster.
Technical comparisons never produce a proposal, change a setting or add a verified acceptance.

`consumption` groups actual attempts in the last 30 days by provider, model
and effort. `host_consumption` includes other local projects linked to the
same host by hook history. Neither reports project identifiers. Each resource
shows `samples`, the `measured` subtotal and a `total` only with full coverage.
`new_tokens` subtracts cache reads once from total tokens, so it includes
output and cache writes. `uncached_input_tokens` subtracts cached reads from
Codex input and uses Claude's separate input counter. Missing reads leave
the derived difference unknown. Measured
failed attempts and retries count against the model that ran them. This is
separate from the initial-option task accounting used to compare strategies.

## Diagnose and compare

From the target workspace, run the installed helper with `doctor` to inspect
both hosts without creating history. Use `doctor --inspect` for a live Codex
`hooks/list` query and a Claude sign-in check. No inference or trust changes
are performed. A package in the cache can still be disabled. Confirm that
UserPromptSubmit and Stop are enabled and trusted, and look for a fresh
`last_hook_write` after a normal turn in this directory. The host-wide timestamp
can indicate activity in another workspace. Events are scoped to this package
version. Source coverage includes older local history. A CLI write alone does
not verify native hooks. Never copy a trust hash from another installation.

The Codex compatibility manifest declares the hooks. Keep the root manifest
without a schema selector for Codex CLI 0.169.0. In testing, selecting the
portable schema on that release hid all three hooks from hooks/list.

Use `--difficulty simple|standard|complex|unknown` with run, opinion, run-lane.sh
or capture. The environment equivalent is `ARCH_ADVISOR_DIFFICULTY`. Lane and direct collectors look for complexity cues such as concurrency or
migration, and simple cues such as spelling or a rename. Other specific
requests default to standard. A successful edit, review, test invocation or
read can disambiguate a generic request at completion, in that order. The
`intent_sources` and `classifiers` counts distinguish these rules, ambiguous
requests and explicit difficulty. Neither elapsed time nor a failed test
increases difficulty.
The original difficulty stays with a retry. Explicit follow-ups such as
`tenta de novo` within 24 hours reuse the preceding direct task in that session.
A correction triggers reassessment. Short standalone feedback remains separate.
Manual and generic capture records default to standard (complex for the complex
runner). Set difficulty explicitly when importing mixed workloads. Legacy direct
turns without known difficulty can be displayed but cannot justify a switch.

`report` includes outcome and evidence counts, retries, escalations, technical
failures, interruptions, median and nearest-rank P90 wall time. It compares
the most recent ten assessed tasks with the previous ten in each segment.
Resource totals require complete data. Per-accepted cost divides the sum across
assessed tasks, including rejected work and retries, by the number accepted.
Codex input includes cached reads. Claude reports cache reads and writes
separately. Avoid adding cache to the total again. Unavailable API cost, quota
or mixed quota units remain null.

For each eligible pair, use the same difficulty weights from the combined
sample. Each difficulty needs the minimum sample count for both options.
Block unknown difficulty, a reversal between raw and adjusted savings, slower
segments, first-pass or acceptance regressions, extra retries per task, a
candidate that needed another option and higher cost per accepted task on
the chosen axis. Compare effort first, then models at the same effort,
then combinations. Token, time and USD savings are displayed where measured,
with quota only for one common unit. Savings are estimates based on observed
tasks. No alternate model runs or scheduled changes are required.

## Start collecting and verify outcomes

In the Claude package use `python3 /path/to/plugin/scripts/adaptive.py`.
In the Codex package use `python3 /path/to/plugin/scripts/advisor.py adaptive`
(or its `scripts/adaptive.py` directly). These commands make no inference calls.
All examples below use the helper path and run from your project directory;
otherwise put `--cd /path/to/project` **before** the subcommand.

```sh
# Give comparable work a stable class. Reuse this ID only for retries/escalations.
export ARCH_ADVISOR_TASK_CLASS=python-unit-tests
export ARCH_ADVISOR_TASK_ID=issue-42-tests
# Execute the existing plugin lane as usual; it prints ADAPTIVE_TASK_ID.

python3 /path/to/plugin/scripts/adaptive.py feedback issue-42-tests accepted --evidence test-run:42
python3 /path/to/plugin/scripts/adaptive.py history
unset ARCH_ADVISOR_TASK_ID ARCH_ADVISOR_TASK_CLASS
```

Codex `advisor.py run` and `opinion` also accept `--task-id` and `--context`.
Without an ID, each invocation is a separate task. Without a class, it is
`general`; create narrower classes for meaningful comparisons. Separate review
and verification jobs need their own IDs. Retry/escalation attempts share an ID,
are attributed to the **initial** role/model/effort, and include all attempts'
resources. Another manually recorded or CLI attempt invalidates earlier feedback.

Record `accepted` only after checking task acceptance criteria, tests and relevant
review evidence. `rejected` means the completed task failed those criteria;
`unknown` means it has not been assessed. A passing test that does not exercise
the requirement is not enough. Evidence is a short reference to a local test run,
review or user decision; raw logs, prompts, responses and code are refused.
An orchestrator can record verified results; do not use the producer's own claim
or CLI exit code as the outcome. Revise feedback if a regression is discovered.

The orchestration coordinator records feedback after checking the result. Each feedback command returns a 30-day summary for that task class. Once two options have ten assessed tasks each, all five roles can produce advice for the specific task class using the saved subscriptions. For session and verification the reference is the latest observed choice in that class. A catalog failure leaves the feedback saved. This comparison never applies a model change.

For the selected provider, model and effort, feedback reports verified acceptances, retries, and mean duration from the first assessed task. Within the same role, class, difficulty, project and host it compares the ten latest assessed tasks by last attempt time with the ten immediately before them, all within 30 days. Unknown outcomes are counted separately. Directional signals use non-overlapping 95% Wilson intervals for acceptance and a bootstrap interval for elapsed time. These rolling observations can reflect a changing mix of tasks. Review the counts even when a difference is inconclusive. Monitoring uses just the chosen model.

Feedback includes a category recommendation. In a single-difficulty comparison, a detected decline in the reference model’s acceptance or speed triggers a comparison of the latest ten assessed tasks per option in this class. Otherwise it uses up to 30 days of assessed work. An alternative qualifies under the existing time-saving policy or when its acceptance is demonstrably higher and the lower bound on time saved is at least zero. Within the same comparison axis, prefer the strongest acceptance lower bound, then the savings lower bound. If only the reference model has enough data and it declines, the advice is to evaluate an alternative; no untried model is reported as a proven upgrade. Applying a supported proposal affects only that project, host, role and class.
Pass the same `--context` to Codex run, opinion or show and to Claude run-lane.sh,
or set `ARCH_ADVISOR_TASK_CLASS`. Per-task effort overrides still take priority.
If the configured effort lacks enough samples, the latest eligible effort of
the same provider and model serves as the reference. Acceptance rechecks the
original configured setting. Unrelated roles and classes do not expire a proposal.

## Suggest, accept, reject, undo

```sh
python3 /path/to/plugin/scripts/adaptive.py suggest --role routine --context python-unit-tests --providers claude codex
python3 /path/to/plugin/scripts/adaptive.py accept PROPOSAL_ID --providers claude codex
python3 /path/to/plugin/scripts/adaptive.py reject PROPOSAL_ID
python3 /path/to/plugin/scripts/adaptive.py reopen PROPOSAL_ID
python3 /path/to/plugin/scripts/adaptive.py undo PROPOSAL_ID
```

Reuse saved subscription choices from the AA recommender by omitting `--providers`.
Use `--providers codex` for Codex only, or add `opencode` for OpenCode Go. The live
models.dev catalog filters candidates **before** Pareto selection. `--available`
accepts the same provider-to-model-ID-list JSON as the AA helper and restricts
candidates to account-confirmed access. Observed models outside that selection
cannot become recommendations. Catalogs cannot verify supported effort levels
or remaining quota. Use exact versioned model IDs where possible: aliases and
inherited effort can change, making old observations less comparable.

Output contains the current choice, observed frontier, sample counts, accepted
fraction, quality intervals, mean resources, resources per accepted task, attempt
counts, evidence references, and qualifying proposals. A proposal includes the
before/after model and effort and an interval for the resource saving. An empty
suggestion list is valid: inspect missing outcomes, insufficient samples and
uncertainty instead of forcing a change. No AA key is needed for personal analysis.

Acceptance rechecks the evidence, current configuration and current selected
catalog; proposals expire after 24 hours. New evidence in that category requires `suggest` again.
Rejection stays recorded for that model pair, role, class and metric until you
`reopen`. Acceptance changes only `.arch-advisor/codex.json` (Codex host) or
`.arch-advisor/claude-categories.json` (Claude host), preserving other lane settings. Explicit
configuration overrides and symlinks are refused. Configuration writes are atomic;
undo refuses to overwrite subsequent edits. Keep generated project preferences
out of version control unless you intend to share them.

Session and verification have no configurable native lane. By default the reference is the most recently used eligible option. Optionally supply `--current
current.json` when suggesting those roles, with e.g.:

```json
{"provider":"codex","model":"gpt-6-luna","effort":"max"}
```

They receive the same evidence criteria. Suggestions for any unsupported route
(e.g. OpenCode implementation) are labelled manual. Accepting one records
`accepted-manual` and tells you what to select; it changes no execution setting.
Session models remain selected by you in the host application.

## What is optimized and why

Default: **less elapsed CLI time without an evidenced loss of acceptance rate**.
Change the resource axis with `--metric tokens`, `api_cost_usd`, or `quota_units`.
For quota, also supply `--quota-key provider:plan:unit`; differing units cannot be
combined. Missing metrics remain unknown, including unreported consumption from
failed/partial invocations. Retries cannot silently discard their missing cost.

The observed Pareto frontier maximizes acceptance rate and minimizes mean total
resources per task. It includes options with complete measurements even after a
single task. The raw frontier is descriptive. Proposals and confidence adjustments use only
options meeting the sample and measurement requirements below.

- At least 10 assessed tasks per option in the last 30 days, within the same
  project, role and task class; every task must have the selected resource metric.
- For a resource saving, require at least equal observed acceptance and a
  positive lower bound on savings across 1,000 deterministic bootstrap resamples.
  The candidate Wilson lower bound minus the baseline upper bound must be at
  least `-quality_margin`. When both have perfect acceptance use the exact
  one-sided binomial lower limit against 100% baseline acceptance. Adjust for
  eligible option and difficulty counts. A significantly better acceptance rate can also qualify
  when the resource saving lower bound is nonnegative.

Default nominal confidence is 95%. Advice allows uncertainty of 10 percentage
points for routine tasks and 5 for other roles. With two options at 40/40, the
lower bound on the acceptance difference is about −8.8 points. This can support
routine advice with clear savings. Two sets of 10/10 cannot. Use
`--quality-margin 0` for strict comparisons. The optional auto-adjust mode
requires a nonnegative quality bound and exact configured baseline even if a
looser margin is selected for advice. Other controls include `--min-samples`,
`--days` and `--confidence`.

This is a conservative observational screen, not a trained router or a causal
experiment. Task difficulty, test quality, correlated work, repeated analyses
and changes in the repository can bias results; the intervals do not provide
sequential-testing guarantees. Prefer comparable tasks and independent outcomes.
It learns from models you actually use, without launching paid exploration or
claiming to know how untried models would perform. AA stays a separate cold-start
reference; its scores are not mixed with your acceptance rates.

Tokens measure workload, not subscription allowance. Claude-reported dollar
costs are API-price estimates; AA prices are benchmark costs. Neither represents
your subscription bill. Codex usage events provide tokens but no reliable
per-task subscription quota. OpenCode normalized terminal usage can provide
`usage.opencode.allowance` for Go, kept under a provider/plan-specific unit key.
The helper never infers task quota from shared account-wide reset counters.
No adapter polls remaining allowances, changes subscriptions or schedules work
around resets in this version.

## Optional auto-adjust

```sh
python3 /path/to/plugin/scripts/adaptive.py auto-adjust status
python3 /path/to/plugin/scripts/adaptive.py auto-adjust enable --acknowledge
python3 /path/to/plugin/scripts/adaptive.py auto-adjust disable
```

Off by default, scoped to this project and host. Enabling prints a warning and
requires `--acknowledge`. When enabled, **running `suggest` can change a supported
project lane**, using that command's evidence policy and subscription selection.
It prints another warning and applies at most one qualifying proposal. Rejected
proposals, manual routes and offline `--catalog` snapshots are never auto-applied.
There is no daemon or scheduled polling; collect/feedback never change models.
Use `undo` for an applied proposal, or disable to prevent future automatic changes.

## Other executions and local storage

Wrap a CLI that emits terminal usage JSON on stdout; stdin, stdout, stderr and
exit status are preserved. Claude needs JSON output and Codex needs `--json`.
Do not wrap an already instrumented plugin lane (that would count it twice).

```sh
python3 /path/to/plugin/scripts/adaptive.py capture --role verification --provider codex --model gpt-6-luna --effort max --context python-unit-tests -- codex exec --json --model gpt-6-luna -c model_reasoning_effort=max --sandbox read-only -
```

Alternatively `record observation.json` imports one normalized observation:

```json
{
  "id": "unique-run-id",
  "task_id": "issue-42-tests",
  "role": "verification",
  "context": "python-unit-tests",
  "provider": "codex",
  "model": "gpt-6-luna",
  "effort": "max",
  "exit_code": 0,
  "duration_seconds": 42.5,
  "tokens": 18200,
  "api_cost_usd": null,
  "quota_units": null,
  "usage_source": "manual"
}
```

Duplicate run IDs are refused. Imports are user-supplied evidence, not independent
verification. Optional `quota_key` is required when quota units are supplied.
The collector only extracts numeric terminal usage events; unknown event formats
remain unknown. Stdout still reaches the caller, but is not persisted by this
feature. Dry-runs and plugin smoke probes do not collect observations.

SQLite data stays at `$ARCH_ADVISOR_STATE_DIR/history.sqlite3`, otherwise
`$XDG_STATE_HOME/arch-advisor/history.sqlite3`, otherwise
`~/.local/state/arch-advisor/history.sqlite3`. The database has mode 0600. It stores
identifiers, timings, numeric metrics, outcomes, evidence references, decisions
and prior lane configuration for undo. Workspace paths are hashed for grouping.
Nothing is uploaded. `ARCH_ADVISOR_TELEMETRY=0` disables automatic collection;
explicit imports and feedback remain available. The rolling analysis window does
not delete old records. Close plugin commands and remove the database to erase
history, decisions and auto-adjust policies; this does not undo project settings.
