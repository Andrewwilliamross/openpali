"""Matured fixed-horizon Brier scores for frozen forecasts and subsequently observed stages."""

from collections import defaultdict
from datetime import date, timedelta


def score(forecast, truth):
    vintage = date.fromisoformat(forecast["as_of"])
    observed = date.fromisoformat(truth["data_through"])
    if observed < vintage:
        raise ValueError("truth predates forecast")
    homes = {h["ain"]: h for h in truth["homes"]}
    metrics = {}
    for weeks in (1, 2, 4, 13, 26, 52, 104):
        due = vintage + timedelta(weeks=weeks)
        if due > observed:
            break
        cohorts = defaultdict(list)
        unmatched = 0
        for prediction in forecast["homes"]:
            if (home := homes.get(prediction["ain"])) is None:
                unmatched += 1
                continue
            for stage, distribution in prediction["remaining"].items():
                dt = home["reached"][stage]
                hit = int(bool(dt) and dt <= due.isoformat())
                chance = distribution[f"chance_within_{weeks}_weeks"]
                if not 0 <= chance <= 1:
                    raise ValueError("invalid probability")
                for group in ("all", home["jurisdiction"]):
                    cohorts[group, stage].append((chance, hit))
        rows = []
        for (group, stage), values in sorted(cohorts.items()):
            n = len(values)
            rows.append(
                {
                    "jurisdiction": group,
                    "stage": stage,
                    "n": n,
                    "reached": sum(h for _, h in values),
                    "mean_predicted": sum(p for p, _ in values) / n,
                    "brier": sum((p - h) ** 2 for p, h in values) / n,
                }
            )
        metrics[str(weeks)] = {
            "through": str(due),
            "unmatched_lots": unmatched,
            "by_stage": rows,
        }
    return {
        "forecast_day": str(vintage),
        "observation_day": str(observed),
        "horizons_weeks": metrics,
    }
