# arch-advisor

This repository contains two independent packages: **Claude Code 6.17.0** at the
repository root and **Codex 1.14.0** under [`codex/`](codex/README.md). The Codex
variant keeps your selected Codex session model and adds routine/complex lanes
plus a second opinion from Codex **or Claude**, configured through a local
terminal menu without inference calls. Each package has its own marketplace and
preferences. The instructions below describe the Claude Code package.

Claude owns architecture, coordination and verification. Codex implements through
configurable routine and complex lanes. A read-only Codex second opinion reviews
each deliverable. Choose your Claude model directly inside Claude Code.

| Component | Role | Default model |
|---|---|---|
| Claude session | Architecture and coordination | Your choice via `/model` |
| `implementer-routine` | Routine implementation through Codex CLI, or the next subscription | Automatic |
| `implementer-complex` | Complex implementation through Codex CLI, or the next subscription | Automatic |
| `second-opinion` | Independent read-only advice and final review through Codex CLI, or the next subscription | Automatic |
| `implementer-escalation` | Security-sensitive changes and tasks that failed twice, written by Claude | Automatic |

The agents' Claude wrappers inherit the session model. The actual models come from
the [automatic choice](#automatic-model-choice) or your saved settings. There is no separate
Claude advisor or pinned Opus reviewer.

This is a fork of [DannyMac180/fable-advisor](https://github.com/DannyMac180/fable-advisor).
Codex models, allowed reasoning efforts and wall-clock caps are resolved at runtime
by `scripts/lane.sh`; explicit task effort overrides saved defaults and is
validated before a call.

## Automatic model choice

No model IDs are fixed in the package. Lanes ship as `auto`:

1. **First run.** The first session (in the background) or lane call reads your account's
   model lists and Artificial Analysis (AA), applies the rules below and stores the result in
   `~/.local/state/arch-advisor/selection.json`. This takes a few seconds, uses no
   inference and shows one notice. Claude Code and Codex share the choice.
2. **Every day, in the background.** The same rules run on fresh data. When a model that
   was not measured before wins a role, or a chosen model or effort leaves your account, the
   whole table is chosen again. One notice shows what changed. `adaptive.py models --undo`
   goes back, and the undone model does not return on its own. It can return when another new
   model wins a role. A new version of the selection rules also chooses again once. Models
   that you saved yourself never change. `ARCH_ADVISOR_REFRESH=0` stops the daily check.

| Kind of work | Runs on | Simple | Standard | Complex | Judged by |
|---|---|---|---|---|---|
| Code | Codex lanes | P50 (routine, `simple`) | P70 (routine) | P75 (complex) | AA Intelligence Index, coding check |
| Code: security, or failed twice (escalation) | Claude | P70 | P90 | P90 | AA Intelligence Index, coding check. Only the newest version of each model family, because subagents take only the family name |
| Final review (second opinion) | Codex or Claude | P70 | P80 | P90 | AA Intelligence Index, coding check |
| Planning | Your session | P70 | P90 | P90 | AA Intelligence Index |
| Analysis and research | Your session | P50 | P75 | P90 | AA Intelligence Index |
| Documents and strategy | Your session | P50 | P75 | P90 | AA Strategy and Ops Index |
| Finance, legal, healthcare, engineering, economics | Your session | P50 | P75 | P90 | The AA index for that subject |

Each cell is a quality floor. The cheapest measured option at or above it is chosen, or a
better one that costs at most 10% more.

The three difficulties do not repeat a choice while another option qualifies. Simple work
takes a cheaper option than standard work. When the standard choice already reaches the
complex floor, complex work takes an option at least 2 points better for at most twice the
cost. If there is none, it takes any better option for at most five times the cost. If there
is still none, the table says `as Standard`.

`models --table` shows one table with the best value across all your subscriptions. Review
has one row per client, because the reviewer should not be the model that wrote the work: the
automatic reviewer avoids the routine lane's model, and the runner moves a reviewer back when
it was the last writer.

- **Coding check.** A model that writes or reviews code must also score above the same
  percentile on Terminal-Bench 4.1. Most models are tested there only at maximum effort, so
  effort and cost still come from AA. If no model passes, or the results are unavailable,
  the AA index alone decides.
- **Missing scores.** When a subject's index did not test the model chosen for analysis,
  that model is used, instead of an older or dearer one that happens to have a score.
- Costs are AA's cost per Intelligence Index task, a stand-in for the other kinds of work.

Efforts `max` and above are never chosen or suggested. Every measured effort competes, so
a better model at a low effort can beat a cheaper model at a high one.

```sh
python3 /path/to/plugin/scripts/adaptive.py models            # current choice
python3 /path/to/plugin/scripts/adaptive.py models --table    # the choice per kind of work and difficulty
python3 /path/to/plugin/scripts/adaptive.py models --update   # choose again from current data
python3 /path/to/plugin/scripts/adaptive.py models --undo     # restore the previous choice
```

Saved user and project settings always win over the automatic choice. Without an AA key,
automatic lanes use your Codex default model and say so. Run `recommend` in a terminal to
add a key.

## Subscriptions and exhausted limits

Say which subscriptions you have, for example "I have Claude, Codex and OpenCode Go", or run:

```sh
python3 /path/to/plugin/scripts/adaptive.py models --subscriptions claude codex opencode
```

Every subscription then competes for each role, and the best option of each one is kept as
an alternate. When the client running a lane reports that its limit is used up:

- The same task continues with the next subscription, and the report names what really ran
  (`LANE_RAN`). The exhausted client is skipped until its reset time, or for one hour when
  that time is unknown.
- Options at or above the quality floor come first. Below it, simple and standard code still
  runs and is marked as below the floor. Complex code and reviews never move to such an option.
- If the first client had already changed files, the next one is told to continue from them.
- Claude and OpenCode can only read and edit files inside the project. They have no shell, so
  the coordinating session runs the tests.
- A model you saved yourself and a resumed thread never switch. They stop and say why.
- Work in your own session cannot move by itself. The routing line names the client to open.

OpenCode runs lanes from version 2.2.6, the first with `opencode run --archived`. Check
`opencode --version`; an older version rejects the call.

Temporary errors such as rate limits (HTTP 429) or overload do not count as exhausted. If a
limit was recorded by mistake, run `adaptive.py models --available-again codex`. The plugin
never turns on paid credits. If "Use balance" is on in your OpenCode account, OpenCode itself
spends that balance after the limit. Free `contributor` models are left out, because they may
train on your data.

## Routing by task

On each prompt, a local hook classifies the task by keywords and may add one line for the
session, such as `code change → implementer-routine (model, effort)`. It costs no model
call and stores nothing. The line comes after your prompt, so cached context stays valid.
Questions, planning, commits and small edits get no line and stay in the session. For a
document or a subject such as finance or legal, the line names the best value across your
subscriptions first, then the choice in this client. Inside a repository, that needs a clear
subject and no word that suggests code.

Delegation of that work is in **log mode**: the session still does the work, and ends its reply
with `Arch Advisor log: ... → would delegate to ...` or `→ would stay here: ...`. Nothing is
delegated and the plugin stores no log; the lines stay in the client's own transcripts. They
show whether the guesses are good enough to delegate for real in a later version.

Difficulty is guessed from the prompt too: "a short memo" or "summarise" suggests simple work;
negotiations, audits, forecasts or migrations suggest complex work, and win over the rest. The line also gives the
choice for the other levels, so the session can correct a wrong guess. For lanes, pass
`--difficulty simple|standard|complex`; it changes only automatic lanes. It is advice: your
instructions win. Set `ARCH_ADVISOR_ROUTING=0` to turn it off.

A correction resumes the lane's Codex thread instead of starting again. The runner prints
`CODEX_THREAD_ID`; pass it back with `--resume`. The thread keeps its own model and effort,
because changing either discards its cache. Do not change your session's `/model` or
`/effort` halfway for the same reason: start a new session for a new subject.

## Daily model updates

Normal activity starts a background check at most once per 24 hours across
both clients. It reads CLI model lists without inference and, when a key is available,
fetches Artificial Analysis (AA) benchmarks and the public Terminal-Bench page. Only AA
receives the key. The next hook can show a
proposal ID. No prompt, project history or code is sent. Use
`ARCH_ADVISOR_REFRESH=0` to disable background checks and benchmark notices.
`ARCH_ADVISOR_TELEMETRY=0` disables automatic collection; model checks and
model-choice notices continue.

Run these from the project with the relevant installed package path.

```sh
python3 /path/to/plugin/scripts/adaptive.py refresh
python3 /path/to/plugin/scripts/adaptive.py catalog
python3 /path/to/plugin/scripts/adaptive.py report --context general
python3 /path/to/plugin/scripts/adaptive.py accept ID
```

Check `evaluations.new`, `evaluations.roles` and each category's `evaluation`
before deciding. Use `reject ID`, `reopen ID` or `undo ID` with the same helper.
AA proposals invite evaluation. AA prices are benchmark API costs per task.
Local quality, time and quota gains need separate evidence. Only explicit
acceptance writes a supported project lane. Direct turns, session choices and
verification stay manual. See [daily checks](codex/ADAPTIVE.md#daily-catalog-and-benchmark-decisions).

## Personal usage and change suggestions

Run `python3 /path/to/plugin/scripts/adaptive.py doctor --inspect` from your
project. Check both hosts for recent writes, coverage, Claude sign-in and Codex
hook trust. Omit `--inspect` for offline diagnostics. Compare difficulty segments,
first-pass results, median and P90 times, retries and savings using `report`.

After updating, restart Claude Code or open a new Codex thread. Review and
trust the Arch Advisor hooks in Codex (`/hooks` or Settings → Hooks). With hooks
enabled, regular conversations and plugin workers contribute separate local
measurements. Run `python3 /path/to/plugin/scripts/adaptive.py report` in the
project for timing, token coverage and verified recommendations by category.
Within 24 hours in the same project and session, `It worked! Now run the tests`
assesses the previous task and starts a new one. `Não funcionou, tenta novamente`
records a rejection and links the retry. Explicit manual checks take priority.
The report separates acceptance from test results, including recoveries,
inconclusive runs and tasks with no observed tests. Compare coverage and retries
for each model and effort before trying an alternative. Usage includes cache
reads and known costs of failed attempts. Technical results, elapsed time and
matched comparisons across local projects can only suggest a trial. Set
`ARCH_ADVISOR_TELEMETRY=0` before launch to disable collection.

No models change by default. Review each suggestion, then accept or reject it;
accepted native lane changes are scoped to one project and category and can be undone. Optional
`auto-adjust` requires an explicit warning acknowledgment and only runs when you
request suggestions. AA remains the benchmark starting point when local evidence
is insufficient; its percentile settings are not learned from your usage.

See [local collection, evidence policy and commands](codex/ADAPTIVE.md) for all five roles,
feedback, privacy, manual routes and the limits of subscription quota measurement.

## Install

```bash
claude plugin marketplace add rubensousa-uw/arch-advisor
claude plugin install arch-advisor@arch-advisor
```

Requires `jq`, Python 3 for reading native settings, an installed and authenticated Codex CLI (`codex login`), and
access to the configured models. For consultation timeouts on macOS, install
coreutils (`gtimeout`); without `gtimeout` or `timeout`, the helper warns and
runs without a wall-clock cap. Restart Claude Code after updating the plugin
so it discovers the new agent. Select your session model with `/model`.

## Update an existing installation (Ubuntu)

Update the marketplace and the existing plugin from a terminal:

```bash
claude plugin marketplace update arch-advisor
claude plugin update arch-advisor@arch-advisor
```

Restart Claude Code once to load version 6.17.0 and the native settings. Ubuntu uses
`timeout` from `coreutils`; no Homebrew is needed. If dependencies are missing:

```bash
sudo apt update
sudo apt install jq python3 coreutils
```

## Choose models and default effort

Requires **Claude Code 2.1.271 or later** for native plugin pickers. Check
`claude --version`; update Claude Code first if needed with `claude update`.

For a dynamic project menu, ask `arch-advisor:adaptive-models` to show the
account catalog or run `python3 /path/to/plugin/scripts/adaptive.py configure --context general`
in a terminal. Confirming Save writes only the selected project's Claude category.

Inside Claude Code, open **`/config`** and find the **arch-advisor** option rows.
There is a model field and a default effort list for **Routine**, **Complex** and
**Second opinion**. These are native
Claude Code controls: changing a value does not prompt a model, spend inference
tokens, or run a conversational skill. `/arch-advisor:configure` has been removed.

- Model: leave `default` for the automatic choice, or type any model ID to pin it.
  `scripts/adaptive.py catalog` lists the IDs in your account. IDs saved by earlier
  versions keep working, and so does `custom` with the custom model ID field.
- The static effort list includes `none`, `minimal`, `low`, `medium`, `high`, `xhigh`,
  `max`, `ultra` and `persistent`. Choose a level shown by `scripts/lane.sh list`
  for your model, or `inherit` for the global Codex default.
- `default` keeps a setting from an older `lanes.json` if you have one; otherwise it
  uses the automatic choice. A pinned model with effort `default` inherits Codex's effort.

Claude Code stores the non-sensitive fields under
`pluginConfigs["arch-advisor@arch-advisor"].options` in user `settings.json`.
The runner reads those saved values on every invocation; changes apply to the
next Codex call and survive plugin updates. They are local to this machine.
Choose the Claude session model/effort separately with `/model` and `/effort`.

You can also inspect or set these same native values from the terminal, without
using a model:

```bash
claude plugin configure arch-advisor@arch-advisor --json
claude plugin configure arch-advisor@arch-advisor --values-stdin <<'OPTIONS'
{"routine_model":"default","routine_effort":"default","complex_model":"YOUR-MODEL-ID","complex_effort":"high"}
OPTIONS
```

Omitted options keep their saved values. Choices do not prove API/account access
or accepted model efforts; runtime validates against the lane allowlist and
reports API failures. Empty/invalid custom IDs fail before Codex starts.

Explicit task `REASONING` overrides the effective saved effort. `inherit` removes
the lane default for that invocation. The smoke probe uses the saved effort when
present; otherwise it probes the first declared rung.

`ARCH_ADVISOR_CONFIG` and project `./.arch-advisor/lanes.json` overrides take
priority over the native user preferences. `scripts/lane.sh list` shows the
base configuration, effective model/effort and native settings source; a project
or explicit override shows no applied native settings. Legacy user preferences
still supply timeouts/allowlists and any model/effort set to `default`.

Use `arch-advisor:second-opinion` for advice. `arch-advisor:2nd-advisor` remains a
compatible alias with the same read-only sandbox and stable stored lane key.

If you previously used the 6.2.0 Claude reviewer, this version does not use its
obsolete generated agents; there is no separate Claude reviewer in the workflow.

Native picker reference: [Claude Code user configuration](https://code.claude.com/docs/en/plugins-reference#user-configuration).

## Automatic model suggestions (Artificial Analysis)

Ask for `arch-advisor:recommend-models`, or run the following from this checkout
(in an installed plugin, use its absolute `scripts/recommend.py` path):

```sh
python3 scripts/recommend.py
```

The terminal asks which services you have, with ✓/✗ defaults: **Claude**, **Codex**,
and **OpenCode Go**. Successful interactive runs remember those choices in
`$XDG_CONFIG_HOME/arch-advisor/recommendations.json` (default
`~/.config/arch-advisor/recommendations.json`), shared by the two packages.
The selected access routes are the only saved settings. Lane and session models
are never changed, and no inference calls are made.

Create a free [AA API key](https://artificialanalysis.ai/api-key-management-redirect).
The helper first uses `ARTIFICIAL_ANALYSIS_API_KEY`, then the macOS Keychain or,
on other platforms, the file `~/.config/arch-advisor/aa-api-key`.
It only prompts invisibly if neither has a key. On macOS, a prompted key is saved
after a successful AA fetch under service `arch-advisor.artificial-analysis`,
account `api-key`, and reused across both packages and future runs. It is never
written to preferences or command-line arguments. If the Keychain is locked,
unlock it; the helper reports the error rather than asking for the key again.
To replace a saved key, delete that item in Keychain Access and rerun, or override
it with the environment variable. On other platforms, a prompted key is saved to the
file after a successful AA fetch, readable only by your user. Both packages use it, whatever
terminal starts them. The file holds only the key, as plain text; the helper refuses it when
other users can access it. To replace the key, delete the file and rerun. For scripts or the conversational skill, supply access explicitly:

```sh
python3 scripts/recommend.py --providers claude codex opencode --json
```

On macOS, Python automatically uses `/etc/ssl/cert.pem` if its default CA file and
directory are missing. Existing trust stores and explicit `SSL_CERT_FILE` or
`SSL_CERT_DIR` settings take priority. HTTPS verification stays enabled.

The report starts with a setup table: component, role, suggested model with the
exact AA effort variant, catalog model ID, invocation and routing guidance.
All models from the selected active subscriptions compete for **every role**.
Codex only means Codex candidates only; Claude + Codex
means the union; enabling OpenCode Go adds its candidates too.

| Component | Minimum general-intelligence percentile |
| --- | --- |
| Session | P90 |
| `implementer-routine` | P70 |
| `implementer-complex` | P75 |
| `second-opinion` | P80 |
| `verifier` (verification/tests) | P75 |
| `implementer-escalation` | P90 |

For every role, choose the **cheapest model meeting the quality floor**. Efforts `max` and
above appear in the comparison but are never suggested, so a pick can sit off the frontier.
This adapts the minimum-quality/lowest-price idea from the
[OpenRouter Pareto Router](https://openrouter.ai/docs/guides/routing/routers/pareto-router);
it does not call OpenRouter or use its curated coding tiers. The defaults above
are advisor policies, not validated task-specific requirements or AA endorsements.
Override them explicitly, for example:

```sh
python3 scripts/recommend.py --min-percentile routine=40 --min-percentile complex=80
```

The last role, `verification`, runs tests, checks acceptance criteria and looks
for regressions after implementation, reporting evidence separately from the code
review. Adjust its floor with `--min-percentile verification=80`. Its model is
selected by the same Pareto/cost rule across active subscriptions. There is no
dedicated verifier execution agent yet, so the table marks this route for manual use.

Percentiles use the nearest-rank method across **all AA entries with a valid
general Intelligence Index**, including effort variants and entries without cost
measurements, before filtering subscriptions. P75 is the score at rank
`ceil(0.75 * N)` in the sorted population; P0 uses its minimum. Ties share a cutoff.
These are locally calculated intelligence percentiles, not official AA coding
percentiles or success probabilities. New benchmark entries can move the cutoff.
The table shows both the percentile and the raw AA score required. Changing active
subscriptions changes the candidates, not the quality bar for that AA snapshot.

No qualifying accessible model means **no suggestion for that role**; the helper
never silently lowers the floor. Role overrides apply to that invocation and are
not saved. Models may repeat; review independence requires a separate context.
Suggestions are not applied automatically. Confirm model/effort support before use.

`--host claude` (this entrypoint's default) or `--host codex` labels which current
plugin routes can execute a suggestion. It never changes the ranking. If the
winning provider has no route for that role, the table marks manual use instead
of replacing it with a lower-ranked model. Automatic lanes can run OpenCode Go; see
[Subscriptions and exhausted limits](#subscriptions-and-exhausted-limits).

Every run fetches all pages of the [AA v2 free model endpoint](https://artificialanalysis.ai/api/v2/openapi)
and the current [models.dev catalog](https://models.dev/). `opencode` means the
`opencode-go` catalog, not OpenCode Zen or every provider usable in OpenCode.
Claude/OpenAI catalog membership is **not proof of Claude Code/Codex subscription
access**. To restrict to account-confirmed catalog IDs, use `--available access.json`:

```json
{"claude": ["claude-haiku-5-5"], "codex": ["gpt-6-luna"], "opencode": ["deepseek-v4.1-flash"]}
```

The report also lists models.dev facts for each frontier model: list prices
(input, cache read and output), long-context prices, context window, release date and
documented efforts. Catalog models without an exact AA match are shown separately,
newest first. These facts never affect the ranking. Missing values appear as `—`, and
an AA effort that models.dev does not document is flagged.

Include a list for every selected provider. Names and punctuation are matched
conservatively, retaining AA effort variants and using exact release slugs before
display names. Unknown matches are reported instead of guessed. Model IDs for
execution come from the catalog, not from AA slugs.

The filtered Pareto frontier maximizes the **AA Intelligence Index** and minimizes
**AA cost per Intelligence Index task**. A candidate is excluded only when another
is at least as capable and no more expensive, with one strict improvement. Ties
remain. For comparison only, JSON also retains three points below maximum effort: cheapest, highest score, and a
balanced point minimizing equal-weight squared distance to the ideal after
normalizing both axes to the frontier's ranges. This balance is our heuristic,
not an AA ranking, and does not select the role suggestions. Selection minimizes
cost subject to the quality floor; cost ties prefer higher intelligence, then AA ID.

Costs are **API benchmark reference costs**, not subscription charges, remaining
quotas or OpenCode Go allowance consumption. The Intelligence Index is general,
not coding-only; the deprecated Coding/Agentic indexes are not used. Missing or
invalid intelligence/cost data is excluded. Authentication, rate-limit, malformed
data and pagination failures stop the comparison rather than use old rankings.
The output includes AA attribution, index version, retrieval time, exclusions
and unverified access/region/privacy caveats. The Terminal-Bench page is
read live; no leaderboard copy or historic price list is bundled.

For reproducible offline analysis, `--data complete-aa.json --catalog models.json`
accepts snapshots and labels the report accordingly. The AA JSON must use the
v2 envelope with all models in one page (`page: 1`, `total_pages: 1`,
`has_more: false`). `retrieved_at` is the time the helper read the data, not proof
of snapshot freshness. The Codex package also exposes `advisor.py recommend`
and **Suggest models (Artificial Analysis)** in its existing `configure` menu.

### Best model by kind of work

One index cannot describe every job, so the report also compares your models per kind of
work. Each row has its own benchmark and its own P75 floor; compare scores within a row only.

| Work | Benchmark | Cost used | Compares efforts |
| --- | --- | --- | --- |
| Coding | [Terminal-Bench 4.1](https://www.tbench.ai/) | Measured cost per trial | No |
| Planning and general work | AA Intelligence Index | AA cost per task | Yes |
| Strategy, finance, legal, healthcare, engineering, economics | AA capability indexes | AA Intelligence Index cost, as a proxy | Yes |

Most coding results exist only at a model's highest effort: use that row to pick a model,
not an effort. Claude and Codex models count only when run in Claude Code or Codex;
OpenCode Go models use whichever CLI was tested, which is shown. AA's Engineering Index
covers engineering disciplines, and only 15% of it measures coding.

Role suggestions still use the general index, so check the coding row before choosing an
implementer model. Coding results are read live from the public leaderboard page. If that
page changes or is offline, the row is omitted with a note. Runs with `--catalog` skip it
unless `--coding page.html` gives a saved copy.

## Advanced lane configuration

Run `scripts/lane.sh list` to see the effective configuration. The first existing
configuration wins:

| Priority | Location | Scope |
|---|---|---|
| 1 | `$ARCH_ADVISOR_CONFIG` | Explicit override |
| 2 | `./.arch-advisor/lanes.json` | Current project |
| 3 | `~/.claude/arch-advisor/lanes.json` (or under `CLAUDE_CONFIG_DIR`) | All projects |
| 4 | Plugin `config/lanes.json` | Defaults |

Native controls preserve unrelated settings. For advanced manual
configuration, copy the default file to the desired scope and edit it. Keep all three lane
entries; adding a lane also requires an agent definition under `agents/`.

```json
"2nd-advisor": {
  "agent": "second-opinion",
  "model": "gpt-6.3-astra",
  "default_effort": "high",
  "efforts": ["low", "medium", "high", "xhigh", "max"],
  "timeout_seconds": 900
}
```

Shipped lanes use the discovered efforts for each model, falling back to
`low`, `medium`, `high`, `xhigh` and `max` for custom or undiscovered IDs.
Explicit lane files restrict the discovered choices to their declared efforts.
`efforts: null` means undeclared. When neither a task effort nor a saved default
exists, callers omit the flag and report that Codex used its own default. An
explicit or saved effort is rejected before any Codex call when the allowlist is
null; declare the rungs to enable it. A
requested effort is never silently dropped. Account access and accepted efforts should be checked
with a live smoke test if needed. Smoke tests use inference.

`ARCH_ADVISOR_CONFIG` and project configurations take priority over native user
preferences. Use `lane.sh list` in the target workspace to check the actual
model and effort before running.

## Use the second opinion

Ask Claude to use `arch-advisor:second-opinion` on a decision, or activate
`arch-advisor:orchestration` for the complete architect workflow. For example:

> Use arch-advisor:second-opinion to review this plan. Workspace: /absolute/path/to/project.
> Check the API contract and migration risk. REASONING: high. Do not change files.

The second advisor reads referenced files and returns its verdict through:

```bash
scripts/second-opinion.sh --cd /absolute/path/to/project --effort high <<'QUESTION'
Review the proposed migration against docs/plan.md and the current schema.
Return the decisive risks and missing evidence. Do not change files.
QUESTION
```

The helper resolves the `2nd-advisor` lane relative to the target workspace,
validates the effort, passes the prompt through stdin, and uses the shared
`scripts/run-lane.sh` to run `codex exec`
with `--sandbox read-only` and approvals disabled. Temporary prompt and result
files are removed afterwards. No code change is expected from this lane, so an
unchanged diff is a successful consultation rather than an implementation refusal.
Missing CLI, invalid configuration, unavailable models and timeouts are reported
explicitly; the Claude wrapper never silently substitutes its own advice.

Consult second-opinion for significant decisions or persistent failures. At the
end of each deliverable, obtain its review before reporting done. Supply the
goal, constraints, workspace, paths, diff/base reference and verification
evidence. The Claude session evaluates the findings, verifies fixes and reports
any disagreement or unavailable review.

Routine and complex agents use the same runner with `workspace-write`
sandboxes. Every implementation delegation must explicitly supply
`WORKSPACE: /absolute/path/to/project`; a missing workspace is a blocker. The
runner enters it before resolving overrides and uses it for Codex `--cd`. The
second-opinion advisor never implements. The optional official Codex plugin can
add specialized review commands, but is not required for the second advisor.

## Validate

Without inference calls:

```bash
scripts/lane.sh list
scripts/lane.sh validate routine high
scripts/smoke.sh --dry-run
python3 -m unittest discover -s tests -v
claude plugin validate .
```

The smoke test is a minimal capability probe: it checks model access,
authentication and one effort per lane (uses tokens). It uses the shared runner
in read-only mode, applies the configured timeout when a timeout binary exists,
and requires both exit status 0 and an exact `OK` in the final-message file. It
does not verify implementation edits, advisory verdicts or all effort levels.
Run it against the intended workspace:

```bash
scripts/smoke.sh --cd /absolute/path/to/project
scripts/smoke.sh second-opinion --cd /absolute/path/to/project --effort high
```
