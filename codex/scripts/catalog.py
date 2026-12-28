"""Private, shared account capabilities and benchmark cache. No model prompts."""
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

LEGACY = ("low", "medium", "high", "xhigh", "max")
EFFORTS = ("none", "minimal", *LEGACY, "ultra", "persistent")
# Never proposed automatically: these efforts multiply token use for small gains.
HEAVY = ("max", "ultra", "persistent")
# Harder work needs a better model. Floors for each difficulty of a kind of work, and of the roles that vary with it.
DIFFICULTY = {"-simple": 50, "": 75, "-complex": 90}
LEVELS = {"routine-simple": 50, "second-opinion-complex": 90, "planning-simple": 70, "planning-complex": 90,
          **{"analysis" + level: floor for level, floor in DIFFICULTY.items()}}
# Raise when the stored benchmark gains a field that a choice needs.
SCHEMA = 2
# Roles that write or review code also need coding evidence.
CODE_ROLES = ("routine", "complex", "second-opinion", "escalation")
# Quality floor per role, as a percentile of every measured option.
FLOORS = {"session": 90, "routine": 70, "complex": 75, "second-opinion": 80, "verification": 75, "escalation": 90}
DAY = 86400


def state_dir():
    return Path(os.environ.get("ARCH_ADVISOR_STATE_DIR", str(Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "arch-advisor")))


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".adaptive-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def valid_id(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@+\-]{0,199}", value))


def opencode_path():
    return str(Path.home() / ".opencode/bin/opencode")


def discover(provider):
    import recommend as r
    if provider == "codex":
        argv = ["codex", "debug", "models"]
        stdin = ""
    elif provider == "opencode":
        argv = [shutil.which(provider) or opencode_path(), "models"]
        stdin = ""
    else:
        argv = ["claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json",
                "--verbose", "--no-session-persistence", "--tools", "", "--strict-mcp-config",
                "--setting-sources", "user"]
        stdin = '{"type":"control_request","request_id":"catalog","request":{"subtype":"initialize"}}\n'
    env = dict(os.environ, ARCH_ADVISOR_NESTED="1")
    env.pop("ARTIFICIAL_ANALYSIS_API_KEY", None)
    with tempfile.TemporaryDirectory() as work:
        result = subprocess.run(argv, cwd=work, input=stdin, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True, timeout=15, check=True)
    if provider == "opencode":
        published = r.fetch_json(r.CATALOG_URL)["opencode-go"]["models"]
        ids = {line.strip().removeprefix("opencode-go/") for line in result.stdout.splitlines()
               if line.strip().startswith("opencode-go/")}
        models = {model: r.catalog_details(published[model])["efforts"] or [] for model in sorted(ids)
                  if valid_id(model) and "contributor" not in model.lower() and isinstance(published.get(model), dict)
                  and published[model].get("status") not in ("deprecated", "alpha")}
        if not models:
            raise ValueError("No account models")
        return models, []
    if provider == "codex":
        rows = json.loads(result.stdout)["models"]
    else:
        rows = []
        for line in result.stdout.splitlines():
            if not line.strip():
                continue
            event = json.loads(line)
            if event.get("type") == "control_response" and event["response"].get("request_id") == "catalog":
                rows = event["response"]["response"]["models"]
                break
    models, hidden = {}, set()
    for row in rows:
        model = row.get("slug" if provider == "codex" else "resolvedModel")
        if not valid_id(model):
            continue
        if provider == "codex":
            if row.get("visibility") != "list":
                hidden.add(model)
                continue
            levels = [v.get("effort") for v in row.get("supported_reasoning_levels", []) if isinstance(v, dict)]
        else:
            levels = row.get("supportedEffortLevels") or []
        if isinstance(levels, list):
            models[model] = [e for e in EFFORTS if e in levels]
    if not models:
        raise ValueError("No account models")
    return models, sorted(hidden - models.keys())


def read():
    try:
        value = json.loads((state_dir() / "catalog.json").read_text())
        if (isinstance(value, dict) and isinstance(value.get("attempt"), (int, float))
                and isinstance(value.get("accounts"), dict)):
            return value
    except (OSError, ValueError):
        pass
    return {}


def aliases(provider, model, models):
    if provider == "claude" and model in ("opus", "sonnet", "haiku", "fable"):
        return [m for m in models if m.startswith(f"claude-{model}-")]
    return []


def resolved(choice, cache):
    if not choice or choice["provider"] != "claude":
        return choice
    models = cache.get("accounts", {}).get("claude", {}).get("models", {})
    matches = aliases("claude", choice["model"], models)
    return dict(choice, model=matches[0]) if len(matches) == 1 else choice


def levels(provider, model, fallback=LEGACY, cache=None):
    account = (read() if cache is None else cache).get("accounts", {}).get(provider, {})
    models = account.get("models", {})
    matches = aliases(provider, model, models)
    if matches:
        return [e for e in EFFORTS if all(e in models[m] for m in matches)]
    if model in account.get("blocked", []):
        raise ValueError("Model is hidden or no longer listed by the client")
    return account.get("models", {}).get(model, fallback)


def check(provider, model, effort, cache=None):
    supported = levels(provider, model, cache=cache)
    if not valid_id(model) or effort is not None and (effort not in EFFORTS or effort not in supported):
        raise ValueError("Invalid model or unsupported effort. Refresh the catalog or inherit the client default.")


def outdated(cache):
    """True when the benchmark uses an older policy or a different set of subscriptions."""
    import recommend as r
    benchmark = cache.get("benchmark", {})
    thresholds = benchmark.get("thresholds", {})
    if cache.get("status", {}).get("aa") != "ok":
        return False
    try:
        providers = sorted(profile())
    except (ValueError, KeyError, TypeError, r.RecommendationError):
        return True
    # Older benchmarks did not discover OpenCode, even if it appeared in the profile.
    saved = benchmark.get("providers")
    if saved is None:
        saved = sorted(set(cache.get("providers", ("codex", "claude"))) - {"opencode"})
    return saved != providers or benchmark.get("schema") != SCHEMA or benchmark.get("levels") != LEVELS or any(
        thresholds.get(role, {}).get("min_percentile") != floor for role, floor in FLOORS.items())


def due(cache):
    return not 0 <= time.time() - cache.get("attempt", 0) < DAY or outdated(cache)


def schedule(now=False):
    if os.getenv("ARCH_ADVISOR_REFRESH") == "0" or not now and not due(read()):
        return
    subprocess.Popen([sys.executable, "-B", str(Path(__file__).resolve()), *(["--now"] if now else [])], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                     cwd=Path(__file__).resolve().parent)


def coding(entries, previous):
    """Best Terminal-Bench score per account model, with a floor per code role. Keeps the last result when offline.

    It says which models can code. Most models are only tested at maximum effort, so it cannot choose the effort.
    """
    import recommend as r
    try:
        runs = r.parse_coding_runs(r.fetch_text(r.CODING_URL))
    except r.RecommendationError:
        return previous
    scores = {}
    for item in r.coding_candidates(runs, entries):
        for access in item["access"]:
            name = f'{access["provider"]}/{access["model_id"]}'
            scores[name] = max(item["intelligence"], scores.get(name, 0))
    population = [run["score"] for run in runs]
    return dict(source=r.CODING_BENCHMARK, scores=scores,
                floors={role: r.percentile_score(population, floor) for role, floor in {**FLOORS, **LEVELS}.items()
                        if role.removesuffix("-simple").removesuffix("-complex") in CODE_ROLES})


def allowed(available, provider, model):
    return available is None or (provider == "opencode" and provider not in available) or model in available.get(provider, [])


def benchmark(key, accounts, providers, available, previous=None):
    import recommend as r
    data = r.load_aa(key)
    thresholds, population = r.quality_thresholds(data, {**r.MIN_PERCENTILES, **LEVELS})
    entries = []
    for provider in providers:
        for model in accounts.get(provider, {}).get("models", {}):
            if allowed(available, provider, model):
                entries.append(dict(provider=provider, model_id=model, keys={r.normalized(model)}, coding_keys={r.normalized(model)}))
    candidates, _, _ = r.candidates(data["data"], entries)
    if not candidates:
        raise ValueError("No benchmark matches")
    # Each kind of work is judged on its own index, when AA publishes it.
    scores = {}
    for name, _, metric in r.TASKS:
        if metric == r.GENERAL_INDEX:
            continue
        kind = {"strategy-ops": "documents"}.get(name, name)
        try:
            thresholds.update(r.quality_thresholds(data, {kind + level: floor for level, floor in DIFFICULTY.items()}, metric)[0])
        except r.RecommendationError:
            continue
        scores[kind] = {item["id"]: item["intelligence"] for item in r.candidates(data["data"], entries, metric)[0]}
    rows = []
    for item in candidates:
        effort = r.benchmark_effort(item["name"])
        for access in item["access"]:
            provider, model = access["provider"], access["model_id"]
            supported = accounts.get(provider, {}).get("models", {}).get(model, [])
            if effort not in supported if effort else supported:
                continue
            rows.append(dict(option=dict(provider=provider, model=model, effort=effort),
                             **{kind: found.get(item["id"]) for kind, found in scores.items()},
                             intelligence=item["intelligence"], cost_per_task_usd=item["cost_per_task_usd"]))
    if not rows:
        raise ValueError("No supported effort matches")
    return dict(schema=SCHEMA, levels=LEVELS, providers=sorted(providers), coding=coding(entries, previous), rows=rows,
                thresholds=thresholds, population=population, source=r.SOURCE, version=data["intelligence_index_version"], updated=time.time())


def profile():
    import recommend as r
    path = r.profile_path()
    providers = r.read_json(path)["providers"] if path.exists() else ["codex", "claude"]
    if not isinstance(providers, list) or not providers or any(p not in r.PROVIDERS for p in providers):
        raise ValueError("Invalid recommendation profile")
    return list(dict.fromkeys(providers))


def refresh(force=True, available=None):
    import recommend as r
    path = state_dir() / "catalog.json"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # A separate SQLite lock is released on process death and never blocks history writers.
    lock = sqlite3.connect(path.with_suffix(".lock"), timeout=0)
    try:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as error:
            if "locked" not in str(error):
                raise
            return dict(read(), refresh_status="busy")
        cache = read()
        if not force and not due(cache):
            return cache
        if available is None and not force:
            available = cache.get("available")
        if available is not None and (not isinstance(available, dict) or set(available) - set(r.PROVIDERS)
                or any(not isinstance(ids, list) or not all(map(valid_id, ids)) for ids in available.values())):
            raise ValueError("Invalid available IDs")
        status = {}
        accounts = cache.setdefault("accounts", {})
        cache.update(attempt=time.time(), status=status, available=available)
        def save():
            atomic_write(path, json.dumps(cache, allow_nan=False).encode())
        try:
            providers = profile()
        except (ValueError, KeyError, TypeError, r.RecommendationError):
            status["profile"] = "invalid"
            save()
            return cache
        previous_new = cache.get("new", [])
        cache.update(providers=providers, new=[])
        status["aa"] = "refreshing"
        save()
        for provider in providers:
            old = accounts.get(provider, {})
            try:
                models, hidden = discover(provider)
            except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError, r.RecommendationError):
                status[provider] = "unavailable"
                cache["new"].extend(item for item in previous_new if item["provider"] == provider
                                    and allowed(available, provider, item["model"]))
                continue
            previous = old.get("models", {})
            blocked = set(old.get("blocked", [])) | set(hidden) | set(previous)
            accounts[provider] = dict(models=models, blocked=sorted(blocked - models.keys()), updated=time.time())
            for model, efforts in models.items():
                if not allowed(available, provider, model):
                    continue
                added = [e for e in efforts if e not in previous.get(model, [])]
                if model not in previous or added:
                    cache["new"].append(dict(provider=provider, model=model, efforts=added))
            status[provider] = "ok"
        save()
        try:
            key, _ = r.api_key(False)
        except r.RecommendationError:
            status["aa"] = "key_unavailable"
        else:
            try:
                cache["benchmark"] = benchmark(key, accounts, providers, available, cache.get("benchmark", {}).get("coding"))
                status["aa"] = "ok"
                import autoselect
                autoselect.first_run(cache, retry_subscriptions=True)
            except (r.RecommendationError, ValueError, OSError, TypeError, KeyError, OverflowError):
                status["aa"] = "unavailable"
        save()
        return cache
    finally:
        lock.close()


def eligible(cache):
    import recommend as r
    status = cache.get("status", {})
    benchmark = cache.get("benchmark", {})
    if due(cache) or status.get("aa") != "ok" or not 0 <= time.time() - benchmark.get("updated", 0) < DAY:
        return []
    try:
        providers = profile()
    except (ValueError, KeyError, TypeError, r.RecommendationError):
        return []
    available = cache.get("available")
    rows = []
    installed = {p for p in providers if status.get(p) == "ok"
                 and (shutil.which(p) or p == "opencode" and shutil.which(opencode_path()))}
    for row in benchmark["rows"]:
        choice = row["option"]
        provider, model, effort = choice["provider"], choice["model"], choice["effort"]
        if provider not in installed or not allowed(available, provider, model):
            continue
        models = cache["accounts"][provider]["models"]
        if model not in models or (effort not in models[model] if effort else models[model]):
            continue
        rows.append(row)
    return rows


if __name__ == "__main__":
    if "--now" in sys.argv:
        refresh(available=read().get("available"))
    else:
        refresh(force=False)
