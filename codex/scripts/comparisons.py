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


def describe(rows, metrics):
    assessed = [r for r in rows if r["outcome"] != "unknown"]
    accepted = [r for r in assessed if r["outcome"] == "accepted"]
    first = sum(r["attempts"] == 1 for r in accepted)
    times = sorted(r["duration_seconds"] for r in rows)
    costs = {}
    for key in metrics:
        data = [r[key] for r in rows if r.get(key) is not None]
        comparable = key != "quota_units" or len({r.get("quota_key") for r in rows}) == 1
        total = sum(data) if comparable and len(data) == len(rows) else None
        complete = comparable and all(r.get(key) is not None for r in assessed)
        costs[key] = dict(samples=len(data), coverage=len(data)/len(rows), total=total,
                          per_accepted=sum(r[key] for r in assessed)/len(accepted) if accepted and complete else None)
    return dict(tasks=len(rows), assessed=len(assessed), verified_fraction=len(assessed)/len(rows),
                evidence_types=dict(Counter(
                    next((key for key in ("test", "review", "user") if (r["evidence"] or "").startswith(key+":")),
                         "other") for r in assessed)),
                first_pass_accepted=first, accepted_after_retry=len(accepted)-first,
                first_pass_rate=first/len(assessed) if assessed else None,
                rejected=len(assessed)-len(accepted), unknown=len(rows)-len(assessed),
                interruptions=sum(r["interruptions"] for r in rows),
                technical_failures=sum(r["technical_failures"] for r in rows),
                retries=sum(r["attempts"]-1 for r in rows), escalations=sum(r["escalations"] for r in rows),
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
        old_first, new_first = [sum(r["outcome"] == "accepted" and r["attempts"] == 1
                                    for r in part)/len(part) for part in (a, b)]
        segment.update(baseline_acceptance=old_good/len(a), candidate_acceptance=new_good/len(b),
                       baseline_first_pass=old_first, candidate_first_pass=new_first)
        if new_good/len(b) < old_good/len(a) or new_first < old_first:
            result["blocked"] = "quality_or_first_pass_regression"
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
