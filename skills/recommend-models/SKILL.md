---
name: recommend-models
description: Suggest models for the user's Claude, Codex and optional OpenCode Go access using live Artificial Analysis intelligence versus cost-per-task Pareto data. Use for model selection and subscription-aware candidate comparisons, without changing execution lanes.
---

Use `python3 ../../scripts/adaptive.py --cd PROJECT report` (resolve the path
from this skill) for cached account-aware comparisons. Inspect `evaluations.new`,
`evaluations.roles`, category `evaluation` and refresh status. Use `catalog` for
model-specific effort lists and `refresh` for an explicit update without inference.
Give verified local recommendations priority. Label AA-only proposals as trials,
include the ID, route, sample counts and unknown local gains. Only an explicit
decision authorizes `accept ID` or `reject ID` through the same helper.
For a dynamic Claude project picker use the helper's `configure --context CLASS`
in a terminal. In chat, show cached Codex IDs and the chosen model's supported
efforts. Keep the static `/config` and session choices separate.

Resolve `../../scripts/recommend.py` relative to this file. The helper needs
Python 3.10+ and an AA API key. It checks `ARTIFICIAL_ANALYSIS_API_KEY` first, then
macOS Keychain or, on other platforms, `~/.config/arch-advisor/aa-api-key`; reuse any without prompting. Never ask for a key in chat. The
terminal prompts invisibly only when none has one, and on macOS saves the key
in Keychain after a successful AA fetch. Other platforms save it to
that file, readable only by the user. Never read or print the file. Never put credentials in preference files or command-line arguments.

Ask which services the user has: Claude ✓/✗, Codex ✓/✗, OpenCode Go ✓/✗. Reuse
answers already provided. OpenCode means Go here, not arbitrary connected API providers.
For an interactive terminal, `python3 <helper>` asks the questions and remembers
the choices. In chat/headless tools pass them explicitly:

```sh
python3 <helper> --providers claude codex --json
```

Present the returned `lane_recommendations` as a table: component, role, model
with AA effort, provider/model ID, invocation and routing guidance. All active
subscriptions compete for EVERY role. Never
restrict a role to a fixed provider. EVERY role picks the cheapest model
meeting its minimum general-intelligence percentile: session P90, routine P70,
complex P75, review P80, verification/tests P75 and escalation P90 by default. Efforts `max`
and above are shown but never suggested; never present one as the best choice. Use `--min-percentile ROLE=0..100` to override a
floor explicitly; repeat for several roles. These are advisor defaults, not
OpenRouter tiers or official AA coding percentiles. They use nearest-rank
percentiles across all valid AA Intelligence Index entries (including effort
variants), before subscription filtering. Show the percentile AND its raw score
cutoff. If a role has no qualifying model, preserve that result without lowering
the bar or inventing a substitute. Models may repeat; review uses a fresh context. Include the fifth `verifier` role:
it runs tests, validates acceptance criteria and checks regressions after
implementation. `--min-percentile verification=80` adjusts its floor. Its route
is manual until a dedicated executor exists; do not claim tests ran from a recommendation.
The `--host` option only labels current plugin route support; it never filters
rankings. Preserve manual/unsupported route labels rather than claiming an agent
can execute them. The helper also returns the frontier and global suggestions. Retain exact model names including effort, AA IDs, source/date and
access routes. The global balanced point in JSON is only a comparison reference;
role selection uses minimum quality then minimum cost, not maximum score alone. Attribute data to https://artificialanalysis.ai/.

The helper matches catalog model IDs/names exactly apart from punctuation and
reasoning labels. It reports unmatched models and skips missing metrics. Do not
invent matches for Free, Contributor, Preview or differently dated releases.
Public catalogs do not prove account entitlement. If the user supplies their
available model IDs, put a provider-to-ID-list mapping in a temporary JSON file
and pass `--available <file>` to restrict candidates. Keep the file to model IDs,
never credentials. No model invocation is needed to make recommendations.

Each `access` and `unmatched` entry carries `catalog` facts from models.dev: list
prices per 1M tokens, long-context tiers, context window, release date and efforts.
Show them as supporting data with `catalog_source`; they never change the ranking.
Null means unknown, not free. Mention recent unmatched models as unbenchmarked.

`task_recommendations` compares models per kind of work. Ask what the user mainly does,
then lead with that row. Never compare scores across rows. The coding row picks a model,
not an effort (`effort_compared` is false): say which effort and harness were tested. For
the other AA indexes the cost is a proxy, and `unscored` names leading variants with no
score. If the coding row is missing, say so. When it disagrees with a role suggestion for
an implementer, show both.

AA API costs are benchmark reference costs, not the user's subscription bill,
Go quota consumption or an estimate of remaining usage. The general Intelligence
Index is not a coding-only score. API failures and absent coverage are limitations,
not grounds to substitute remembered rankings. Local `--data` snapshots must be
labelled as snapshots. Applying model choices is a separate user request; never
put an AA slug directly into execution configuration or change the session model.


For recommendations based on the user's measured outcomes and resource use, use
`adaptive-models`. AA is the cold-start benchmark reference; its role percentiles
are heuristic policy defaults and are not automatically calibrated from usage.
Keep local evidence distinct from AA scores and never substitute benchmark prices
for measured subscription allowance.
