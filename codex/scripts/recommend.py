#!/usr/bin/env python3
"""Read-only model suggestions from AA's cost/intelligence Pareto frontier."""
import argparse
import catalog as account
from datetime import datetime, timezone
import getpass
import json
import math
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import tempfile
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

AA_URL = "https://artificialanalysis.ai/api/v2/language/models/free"
CATALOG_URL = "https://models.dev/api.json"
CODING_BENCHMARK = "Terminal-Bench 4.1"
CODING_URL = "https://www.tbench.ai/?efforts=all&version=4.1"
# Score coding runs only in the CLI that would execute them; OpenCode has no runs of its own.
CODING_HARNESS = {"claude": "Claude Code", "codex": "Codex"}
GENERAL_INDEX = "artificial_analysis_intelligence_index"
STRATEGY_INDEX = "artificial_analysis_strategy_and_ops_index"
TASK_PERCENTILE = 75
TASKS = (
    ("general", "Planning and general work", GENERAL_INDEX),
    ("strategy-ops", "Strategy and operations", STRATEGY_INDEX),
    ("finance", "Finance and accounting", "artificial_analysis_finance_and_accounting_index"),
    ("legal", "Legal", "artificial_analysis_legal_index"),
    ("healthcare", "Healthcare and medical", "artificial_analysis_healthcare_and_medical_index"),
    ("engineering", "Engineering (not software)", "artificial_analysis_engineering_index"),
    ("economics", "Economics", "artificial_analysis_economics_index"),
)
PROVIDERS = {"claude": "anthropic", "codex": "openai", "opencode": "opencode-go"}
SOURCE = "Artificial Analysis — https://artificialanalysis.ai/"
KEYCHAIN_SERVICE = "arch-advisor.artificial-analysis"
MIN_PERCENTILES = account.FLOORS


class RecommendationError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward the AA key to a redirected origin.
        return None


def https_context():
    context = ssl.create_default_context()
    paths = ssl.get_default_verify_paths()
    # python.org macOS installs can lack their optional CA bundle.
    if (sys.platform == "darwin" and not paths.cafile and not paths.capath
            and "SSL_CERT_FILE" not in os.environ and "SSL_CERT_DIR" not in os.environ
            and Path("/etc/ssl/cert.pem").is_file()):
        context.load_verify_locations(cafile="/etc/ssl/cert.pem")
    return context


def source_name(url):
    return {AA_URL: "Artificial Analysis", CODING_URL.split("?", 1)[0]: "Terminal-Bench"}.get(url.split("?", 1)[0], "Model catalog")


def fetch(url, key=None, accept="application/json"):
    source = source_name(url)
    headers = {"Accept": accept, "User-Agent": "arch-advisor-recommend/1"}
    if key:
        headers["x-api-key"] = key
    try:
        with build_opener(NoRedirect, HTTPSHandler(context=https_context())).open(Request(url, headers=headers), timeout=30) as response:
            body = response.read(32 * 1024 * 1024 + 1)
        if len(body) > 32 * 1024 * 1024:
            raise RecommendationError("API response is too large")
        return body
    except HTTPError as error:
        reason = {401: "invalid or missing API key", 403: "API access denied",
                  429: "rate limit reached; retry later"}.get(error.code, "request failed")
        raise RecommendationError(f"{source}: HTTP {error.code}: {reason}") from None
    except (URLError, OSError) as error:
        cause = error.reason if isinstance(error, URLError) else error
        if isinstance(cause, ssl.SSLCertVerificationError):
            reason = "HTTPS certificate verification failed; configure Python's trusted CA certificates"
            if sys.platform == "darwin":
                reason += "; try SSL_CERT_FILE=/etc/ssl/cert.pem when running this command"
        elif isinstance(cause, TimeoutError):
            reason = "request timed out; retry later"
        else:
            reason = "connection failed; check the network and retry"
        raise RecommendationError(f"{source}: {reason}") from None


def fetch_json(url, key=None):
    try:
        return json.loads(fetch(url, key))
    except ValueError:
        raise RecommendationError(f"{source_name(url)}: response is not valid JSON") from None


def fetch_text(url):
    return fetch(url, accept="text/html").decode("utf-8", "replace")


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise RecommendationError(f"Cannot read valid JSON from {path}") from None


def key_file(value=None):
    path = profile_path().with_name("aa-api-key")
    try:
        if value is not None:
            account.atomic_write(path, value.encode() + b"\n")
            return ""
        if os.name == "posix" and path.stat().st_mode & 0o077:
            raise RecommendationError(f"Other users can access {path}; run: chmod 600 {path}")
        key = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeError):
        raise RecommendationError(f"Cannot access {path}; set ARTIFICIAL_ANALYSIS_API_KEY") from None
    if not re.fullmatch(r"[!-~]*", key) or key.startswith("ARTIFICIAL_ANALYSIS_API_KEY"):
        raise RecommendationError(f"{path} must contain only the key, without a variable name")
    return key


def keychain_key(value=None):
    """Read or save the key: macOS Keychain, or a file only the user can read on other platforms."""
    if sys.platform != "darwin":
        return key_file(value)
    try:
        if value is None:
            result = subprocess.run(["/usr/bin/security", "find-generic-password", "-a", "api-key",
                                     "-s", KEYCHAIN_SERVICE, "-w"], capture_output=True, text=True, timeout=30)
            if result.returncode == 44:  # errSecItemNotFound (-25300), modulo 256.
                return ""
        else:
            # Send hex-encoded credential over stdin, never in process arguments.
            command = f"add-generic-password -U -a api-key -s {KEYCHAIN_SERVICE} -X {value.encode().hex()}\n"
            result = subprocess.run(["/usr/bin/security", "-i"], input=command,
                                    capture_output=True, text=True, timeout=30)
        if result.returncode:
            raise RecommendationError("Cannot access macOS Keychain; unlock it or set ARTIFICIAL_ANALYSIS_API_KEY")
        return result.stdout.strip() if value is None else ""
    except (OSError, subprocess.TimeoutExpired):
        raise RecommendationError("macOS Keychain unavailable; set ARTIFICIAL_ANALYSIS_API_KEY") from None


def api_key(interactive):
    key = os.environ.get("ARTIFICIAL_ANALYSIS_API_KEY", "").strip() or keychain_key()
    prompted = False
    if not key and interactive:
        storage = f"saved to {'macOS Keychain' if sys.platform == 'darwin' else profile_path().with_name('aa-api-key')} after validation"
        key = getpass.getpass(f"AA API key (hidden; {storage}): ").strip()
        prompted = True
    if not key:
        raise RecommendationError("Run `recommend` in a terminal to save a key, or set ARTIFICIAL_ANALYSIS_API_KEY; create a key at https://artificialanalysis.ai/api-key-management-redirect")
    return key, prompted


def number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def validate_page(value, page):
    if not isinstance(value, dict) or not isinstance(value.get("data"), list):
        raise RecommendationError("AA response must contain a data array")
    meta = value.get("pagination", {})
    if (not isinstance(meta, dict) or type(meta.get("page")) is not int
            or meta["page"] != page or type(meta.get("total_pages")) is not int
            or not page <= meta["total_pages"] <= 100
            or type(meta.get("has_more")) is not bool
            or meta["has_more"] != (page < meta["total_pages"])):
        raise RecommendationError("Invalid AA pagination; refusing an incomplete comparison")
    if not number(value.get("intelligence_index_version")):
        raise RecommendationError("Missing or invalid AA Intelligence Index version")
    seen = set()
    for model in value["data"]:
        if not isinstance(model, dict) or any(
            not isinstance(model.get(k), str) or not model[k] or not model[k].isprintable()
            for k in ("id", "name", "slug")
        ):
            raise RecommendationError("Invalid model identity in AA response")
        if model["id"] in seen:
            raise RecommendationError("Duplicate AA model ID; refusing an ambiguous comparison")
        seen.add(model["id"])
    return value


def load_aa(key):
    rows, seen = [], set()
    version, total_pages = None, None
    for page in range(1, 101):
        data = validate_page(fetch_json(f"{AA_URL}?page={page}", key), page)
        if page == 1:
            version = data["intelligence_index_version"]
            total_pages = data["pagination"]["total_pages"]
        if version != data["intelligence_index_version"] or total_pages != data["pagination"]["total_pages"]:
            raise RecommendationError("AA dataset changed during pagination; retry")
        for model in data["data"]:
            if model["id"] in seen:
                raise RecommendationError("Duplicate AA model ID across pages; retry")
            seen.add(model["id"])
            rows.append(model)
        if not data["pagination"]["has_more"]:
            return {"data": rows, "intelligence_index_version": version}
    raise RecommendationError("AA pagination exceeded its safety limit")


def normalized(value):
    return re.sub(r"[^a-z0-9]", "", value.lower())


def benchmark_effort(name):
    match = re.search(r"\((" + "|".join(account.EFFORTS) + r")(?:, [^()]*)?\)$", name, re.I)
    return match.group(1).lower() if match else None


def model_name(model):
    # Strip only reasoning labels, never version dates or Preview/Free/Contributor.
    name = re.sub(r"\s*\((?:" + "|".join(account.EFFORTS) + r"|non-reasoning|reasoning)(?:, [^()]*)?\)$",
                  "", model["name"], flags=re.I)
    return normalized(name)


def catalog_details(model):
    """Reference facts from models.dev. Missing or invalid values stay unknown, never zero."""
    def prices(block):
        block = block if isinstance(block, dict) else {}
        return {key: block[key] if number(block.get(key)) else None
                for key in ("input", "cache_read", "cache_write", "output")}
    def tokens(value):
        return value if type(value) is int and value > 0 else None
    cost = model.get("cost") if isinstance(model.get("cost"), dict) else {}
    limit = model.get("limit") if isinstance(model.get("limit"), dict) else {}
    tiers = []
    for block in cost["tiers"] if isinstance(cost.get("tiers"), list) else []:
        tier = block.get("tier") if isinstance(block, dict) else None
        if isinstance(tier, dict) and tier.get("type") == "context" and tokens(tier.get("size")):
            tiers.append({"above_tokens": tier["size"], **prices(block)})
    options = model.get("reasoning_options")
    levels = [option.get("values") for option in options if isinstance(option, dict) and option.get("type") == "effort"
              ] if isinstance(options, list) else []
    levels = [value for values in levels if isinstance(values, list) for value in values]
    released = model.get("release_date")
    return {"usd_per_1m_tokens": prices(cost),
            "long_context_usd_per_1m_tokens": sorted(tiers, key=lambda t: t["above_tokens"]),
            "context_tokens": tokens(limit.get("context")), "output_tokens": tokens(limit.get("output")),
            "release_date": released if isinstance(released, str) and re.fullmatch(r"\d{4}-\d{2}(-\d{2})?", released) else None,
            "efforts": [effort for effort in account.EFFORTS if effort in levels] or None}


def available_models(catalog, providers, override=None):
    if not isinstance(catalog, dict):
        raise RecommendationError("Model catalog must be an object")
    if override is not None and (not isinstance(override, dict) or set(override) - set(PROVIDERS)):
        raise RecommendationError("--available must map claude/codex/opencode to catalog model IDs")
    entries, warnings = [], []
    for provider in providers:
        section = catalog.get(PROVIDERS[provider])
        models = section.get("models") if isinstance(section, dict) else None
        if not isinstance(models, dict) or not models:
            raise RecommendationError(f"No model catalog for {provider}; cannot verify candidates")
        allowed = None
        if override is not None:
            allowed = override.get(provider)
            if not isinstance(allowed, list) or any(not isinstance(x, str) for x in allowed):
                raise RecommendationError(f"--available needs a model ID list for {provider}")
            if any(x not in models for x in allowed):
                raise RecommendationError(f"Unknown {provider} model ID in --available")
        for model_id, model in models.items():
            if allowed is not None and model_id not in allowed:
                continue
            if not isinstance(model, dict) or model.get("status") in ("deprecated", "alpha"):
                continue
            modalities = model.get("modalities")
            if (model.get("tool_call") is not True or not isinstance(modalities, dict)
                    or not isinstance(modalities.get("output"), list) or "text" not in modalities["output"]):
                continue
            if not account.valid_id(model_id):
                continue
            keys = {normalized(model_id)}
            canonical = model.get("canonical_model_id")
            for value in (model.get("name"), canonical.split("/")[-1] if isinstance(canonical, str) else None):
                if isinstance(value, str) and value:
                    keys.add(normalized(value))
            # Resold variants (e.g. Fast) share a canonical ID at another price, so coding keys omit it.
            names = [model_id] + ([model["name"]] if provider == "opencode" and isinstance(model.get("name"), str) else [])
            entries.append({"provider": provider, "model_id": model_id, "keys": keys,
                            "coding_keys": {normalized(name) for name in names}, "catalog": catalog_details(model)})
        if allowed is None:
            warnings.append(f"{provider}: public catalog only; confirm model/effort access in your account or use --available.")
    return entries, warnings


def parse_coding_runs(page):
    """Read the public Terminal-Bench leaderboard rows embedded in its page; fail on any other shape."""
    problem = RecommendationError(f"{CODING_BENCHMARK}: leaderboard format not recognised")
    try:
        parts = [json.loads(part) for part in re.findall(r"self\.__next_f\.push\((\[.*?\])\)</script>", page, re.S)]
        text = "".join(part[1] for part in parts if len(part) > 1 and isinstance(part[1], str))
        starts = [match.end() - 1 for match in re.finditer(r'"rows":\[', text)]
        # The title guards against the site serving another benchmark version here.
        if len(starts) != 1 or f'"title":"{CODING_BENCHMARK}"' not in text:
            raise problem
        rows, runs = json.JSONDecoder().raw_decode(text, starts[0])[0], []
        for row in rows:
            facts, metrics = row["metadata"], row["metrics"]
            run = {"id": row["id"], "model": facts["model_display"]["label"], "lab": facts["model_org"]["label"],
                   "harness": facts["agent_display"]["label"], "effort": facts["reasoning_effort"], "date": facts["date"]}
            if (any(not isinstance(value, str) or not value or not value.isprintable() for value in run.values())
                    or not number(metrics["accuracy"]) or metrics["accuracy"] > 100
                    or not number(metrics["total_cost_usd"]) or not number(metrics["n_trials"]) or not metrics["n_trials"]):
                raise problem
            # A zero total means unreported, not free.
            cost = metrics["total_cost_usd"] / metrics["n_trials"] if metrics["total_cost_usd"] else None
            runs.append({**run, "score": metrics["accuracy"], "cost": cost})
    except (ValueError, KeyError, TypeError, IndexError):
        raise problem from None
    if not runs or len({run["id"] for run in runs}) != len(runs):
        raise problem
    return runs


def coding_candidates(runs, entries):
    result = []
    for run in runs:
        keys = {normalized(run["model"])} | ({normalized("claude " + run["model"])} if run["lab"] == "Anthropic" else set())
        access = [access_route(entry) for entry in entries if entry["coding_keys"] & keys
                  and CODING_HARNESS.get(entry["provider"], run["harness"]) == run["harness"]]
        if access and run["cost"] is not None:
            result.append({"id": run["id"], "name": f"{run['model']} ({run['effort'].title()})", "intelligence": run["score"],
                           "cost_per_task_usd": run["cost"], "effort": run["effort"], "harness": run["harness"],
                           "date": run["date"], "access": access})
    return result


def access_route(entry):
    # Account-discovered entries have no models.dev details.
    return {key: entry[key] for key in ("provider", "model_id", "catalog") if key in entry}


def candidates(rows, entries, metric=GENERAL_INDEX):
    result, skipped, matched = [], [], set()
    # Prefer release slugs over display names (e.g. an older identically named Qwen).
    releases = {}
    for index, entry in enumerate(entries):
        exact = [r for r in rows if normalized(r["slug"]) in entry["keys"]]
        releases[index] = {model_name(r) for r in exact} if exact else entry["keys"]
    for model in rows:
        matches = [entry for index, entry in enumerate(entries) if model_name(model) in releases[index]]
        if not matches:
            continue
        for entry in matches:
            matched.add((entry["provider"], entry["model_id"]))
        evaluations = model.get("evaluations") or {}
        cost_block = model.get("artificial_analysis_intelligence_index_cost") or {}
        task_cost = (cost_block.get("cost_per_task") or {}) if isinstance(cost_block, dict) else {}
        score = evaluations.get(metric) if isinstance(evaluations, dict) else None
        cost = task_cost.get("total_cost") if isinstance(task_cost, dict) else None
        if not number(score) or not number(cost):
            skipped.append({"id": model["id"], "name": model["name"], "reason": "missing/invalid intelligence or cost per task"})
            continue
        result.append({"id": model["id"], "slug": model["slug"], "name": model["name"],
                       "intelligence": score, "cost_per_task_usd": cost,
                       "access": [access_route(m) for m in matches]})
    unmatched = [access_route(e) for e in entries
                 if (e["provider"], e["model_id"]) not in matched]
    return result, skipped, unmatched


def pareto(rows):
    return sorted((row for row in rows if not any(
        other["intelligence"] >= row["intelligence"]
        and other["cost_per_task_usd"] <= row["cost_per_task_usd"]
        and (other["intelligence"] > row["intelligence"]
             or other["cost_per_task_usd"] < row["cost_per_task_usd"])
        for other in rows)), key=lambda r: (r["cost_per_task_usd"], -r["intelligence"], r["id"]))


def choices(rows):
    """Reference points for comparison. Maximum efforts are left out, as everywhere a model is suggested."""
    frontier = pareto([row for row in rows if benchmark_effort(row["name"]) not in account.HEAVY])
    if not frontier:
        return dict.fromkeys(("economical", "balanced", "most_capable"))
    low, high = frontier[0], max(frontier, key=lambda r: (r["intelligence"], -r["cost_per_task_usd"]))
    cost_range = high["cost_per_task_usd"] - low["cost_per_task_usd"]
    score_range = high["intelligence"] - low["intelligence"]
    def distance(row):
        return ((row["cost_per_task_usd"] - low["cost_per_task_usd"]) / (cost_range or 1)) ** 2 + (
            (high["intelligence"] - row["intelligence"]) / (score_range or 1)) ** 2
    balanced = min(frontier, key=lambda r: (distance(r), r["cost_per_task_usd"], r["id"]))
    return {"economical": low, "balanced": balanced, "most_capable": high}


def percentile_score(scores, percentile):
    scores = sorted(scores)
    return scores[max(0, math.ceil(percentile / 100 * len(scores)) - 1)]


def quality_thresholds(data, minimums, metric=GENERAL_INDEX):
    scores = []
    for row in data["data"]:
        evaluations = row.get("evaluations")
        score = evaluations.get(metric) if isinstance(evaluations, dict) else None
        if number(score):
            scores.append(score)
    if not scores:
        raise RecommendationError("No valid AA scores for quality thresholds")
    thresholds = {lane: {"min_percentile": percentile,
                         "min_intelligence": percentile_score(scores, percentile)}
                  for lane, percentile in minimums.items()}
    return thresholds, len(scores)


def lane_recommendations(rows, host, thresholds):
    specs = [
        ("session", "Session", "Architecture and coordination", [host],
         "/model", "Architecture, planning and coordination"),
        ("routine", "implementer-routine", "Routine implementation", ["codex"],
         "implementer-routine agent" if host == "claude" else "advisor.py run routine",
         "The spec determines the outcome; mechanical edits and ordinary features"),
        ("complex", "implementer-complex", "Complex implementation", ["codex"],
         "implementer-complex agent" if host == "claude" else "advisor.py run complex",
         "Subtle concurrency, hard debugging and wide refactors"),
        ("second-opinion", "second-opinion", "Independent read-only advice and final review",
         ["codex"] if host == "claude" else ["claude", "codex"],
         "second-opinion agent" if host == "claude" else "advisor.py opinion",
         "Commitment boundaries and always once at the end, in a separate context"),
        ("escalation", "implementer-escalation", "Failed twice, or security-sensitive", ["claude"] if host == "claude" else [],
         "implementer-escalation agent" if host == "claude" else "",
         "A clean context with the failing evidence; never the default lane"),
        ("verification", "verifier", "Verification and tests", [], "",
         "After implementation: run tests, validate acceptance criteria and check regressions; report evidence"),
    ]
    result = []
    for lane, component, role, providers, invocation, route_when in specs:
        threshold = thresholds[lane]
        selected = cheapest_above(rows, threshold["min_intelligence"])
        # Route support describes execution; it must never filter the ranking.
        access = next((a for a in selected["access"] if a["provider"] in providers), selected["access"][0]) if selected else None
        supported = bool(access and access["provider"] in providers)
        result.append({"lane": lane, "component": component, "role": role,
                       "policy": "cheapest_above_quality_floor", **threshold, "route_supported": supported,
                       "invocation": invocation if supported else access["provider"] + " manually; plugin route unavailable" if access else "—",
                       "route_when": route_when, "model": selected, "access": access,
                       "benchmark_effort": benchmark_effort(selected["name"]) if selected else None,
                       "reason": "Cheapest model meeting the quality floor, below maximum effort" if selected else
                                 "No model in your active subscriptions meets this quality floor; no automatic downgrade"})
    return result


def cheapest_above(rows, floor):
    """Skip maximum efforts, except where the benchmark tested nothing else (rows carrying their own effort).

    Takes every row, not the frontier: a maximum effort there can hide the best option that remains.
    """
    eligible = [row for row in rows if row["intelligence"] >= floor
                and ("effort" in row or benchmark_effort(row["name"]) not in account.HEAVY)]
    return min(eligible, key=lambda r: (r["cost_per_task_usd"], -r["intelligence"], r["id"])) if eligible else None


def task_recommendations(data, entries, general_frontier, runs=None):
    """Compare models per kind of work, each against the population of its own benchmark."""
    def task(key, label, benchmark, rows, floor, **facts):
        frontier = pareto(rows)
        return {"task": key, "label": label, "benchmark": benchmark, "min_percentile": TASK_PERCENTILE, "min_score": floor,
                "good_value": cheapest_above(rows, floor),
                "frontier": frontier, **facts}
    result = []
    if runs:
        rows = coding_candidates(runs, entries)
        result.append(task("coding", "Coding", CODING_BENCHMARK, rows, percentile_score([run["score"] for run in runs], TASK_PERCENTILE),
                           cost_basis="Measured API cost per benchmark trial", effort_compared=False, unscored=[], results=rows))
    leading = {row["id"] for row in general_frontier}
    for key, label, metric in TASKS:
        rows, skipped, _ = candidates(data["data"], entries, metric)
        try:
            floor = quality_thresholds(data, {key: TASK_PERCENTILE}, metric)[0][key]["min_intelligence"]
        except RecommendationError:
            continue
        name = metric.replace("artificial_analysis_", "AA ").replace("_", " ")
        result.append(task(key, label, name, rows, floor, effort_compared=True,
                           cost_basis="AA Intelligence Index cost per task" + ("" if metric == GENERAL_INDEX else "; proxy, not this index's own cost"),
                           unscored=[row["name"] for row in skipped if row["id"] in leading]))
    return result


def undocumented_efforts(frontier):
    notes = []
    for row in frontier:
        effort = benchmark_effort(row["name"])
        for access in row["access"]:
            listed = access.get("catalog", {}).get("efforts")
            if effort and listed and effort not in listed:
                notes.append(f"models.dev does not list effort {effort} for {access['provider']}: {access['model_id']}.")
    return notes


def report(data, entries, warnings, source, host="codex", minimums=None, catalog_source=CATALOG_URL, runs=None, coding_source=None):
    rows, skipped, unmatched = candidates(data["data"], entries)
    frontier = pareto(rows)
    if not frontier:
        raise RecommendationError("No matched models have both intelligence and cost per task. Check access IDs and AA coverage.")
    thresholds, population_count = quality_thresholds(data, minimums if minimums is not None else MIN_PERCENTILES)
    return {"source": SOURCE, "data_source": source, "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "intelligence_index_version": data["intelligence_index_version"],
            "catalog_source": catalog_source, "coding_source": coding_source,
            "axes": {"maximize": "intelligence", "minimize": "cost_per_task_usd"},
            "cost_basis": "AA benchmark API cost per task; NOT subscription price, quota or Go allowance consumption",
            "balance_method": "Equal-weight normalized distance to ideal intelligence/cost within the filtered frontier",
            "recommendations": choices(rows), "host": host,
            "selection_method": "Cheapest model meeting each role's minimum intelligence percentile, below maximum effort",
            "quality_reference": {"population_count": population_count,
                                  "population": "All AA entries with valid Intelligence Index, including effort variants, before subscription filtering",
                                  "method": "Nearest-rank percentile of general intelligence, computed locally; not an AA coding percentile"},
            "lane_recommendations": lane_recommendations(rows, host, thresholds),
            "task_recommendations": task_recommendations(data, entries, frontier, runs),
            "frontier": frontier, "candidate_count": len(rows), "skipped": skipped, "unmatched": unmatched,
            "warnings": warnings + undocumented_efforts(frontier) + ["Roles are ranked by the general Intelligence Index; compare the coding row before choosing an implementer model. Benchmark effort variants are shown; CLI support is not verified.",
                                      "Public catalogs do not prove subscription entitlement, remaining quota, region or privacy eligibility.",
                                      "Lane policies are advisor heuristics, not AA endorsements. Review independence requires a separate context; models may repeat.",
                                      "All active subscriptions compete for every role. Unsupported plugin routes are marked for manual use, not excluded from ranking."]}


def price(block):
    return " / ".join("—" if block[key] is None else f"${block[key]:g}" for key in ("input", "cache_read", "output"))


def print_tasks(value):
    def pick(row):
        if not row:
            return "No qualifying model"
        harness = f" (run in {row['harness']})" if "harness" in row else ""
        # Coding runs compare models; naming the tested effort here would read as advice to use it.
        name = row["name"].rsplit(" (", 1)[0] if "effort" in row else row["name"]
        return f"{name}, {row['access'][0]['provider']}: {row['intelligence']:g} at ${row['cost_per_task_usd']:.2f}{harness}"
    print("\nBest model by kind of work (score at API cost per task; compare within a row only):")
    print(f"| Work | Measured by | Good value (cheapest at P{TASK_PERCENTILE} or above) | Effort |")
    print("| --- | --- | --- | --- |")
    for task in value["task_recommendations"]:
        print("| " + " | ".join(cell.replace("|", "\\|") for cell in (
            task["label"], f"{task['benchmark']} >= {task['min_score']:g}", pick(task["good_value"]),
            "compared" if task["effort_compared"] else "as tested only")) + " |")
    for task in value["task_recommendations"]:
        if task["unscored"]:
            print(f"  {task['label']}: no score for {', '.join(task['unscored'])}")
    print("  Other than general work, AA rows use the Intelligence Index cost as a proxy for the task's cost.")
    coding = next((task for task in value["task_recommendations"] if task["task"] == "coding"), None)
    if not coding:
        return
    print(f"\n{CODING_BENCHMARK} from {value['coding_source']}. Picks a model, not an effort: most models ran only at their highest.")
    print("| Model (tested effort) | Access | Score | Cost per trial | Harness | Date | Beaten on score and cost by |")
    print("| --- | --- | --- | --- | --- | --- | --- |")
    known = {(a["provider"], a["model_id"]) for row in value["frontier"] for a in row["access"]}
    leading = {row["id"] for row in coding["frontier"]}
    for row in sorted(coding["results"], key=lambda r: (-r["intelligence"], r["cost_per_task_usd"])):
        if row["id"] not in leading and not any((a["provider"], a["model_id"]) in known for a in row["access"]):
            continue
        better = [r for r in coding["frontier"] if r["id"] != row["id"] and r["intelligence"] >= row["intelligence"]
                  and r["cost_per_task_usd"] <= row["cost_per_task_usd"]] if row["id"] not in leading else []
        print("| " + " | ".join(str(cell).replace("|", "\\|") for cell in (
            row["name"], ", ".join(f"{a['provider']}: {a['model_id']}" for a in row["access"]), f"{row['intelligence']:g}%",
            f"${row['cost_per_task_usd']:.2f}", row["harness"], row["date"], better[0]["name"] if better else "—")) + " |")


def print_catalog(value):
    routes = {(access["provider"], access["model_id"]): access["catalog"]
              for row in value["frontier"] for access in row["access"] if "catalog" in access}
    if routes:
        print(f"\nModel facts from {value['catalog_source']} (list prices, USD per 1M tokens: input / cache read / output):")
        print("| Access / model ID | Price | Long-context price | Context | Released | Efforts |")
        print("| --- | --- | --- | --- | --- | --- |")
        for (provider, model_id), facts in sorted(routes.items()):
            tiers = "; ".join(f">{tier['above_tokens']:,}: {price(tier)}" for tier in facts["long_context_usd_per_1m_tokens"])
            context = f"{facts['context_tokens']:,}" if facts["context_tokens"] else "—"
            print(f"| {provider}: {model_id} | {price(facts['usd_per_1m_tokens'])} | {tiers or '—'} | {context} | "
                  f"{facts['release_date'] or '—'} | {', '.join(facts['efforts'] or ['—'])} |")
    unscored = [entry for entry in value["unmatched"] if "catalog" in entry]
    if unscored:
        print("\nIn your catalogs without an exact AA match (not ranked), newest first:")
        for entry in sorted(unscored, key=lambda e: e["catalog"]["release_date"] or "", reverse=True):
            facts = entry["catalog"]
            print(f"  {entry['provider']}: {entry['model_id']} | {price(facts['usd_per_1m_tokens'])} | released {facts['release_date'] or '—'}")


def print_report(value):
    print(f"\n{SOURCE}\nIndex v{value['intelligence_index_version']} | {value['data_source']} | {value['retrieved_at']}")
    print(value["cost_basis"])
    print(f"\nSuggested setup for the {value['host'].title()} plugin (not applied):")
    print("| Component | Role | Minimum quality | Suggested model (AA variant) | Access / model ID | Invocation | Route here when |")
    print("| --- | --- | --- | --- | --- | --- | --- |")
    for lane in value["lane_recommendations"]:
        row, access = lane["model"], lane["access"]
        cells = [lane["component"], lane["role"], f"P{lane['min_percentile']:g} / AA >= {lane['min_intelligence']:g}",
                 row["name"] if row else "No qualifying model",
                 f"{access['provider']}: {access['model_id']}" if access else "—", lane["invocation"], lane["route_when"]]
        print("| " + " | ".join(cell.replace("|", "\\|") for cell in cells) + " |")
    for lane in value["lane_recommendations"]:
        row = lane["model"]
        metrics = f" | AA {row['intelligence']:g} | ${row['cost_per_task_usd']:.4f}/task" if row else ""
        print(f"  {lane['component']}: {lane['reason']}{metrics}")
    print_tasks(value)
    print("\nPareto frontier (no cheaper equally capable candidate in your selection):")
    for row in value["frontier"]:
        print(f"  {row['name']} | AA {row['intelligence']:g} | ${row['cost_per_task_usd']:.4f}/task")
    print_catalog(value)
    print(f"\n{len(value['skipped'])} excluded for missing metrics; {len(value['unmatched'])} catalog entries without an exact AA match.")
    print("Selection: " + value["selection_method"])
    print(f"Quality reference: {value['quality_reference']['population_count']} AA entries; " + value["quality_reference"]["method"])
    for warning in value["warnings"]:
        print("Note: " + warning)


def profile_path():
    return Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "arch-advisor/recommendations.json"


def ask_providers(path):
    saved = read_json(path) if path.exists() else {"providers": ["claude", "codex"]}
    if (not isinstance(saved, dict) or not isinstance(saved.get("providers"), list)
            or any(not isinstance(p, str) or p not in PROVIDERS for p in saved["providers"])):
        raise RecommendationError("Invalid recommendation access profile")
    selected = []
    print("Tens acesso a quê? (s/n; Enter mantém a seleção; q cancela)")
    for provider in PROVIDERS:
        default = provider in saved["providers"]
        label = "OpenCode Go" if provider == "opencode" else provider.title()
        while True:
            answer = input(f"  [{'✓' if default else '✗'}] {label}: ").strip().lower()
            if answer == "q":
                raise KeyboardInterrupt
            if answer in ("", "s", "sim", "y", "yes", "n", "não", "nao", "no"):
                enabled = default if not answer else answer in ("s", "sim", "y", "yes")
                if enabled:
                    selected.append(provider)
                break
    return selected


def save_profile(path, providers):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".recommendations-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"providers": providers}, stream, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def percentile_override(value):
    try:
        lane, raw = value.split("=", 1)
        percentile = float(raw)
        if lane not in MIN_PERCENTILES or not number(percentile) or percentile > 100:
            raise ValueError
        return lane, percentile
    except ValueError:
        raise argparse.ArgumentTypeError("Use " + "|".join(MIN_PERCENTILES) + "=NUMBER, with NUMBER between 0 and 100") from None


def add_arguments(parser, default_host="codex"):
    parser.add_argument("--min-percentile", action="append", type=percentile_override, default=[], metavar="ROLE=0..100",
                        help="Override the minimum general-intelligence percentile; repeat per role. Defaults: " + ", ".join(f"{role}={value}" for role, value in MIN_PERCENTILES.items()))
    parser.add_argument("--host", choices=("claude", "codex"), default=default_host,
                        help="Current plugin, used only to label execution support; never filters recommendations")
    parser.add_argument("--providers", nargs="+", choices=PROVIDERS, help="Skip the interactive access questions")
    parser.add_argument("--available", type=Path, help="JSON map of selected providers to account-confirmed catalog model IDs")
    parser.add_argument("--data", type=Path, help="Complete single-page AA JSON snapshot instead of the live API")
    parser.add_argument("--catalog", type=Path, help="models.dev JSON snapshot instead of the live catalog")
    parser.add_argument("--coding", type=Path, help="Saved Terminal-Bench leaderboard page; with --catalog alone, coding results are skipped")
    parser.add_argument("--profile", type=Path, default=profile_path(), help="Access preference file; contains no keys")
    parser.add_argument("--json", action="store_true")


def run(args):
    interactive = args.providers is None
    if interactive and (not sys.stdin.isatty() or not sys.stdout.isatty() or args.json):
        raise RecommendationError("Use --providers claude codex [opencode] outside an interactive terminal")
    providers = ask_providers(args.profile) if interactive else list(dict.fromkeys(args.providers))
    if not providers:
        raise RecommendationError("Select at least one provider")
    if args.data:
        data = validate_page(read_json(args.data), 1)
        if data["pagination"]["has_more"]:
            raise RecommendationError("--data must include all models in a single-page snapshot")
    else:
        key, prompted = api_key(interactive)
        data = load_aa(key)
        if prompted:
            try:
                keychain_key(key)
            except RecommendationError as error:
                print(f"Warning: key not saved. {error}", file=sys.stderr)
            else:
                # A first key makes automatic lane choices possible; do not wait for the daily check.
                account.schedule(now=True)
    catalog = read_json(args.catalog) if args.catalog else fetch_json(CATALOG_URL)
    entries, warnings = available_models(catalog, providers, read_json(args.available) if args.available else None)
    runs = coding_source = None
    # A catalog snapshot means offline use, so only read coding results when also given a file.
    if args.coding or not args.catalog:
        try:
            if args.coding:
                runs, coding_source = parse_coding_runs(args.coding.read_text(encoding="utf-8")), f"local snapshot: {args.coding}"
            else:
                runs, coding_source = parse_coding_runs(fetch_text(CODING_URL)), CODING_URL
        except RecommendationError as error:
            if args.coding:
                raise
            warnings.append(f"Coding comparison unavailable; role suggestions unaffected. {error}")
    minimums = dict(MIN_PERCENTILES, **dict(args.min_percentile))
    value = report(data, entries, warnings, f"local snapshot: {args.data}" if args.data else AA_URL, args.host, minimums,
                   f"local snapshot: {args.catalog}" if args.catalog else CATALOG_URL, runs, coding_source)
    if args.json:
        print(json.dumps(value, indent=2, ensure_ascii=False))
    else:
        print_report(value)
    if interactive:
        save_profile(args.profile, providers)
    return 0


def main(argv=None, default_host="codex"):
    parser = argparse.ArgumentParser(description=__doc__)
    add_arguments(parser, default_host)
    args = parser.parse_args(argv)
    try:
        return run(args)
    except (RecommendationError, OSError) as error:
        print(f"arch-advisor recommend: {error}", file=sys.stderr)
        return 4
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled; no access preferences saved.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
