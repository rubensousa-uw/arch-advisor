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
# role: (provider that runs it, benchmark field). Quality floors: recommend.MIN_PERCENTILES.
POLICY = {
    "routine": ("codex", "intelligence"),
    "complex": ("codex", "intelligence"),
    "second-opinion": ("codex", "intelligence"),
    "second-opinion-claude": ("claude", "intelligence"),
    "escalation": ("claude", "intelligence"),
    "documents": ("claude", "strategy"),
}


def path():
    return catalog.state_dir() / "selection.json"


def load():
    try:
        value = json.loads(path().read_text())
        roles = value["roles"]
        if (value["version"] == 1 and roles and isinstance(value["known"], list) and all(
                role in POLICY and row["provider"] == POLICY[role][0] and catalog.valid_id(row["model"])
                and row["effort"] in (None, *catalog.EFFORTS) for role, row in roles.items())):
            return value
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {}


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
    """Cheapest measured option at or above each role's floor, never at a maximum effort."""
    rows = [row for row in catalog.eligible(cache) if row["option"]["effort"] not in catalog.HEAVY]
    result = {}
    for role, (provider, field) in POLICY.items():
        floor = cache.get("benchmark", {}).get("thresholds", {}).get(role.removesuffix("-claude"), {}).get("min_intelligence")
        if floor is None:
            continue
        options = [row for row in rows if row["option"]["provider"] == provider
                   and row.get(field) is not None and row[field] >= floor]
        if role == "escalation":
            options = [row for row in options if newest(row["option"]["model"], cache["accounts"][provider]["models"])]
        if role == "second-opinion":
            # A reviewer should not be the model that wrote the code, when there is a choice.
            writers = {result[name]["model"] for name in ("routine", "complex") if name in result}
            options = [row for row in options if row["option"]["model"] not in writers] or options
        if options:
            best = min(options, key=lambda row: (row["cost_per_task_usd"], -row[field], row["option"]["model"],
                                                 row["option"]["effort"] or ""))
            result[role] = dict(best["option"], score=best[field], floor=floor, cost_per_task_usd=best["cost_per_task_usd"])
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
    value = dict(version=1, source=source, chosen_at=time.time(), index_version=cache["benchmark"]["version"], roles=roles,
                 known=sorted({*known(cache), *current.get("known", [])}),
                 previous={key: current[key] for key in ("roles", "known", "index_version")} if current else None)
    if current and roles.keys() == old.keys() and all(same(old[role], roles[role]) for role in roles):
        # Nothing changed: keep the undo point and the original date.
        value.update({key: current.get(key) for key in ("source", "chosen_at", "previous")})
    catalog.atomic_write(path(), json.dumps(value, allow_nan=False, indent=1).encode())
    return value


def first_run(cache):
    return load() or ({} if catalog.outdated(cache) else save(cache, "first-run"))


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
        parts = [f'{row["role"]} {label(row["from"])} → ' + (
            f'{label(row["to"])} (AA {row["to"]["score"]:g}, ${row["to"]["cost_per_task_usd"]:.2f}/task)' if row["to"]
            else "no longer available, no measured replacement") for row in updates]
        return (["update", [[row["role"], label(row["to"])] for row in updates]],
                "Arch Advisor · model changes available · " + " · ".join(parts) + " · apply with `adaptive models --update`")
    if current["source"] == "first-run":
        return (["first-run", current["chosen_at"]],
                "Arch Advisor · models chosen from your account and Artificial Analysis · "
                + " · ".join(f"{role} {label(row)}" for role, row in current["roles"].items())
                + " · saved settings still win · see `adaptive models`")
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
    value = dict(current, source="restored", chosen_at=time.time(), roles=previous["roles"], previous=None)
    catalog.atomic_write(path(), json.dumps(value, allow_nan=False, indent=1).encode())
    return value
