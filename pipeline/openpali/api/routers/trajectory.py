import json
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, JSONResponse

router = APIRouter(prefix="/v1/trajectory",tags=["trajectory"])
Channel = Literal["live","replay"]


def state():
    return Path(os.getenv("OPENPALI_DAILY_STATE","data/out/daily"))


@router.get("/health")
def health():
    path = state()/"public/live/current.json"
    stamp = json.loads(path.read_bytes())["as_of"] if path.is_file() else None
    alert = state()/"alert.json"
    failed = json.loads(alert.read_bytes()) if alert.is_file() else None
    stale = not stamp or datetime.now(timezone.utc).date() - date.fromisoformat(stamp) > timedelta(days=1)
    return JSONResponse({"as_of":stamp,"stale":stale,"alert":failed},status_code=503 if failed or stale else 200,
                        headers={"Cache-Control":"no-store"})


@router.get("/{channel}/current")
def current(channel:Channel):
    path = state()/"public"/channel/"current.json"
    if not path.exists():
        raise HTTPException(503,"No completed trajectory release")
    return FileResponse(path,media_type="application/json",headers={"Cache-Control":"no-cache"})


@router.get("/{channel}/{day}/{name}")
def artifact(channel:Channel,day:date,name:Literal["forecast","scorecard"]):
    folder = state()/"public"/channel/day.isoformat()
    filename = "forecast.json.gz" if name=="forecast" else "scorecard.json"
    if not (folder/"manifest.json").exists():
        raise HTTPException(404,"Unknown trajectory release")
    manifest = json.loads((folder/"manifest.json").read_bytes())
    headers = {"ETag":'"'+manifest["files"][filename]+'"',"Cache-Control":"public, max-age=31536000, immutable"}
    if name=="forecast":
        headers["Content-Encoding"]="gzip"
    return FileResponse(folder/filename,media_type="application/json",headers=headers)
