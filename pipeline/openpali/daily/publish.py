"""Atomic, immutable release directories on a shared POSIX volume."""

import gzip
import json
import os
import tempfile
from datetime import date
from pathlib import Path

from .evaluate import score
from .storage import digest, encode, write


def read_forecast(path):
    return json.loads(gzip.decompress(path.read_bytes()))


def verify(folder):
    manifest = json.loads((folder / "manifest.json").read_bytes())
    for name in ("forecast.json.gz", "scorecard.json"):
        if digest((folder / name).read_bytes()) != manifest["files"][name]:
            raise ValueError(f"published {name} checksum mismatch")
    return manifest


def publish(public, channel, forecast, timeline):
    """Caller holds a single writer lease for the shared state root."""
    day = str(date.fromisoformat(forecast["as_of"]))
    if day != timeline["data_through"] or channel not in {"live", "replay", "partial"}:
        raise ValueError("invalid release date or channel")
    expected = {h["ain"] for h in timeline["homes"]}
    got = [h["ain"] for h in forecast["homes"]]
    if len(got) != len(expected) or set(got) != expected:
        raise ValueError("incomplete forecast inventory")
    root = public / channel
    dest = root / day
    root.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        history = []
        channels = ("replay",) if channel == "replay" else ("live", "partial")
        for prior_channel in channels:
            for previous in sorted((public / prior_channel).glob("????-??-??")):
                if previous.name < day:
                    verify(previous)
                    result = score(
                        read_forecast(previous / "forecast.json.gz"), timeline
                    )
                    history.append({**result, "forecast_channel": prior_channel})
        history.sort(key=lambda r: (r["forecast_day"], r["forecast_channel"]))
        card = {
            "observed_through": day,
            "channel": channel,
            "model": forecast["model"],
            "lots": len(got),
            "source_rows": timeline["counts"],
            "matches": timeline["matches"],
            "scores": history,
            "missing_sources": timeline.get("missing_sources", []),
            "outcome": "recorded stage attainment",
            "inputs": timeline["inputs"],
        }
        files = {
            "forecast.json.gz": gzip.compress(
                encode(forecast), compresslevel=5, mtime=0
            ),
            "scorecard.json": encode(card),
        }
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            staged = Path(tmp) / day
            for name, body in files.items():
                write(staged / name, body)
            write(
                staged / "manifest.json",
                encode(
                    {
                        "as_of": day,
                        "channel": channel,
                        "lots": len(got),
                        "cleaned_sha256": forecast["cleaned_sha256"],
                        "files": {k: digest(v) for k, v in files.items()},
                    }
                ),
            )
            os.rename(staged, dest)
    manifest = verify(dest)
    if manifest["cleaned_sha256"] != forecast["cleaned_sha256"]:
        raise ValueError("release already exists for a different input vintage")
    pointer = root / "current.json"
    if not pointer.exists() or json.loads(pointer.read_bytes())["as_of"] <= day:
        write(pointer, encode(manifest), replace=True)
    return manifest
