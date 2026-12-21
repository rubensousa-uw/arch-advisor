"""Descriptive coverage and like-for-like comparisons of observed tasks."""
from collections import Counter, defaultdict
from math import ceil
from statistics import mean, median, NormalDist


def axis(before, after):
    if (before["provider"], before["model"]) == (after["provider"], after["model"]):
        return "effort"
    if before["effort"] is not None and before["effort"] == after["effort"]:
        return "model"
    return "combination"


def preference(candidate):
    # Only called after applying all evidence gates.
    return ({"effort": 2, "model": 1, "combination": 0}[candidate["axis"]],
            candidate["quality_difference_lower_bound"], candidate["saving_interval"][0])


def first_pass(row):
    return row["outcome"] == "accepted" and row["attempts"] == 1 and row.get("technical_status") != "recovered"


def evidence(rows):
    # A rescue counts toward total work, but cannot prove the original option passed.
    tests = Counter(r["technical_status"] for r in rows if not r["escalations"]
                    and r["technical_status"] in ("passed", "recovered", "failed"))
    n = sum(tests.values())
    retries = sum(r["attempts"] - 1 for r in rows)
    return dict(technical_results=dict(Counter(r["technical_status"] for r in rows)),
                conclusive_tests=n, test_coverage=n/len(rows),
                test_first_pass_rate=tests["passed"]/n if n else None,
                test_pass_rate=(tests["passed"]+tests["recovered"])/n if n else None,
                retries=retries, retries_per_task=retries/len(rows),
                switched_tasks=sum(bool(r["escalations"]) for r in rows),
                accepted=sum(r["outcome"] == "accepted" for r in rows),
                rejected=sum(r["outcome"] == "rejected" for r in rows))


def describe(rows, metrics):
    assessed = [r for r in rows if r["outcome"] != "unknown"]
    accepted = [r for r in assessed if r["outcome"] == "accepted"]
    first = sum(first_pass(r) for r in accepted)
    times = sorted(r["duration_seconds"] for r in rows)
    costs = {}
    for key in metrics:
        data = [r[key] for r in rows if r.get(key) is not None]
        comparable = key != "quota_units" or len({r.get("quota_key") for r in rows}) == 1
        total = sum(data) if comparable and len(data) == len(rows) else None
        complete = comparable and all(r.get(key) is not None for r in assessed)
        costs[key] = dict(samples=len(data), coverage=len(data)/len(rows), total=total,
                          per_accepted=sum(r[key] for r in assessed)/len(accepted) if accepted and complete else None)
    return dict(**evidence(rows),
                signals=dict(sum((Counter(r["signals"]) for r in rows), Counter())),
                intent_sources=dict(Counter(r["intent_source"] for r in rows)),
                classifiers=dict(Counter(r["classifier"] for r in rows)),
                tasks=len(rows), assessed=len(assessed), verified_fraction=len(assessed)/len(rows),
                evidence_types=dict(Counter(
                    next((key for key in ("test", "review", "user") if (r["evidence"] or "").startswith(key+":")),
                         "other") for r in assessed)),
                first_pass_accepted=first, accepted_after_retry=len(accepted)-first,
                first_pass_rate=first/len(assessed) if assessed else None,
                unknown=len(rows)-len(assessed),
                interruptions=sum(r["interruptions"] for r in rows),
                technical_failures=sum(r["technical_failures"] for r in rows),
                escalations=sum(r["escalations"] for r in rows),
                median_seconds=median(times), p90_seconds=times[ceil(.90*len(times))-1],
                quota_key=rows[0]["quota_key"] if costs["quota_units"]["total"] is not None else None,
                resources=costs)


def partition(rows):
    parts = defaultdict(list)
    for row in rows:
        parts[row["difficulty"]].append(row)
    return parts


def weighted_saving(left, right, weights, key):
    """Standardise total resource and accepted count to the same task mix."""
    def unit_cost(groups):
        total = rate = 0
        for level, weight in weights.items():
            items = groups[level]
            if any(r.get(key) is None for r in items):
                return None
            total += weight * mean(r[key] for r in items)
            rate += weight * sum(r["outcome"] == "accepted" for r in items)/len(items)
        return total/rate if rate else None
    old, new = unit_cost(left), unit_cost(right)
    if old is None or new is None:
        return None
    return dict(before=old, after=new, saved=old-new, fraction=(old-new)/old if old else None)


def compare(left, right, metric, minimum, confidence, count, interval, wilson, timing=False):
    """Stratify before comparing. Both options must cover the entire pair's workload."""
    groups = partition(left), partition(right)
    frequencies = Counter(r["difficulty"] for r in left+right)
    weights = {level: n/(len(left)+len(right)) for level, n in sorted(frequencies.items())}
    result = dict(axis=axis(left[0]["option"], right[0]["option"]), to=right[0]["option"],
                  weights=weights, segments=[], blocked=None)
    alpha = (1-confidence)/(count*len(weights))
    z = NormalDist().inv_cdf(1-alpha/2)
    raw = mean(r[metric] for r in left) - mean(r[metric] for r in right)
    adjusted = quality = 0
    bounds = [0., 0.]
    for level, weight in weights.items():
        a, b = [g[level] for g in groups]
        segment = dict(difficulty=level, baseline_tasks=len(a), candidate_tasks=len(b))
        result["segments"].append(segment)
        if level == "unknown" or min(len(a), len(b)) < minimum:
            result["blocked"] = "insufficient_difficulty_coverage"
            continue
        old, new = [r[metric] for r in a], [r[metric] for r in b]
        delta = mean(old)-mean(new)
        segment.update(baseline_mean=mean(old), candidate_mean=mean(new), saving=delta)
        adjusted += weight*delta
        limits = interval(old, new, 1-alpha)
        for i in range(2):
            bounds[i] += weight*limits[i]
        if delta < 0:
            result["blocked"] = "slower_segment"
        if timing:
            continue
        old_good, new_good = [sum(r["outcome"] == "accepted" for r in part) for part in (a, b)]
        old_first, new_first = [sum(first_pass(r) for r in part)/len(part) for part in (a, b)]
        segment.update(baseline_acceptance=old_good/len(a), candidate_acceptance=new_good/len(b),
                       baseline_first_pass=old_first, candidate_first_pass=new_first)
        if new_good/len(b) < old_good/len(a) or new_first < old_first:
            result["blocked"] = "quality_or_first_pass_regression"
        elif any(r["escalations"] for r in b):
            result["blocked"] = "candidate_switched_option"
        elif mean(r["attempts"] for r in b) > mean(r["attempts"] for r in a):
            result["blocked"] = "more_retries"
        if new_good == len(b) and old_good == len(a):
            bound = alpha**(1/len(b)) - 1
        else:
            bound = wilson(new_good, len(b), z)[0] - wilson(old_good, len(a), z)[1]
        quality += weight*bound
    if any("saving" not in segment for segment in result["segments"]):
        result["blocked"] = "insufficient_difficulty_coverage"
        return result
    result.update(raw_saving=raw, adjusted_saving=adjusted, saving_interval=bounds)
    if raw*adjusted < 0:
        result["blocked"] = "direction_reversal"
    if not timing:
        result["quality_difference_lower_bound"] = quality
        keys = ["duration_seconds", "tokens", "api_cost_usd"]
        quota = {r["quota_key"] for r in left+right}
        if len(quota) == 1 and None not in quota:
            keys.append("quota_units")
            result["quota_key"] = next(iter(quota))
        savings = {k: weighted_saving(*groups, weights, k) for k in keys}
        result["per_accepted"] = savings
        if not result["blocked"] and savings.get(metric) and savings[metric]["saved"] < 0:
            result["blocked"] = "higher_cost_per_acceptance"
    return result


def advisory(local, projects):
    """Descriptive comparisons only. Pair within a project before averaging projects."""
    result = []
    for difficulty, current in partition(local).items():
        if difficulty == "unknown":
            continue
        last = max(current, key=lambda r: r["last_attempt_at"])
        baseline = last.get("last_option", last["option"])
        if last["source"] != "hook" or not baseline["effort"]:
            continue
        pairs = defaultdict(list)
        for index, project in enumerate(projects):
            groups = defaultdict(list)
            for row in project:
                if (row["source"] == "hook" and row["role"] == last["role"] and row["context"] == last["context"]
                        and row["difficulty"] == difficulty and row["option"]["effort"] and row["exit_code"] == 0):
                    groups[tuple(row["option"].items())].append(row)
            before = groups.pop(tuple(baseline.items()), [])
            if before:
                for choice, after in groups.items():
                    pairs[choice].append((index, before, after))
        for choice, matched in pairs.items():
            local_pairs = [pair for pair in matched if pair[0] == 0]
            for source, pairs_for_source in (("local", local_pairs), ("cross_project", matched)):
                if len(pairs_for_source) < (2 if source == "cross_project" else 1):
                    continue
                result.append(advisory_pair(source, pairs_for_source, difficulty, baseline, dict(choice)))
    return result


def advisory_pair(source, pairs, difficulty, baseline, candidate):
    """Keep terminal checks and automatic tests on separate axes. Never create proposals."""
    totals = [[], []]
    savings = []
    deltas = []
    first_deltas = []
    retry_deltas = []
    blocked = None
    for _, left, right in pairs:
        for group, items in zip(totals, (left, right)):
            group.extend(items)
        saving = mean(r["duration_seconds"] for r in left) - mean(r["duration_seconds"] for r in right)
        savings.append(saving)
        if saving < 0:
            blocked = "slower_project"
        before, after = evidence(left), evidence(right)
        retry_deltas.append(after["retries_per_task"]-before["retries_per_task"])
        if after["rejected"]:
            blocked = "explicit_rejection"
        elif after["switched_tasks"]:
            blocked = "candidate_switched_option"
        elif retry_deltas[-1] > 0:
            blocked = "more_retries"
        if before["conclusive_tests"] and after["conclusive_tests"]:
            first_deltas.append(after["test_first_pass_rate"]-before["test_first_pass_rate"])
            deltas.append(after["test_pass_rate"]-before["test_pass_rate"])
            if deltas[-1] < 0 or first_deltas[-1] < 0:
                blocked = blocked or "technical_regression"
            if after["test_coverage"] < before["test_coverage"]:
                blocked = blocked or "lower_test_coverage"
    raw = mean(r["duration_seconds"] for r in totals[0]) - mean(r["duration_seconds"] for r in totals[1])
    adjusted = mean(savings)
    if raw * adjusted < 0:
        blocked = "direction_reversal"
    before, after = map(evidence, totals)
    if len(deltas) != len(pairs) or min(before["conclusive_tests"], after["conclusive_tests"]) < 10:
        blocked = blocked or "insufficient_test_evidence"
    evaluate = not blocked and (adjusted > 0 or mean(deltas) > 0 or mean(first_deltas) > 0 or mean(retry_deltas) < 0)
    return {"source": source, "projects": len(pairs), "difficulty": difficulty, "axis": axis(baseline, candidate),
            "from": baseline, "to": candidate, "baseline_tasks": len(totals[0]), "candidate_tasks": len(totals[1]),
            "technical_results": [before["technical_results"], after["technical_results"]],
            "baseline_evidence": before, "candidate_evidence": after,
            "test_first_pass_rate_delta": mean(first_deltas) if first_deltas else None,
            "retries_per_task_delta": mean(retry_deltas),
            "matched_test_projects": len(deltas), "test_pass_rate_delta": mean(deltas) if deltas else None,
            "adjusted_saving_seconds": adjusted, "blocked": blocked,
            "action": "evaluate_only" if evaluate else "collect"}
