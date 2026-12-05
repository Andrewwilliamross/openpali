import json
from pathlib import Path
import pytest
import yaml
import httpx
from openpali.daily.collect import Client, CollectionFailure, collect, sources
from openpali.daily.status import health
from test_daily_collection import EXAMPLES


def test_daily_scheduler_uses_pipeline_command():
    root = Path(__file__).resolve().parents[2]
    cron = yaml.safe_load((root / "infra/daily/cronjob.yaml").read_text())["spec"]
    pod = cron["jobTemplate"]["spec"]["template"]["spec"]
    assert cron["concurrencyPolicy"] == "Forbid" and cron["timeZone"] == "Etc/UTC"
    assert pod["containers"][0]["command"] == ["python", "-m", "openpali.daily"]
    assert "-m openpali.daily" in (root / "Makefile").read_text()


def test_denial_is_terminal_and_run_is_visible(tmp_path):
    request_count = 0

    def deny(req):
        nonlocal request_count
        request_count += 1
        return httpx.Response(403)

    src = next(s for s in sources() if s["snapshot"].get("kind") == "json_list")
    with (
        httpx.Client(transport=httpx.MockTransport(deny)) as http,
        pytest.raises(CollectionFailure),
    ):
        collect(tmp_path, Client(http, 0), [src])
    attempt = json.loads(next((tmp_path / "attempts").glob("*.json")).read_bytes())
    assert request_count == 1 and not attempt["complete"]
    assert attempt["sources"][src["id"]]["http_status"] == 403
    assert health(tmp_path)["consecutive_scheduled_days"] == 0


def test_retry_uses_real_project_response(monkeypatch):
    payload = json.loads((EXAMPLES / "malibu.json").read_bytes())
    replies = iter(
        [
            httpx.Response(429, headers={"Retry-After": "2"}),
            httpx.Response(200, json=payload),
        ]
    )
    waits = []
    monkeypatch.setattr("openpali.daily.collect.time.sleep", waits.append)
    src = next(s for s in sources() if s["snapshot"].get("kind") == "json_list")
    with httpx.Client(transport=httpx.MockTransport(lambda req: next(replies))) as http:
        assert Client(http, 0.5).get(src["url"]).json() == payload
    assert waits == [0.5, 2, 0.5]
