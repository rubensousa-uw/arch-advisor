"""Choose lane models from the account catalog and Artificial Analysis. No model IDs live in code.

The first run stores one choice per role. Later refreshes only suggest a change;
`adaptive models --update` applies it. Saved user and project settings always win.
"""
import json
import os
import re
import sqlite3
import time

import catalog
import recommend

AUTO = "auto"
RETRY = 600
# For almost the same cost, take the better option. Complex work pays more only for a real gain; AA rounds scores to whole points.
NEAR, GAIN, DEARER = 1.1, 2, 2
DEAREST = 5
VERSION = 2
# Work with code has a lane. role: (provider that runs it, benchmark field, floor name).
LANES = {
    "routine": ("codex", "intelligence", "routine"),
    "complex": ("codex", "intelligence", "complex"),
    "second-opinion": ("codex", "intelligence", "second-opinion"),
    "second-opinion-claude": ("claude", "intelligence", "second-opinion"),
    "escalation": ("claude", "intelligence", "escalation"),
}
# The routine lane has a cheaper choice for simple work, and the reviewer a stronger one for complex work.
VARIANTS = {
    ("routine", "simple"): "routine-simple",
    ("second-opinion", "complex"): "second-opinion-complex",
    ("second-opinion-claude", "complex"): "second-opinion-claude-complex",
}
# Other work runs in a session, so each client needs its own choice. kind: (benchmark field, standard floor name).
KINDS = {
    "planning": ("intelligence", "session"),
    "analysis": ("intelligence", "analysis"),
    **{kind: (kind, kind) for kind in ("documents", "finance", "legal", "healthcare", "engineering", "economics")},
}
SUFFIX = {"claude": "", "codex": "-codex"}
LEVELS = {"simple": "-simple", "standard": "", "complex": "-complex"}
IMPLEMENTERS = ("routine-simple", "routine", "complex")
REVIEWERS = ("second-opinion", "second-opinion-complex")
# Never run below the quality floor: no result is better than a weak one here.
STRICT = ("complex", *REVIEWERS)


def name(kind, level, host):
    return kind + LEVELS[level] + SUFFIX[host]


POLICY = {
    **LANES,
    "routine-simple": ("codex", "intelligence", "routine-simple"),
    "second-opinion-complex": ("codex", "intelligence", "second-opinion-complex"),
    "second-opinion-claude-complex": ("claude", "intelligence", "second-opinion-complex"),
    **{name(kind, level, host): (host, field, floor if level == "standard" else kind + LEVELS[level])
       for kind, (field, floor) in KINDS.items() for level in LEVELS for host in SUFFIX},
}
# Older versions share the file and reject roles they do not know, so each generation keeps its own part.
SHARED = (*LANES, "documents")
TASKS = tuple(name(kind, "standard", host) for kind in KINDS for host in SUFFIX if name(kind, "standard", host) not in SHARED)
SUBJECTS = {name(kind, level, "claude"): level for kind in KINDS for level in LEVELS}
ALTERNATE_ROLES = (*IMPLEMENTERS, *REVIEWERS, *SUBJECTS)


def path():
    return catalog.state_dir() / "selection.json"


def pending_path():
    return catalog.state_dir() / "selection-subscriptions.json"


def valid_alternates(value):
    return isinstance(value, dict) and all(
        role in ALTERNATE_ROLES and isinstance(rows, list) and all(
            isinstance(row, dict) and row.get("provider") in ("claude", "codex", "opencode")
            and catalog.valid_id(row.get("model")) and "effort" in row and row["effort"] in (None, *catalog.EFFORTS)
            and isinstance(row.get("below"), bool) and isinstance(row.get("index"), str)
            and all(recommend.number(row.get(key)) for key in ("score", "floor", "cost_per_task_usd")) for row in rows)
        for role, rows in value.items())


def load():
    try:
        value = json.loads(path().read_text())
        for part in filter(None, (value, value.get("previous"))):
            part["roles"] = {**part["roles"], **part.pop("tasks", {}), **part.pop("levels", {})}
            if "alternates" in part and not valid_alternates(part["alternates"]):
                del part["alternates"]
        roles = value["roles"]
        if (value["version"] == 1 and (roles or any(value.get("alternates", {}).values())) and isinstance(value["known"], list) and all(
                role in POLICY and row["provider"] == POLICY[role][0] and catalog.valid_id(row["model"])
                and row["effort"] in (None, *catalog.EFFORTS) for role, row in roles.items())):
            return value
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return {}


def store(value):
    def split(part):
        roles = part["roles"]
        return dict(part, roles={role: row for role, row in roles.items() if role in SHARED},
                    tasks={role: row for role, row in roles.items() if role in TASKS},
                    levels={role: row for role, row in roles.items() if role not in SHARED and role not in TASKS})
    previous = value.get("previous")
    catalog.atomic_write(path(), json.dumps(dict(split(value), previous=split(previous) if previous else None),
                                            allow_nan=False, indent=1).encode())
    return value


def subscriptions():
    try:
        return catalog.profile()
    except (ValueError, KeyError, TypeError, recommend.RecommendationError):
        return []


def selection():
    current = load()
    return first_run(catalog.read()) if current and "alternates" not in current else current


def option(role):
    """The choice for a role. A run declared simple or complex gets that level's choice, when the role has one."""
    roles = load().get("roles", {})
    row = roles.get(VARIANTS.get((role, os.getenv("ARCH_ADVISOR_DIFFICULTY")))) or roles.get(role)
    return {key: row[key] for key in ("provider", "model", "effort")} if row else None


def ordered(role, value, providers):
    own = value.get("roles", {}).get(role)
    rows = [row for row in (own, *value.get("alternates", {}).get(role, [])) if row and row["provider"] in providers]
    ready = [row for row in rows if not row.get("below")]
    result = []
    if role in REVIEWERS and own in ready:
        ready.remove(own)
        result.append(own)
    while ready:
        # Claude usually runs the session and the review, so it writes only when the lane's own client cannot.
        options = [row for row in ready if row["provider"] != "claude"] if role in IMPLEMENTERS and own in ready else ready
        best = best_value(options)
        ready.remove(best)
        result.append(best)
    if role not in STRICT:
        result.extend(sorted((row for row in rows if row.get("below")), key=lambda row: -row["score"]))
    return result


def chain(role, blocked=()):
    """Saved choices for this lane, in order of preference across subscriptions."""
    value = selection()
    variant = VARIANTS.get((role, os.getenv("ARCH_ADVISOR_DIFFICULTY")))
    if variant in value.get("roles", {}) or value.get("alternates", {}).get(variant):
        role = variant
    return ordered(role, value, set(subscriptions()) - set(blocked))


def resolve(role, model, effort):
    """Return (model, effort). A model of None means the client's own default."""
    chosen = option(role) if model == AUTO else None
    if model == AUTO:
        model = chosen["model"] if chosen else None
    if effort == AUTO:
        effort = chosen["effort"] if chosen else None
    return model, effort


def newest(model, models):
    """Subagents accept only a family alias, which runs the newest version. Choose nothing older."""
    def parse(name):
        match = re.match(r"claude-([a-z]+)-(\d+(?:-\d+)*)", name)
        # An eight-digit part is a release date, not a version.
        return (match[1], [int(part) for part in match[2].split("-") if len(part) < 8]) if match else (None, [])
    family, version = parse(model)
    return family is not None and all(parse(name)[1] <= version for name in models if parse(name)[0] == family)


def best_value(options, field="score"):
    limit = min(row["cost_per_task_usd"] for row in options) * NEAR
    return min((row for row in options if row["cost_per_task_usd"] <= limit), key=lambda row: (
        -row[field], row["cost_per_task_usd"], row.get("option", row)["model"], row.get("option", row)["effort"] or ""))


def coding_score(coding, option):
    return coding["scores"].get(f'{option["provider"]}/{option["model"]}')


def proven_options(options, coding, needs):
    if needs not in coding["floors"]:
        return []
    return [row for row in options if (score := coding_score(coding, row["option"])) is not None and score >= coding["floors"][needs]]


def choose(cache, eligible=None):
    """Best value at or above each role's floor, never at a maximum effort: the cheapest option, or a better one within 10%.

    Each kind of work uses its own index. Code roles also need a coding score above their floor, when one is known.
    """
    benchmark = cache.get("benchmark", {})
    coding = benchmark.get("coding") or dict(scores={}, floors={})
    rows = [row for row in (catalog.eligible(cache) if eligible is None else eligible) if row["option"]["effort"] not in catalog.HEAVY]
    result, general = {}, {}
    for role, (provider, field, needs) in POLICY.items():
        level = next((level for level in ("-simple", "-complex") if needs.endswith(level)), "")
        floor = benchmark.get("thresholds", {}).get(needs, {}).get("min_intelligence")
        # An index that skipped this client's general choice would only offer older or dearer models.
        if field != "intelligence" and (provider, level) in general and (
                floor is None or general[provider, level].get(field) is None):
            result[role] = result["analysis" + level + SUFFIX[provider]]
            continue
        if floor is None:
            continue
        options = [row for row in rows if row["option"]["provider"] == provider
                   and row.get(field) is not None and row[field] >= floor]
        if role == "escalation":
            options = [row for row in options if newest(row["option"]["model"], cache["accounts"][provider]["models"])]
        proven = proven_options(options, coding, needs)
        options = proven or options
        if role in REVIEWERS:
            # A reviewer should not be the model that wrote the code, when there is a choice.
            writers = {result[writer]["model"] for writer in ("routine", "complex") if writer in result}
            options = [row for row in options if row["option"]["model"] not in writers] or options
        if options:
            index = "general" if field == "intelligence" else field
            standard = result.get(role.replace("-complex", ""), {}) if level == "-complex" else {}
            if standard.get("index") == index and standard["score"] >= floor:
                # The standard choice is already good enough. Go further only for a real gain at a fair price.
                options = [row for row in options if row[field] >= standard["score"] + GAIN
                           and row["cost_per_task_usd"] <= standard["cost_per_task_usd"] * DEARER] or [
                    row for row in options if same(row["option"], standard)] or options
            best = best_value(options, field)
            result[role] = dict(best["option"], score=best[field], floor=floor, cost_per_task_usd=best["cost_per_task_usd"],
                                index=index)
            if proven:
                result[role]["coding"] = coding["scores"][f'{provider}/{best["option"]["model"]}']
            if needs == "analysis" + level:
                general[provider, level] = best
    return result


def alternates(cache, roles, eligible, previous=None):
    benchmark = cache["benchmark"]
    coding = benchmark.get("coding") or dict(scores={}, floors={})
    rows = [row for row in eligible if row["option"]["effort"] not in catalog.HEAVY]
    result = {}
    providers = sorted(subscriptions())
    for role in ALTERNATE_ROLES:
        _, field, needs = POLICY[role]
        subject = role in SUBJECTS
        own = roles.get(role, {}).get("provider")
        references = [roles[key]["cost_per_task_usd"] for key in (role, role + "-codex") if key in roles
                      and roles[key]["provider"] in providers]
        limit = min(references, default=float("inf")) * DEAREST
        result[role] = []
        for provider in providers:
            if provider in (SUFFIX if subject else (own,)):
                continue
            options = [row for row in rows if row["option"]["provider"] == provider]
            floor = benchmark["thresholds"].get(needs, {}).get("min_intelligence")
            if field != "intelligence":
                analysis = name("analysis", SUBJECTS[role], "claude")
                general = next(iter(result[analysis]), None)
                if floor is None or general and not general["below"] and any(
                        same(row["option"], general) and row.get(field) is None for row in options):
                    field, needs = "intelligence", analysis
                    floor = benchmark["thresholds"].get(needs, {}).get("min_intelligence")
            measured = [row for row in options if row.get(field) is not None and row["cost_per_task_usd"] <= limit] if floor is not None else []
            if not measured:
                if cache.get("status", {}).get(provider) == "unavailable":
                    result[role].extend(row for row in (previous or {}).get(role, []) if row["provider"] == provider
                                        and row["cost_per_task_usd"] <= limit and not gone(row, cache))
                continue
            above = [row for row in measured if row[field] >= floor]
            options = above or measured
            options = proven_options(options, coding, needs) or options
            if above:
                best = best_value(options, field)
            else:
                cutoff = max(row[field] for row in options) - GAIN
                best = min((row for row in options if row[field] >= cutoff), key=lambda row: (
                    row["cost_per_task_usd"], -row[field], row["option"]["model"], row["option"]["effort"] or ""))
            choice = dict(best["option"], score=best[field], floor=floor, cost_per_task_usd=best["cost_per_task_usd"],
                          index="general" if field == "intelligence" else field, below=not above)
            score = coding_score(coding, choice)
            if score is not None:
                choice["coding"] = score
            result[role].append(choice)
    return result


def known(cache, eligible=None):
    return sorted({f'{row["option"]["provider"]}/{row["option"]["model"]}'
                   for row in (catalog.eligible(cache) if eligible is None else eligible)})


def gone(row, cache):
    """True when the account no longer offers this model or effort, or the user excluded the model."""
    account = cache.get("accounts", {}).get(row["provider"])
    if account is None:
        return False
    models = account["models"]
    return (row["model"] not in models or row["effort"] is not None and row["effort"] not in models[row["model"]]
            or not catalog.allowed(cache.get("available"), row["provider"], row["model"]))


def same(old, new):
    return bool(old and new) and all(old[key] == new[key] for key in ("provider", "model", "effort"))


def save(cache, source):
    eligible = catalog.eligible(cache)
    if not eligible:
        return {}
    current = load()
    old = current.get("roles", {})
    old_alternates = current.get("alternates")
    chosen = choose(cache, eligible)
    # A client that did not answer today must not lose its roles.
    roles = {**{role: row for role, row in old.items() if not gone(row, cache)}, **chosen}
    alternatives = alternates(cache, roles, eligible, old_alternates)
    if not chosen and not any(alternatives.values()):
        return {}
    def identities(rows):
        return {role: [(row["provider"], row["model"], row["effort"], row["below"]) for row in options]
                for role, options in rows.items() if options}
    value = dict(version=1, policy=VERSION, floors=cache["benchmark"].get("levels"), source=source, chosen_at=time.time(),
                 index_version=cache["benchmark"]["version"], roles=roles, alternates=alternatives,
                 known=sorted({*known(cache, eligible), *current.get("known", [])}),
                 previous={key: current[key] for key in ("roles", "known", "index_version", "alternates") if key in current} if current else None)
    if (current and roles.keys() == old.keys() and all(same(old[role], roles[role]) for role in roles)
            and (old_alternates is None or identities(old_alternates) == identities(alternatives))):
        # Nothing changed: keep the undo point and the original date.
        value.update({key: current.get(key) for key in ("source", "chosen_at", "previous")})
    return store(value)


def first_run(cache, retry_subscriptions=False):
    current = load()
    if retry_subscriptions:
        pending = pending_path()
        try:
            requested = json.loads(pending.read_text())
        except (OSError, ValueError):
            requested = None
        if requested and requested == sorted(subscriptions()):
            value = save(cache, "updated")
            if value:
                pending.unlink(missing_ok=True)
                return value
        elif requested:
            pending.unlink(missing_ok=True)
    if catalog.outdated(cache):
        return current
    if current.get("policy") == VERSION and current.get("floors") == catalog.LEVELS:
        if "alternates" not in current and (eligible := catalog.eligible(cache)):
            return store(dict(current, alternates=alternates(cache, current["roles"], eligible)))
        return current
    if not current:
        return save(cache, "first-run")
    # Chosen before roles had kinds of work or difficulty: add what is missing and keep every existing choice.
    # "floors" is what the benchmark really had, so levels missing today are still added after the next refresh.
    eligible = catalog.eligible(cache)
    chosen = choose(cache, eligible)
    if not chosen:
        return current
    roles = {**chosen, **current["roles"]}
    return store(dict(current, policy=VERSION, floors=cache["benchmark"].get("levels"), roles=roles,
                      alternates=current["alternates"] if "alternates" in current else alternates(cache, roles, eligible)))


def ensure():
    """Make the first choice before the first lane call. Never raises and never replaces a choice."""
    if load() or os.getenv("ARCH_ADVISOR_REFRESH") == "0":
        return
    try:
        recommend.api_key(False)
    except recommend.RecommendationError:
        return
    cache = catalog.read()
    state = cache.get("status", {}).get("aa") if 0 <= time.time() - cache.get("attempt", 0) < RETRY else None
    try:
        if (state in (None, "key_unavailable") or catalog.outdated(cache)) and catalog.refresh(
                available=cache.get("available")).get("refresh_status") != "busy":
            return
        if state in ("ok", "unavailable"):
            first_run(cache)
            return
        # A background refresh is already making this choice.
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not load():
            time.sleep(.5)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        pass


def changes(cache):
    """Roles where a model that is new since the last choice now wins, or the chosen one is gone."""
    current = load()
    if not current:
        return []
    eligible = catalog.eligible(cache)
    chosen = choose(cache, eligible)
    new_models = set(known(cache, eligible)) - set(current["known"])
    result = {}
    for role in POLICY:
        old, new = current["roles"].get(role), chosen.get(role)
        if same(old, new):
            continue
        # With nothing left above the floor, "to" is None and the lane needs the client's default.
        if old and gone(old, cache) or new and (not old or f'{new["provider"]}/{new["model"]}' not in current["known"]):
            result[role] = {"role": role, "from": old, "to": new}
    leaders = []
    if new_models:
        roles = {**{role: row for role, row in current["roles"].items() if not gone(row, cache)}, **chosen}
        proposed = dict(roles=roles, alternates=alternates(cache, roles, eligible, current.get("alternates")))
        providers = subscriptions()
        for role in (*IMPLEMENTERS, *REVIEWERS):
            before = next(iter(ordered(role, current, providers)), None)
            after = next(iter(ordered(role, proposed, providers)), None)
            if (after and not same(before, after) and f'{after["provider"]}/{after["model"]}' in new_models
                    and not same(result.get(role, {}).get("to"), after)):
                leaders.append({"role": role, "from": before, "to": after})
    return [*leaders, *result.values()]


def label(row):
    return f'{row["model"]}/{row["effort"] or "inherit"}' if row else "none"


def unseen(cache):
    """Return the current notice the first time it applies, then None."""
    note = notice(cache)
    if not note:
        return None
    seen_path = catalog.state_dir() / "selection-notices.json"
    try:
        seen = json.loads(seen_path.read_text())
    except (OSError, ValueError):
        seen = []
    if not isinstance(seen, list):
        seen = []
    if note[0] in seen:
        return None
    catalog.atomic_write(seen_path, json.dumps([*seen, note[0]][-50:]).encode())
    return note[1]


def notice(cache):
    """Return (dedup key, text) for the one message worth showing now, or None."""
    current = load()
    if not current:
        if cache.get("status", {}).get("aa") == "key_unavailable":
            return "no-key", ("Arch Advisor · no Artificial Analysis key, so automatic lanes use your Codex default model. "
                              "Run `recommend` in a terminal to add a key.")
        return None
    def display(row):
        return ("OpenCode Go " if row and row["provider"] == "opencode" else "") + label(row)

    updates = changes(cache)
    if updates:
        # One line per change, however many kinds of work share it.
        groups = {}
        for row in updates:
            groups.setdefault((display(row["from"]), display(row["to"])), []).append(row)
        def names(rows):
            return ", ".join(row["role"] for row in rows[:3]) + (f" +{len(rows) - 3}" if len(rows) > 3 else "")
        parts = [f'{names(rows)} {display(rows[0]["from"])} → ' + (
            f'{display(rows[0]["to"])} (AA {rows[0]["to"]["score"]:g}, ${rows[0]["to"]["cost_per_task_usd"]:.2f}/task)'
            if rows[0]["to"] else "no longer available, no measured replacement") for rows in groups.values()]
        if len(parts) > 4:
            parts[4:] = [f"{len(parts) - 4} more in `adaptive models`"]
        return (["update", [[row["role"], display(row["to"])] for row in updates]],
                "Arch Advisor · model changes available · " + " · ".join(parts) + " · apply with `adaptive models --update`")
    if current["source"] == "first-run":
        providers = subscriptions()
        choices = {role: row for role, row in current["roles"].items() if role in LANES}
        for role in ("routine", "complex", "second-opinion"):
            lead = next(iter(ordered(role, current, providers)), None)
            if lead and lead["provider"] == "opencode":
                choices[role] = lead
        return (["first-run", current["chosen_at"]],
                "Arch Advisor · models chosen from your account and Artificial Analysis"
                + "".join(f" · {role} {display(row)}" for role, row in choices.items())
                + " · saved settings still win · by kind and difficulty: `adaptive models --table`")
    return None


def update(cache=None):
    if cache is None:
        cache = catalog.read()
        if not catalog.eligible(cache):
            cache = catalog.refresh(available=cache.get("available"))
    value = save(cache, "updated")
    if not value:
        raise ValueError("No current benchmark data. Check `adaptive catalog` for the refresh status.")
    pending_path().unlink(missing_ok=True)
    return value


def undo():
    current = load()
    previous = current.get("previous")
    if not previous:
        raise ValueError("No previous model choice to restore")
    # Keep today's known models, so the same suggestion does not return tomorrow.
    value = dict(current, source="restored", chosen_at=time.time(), previous=None,
                 roles={**{role: row for role, row in current["roles"].items() if role not in SHARED}, **previous["roles"]})
    if "alternates" in previous:
        value["alternates"] = previous["alternates"]
    else:
        value.pop("alternates", None)
    return store(value)


def advise(kind, level, host, blocked=()):
    """Say which model is enough for this kind and difficulty, and what changes if the difficulty was misjudged."""
    value = selection()
    providers = set(subscriptions()) - set(blocked)
    roles = {role: row for role, row in value.get("roles", {}).items() if row["provider"] in providers}
    alternatives = value.get("alternates", {}) if "opencode" in providers else {}
    other = "codex" if host == "claude" else "claude"
    client = {"claude": "Claude Code", "codex": "Codex"}[other]

    def description(row):
        return f'{row["model"]} at effort {row["effort"] or "default"}'

    def pick(level):
        own, elsewhere = roles.get(name(kind, level, host)), roles.get(name(kind, level, other))
        go = next(iter(alternatives.get(name(kind, level, "claude"), [])), None)
        if own:
            return description(own), own, elsewhere, go
        if elsewhere:
            return f"{client} with {description(elsewhere)}", own, elsewhere, go
        if go:
            return f"OpenCode with {description(go)}" + (" (below the usual quality floor)" if go["below"] else ""), own, elsewhere, go
        return None, own, elsewhere, go
    text, own, elsewhere, go = pick(level)
    if not text:
        # No client has a choice for this level, for example because it was not measured yet.
        text, own, elsewhere, go = pick("standard")
    if not text:
        return None
    result = text if go and go["below"] and not (own or elsewhere) else f"{text} is enough"
    if own and elsewhere and elsewhere["cost_per_task_usd"] * 2 < own["cost_per_task_usd"]:
        result += f"; {client} with {description(elsewhere)} costs less than half"
    if go and not go["below"] and (own or elsewhere) and go["cost_per_task_usd"] * 2 < min(
            row["cost_per_task_usd"] for row in (own, elsewhere) if row):
        result += f"; OpenCode with {description(go)} costs less than half"
    choices = {}
    for item in LEVELS:
        choice = pick(item)[0]
        if item != level and choice not in (None, text):
            choices.setdefault(choice, []).append(item)
    others = [f"{' or '.join(items)}, {choice}" for choice, items in choices.items()]
    return result + (f". If you judge it differently: {'; '.join(others)}" if others else "")


def table():
    """The automatic choice per kind of work and difficulty, for people."""
    value = selection()
    providers = subscriptions()
    # Show what really runs: a lane whose usual client is not subscribed goes to the next one in its chain.
    roles = {role: row for role, row in value.get("roles", {}).items() if row["provider"] in providers}
    for role in (*IMPLEMENTERS, *REVIEWERS):
        lead = next(iter(ordered(role, value, providers)), None)
        if role not in roles and lead:
            roles[role] = lead
    review = {"claude": "second-opinion", "codex": "second-opinion-claude"}

    def format_cell(row, index):
        mark = "*" if index and row.get("index") != index else ""
        weak = " (weak)" if row.get("below") else ""
        return f'{label(row)} ${row["cost_per_task_usd"]:.2f}{mark}{weak}'

    def basis(row):
        return ("coding + general" if "coding" in row else row.get("index", "general")) + " index"

    def section(host, title):
        client = "Codex" if host == "claude" else "Claude Code"

        def cell(role, elsewhere=None, index=None):
            row = roles.get(role)
            if not row:
                return f"use {client}" if roles.get(elsewhere) else "—"
            return ("OpenCode " if row["provider"] == "opencode" else "") + format_cell(row, index)
        security = cell("escalation" if host == "claude" else "complex")
        lines = [(title, "Simple", "Standard", "Complex", "Judged by"),
                 ("Code", cell("routine-simple"), cell("routine"), cell("complex"), basis(roles.get("routine", {}))),
                 ("Code: security, failed twice", security, security, security, basis(roles.get("escalation", {}))),
                 ("Final review", *[cell(review[host])] * 2, cell(review[host] + "-complex"), basis(roles.get(review[host], {})))]
        other = "codex" if host == "claude" else "claude"
        lines += [(kind.capitalize(), *(cell(name(kind, level, host), name(kind, level, other), index) for level in LEVELS),
                   f"{index} index") for kind, index in subjects]
        return lines

    subjects = [(kind, "general" if field == "intelligence" else field) for kind, (field, _) in KINDS.items()]
    sections = [section(host, title) for host, title in (("claude", "In Claude Code"), ("codex", "In Codex")) if host in providers]
    if "opencode" in providers:
        go = {role: row for role, rows in value.get("alternates", {}).items() for row in rows
              if row["provider"] == "opencode" and not (row["below"] and role in STRICT)}
        def cell(role, index=None):
            return format_cell(go[role], index) if role in go else "—"
        sections.append([("In OpenCode Go", "Simple", "Standard", "Complex", "Judged by"),
                         ("Code", *(cell(role) for role in IMPLEMENTERS), basis(go.get("routine", {}))),
                         ("Code: security, failed twice", "—", "—", "—", "—"),
                         ("Final review", *[cell("second-opinion")] * 2, cell("second-opinion-complex"), basis(go.get("second-opinion", {}))),
                         *((kind.capitalize(), *(cell(name(kind, level, "claude"), index) for level in LEVELS), f"{index} index")
                           for kind, index in subjects)])
    widths = [max(len(line[column]) for lines in sections for line in lines) for column in range(5)]
    text = "\n\n".join("\n".join("  ".join(value.ljust(width) for value, width in zip(line, widths)).rstrip()
                                 for line in lines) for lines in sections)
    return (text + ("\n\n* Not tested on that subject's index, so the general index decides." if "*" in text else "")
            + ("\n\nWeak means below the usual quality floor." if " (weak)" in text else ""))
