"""Read-only desktop view of the local P2A installation. No MCP requests or imports of Skills."""
from datetime import datetime, timezone
from pathlib import Path
import csv
import json
import sqlite3
import sys

HERE = Path(__file__).resolve().parent
HOME = Path.home()
MONITOR = HOME / "AppData/Local/P2A-monitor"
STREAM = "deployment"

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(HERE.parent / "source"))
from p2a import __version__
from p2a.catalog import Catalog, EXCLUDED_IDS
from p2a.skill_profiles import PROFILE_FIELDS, snapshot_hash

READ_ERRORS = (OSError, sqlite3.Error, ValueError, KeyError, TypeError, csv.Error)


def stamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def library(store, ledger):
    """Registration, admission and actual shared visibility have different meanings."""
    try:
        with (ledger / "P2A-中央库.csv").open(encoding="utf-8-sig", newline="") as f:
            labels = {r["稳定 ID"]: r for r in csv.DictReader(f)}
    except READ_ERRORS:
        labels = {}
    rows = []
    with Catalog(store, writable=False) as catalog:
        catalog.db.execute("PRAGMA query_only=ON")
        catalog.db.execute("BEGIN")
        # Read the deployed eligibility view in the same snapshot as all registration fields.
        visible = {r["skill_id"] for r in catalog.db.execute(
            "SELECT skill_id, name_key FROM catalog_eligible WHERE scope_project=''")
            if r["name_key"] not in EXCLUDED_IDS}
        profiles = {r["skill_id"]: r for r in catalog.db.execute("""
            SELECT s.skill_id, s.digest, s.manifest, p.profile_json, p.profile_source_hash, p.reference_paths
            FROM skills AS s LEFT JOIN skill_profiles AS p USING(skill_id)
            LEFT JOIN catalog_admissions AS a ON s.skill_id=a.skill_id
            WHERE a.scope_project='' OR a.skill_id IS NULL
        """)}
        for d in catalog.decisions():
            key = d["skill_id"]
            past = labels.get(key, {})
            scope = d.get("scope")
            if d["state"] == "admitted":
                state = "已批准"
            elif d["state"] == "excluded":
                state = "已排除"
            elif scope == "unconfirmed":
                state = "范围待确认"
            else:
                state = past.get("准入")
                if state not in ("待审核", "暂缓", "归档"):
                    state = "未准入"
            rec = profiles.get(key)
            profile, freshness = {}, "未登记档案" if rec else "仅显示登记状态"
            if rec and rec["profile_json"]:
                basis = snapshot_hash(rec["digest"], rec["manifest"], rec["reference_paths"])
                freshness = "与登记快照一致" if basis == rec["profile_source_hash"] else "与登记快照有差异"
                obj = json.loads(rec["profile_json"])
                profile = {k: obj.get(k) for k in PROFILE_FIELDS}
            rows.append({
                "id": key, "name": d["name"], "source": d["source"],
                "enabled": d["enabled"], "visible": key in visible, "status": state,
                "scope": {"global": "全局共享", "project": "项目专属",
                          "unconfirmed": "待确认"}.get(scope, "未授予"),
                "category": d.get("category") or "未赋类",
                "pool": past.get("能力池", "未标注"), "trigger": past.get("触发", "未标注"),
                "function": past.get("功能", "未标注"), "profile": profile, "freshness": freshness,
                "audit": {k: past[k] for k in ("准入", "本轮或保留处置", "来源核查", "附件读回",
                                               "上游限制", "源作用域") if k in past},
            })
    return {"skills": rows, "version": __version__, "asof": stamp(), "ledger": bool(labels)}


def monitor(store, directory=MONITOR):
    from p2a.monitor_runtime import config, read
    from p2a.monitor_usage import query
    from p2a.plugin_usage import report
    from p2a.monitor_diagnostics import read_jsonl, summarize

    db = directory / "usage.sqlite3"
    result = dict.fromkeys(("session", "plugin", "diagnostic", "quota", "runtime"))
    try:
        if STREAM in config(directory)["sessions"]:
            result["session"] = query(db, STREAM)
            # Do not call status(), which opens worker.lock in append mode.
            runtime = read(directory / "runtime.json")
            result["runtime"] = {k: runtime.get(k) for k in ("state", "last_update")}
    except READ_ERRORS:
        pass
    try:
        with Catalog(store, writable=False) as catalog:
            result["plugin"] = report(db, catalog)
    except READ_ERRORS:
        pass
    try:
        path = directory / "diagnostics.jsonl"
        with path.open(encoding="utf-8-sig") as f:
            parsed = summarize(read_jsonl(line for line in f if line.endswith("\n")))
        parsed["modified"] = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
        result["diagnostic"] = parsed
    except READ_ERRORS:
        pass
    try:
        reading = read(directory / "quota.json")
        if reading["status"] == "observed" and reading["source"] == "account_rate_limits_read":
            windows = []
            for w in reading["windows"]:
                reset = datetime.fromisoformat(w["reset_at"])
                mins, left = w["duration_minutes"], w["remaining_percent"]
                if type(mins) is int and type(left) is int and 0 <= left <= 100:
                    windows.append({"minutes": mins, "reset": reset.isoformat(),
                                    "remaining": left if reset > datetime.now(timezone.utc) else None})
            result["quota"] = {"asof": reading.get("observed_at"), "windows": windows}
    except READ_ERRORS:
        pass
    return dict(result, asof=stamp())


def history(ledger):
    path = ledger / "P2A-分类与验收.html"
    if not path.is_file():
        return {"data": {}, "config": {}, "recorded": None}
    html = path.read_text(encoding="utf-8-sig")
    # Extract just the original two JSON objects. Never run scripts from an audit record.
    def payload(marker):
        start = html.index(marker) + len(marker)
        return json.JSONDecoder().raw_decode(html[start:].lstrip())[0]

    return {"data": payload('<script id="payload" type="application/json">'),
            "config": payload("const config="),
            "recorded": datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat()}
