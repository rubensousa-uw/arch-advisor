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

AUTO = "auto"
RETRY = 600
VERSION = 2
# Work with code has a lane. role: (provider that runs it, benchmark field, floor name).
LANES = {
    "routine": ("codex", "intelligence", "routine"),
    "complex": ("codex", "intelligence", "complex"),
    "second-opinion": ("codex", "intelligence", "second-opinion"),
    "second-opinion-claude": ("claude", "intelligence", "second-opinion"),
    "escalation": ("claude", "intelligence", "escalation"),
}
# Other work runs in a session, so each client needs its own choice. kind: (benchmark field, floor name).
KINDS = {
    "planning": ("intelligence", "session"),
    "analysis": ("intelligence", "analysis"),
    **{kind: (kind, kind) for kind in ("documents", "finance", "legal", "healthcare", "engineering", "economics")},
}
SUFFIX = {"claude": "", "codex": "-codex"}
POLICY = {**LANES, **{kind + suffix: (provider, *rule) for kind, rule in KINDS.items() for provider, suffix in SUFFIX.items()}}
# Kept apart in the file: 6.12.0 and 1.9.0 share it and reject roles they do not know.
SHARED = (*LANES, "documents")


def path():
    return catalog.state_dir() / "selection.json"


def load():
    try:
        value = json.loads(path().read_text())
        for part in filter(None, (value, value.get("previous"))):
            part["roles"] = {**part["roles"], **part.pop("tasks", {})}
        roles = value["roles"]
        if (value["version"] == 1 and roles and isinstance(value["known"], list) and all(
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
                    tasks={role: row for role, row in roles.items() if role not in SHARED})
    previous = value.get("previous")
    catalog.atomic_write(path(), json.dumps(dict(split(value), previous=split(previous) if previous else None),
                                            allow_nan=False, indent=1).encode())
    return value


def option(role):
    row = load().get("roles", {}).get(role)
    return {key: row[key] for key in ("provider", "model", "effort")} if row else None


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


def choose(cache):
    """Cheapest measured option at or above each role's floor, never at a maximum effort.

    Each kind of work uses its own index. Code roles also need a coding score above their floor, when one is known.
    """
    benchmark = cache.get("benchmark", {})
    coding = benchmark.get("coding") or dict(scores={}, floors={})
    rows = [row for row in catalog.eligible(cache) if row["option"]["effort"] not in catalog.HEAVY]
    result, general = {}, {}
    for role, (provider, field, name) in POLICY.items():
        floor = benchmark.get("thresholds", {}).get(name, {}).get("min_intelligence")
        # An index that skipped this client's general choice would only offer older or dearer models.
        if field != "intelligence" and provider in general and (floor is None or general[provider].get(field) is None):
            result[role] = result["analysis" + SUFFIX[provider]]
            continue
        if floor is None:
            continue
        options = [row for row in rows if row["option"]["provider"] == provider
                   and row.get(field) is not None and row[field] >= floor]
        if role == "escalation":
            options = [row for row in options if newest(row["option"]["model"], cache["accounts"][provider]["models"])]
        proven = [row for row in options if name in coding["floors"] and coding["scores"].get(
            f'{provider}/{row["option"]["model"]}', -1) >= coding["floors"][name]]
        options = proven or options
        if role == "second-opinion":
            # A reviewer should not be the model that wrote the code, when there is a choice.
            writers = {result[name]["model"] for name in ("routine", "complex") if name in result}
            options = [row for row in options if row["option"]["model"] not in writers] or options
        if options:
            best = min(options, key=lambda row: (row["cost_per_task_usd"], -row[field], row["option"]["model"],
                                                 row["option"]["effort"] or ""))
            result[role] = dict(best["option"], score=best[field], floor=floor, cost_per_task_usd=best["cost_per_task_usd"],
                                index="general" if field == "intelligence" else field)
            if proven:
                result[role]["coding"] = coding["scores"][f'{provider}/{best["option"]["model"]}']
            if name == "analysis":
                general[provider] = best
    return result


def known(cache):
    return sorted({f'{row["option"]["provider"]}/{row["option"]["model"]}' for row in catalog.eligible(cache)})


def gone(row, cache):
    """True when the account no longer offers this model or effort, or the user excluded the model."""
    account = cache.get("accounts", {}).get(row["provider"])
    if account is None:
        return False
    available = cache.get("available")
    models = account["models"]
    return (row["model"] not in models or row["effort"] is not None and row["effort"] not in models[row["model"]]
            or available is not None and row["model"] not in available.get(row["provider"], []))


def same(old, new):
    return bool(old and new) and all(old[key] == new[key] for key in ("provider", "model", "effort"))


def save(cache, source):
    chosen = choose(cache)
    if not chosen:
        return {}
    current = load()
    old = current.get("roles", {})
    # A client that did not answer today must not lose its roles.
    roles = {**{role: row for role, row in old.items() if not gone(row, cache)}, **chosen}
    value = dict(version=1, policy=VERSION, source=source, chosen_at=time.time(), index_version=cache["benchmark"]["version"], roles=roles,
                 known=sorted({*known(cache), *current.get("known", [])}),
                 previous={key: current[key] for key in ("roles", "known", "index_version")} if current else None)
    if current and roles.keys() == old.keys() and all(same(old[role], roles[role]) for role in roles):
        # Nothing changed: keep the undo point and the original date.
        value.update({key: current.get(key) for key in ("source", "chosen_at", "previous")})
    return store(value)


def first_run(cache):
    current = load()
    if current.get("policy") == VERSION or catalog.outdated(cache):
        return current
    if not current:
        return save(cache, "first-run")
    # Chosen before roles had kinds of work: add what is missing and keep every existing choice.
    chosen = choose(cache)
    if not chosen:
        return current
    kept = {role: row for role, row in current["roles"].items() if not same(row, chosen.get(role))}
    return store(dict(current, policy=VERSION, roles={**chosen, **kept}))


def ensure():
    """Make the first choice before the first lane call. Never raises and never replaces a choice."""
    if load() or os.getenv("ARCH_ADVISOR_REFRESH") == "0":
        return
    import recommend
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
    chosen = choose(cache)
    result = []
    for role in POLICY:
        old, new = current["roles"].get(role), chosen.get(role)
        if same(old, new):
            continue
        # With nothing left above the floor, "to" is None and the lane needs the client's default.
        if old and gone(old, cache) or new and (not old or f'{new["provider"]}/{new["model"]}' not in current["known"]):
            result.append({"role": role, "from": old, "to": new})
    return result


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
    updates = changes(cache)
    if updates:
        # One line per change, however many kinds of work share it.
        groups = {}
        for row in updates:
            groups.setdefault((label(row["from"]), label(row["to"])), []).append(row)
        parts = [f'{", ".join(row["role"] for row in rows)} {label(rows[0]["from"])} → ' + (
            f'{label(rows[0]["to"])} (AA {rows[0]["to"]["score"]:g}, ${rows[0]["to"]["cost_per_task_usd"]:.2f}/task)'
            if rows[0]["to"] else "no longer available, no measured replacement") for rows in groups.values()]
        if len(parts) > 4:
            parts[4:] = [f"{len(parts) - 4} more in `adaptive models`"]
        return (["update", [[row["role"], label(row["to"])] for row in updates]],
                "Arch Advisor · model changes available · " + " · ".join(parts) + " · apply with `adaptive models --update`")
    if current["source"] == "first-run":
        return (["first-run", current["chosen_at"]],
                "Arch Advisor · models chosen from your account and Artificial Analysis · "
                + " · ".join(f"{role} {label(row)}" for role, row in current["roles"].items() if role in LANES)
                + " · saved settings still win · other kinds of work: `adaptive models --table`")
    return None


def update():
    cache = catalog.read()
    if not catalog.eligible(cache):
        cache = catalog.refresh(available=cache.get("available"))
    value = save(cache, "updated")
    if not value:
        raise ValueError("No current benchmark data. Check `adaptive catalog` for the refresh status.")
    return value


def undo():
    current = load()
    previous = current.get("previous")
    if not previous:
        raise ValueError("No previous model choice to restore")
    # Keep today's known models, so the same suggestion does not return tomorrow.
    value = dict(current, source="restored", chosen_at=time.time(), previous=None,
                 roles={**{role: row for role, row in current["roles"].items() if role not in SHARED}, **previous["roles"]})
    return store(value)


def advise(kind, host):
    """Say which model is enough for this kind of work, and when the other client is much cheaper."""
    roles = load().get("roles", {})
    other = "codex" if host == "claude" else "claude"
    own, elsewhere = roles.get(kind + SUFFIX[host]), roles.get(kind + SUFFIX[other])
    def text(row):
        return f'{row["model"]} at effort {row["effort"] or "default"}'
    client = {"claude": "Claude Code", "codex": "Codex"}[other]
    if not own:
        return f"{client} with {text(elsewhere)} is enough" if elsewhere else None
    cheaper = elsewhere and elsewhere["cost_per_task_usd"] * 2 < own["cost_per_task_usd"]
    return f"{text(own)} is enough" + (f"; {client} with {text(elsewhere)} costs less than half" if cheaper else "")


def table():
    """The automatic choice per kind of work, for people."""
    roles = load().get("roles", {})
    def cell(role):
        row = roles.get(role)
        return f'{label(row)} ${row["cost_per_task_usd"]:.2f}' if row else "—"
    def basis(role):
        row = roles.get(role, {})
        return ("coding + general" if "coding" in row else row.get("index", "general")) + " index"
    lines = [("Kind of work", "In Claude Code", "In Codex", "Judged by")]
    for name, role in (("Code: settled change", "routine"), ("Code: hard debugging, refactor", "complex")):
        lines.append((name, cell(role), cell(role), basis(role)))
    lines.append(("Code: failed twice, security", cell("escalation"), cell("complex"), basis("escalation")))
    lines.append(("Final review", cell("second-opinion"), cell("second-opinion-claude"), basis("second-opinion")))
    for kind in KINDS:
        lines.append((kind.capitalize(), cell(kind), cell(kind + "-codex"), basis(kind)))
    widths = [max(len(line[column]) for line in lines) for column in range(4)]
    return "\n".join("  ".join(value.ljust(width) for value, width in zip(line, widths)).rstrip() for line in lines)
