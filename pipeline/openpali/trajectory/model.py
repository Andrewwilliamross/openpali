"""Stage-by-stage rebuild forecast for every destroyed City of Los Angeles lot.

Method, in plain terms:

* Time runs in weeks from the fire. Each lot sits on one rung of the ladder in
  ``timeline.STAGES``.
* One gradient-boosted model learns the weekly chance that a home leaves its
  current rung, given what was known about the home on a "landmark" date, which
  rung it is on, and how long it has been there. Homes still waiting count as
  evidence for every week they waited, so unfinished homes are not ignored
  (this is how right-censoring is handled).
* Training rows are built the way forecasts are made: facts are frozen at a
  landmark date and the home is followed forward from there. A forecast never
  uses a kind of information the model was not trained to use the same way.
* A forecast chains the weekly chances rung by rung, which gives the full
  distribution of the date each remaining stage is reached and how long each
  stage is expected to take for that home.
* ``backtest`` refits using only what was known on an earlier date and scores
  the forecasts against what then happened.

Run from the repo root (PYTHONPATH=pipeline):
  pipeline/.venv/bin/python -m openpali.trajectory.model backtest
  pipeline/.venv/bin/python -m openpali.trajectory.model forecast
"""

from __future__ import annotations

import gzip
import json
import os
import sys
from datetime import date, timedelta

import numpy as np
from scipy.spatial import cKDTree
from sklearn.compose import ColumnTransformer
from sklearn.pipeline import Pipeline
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import roc_auc_score

from .dates import FIRE
from .timeline import OUT
from .stages import PASSED, STAGES

TOP = len(STAGES) - 1          # occupancy
HORIZON = 520                  # weeks simulated forward
DCAP = 130                     # weeks-in-stage beyond which the weekly chance is held flat
FAILED = {"Corrections Issued", "Not Ready for Inspection", "No Access for Inspection"}
KINDS = ["grading", "retaining_wall", "shoring", "pool", "sprinkler", "demolition", "second_building", "site_structure"]
CATEGORICAL = ["bluff", "roe", "structure", "geohazard_zone", "construction", "review_track", "office", "eligibility", "zone", "use"]


def week(day: date | None) -> int | None:
    return None if day is None else max(0, (day - FIRE).days // 7)


def as_date(value) -> date | None:
    return date.fromisoformat(value) if value else None


LATE_SIGNS = ("Gas Test", "Underground Mechanical")
RECENT = 13   # weeks used for the pace check
HALF_LIFE = float(os.environ.get("TRAJECTORY_HALF_LIFE", 26))   # weeks
WORKS = ("sewer_permit", "sewer_charge", "sidewalk_driveway", "utility_excavation")


class Homes:
    """City lots with weekly stage paths and the pieces needed to build features as of any week."""

    def __init__(self, data) -> None:
        self.through = date.fromisoformat(data["data_through"])
        self.last_week = ((self.through - FIRE).days + 6) // 7
        self.origin = self.through - timedelta(weeks=self.last_week)
        self.homes = data["homes"]
        n = len(self.homes)
        self.entry = np.full((n, TOP + 1), 10_000, dtype=np.int32)
        self.entry[:, 0] = 0
        for i, home in enumerate(self.homes):
            for k, stage in enumerate(STAGES[1:], 1):
                reached = self.week(as_date(home["reached"][stage]))
                if reached is not None:
                    self.entry[i, k] = reached
        weeks = np.arange(self.last_week + 1)
        self.state = (self.entry[:, :, None] <= weeks[None, None, :]).sum(axis=1).astype(np.int8) - 1
        current_entry = np.take_along_axis(self.entry, self.state.astype(np.int64), axis=1)
        self.in_state = (weeks[None, :] - current_entry).astype(np.int16)
        located = [i for i,h in enumerate(self.homes) if h["lat"] is not None and h["lon"] is not None]
        self.neighbours = [[i] for i in range(n)]
        if located:
            xy = np.array([[self.homes[i]["lon"] * 92000, self.homes[i]["lat"] * 111000] for i in located])
            for i,near in zip(located,cKDTree(xy).query_ball_point(xy,250.0)):
                self.neighbours[i] = [located[j] for j in near]
        self.vocab: dict[str, dict] = {name: {} for name in CATEGORICAL}
        self.prepared = [self._prepare(h) for h in self.homes]
        self.names: list[str] = []

    def week(self, day):
        # A fact enters at the first weekly endpoint on or after its date.
        return None if day is None else max(0, ((day - self.origin).days + 6) // 7)

    def _code(self, name: str, value) -> float:
        if value in (None, "", "None"):
            return np.nan
        table = self.vocab[name]
        if value not in table:
            table[value] = len(table) if len(table) < 60 else 60
        return float(table[value])

    def _prepare(self, home: dict) -> dict:
        lot, permit = home["lot"], home["permit"] or {}
        work = (permit.get("work") or "").lower()
        static = {
            "lat": home["lat"], "lon": home["lon"],
            **{k: lot[k] if lot[k] is not None else np.nan for k in
               ("prefire_sqft", "year_built", "units", "land_value", "improvement_value", "lot_area")},
            "homeowner_exemption": float(lot["homeowner_exemption"]), "mail_at_site": float(lot["mail_at_site"]),
            **{k: self._code(k, lot[k]) for k in ("bluff", "roe", "structure", "geohazard_zone")},
            "prior_geology_reports": float(bool(lot["prior_geology_reports"])),
        }
        project = {
            **{k: permit.get(k) if permit.get(k) is not None else np.nan for k in ("sqft", "valuation", "height")},
            **{k: self._code(k, permit.get(k)) for k in ("construction", "review_track", "office", "eligibility", "zone", "use")},
            "hillside": float(bool(permit.get("hillside"))),
            "basement": float("basement" in work), "says_eo1": float("eo1" in work or "eo 1" in work),
            "says_eo8": float("eo8" in work or "eo 8" in work),
            "size_ratio": (permit.get("sqft") or np.nan) / (lot["prefire_sqft"] or np.nan),
        }
        events = home["events"]
        return {
            "static": static, "project": project,
            "cleared": self.week(as_date(home["cleared"])),
            "sold": [self.week(as_date(d)) for d in home["sold_after_fire"]], "checked": home["assessor_checked"],
            "corrections": self.week(as_date(permit.get("corrections"))),
            "works": [(kind, self.week(as_date(day))) for day, kind in home.get("public_works", [])],
            "street_use": [self.week(as_date(r[0])) for r in home.get("street_use", [])],
            "companions": [(c["kind"], self.week(as_date(c["submitted"])), self.week(as_date(c["issued"]))) for c in home["companions"]],
            "event_week": np.array([self.week(as_date(e[0])) for e in events], dtype=np.int32),
            "event_failed": np.array([e[3] in FAILED for e in events], dtype=bool),
            "event_passed": np.array([e[3] in PASSED for e in events], dtype=bool),
            "event_cancelled": np.array([e[3] == "Insp Cancelled" for e in events], dtype=bool),
            "event_done": np.array([e[3] not in ("Insp Scheduled", "Insp Cancelled") for e in events], dtype=bool),
            "event_primary": np.array([e[1] == "primary" for e in events], dtype=bool),
            "event_type": [e[2] for e in events],
        }

    def features(self, at: int) -> np.ndarray:
        """One row per home using only facts dated on or before week ``at``."""
        applied, issued, building = (self.state[:, at] >= k for k in (1, 3, 4))
        # How fast each stage has been emptying lately: the share of homes sitting in it that left, per week,
        # over the last 8 weeks. This is what lets the forecast follow a slowdown instead of assuming early speed.
        first = max(at - 8, 0)
        pace = {}
        for c in range(TOP):
            sitting = (self.state[:, first:at] == c).sum()
            left = ((self.state[:, first:at] == c) & (self.state[:, first + 1:at + 1] > c)).sum()
            pace[f"pace_{STAGES[c]}"] = left / sitting if sitting >= 20 else np.nan
            if c:
                pace[f"homes_in_{STAGES[c]}"] = int((self.state[:, at] == c).sum())
        rows = []
        for i, p in enumerate(self.prepared):
            state = int(self.state[i, at])
            row = dict(p["static"])
            near = self.neighbours[i]
            row["near_lots"] = len(near)
            row["near_applied"], row["near_issued"], row["near_building"] = applied[near].mean(), issued[near].mean(), building[near].mean()
            row["landmark_state"] = state
            row.update(pace)
            row["landmark_week"] = at
            row["weeks_cleared"] = at - p["cleared"] if p["cleared"] is not None and p["cleared"] <= at else np.nan
            row["sold_after_fire"] = float(any(s <= at for s in p["sold"])) if p["checked"] else np.nan
            sales = [s for s in p["sold"] if s <= at]
            row["weeks_since_sale"] = at - max(sales) if sales else np.nan
            for kind in WORKS:
                seen_works = [w for k, w in p["works"] if k == kind and w <= at]
                row[f"weeks_since_{kind}"] = at - min(seen_works) if seen_works else np.nan
            street = [w for w in p["street_use"] if w <= at]
            row["weeks_since_street_use"] = at - max(street) if street else np.nan
            row.update(p["project"] if state >= 3 else {k: np.nan for k in p["project"]})
            for k in range(1, TOP - 1):
                reached, following = self.entry[i, k], self.entry[i, k + 1]
                row[f"weeks_{STAGES[k]}_took"] = following - reached if following <= at else np.nan
            row["weeks_to_apply"] = self.entry[i, 1] if state >= 1 else np.nan
            row["weeks_to_corrections"] = (p["corrections"] - self.entry[i, 1]
                                           if state >= 1 and p["corrections"] is not None and p["corrections"] <= at else np.nan)
            for kind in KINDS:
                row[f"{kind}_filed"] = sum(1 for k, s, _ in p["companions"] if k == kind and s is not None and s <= at)
            row["companions_unissued"] = sum(1 for _, s, done in p["companions"] if s is not None and s <= at and (done is None or done > at))
            seen = p["event_week"] <= at
            done = seen & p["event_done"]
            row["inspections"] = int(done.sum())
            row["inspections_4w"] = int((done & (p["event_week"] > at - 4)).sum())
            row["inspections_12w"] = int((done & (p["event_week"] > at - 12)).sum())
            row["failed"] = int((seen & p["event_failed"]).sum())
            row["failed_12w"] = int((seen & p["event_failed"] & (p["event_week"] > at - 12)).sum())
            row["cancelled"] = int((seen & p["event_cancelled"]).sum())
            row["passed"] = int((seen & p["event_passed"]).sum())
            row["failed_share"] = row["failed"] / row["inspections"] if row["inspections"] else np.nan
            row["weeks_since_inspection"] = at - int(p["event_week"][done].max()) if done.any() else np.nan
            row["types_passed"] = len({p["event_type"][j] for j in np.flatnonzero(seen & p["event_passed"])})
            row["companion_inspections"] = int((done & ~p["event_primary"]).sum())
            for kind in LATE_SIGNS:      # passed between drywall and finals, when little else is recorded
                weeks = [int(p["event_week"][j]) for j in np.flatnonzero(seen & p["event_passed"]) if p["event_type"][j] == kind]
                row["weeks_since_" + kind.lower().replace(" ", "_")] = at - min(weeks) if weeks else np.nan
            rows.append(row)
        self.names = list(rows[0])
        return np.array([[r[name] for name in self.names] for r in rows], dtype=np.float32)


def training_rows(homes: Homes, cutoff: int, rng: np.random.Generator, plain: bool):
    """Follow every home forward from every landmark, using nothing dated after ``cutoff``."""
    blocks = []
    for landmark in range(8, cutoff, 4):
        frozen = homes.features(landmark)
        span = homes.state[:, landmark:cutoff]
        home_index, offset = np.nonzero(span < TOP)
        at = landmark + offset
        current = homes.state[home_index, at]
        moved = homes.state[home_index, at + 1] > current
        keep = moved | (current > 0) | (rng.random(len(current)) < 0.1)
        # Recent weeks count for more, so the forecast follows the current pace of the recovery, not the early one.
        weight = (np.where(moved | (current > 0), 1.0, 10.0) * 0.5 ** ((cutoff - at) / HALF_LIFE))[keep]
        clock = np.column_stack([current, homes.in_state[home_index, at]])[keep].astype(np.float32)
        x = clock if plain else np.hstack([frozen[home_index[keep]], clock])
        blocks.append((x, moved[keep], weight, at[keep]))
    return tuple(np.vstack([b[0] for b in blocks]) if k == 0 else np.concatenate([b[k] for b in blocks]) for k in range(4))


def fit(homes: Homes, cutoff: int, plain: bool = False):
    """Return the weekly-exit model and the table of which rung a home lands on when it moves."""
    rng = np.random.default_rng(7)
    x, y, weight, when = training_rows(homes, cutoff, rng, plain)
    names = ([] if plain else homes.names) + ["current_state", "weeks_in_state"]
    present = np.flatnonzero(np.isfinite(x).any(axis=0)).tolist()
    names = [names[i] for i in present]
    categorical = [i for i, name in enumerate(names) if name in CATEGORICAL]
    model = HistGradientBoostingClassifier(max_iter=150, learning_rate=0.05, max_leaf_nodes=12, min_samples_leaf=300,
                                           l2_regularization=2.0, categorical_features=categorical or None,
                                           early_stopping=False, random_state=7)
    model = Pipeline([("columns", ColumnTransformer([("present", "passthrough", present)])), ("hazard",model)])
    model.fit(x, y, hazard__sample_weight=weight)
    jumps = np.full((TOP, TOP + 1), 0.05)
    before, after = homes.state[:, :cutoff], homes.state[:, 1:cutoff + 1]
    for a, b in zip(before[after > before], after[after > before]):
        jumps[a, b] += 1
    for c in range(TOP):
        jumps[c, : c + 1] = 0
        jumps[c] /= jumps[c].sum()
    # Beyond the waits actually seen for a stage, the weekly chance is held at its recent average
    # instead of trusting the model where it has no examples.
    caps = [max(8, int(np.quantile(x[x[:, -2] == c, -1], 0.95))) if (x[:, -2] == c).any() else 8 for c in range(TOP)]
    # Pace check: over the latest weeks, compare what happened with what the model says for those same
    # home-weeks, stage by stage, and scale the weekly chance to match. Catches a recovery-wide speed-up
    # or slowdown that the per-home inputs cannot see.
    recent = when >= cutoff - RECENT
    expected = model.predict_proba(x[recent])[:, 1]
    pace = np.ones(TOP)
    for c in range(TOP):
        rows = x[recent][:, -2] == c
        if (weight[recent][rows] * y[recent][rows]).sum() >= 10:
            pace[c] = np.clip((weight[recent][rows] * y[recent][rows]).sum() / (weight[recent][rows] * expected[rows]).sum(), 0.5, 1.5)
    print("     pace check by stage", dict(zip(STAGES, pace.round(2))), file=sys.stderr)
    return model, (jumps, caps, pace), names, len(y)


def predict(homes: Homes, model, jumps, at: int, plain: bool = False) -> np.ndarray:
    """reach[home, stage, lead] = chance the home has reached ``stage`` within ``lead`` weeks of week ``at``."""
    jumps, caps, pace = jumps
    frozen = None if plain else homes.features(at)
    n = len(homes.homes)
    clocks = np.array([[c, d] for c in range(TOP) for d in range(DCAP + 1)], dtype=np.float32)
    hazard = np.zeros((n, TOP, DCAP + 1), dtype=np.float32)
    if plain:
        hazard[:] = model.predict_proba(clocks)[:, 1].reshape(TOP, DCAP + 1)[None]
    else:
        for start in range(0, n, 400):
            chunk = frozen[start:start + 400]
            x = np.hstack([np.repeat(chunk, len(clocks), axis=0), np.tile(clocks, (len(chunk), 1))])
            hazard[start:start + 400] = model.predict_proba(x)[:, 1].reshape(len(chunk), TOP, DCAP + 1)
    if os.environ.get("TRAJECTORY_PACE", "1") == "1":
        hazard *= pace[None, :, None]
        np.clip(hazard, 0.0, 1.0, out=hazard)
    for c, cap in enumerate(caps):
        cap = min(cap, DCAP - 1)
        hazard[:, c, cap + 1:] = hazard[:, c, max(0, cap - 12): cap + 1].mean(axis=1)[:, None]
    reach = np.zeros((n, TOP + 1, HORIZON + 1), dtype=np.float32)
    for i in range(n):
        state, waited = int(homes.state[i, at]), int(homes.in_state[i, at])
        entering = np.zeros((TOP + 1, HORIZON + 1))
        entering[state, 0] = 1.0
        crossing = np.zeros((TOP + 1, HORIZON + 1))   # mass first reaching stage k or beyond, by lead
        crossing[: state + 1, 0] = 1.0
        for c in range(state, TOP):
            first = min(waited, DCAP) if c == state else 0
            h = np.concatenate([hazard[i, c, first:], np.full(HORIZON, hazard[i, c, DCAP])])[:HORIZON]
            leave = h * np.concatenate([[1.0], np.cumprod(1 - h)[:-1]])
            leaving = np.convolve(entering[c], np.concatenate([[0.0], leave]))[: HORIZON + 1]
            entering[c + 1:] += jumps[c, c + 1:, None] * leaving[None, :]
            beyond = np.cumsum(jumps[c, ::-1])[::-1]      # chance the move lands on stage k or later
            crossing[c + 1:] += beyond[c + 1:, None] * leaving[None, :]
        reach[i] = np.minimum(np.cumsum(crossing, axis=1), 1.0)
    return reach


def quantile(curve: np.ndarray, q: float) -> np.ndarray:
    """Lead (weeks) by which the chance first reaches q; HORIZON+1 if it never does."""
    hit = curve >= q
    return np.where(hit.any(axis=-1), hit.argmax(axis=-1), HORIZON + 1)


def score(label: str, chance: np.ndarray, happened: np.ndarray) -> dict:
    base = happened.mean()
    brier, reference = np.mean((chance - happened) ** 2), base * (1 - base)
    order = np.argsort(chance)
    thirds = [(round(float(chance[part].mean()), 3), round(float(happened[part].mean()), 3)) for part in np.array_split(order, 5)]
    return {"question": label, "homes": int(len(happened)), "happened": int(happened.sum()),
            "ranking_auc": round(float(roc_auc_score(happened, chance)), 3) if 0 < happened.sum() < len(happened) else None,
            "skill_vs_base_rate": round(float(1 - brier / reference), 3) if reference else None,
            "predicted_vs_actual_by_fifth": thirds}


def backtest(homes: Homes, weeks_back: int) -> dict:
    at = homes.last_week - weeks_back
    report = {"as_of": str(homes.origin + timedelta(weeks=at)), "follow_up_weeks": weeks_back, "models": {}}
    for label, plain in (("full", False), ("stage_and_wait_only", True)):
        model, jumps, _, rows = fit(homes, at, plain)
        reach = predict(homes, model, jumps, at, plain)
        now, later = homes.state[:, at], homes.state[:, homes.last_week]
        results = []
        for name, group, target in (
            ("not applied -> applies", now == 0, 1),
            ("in plan check -> permit issued", (now == 1) | (now == 2), 3),
            ("permit issued -> foundation passed", now == 3, 4),
            ("building -> next stage", (now >= 4) & (now < TOP), None),
            ("building -> occupancy", (now >= 4) & (now < TOP), TOP),
            ("any filed home -> occupancy", (now >= 1) & (now < TOP), TOP),
        ):
            index = np.flatnonzero(group)
            goal = now[index] + 1 if target is None else np.full(len(index), target)
            chance = reach[index, goal, weeks_back]
            results.append(score(name, chance, (later[index] >= goal).astype(float)))
            if target != TOP:
                curve = reach[index, goal, :]
                actual = np.take_along_axis(homes.entry[index], goal[:, None].astype(np.int64), axis=1)[:, 0] - at
                low, mid, high = (quantile(curve, q) for q in (0.1, 0.5, 0.9))
                judged_high, judged_low = high <= weeks_back, low <= weeks_back
                results[-1].update({
                    "median_width_weeks_10_to_90": float(np.median((high - low)[high <= HORIZON])) if (high <= HORIZON).any() else None,
                    "share_done_by_90pct_date": round(float((actual[judged_high] <= high[judged_high]).mean()), 3) if judged_high.any() else None,
                    "share_done_by_10pct_date": round(float((actual[judged_low] <= low[judged_low]).mean()), 3) if judged_low.any() else None,
                    "homes_judged_90_10": [int(judged_high.sum()), int(judged_low.sum())],
                    "median_abs_error_weeks_when_seen": float(np.median(np.abs(actual - mid)[actual <= weeks_back])) if (actual <= weeks_back).any() else None,
                })
        report["models"][label] = {"training_rows": rows, "results": results}
    return report


def forecast(homes: Homes) -> dict:
    at = homes.last_week
    model, jumps, names, rows = fit(homes, at)
    reach = predict(homes, model, jumps, at)
    today = homes.through
    out = []
    for i, home in enumerate(homes.homes):
        state = int(homes.state[i, at])
        stages = {}
        for k in range(state + 1, TOP + 1):
            low, mid, high = (int(quantile(reach[i, k], q)) for q in (0.1, 0.5, 0.9))
            stages[STAGES[k]] = {
                "p10_weeks": low if low <= HORIZON else None,
                "median_weeks": mid if mid <= HORIZON else None,
                "p90_weeks": high if high <= HORIZON else None,
                **{f"chance_within_{w}_weeks": round(float(reach[i,k,w]),6) for w in (1,2,4,13,26,52,104)},
            }
        out.append({"ain": home["ain"], "jurisdiction": home["jurisdiction"], "stage": STAGES[state],
                    "weeks_in_stage": int(homes.in_state[i, at]), "remaining": stages})
    return {"as_of": str(today), "training_rows": rows, "features": names, "homes": out}


def main() -> None:
    homes = Homes(json.loads(gzip.decompress((OUT / "homes.json.gz").read_bytes())))
    if sys.argv[1:] == ["forecast"]:
        result = forecast(homes)
        (OUT / "forecast.json.gz").write_bytes(gzip.compress(json.dumps(result, sort_keys=True).encode(), mtime=0))
        print("forecast for", len(result["homes"]), "lots as of", result["as_of"])
    else:
        reports = [backtest(homes, weeks_back) for weeks_back in (26, 13)]
        (OUT / "backtest.json").write_text(json.dumps(reports, indent=1))
        for report in reports:
            print("\n== as of", report["as_of"], "scored over the following", report["follow_up_weeks"], "weeks")
            for label, body in report["models"].items():
                print(" ", label, "| training rows", body["training_rows"])
                for r in body["results"]:
                    print("    ", json.dumps(r))


if __name__ == "__main__":
    main()
