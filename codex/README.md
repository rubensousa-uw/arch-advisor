# Arch Advisor for Codex — 1.14.0

The Codex session coordinates architecture, specifications, verification and
acceptance. Choose its model and effort in Codex itself. The packaged workflow
delegates implementation to two Codex CLI lanes and obtains a read-only second
opinion from **Codex or Claude**.

| Component | Factory model | Factory effort |
|---|---|---|
| Codex session | Your session choice | Your session choice |
| Routine | Automatic | Automatic |
| Complex | Automatic | Automatic |
| Second opinion, Codex | Automatic | Automatic |
| Second opinion, Claude | Automatic | Automatic |

The selected second-opinion provider initially is Codex. Both provider choices
are saved separately, so switching to Claude and back preserves each model and
effort. Claude aliases such as `opus` move; use a full model ID to pin a version.
A Codex review has a fresh context but belongs to the same model family as the
coordinator. Claude provides a cross-provider review.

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

The stored choice also has an escalation role, which only the Claude Code package uses.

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
session, such as `code change → advisor.py run routine (model, effort)`. It costs no model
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
verification stay manual. See [daily checks](ADAPTIVE.md#daily-catalog-and-benchmark-decisions).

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

See [local collection, evidence policy and commands](ADAPTIVE.md) for all five roles,
feedback, privacy, manual routes and the limits of subscription quota measurement.

## Add to Codex

Requires Python **3.10+**, an authenticated Codex CLI and access to the selected
Codex models. The Claude option additionally requires an authenticated Claude
Code CLI with `--safe-mode`, `--restricted` and `--permission-prompts` support.
Update Claude Code if its CLI rejects these flags. No API SDK or separate API key
is required by this plugin; each CLI uses its own configured authentication and
billing. On Ubuntu, Python 3 is available through apt, without Homebrew.

For a recent Codex CLI with plugin marketplace/add commands:

```sh
codex plugin marketplace add rubensousa-uw/arch-advisor --ref main
codex plugin add arch-advisor@arch-advisor-codex --json
```

The first command reads `.agents/plugins/marketplace.json`; the Claude Code
catalog remains separately in `.claude-plugin/marketplace.json`. The second
command returns `installedPath`. Restart Codex or open a new chat to discover
the skills. In the desktop plugin directory, choose the **Arch Advisor — Codex**
marketplace and the **Arch Advisor for Codex** plugin when using the UI instead.

This is GitHub marketplace distribution, not publication in OpenAI's universal
public plugin directory. For local development you can instead add the repository
directory with `codex plugin marketplace add /absolute/path/to/arch-advisor`.
The installed `codex/` package is self-contained and does not need the repository's
Claude scripts or settings.

## Configure directly, without a model

Use the `installedPath` returned at installation. For version 1.14.0 and the
default Codex home:

```sh
ADVISOR_RUNNER="$HOME/.codex/plugins/cache/arch-advisor-codex/arch-advisor/1.14.0/scripts/advisor.py"
python3 "$ADVISOR_RUNNER" configure
```

Run this in an interactive terminal. Use **↑/↓ and Enter** to select Routine,
Complex or Second opinion, the provider (second opinion only), the model and
default effort. `auto` uses the automatic choice. `custom` accepts a future model ID without updating the plugin.
`inherit` omits the effort flag so that the chosen CLI applies its own default.
Choose **Save and exit** to persist the selections. Cancel/Esc/Ctrl-C discards
pending changes. Dumb terminals use numbered choices.

The menu reads/writes a normal preferences file and makes **no model calls**.
It does not expose a conversational configure skill or pretend to add Claude's
`/config` controls to Codex. OpenAI does not import Claude `userConfig` pickers.

Inspect the effective configuration from the intended workspace:

```sh
python3 "$ADVISOR_RUNNER" show --cd /absolute/path/to/project
python3 "$ADVISOR_RUNNER" show --cd /absolute/path/to/project --json
```

For exact noninteractive settings, with no inference:

```sh
python3 "$ADVISOR_RUNNER" set routine --model auto --effort auto
python3 "$ADVISOR_RUNNER" set complex --model YOUR-MODEL-ID --effort high
python3 "$ADVISOR_RUNNER" set second-opinion --provider claude --model opus --effort high
python3 "$ADVISOR_RUNNER" set second-opinion --provider codex --model auto --effort auto
```

Omitted fields keep their saved values. Neither menu nor `set` changes the Codex
session model or effort. Choosing a model/effort does not prove account access
or API acceptance. Failures are reported instead of substituting another model.

## Automatic suggestions from Artificial Analysis

Choose **Suggest models (Artificial Analysis)** in `configure`, run
`python3 "$ADVISOR_RUNNER" recommend`, or ask for `$arch-advisor:recommend-models`.
The terminal asks **Claude ✓/✗, Codex ✓/✗, OpenCode Go ✓/✗**, then fetches live AA
data and prints a table for the session, routine implementation, complex
implementation, independent review and verification/tests, with model/AA effort, invocation and
routing guidance. No inference is used and no lane or
session model is changed. Recommendations are independent of pending menu edits.

This optional feature needs a free [AA API key](https://artificialanalysis.ai/api-key-management-redirect).
The helper checks `ARTIFICIAL_ANALYSIS_API_KEY`, then macOS Keychain or, on other
platforms, the file `~/.config/arch-advisor/aa-api-key`, and prompts
invisibly only if neither has a key. On macOS, a prompted key is saved after a
successful AA fetch and reused by both packages (service
`arch-advisor.artificial-analysis`, account `api-key`). Keys never enter preferences
or process arguments. Unlock a locked Keychain; to replace a key, delete that item
in Keychain Access and rerun, or override with the environment variable. On other
platforms, a prompted key is saved to the file after a successful AA fetch, readable only by
your user. The file holds only the key, as plain text; the helper refuses it when other users
can access it. To replace the key, delete the file and rerun. Noninteractive usage:

```sh
python3 "$ADVISOR_RUNNER" recommend --providers claude codex opencode --json
```

On macOS, the helper automatically loads `/etc/ssl/cert.pem` when Python has no
default CA file or directory. Existing certificates and explicit `SSL_CERT_FILE`
or `SSL_CERT_DIR` settings take priority; HTTPS verification remains enabled.

All active subscriptions compete for every role:
Codex only uses Codex candidates; Claude + Codex uses both; OpenCode Go joins when
selected. Every role picks the **cheapest model above its quality floor**, below maximum effort:
session P90, routine P70, complex P75, review P80, verification P75, escalation P90 by
default. Efforts `max` and above are never suggested. This adapts the idea from
[OpenRouter Pareto Router](https://openrouter.ai/docs/guides/routing/routers/pareto-router),
without calling OpenRouter or importing its coding tiers. Override per invocation
with `--min-percentile routine=40 --min-percentile complex=80` (0–100).

The last role, `verifier`, runs tests, validates acceptance criteria and checks
regressions after implementation. It uses the same active-subscription Pareto
selection; override with `--min-percentile verification=80`. It is separate from
read-only review and currently marked for manual use: no dedicated executor is added.

The helper calculates nearest-rank percentiles across all valid general Intelligence
Index entries in the AA response, including effort variants and entries missing
costs, before subscription filtering. The output shows both the percentile and raw
score cutoff. These defaults are advisor policies; the percentiles are not official
coding ranks or success probabilities. A missing qualifying model leaves a role
without a suggestion, never an automatic downgrade. Models may repeat; review
uses a separate context. Threshold overrides are not persisted.
`--host codex` (default) or `--host claude` only labels current execution support;
it never filters rankings. A winning provider without a native route is marked
for manual use, including OpenCode Go. JSON retains the global recommendations and adds
`lane_recommendations`; suggestions are not applied automatically.

Only interactive access choices are saved, in
`$XDG_CONFIG_HOME/arch-advisor/recommendations.json` (default `~/.config/arch-advisor/recommendations.json`).
The helper uses the AA v2 `/language/models/free` endpoint and models.dev's
`anthropic`, `openai`, and `opencode-go` catalogs. Catalog membership does not prove
subscription entitlement. Restrict to confirmed model IDs with `--available file.json`,
for example `{"claude":["claude-haiku-5-5"],"codex":["gpt-6-luna"]}` for those
two selected services. OpenCode means Go here, not arbitrary connected providers.

The report also lists models.dev facts for each frontier model: list prices
(input, cache read and output), long-context prices, context window, release date and
documented efforts. Catalog models without an exact AA match are shown separately,
newest first. These facts never affect the ranking. Missing values appear as `—`, and
an AA effort that models.dev does not document is flagged.

AA costs are **benchmark API costs, not your bill or Go allowance usage**. The
score is the general Intelligence Index, not a coding-only score. Missing scores
or costs are excluded; unmatched model IDs are reported, not guessed. Exact
effort variants are retained, but CLI support, account access, quotas, regions
and privacy eligibility still need confirmation. The global balanced point in JSON
is a comparison reference only; role selection minimizes cost above a quality floor.
Cost ties prefer higher intelligence, then AA ID. AA attribution, date, index version
and limitations accompany output.

`--data complete-aa.json --catalog models.json` runs without network or a key and
labels the result as a snapshot. AA data must be a complete v2 single-page
envelope; its read timestamp does not establish freshness. API failures never
fall back to remembered rankings. All recommendation files are inside this
package; the Claude package calls the same implementation through a thin entrypoint.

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

## Preferences and overrides

Partial JSON configurations merge in this order, with later fields winning:

1. Package `config/defaults.json`.
2. `$CODEX_HOME/arch-advisor/config.json`, or `~/.codex/arch-advisor/config.json`.
3. Target workspace `.arch-advisor/codex.json`.
4. `$ARCH_ADVISOR_CODEX_CONFIG`, when set. A relative path resolves in the target workspace.

User preferences survive plugin updates and are local to each machine. Claude
Code's `.arch-advisor/lanes.json`, `ARCH_ADVISOR_CONFIG` and native settings are
independent and are not imported. The menu edits user preferences; project and
explicit overrides still take priority. `show` prints all applied sources.
Unknown keys, malformed JSON, invalid model IDs/efforts or missing explicit
config files fail before any inference. Python enforces timeouts on macOS and
Ubuntu without requiring `timeout`, `gtimeout` or Homebrew.

Example project override:

```json
{
  "config_version": 1,
  "lanes": {
    "second-opinion": {
      "provider": "claude",
      "claude": {"model": "opus", "effort": "high"}
    }
  }
}
```

The `configure` menu reads the shared account catalog. Choose **Refresh catalog**
to update it now. Efforts include `none`, `minimal`, `low`, `medium`, `high`, `xhigh`,
`max`, `ultra` and `persistent` when listed by the client. JSON `null` inherits
the provider default. Undiscovered or custom IDs retain the legacy low-to-max list.
Execution validates the selected model and effort, including task overrides.
`timeout_seconds` is an integer from 1 to 86400. Factory caps are 600 seconds for
routine, 1800 for complex and 900 for second opinion.

## Use

In Codex:

> Use $arch-advisor:orchestration to implement this task in /absolute/path/to/project.

> Use $arch-advisor:second-opinion to review this plan. REASONING: high. Do not change files.

The coordinator verifies the implementation and obtains the final second opinion
before reporting completion. Both skills resolve their packaged runner relative
to their own location instead of guessing a checkout/cache path.

Direct second opinion:

```sh
python3 "$ADVISOR_RUNNER" opinion --cd /absolute/path/to/project <<'QUESTION'
Review docs/plan.md and the current API contract. Check migration risk.
Return decisive findings with file:line references and missing evidence.
Do not change files.
QUESTION
```

`--provider claude` or `--provider codex` selects a provider for this call only.
`--effort high` overrides its saved effort, and `--effort inherit` omits the flag.
Implementation uses `run routine` or `run complex`, with a complete specification
on stdin and a required `--cd` workspace. Implementation uses Codex's
workspace-write sandbox; the Codex opinion uses read-only, both without runtime
approval prompts. These limits do not override host or managed policies.

The Claude opinion enables safe/restricted mode, disables customizations, skills,
Chrome and MCP, and exposes only Read/Grep/Glob. It has **no shell, write or
delegation tools**. This is a CLI tool restriction, not an OS sandbox. Give Claude
diffs and test outputs in the question when needed; it cannot run tests itself.

Reports show the actual command, target workspace, provider, configured model,
effort, timeout, CLI exit code and original response. When Claude JSON reports
model usage, the report also displays those model IDs separately. Configured IDs
do not independently prove server-side model identity. Timeouts return 124;
provider failures preserve their exit codes. Missing/invalid final responses
cannot pass as successful advice. CLI failure has no automatic fallback.

## Validate and update

Without inference calls:

```sh
python3 "$ADVISOR_RUNNER" opinion --cd /absolute/path/to/project --dry-run
python3 "$ADVISOR_RUNNER" opinion --cd /absolute/path/to/project --provider claude --dry-run
```

A live minimal capability probe uses tokens and the selected CLI's account:

```sh
python3 "$ADVISOR_RUNNER" smoke --cd /absolute/path/to/project
python3 "$ADVISOR_RUNNER" smoke second-opinion --cd /absolute/path/to/project --provider claude
```

The probe requires CLI exit 0 and an exact final `OK`. It does not verify review
quality, implementation edits or every effort level. All probes are read-only.
Repository regressions use mocked CLIs and isolated profiles:
`python3 -m unittest discover -s tests -v`, from the repository root.

To update an existing **Codex** installation:

```sh
codex plugin marketplace upgrade arch-advisor-codex
codex plugin add arch-advisor@arch-advisor-codex --json
```

Use the returned current `installedPath` for terminal commands after an update;
preferences stay at the same external location. Restart Codex. The existing
Claude Code installation continues to use its own update commands in the root README.

References: [Codex plugin packages and marketplaces](https://developers.openai.com/plugins/build/plugins),
[Claude userConfig migration](https://developers.openai.com/plugins/guides/submit-claude-plugin#replace-claude-userconfig).
