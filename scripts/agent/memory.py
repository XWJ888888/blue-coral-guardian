#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
agent.memory —— 长时记忆池（②）
=================================
三类记忆，全部落在本地 SQLite（`data/agent/agent_memory.db`），对 APP 前端透明：

1. **结构化台账**：点位、观测、研判、热胁迫、复核工单、告警、样本库。
2. **向量记忆**：把「研判结论 / 人工复核意见 / 告警处置」切成短文本，用确定性
   哈希嵌入（字符 n-gram → 256 维）建索引，按余弦相似度召回同点位历史上下文。
   不依赖外部 embedding 服务，离线可用；接云端向量库时替换 `_embed()` 即可。
3. **任务检查点**：每个子任务的执行状态落库，进程重启后可 `resume()` 续跑。

为什么不用外部向量库：现场（船载/岸站）常常断网，且历史记录量级在万条以内，
SQLite + 内存余弦检索足够，部署零依赖。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import time
import uuid
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from . import config

VEC_DIM = 256

SCHEMA = """
CREATE TABLE IF NOT EXISTS points(
  id TEXT PRIMARY KEY, name TEXT, lat REAL, lon REAL, site_id TEXT, region TEXT,
  reef_type TEXT, contact TEXT, note TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS observations(
  id TEXT PRIMARY KEY, point_id TEXT, kind TEXT, ts TEXT, lat REAL, lon REAL,
  path TEXT, quality_json TEXT, meta_json TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS analyses(
  id TEXT PRIMARY KEY, obs_id TEXT, point_id TEXT, ts TEXT, verdict TEXT,
  score REAL, result_json TEXT, trace_json TEXT, reflection_json TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS thermal_ledger(
  point_id TEXT, year INTEGER, dhw_max REAL, days4 INTEGER, days8 INTEGER,
  baa_max INTEGER, source TEXT, updated_at TEXT,
  PRIMARY KEY(point_id, year));
CREATE TABLE IF NOT EXISTS reviews(
  id TEXT PRIMARY KEY, analysis_id TEXT, point_id TEXT, status TEXT, reason TEXT,
  payload_json TEXT, resolution_json TEXT, created_at TEXT, resolved_at TEXT, assignee TEXT);
CREATE TABLE IF NOT EXISTS alerts(
  id TEXT PRIMARY KEY, point_id TEXT, analysis_id TEXT, level TEXT, reason TEXT,
  advice TEXT, status TEXT, payload_json TEXT, created_at TEXT, closed_at TEXT,
  closed_by TEXT, close_note TEXT);
CREATE TABLE IF NOT EXISTS tasks(
  id TEXT PRIMARY KEY, point_id TEXT, kind TEXT, status TEXT, question TEXT,
  plan_json TEXT, state_json TEXT, error TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS samples(
  id TEXT PRIMARY KEY, analysis_id TEXT, point_id TEXT, kind TEXT, payload_json TEXT,
  note TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS vectors(
  id TEXT PRIMARY KEY, scope TEXT, ref_id TEXT, text TEXT, vec TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS thresholds(
  key TEXT PRIMARY KEY, value REAL, updated_at TEXT);
CREATE INDEX IF NOT EXISTS idx_vec_scope ON vectors(scope);
CREATE INDEX IF NOT EXISTS idx_obs_point ON observations(point_id, ts);
CREATE INDEX IF NOT EXISTS idx_ana_point ON analyses(point_id, ts);
"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _uid(prefix: str) -> str:
    return f"{prefix}_{datetime.now().strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:6]}"


@contextmanager
def connect(db_path: Path | str | None = None):
    conn = sqlite3.connect(str(db_path or config.DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init(db_path: Path | str | None = None) -> None:
    Path(db_path or config.DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    with connect(db_path) as c:
        c.executescript(SCHEMA)


# ---------------------------------------------------------------- 向量嵌入
_TOKEN = re.compile(r"[a-zA-Z]+|[\u4e00-\u9fa5]")


def _tokens(text: str) -> list[str]:
    raw = _TOKEN.findall((text or "").lower())
    # 中文按单字 + 相邻双字，英文按词；再加 3-gram 便于短文本匹配
    grams = list(raw)
    grams += [raw[i] + raw[i + 1] for i in range(len(raw) - 1)]
    grams += [raw[i] + raw[i + 1] + raw[i + 2] for i in range(len(raw) - 2)]
    return grams


def _embed(text: str) -> list[float]:
    v = [0.0] * VEC_DIM
    for tok in _tokens(text):
        h = int(hashlib.md5(tok.encode("utf-8")).hexdigest()[:8], 16)
        v[h % VEC_DIM] += 1.0 if (h >> 8) % 2 else -1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def _cos(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


# ---------------------------------------------------------------- 点位
def upsert_point(p: dict, db_path=None) -> dict:
    pid = p.get("id") or _uid("pt")
    with connect(db_path) as c:
        row = c.execute("SELECT * FROM points WHERE id=?", (pid,)).fetchone()
        vals = dict(p)
        vals["id"] = pid
        if row:
            c.execute("""UPDATE points SET name=?, lat=?, lon=?, site_id=?, region=?,
                         reef_type=?, contact=?, note=?, updated_at=? WHERE id=?""",
                      (vals.get("name"), vals.get("lat"), vals.get("lon"), vals.get("site_id"),
                       vals.get("region"), vals.get("reef_type"), vals.get("contact"),
                       vals.get("note"), _now(), pid))
        else:
            c.execute("""INSERT INTO points(id,name,lat,lon,site_id,region,reef_type,contact,note,
                         created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                      (pid, vals.get("name"), vals.get("lat"), vals.get("lon"), vals.get("site_id"),
                       vals.get("region"), vals.get("reef_type"), vals.get("contact"),
                       vals.get("note"), _now(), _now()))
    return get_point(pid, db_path) or vals


def get_point(pid: str, db_path=None) -> dict | None:
    with connect(db_path) as c:
        row = c.execute("SELECT * FROM points WHERE id=?", (pid,)).fetchone()
    return dict(row) if row else None


def find_point_by_site(site_id: str, db_path=None) -> dict | None:
    with connect(db_path) as c:
        row = c.execute("SELECT * FROM points WHERE site_id=? ORDER BY created_at LIMIT 1",
                        (site_id,)).fetchone()
    return dict(row) if row else None


def list_points(limit: int = 200, db_path=None) -> list[dict]:
    with connect(db_path) as c:
        rows = c.execute("SELECT * FROM points ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def ensure_site_points(db_path=None) -> int:
    """把点位库（reef_regions.SITES）同步进记忆池，作为可被匹配的固定点位。"""
    import reef_regions as RR
    n = 0
    for s in RR.SITES:
        if find_point_by_site(s["id"], db_path):
            continue
        upsert_point({"id": f"site:{s['id']}", "name": s["nameCn"], "lat": s["lat"], "lon": s["lon"],
                      "site_id": s["id"], "region": s["region"], "reef_type": s["reefType"],
                      "note": f"{s['country']} · {s['subRegion']}"}, db_path)
        n += 1
    return n


# ---------------------------------------------------------------- 观测
def add_observation(obs: dict, db_path=None) -> dict:
    oid = obs.get("id") or _uid("obs")
    with connect(db_path) as c:
        c.execute("""INSERT OR REPLACE INTO observations
                     (id,point_id,kind,ts,lat,lon,path,quality_json,meta_json,created_at)
                     VALUES(?,?,?,?,?,?,?,?,?,?)""",
                  (oid, obs.get("point_id"), obs.get("kind"), obs.get("ts"), obs.get("lat"),
                   obs.get("lon"), obs.get("path"), json.dumps(obs.get("quality") or {}, ensure_ascii=False),
                   json.dumps(obs.get("meta") or {}, ensure_ascii=False), _now()))
    obs = dict(obs)
    obs["id"] = oid
    return obs


def get_observation(oid: str, db_path=None) -> dict | None:
    with connect(db_path) as c:
        r = c.execute("SELECT * FROM observations WHERE id=?", (oid,)).fetchone()
    if not r:
        return None
    d = dict(r)
    for k in ("quality_json", "meta_json"):
        try:
            d[k.replace("_json", "")] = json.loads(d.pop(k) or "{}")
        except Exception:
            d[k.replace("_json", "")] = {}
    return d


# ---------------------------------------------------------------- 研判 + 向量记忆
def save_analysis(a: dict, db_path=None) -> str:
    aid = a.get("id") or _uid("ana")
    with connect(db_path) as c:
        c.execute("""INSERT OR REPLACE INTO analyses
                     (id,obs_id,point_id,ts,verdict,score,result_json,trace_json,reflection_json,created_at)
                     VALUES(?,?,?,?,?,?,?,?,?,?)""",
                  (aid, a.get("obs_id"), a.get("point_id"), a.get("ts") or _now(),
                   a.get("verdict"), a.get("score"),
                   json.dumps(a.get("result") or {}, ensure_ascii=False, default=str),
                   json.dumps(a.get("trace") or [], ensure_ascii=False, default=str),
                   json.dumps(a.get("reflection") or {}, ensure_ascii=False, default=str), _now()))
        for scope, text in (("analysis", a.get("summary") or a.get("verdict") or ""),
                            ("analysis_full", json.dumps(a.get("result") or {}, ensure_ascii=False, default=str)[:2000])):
            if text:
                remember(scope, aid, text, a.get("point_id"), c)
    return aid


def remember(scope: str, ref_id: str, text: str, point_id: str | None = None, conn=None) -> None:
    vid = _uid("vec")
    vec = _embed(text)
    own = conn is None
    if own:
        conn = sqlite3.connect(str(config.DB_PATH))
        conn.row_factory = sqlite3.Row
    try:
        conn.execute("INSERT INTO vectors(id,scope,ref_id,text,vec,ts) VALUES(?,?,?,?,?,?)",
                     (vid, f"{scope}|{point_id or ''}", ref_id, text[:2000],
                      json.dumps(vec), _now()))
        if own:
            conn.commit()
    finally:
        if own:
            conn.close()


def get_analysis(aid: str, db_path=None) -> dict | None:
    """取回一次研判的完整结果（报告导出 / 前端回看用）。"""
    with connect(db_path) as c:
        r = c.execute("SELECT * FROM analyses WHERE id=?", (aid,)).fetchone()
    if not r:
        return None
    d = dict(r)
    for k in ("result_json", "trace_json", "reflection_json"):
        try:
            d[k[:-5]] = json.loads(d.pop(k) or "{}")
        except Exception:
            d[k[:-5]] = {}
    return d


def latest_analysis(point_id: str | None = None, db_path=None) -> dict | None:
    with connect(db_path) as c:
        if point_id:
            r = c.execute("SELECT id FROM analyses WHERE point_id=? ORDER BY created_at DESC LIMIT 1",
                          (point_id,)).fetchone()
        else:
            r = c.execute("SELECT id FROM analyses ORDER BY created_at DESC LIMIT 1").fetchone()
    return get_analysis(r["id"], db_path) if r else None


def recall(query: str, point_id: str | None = None, k: int = 5, db_path=None) -> list[dict]:
    q = _embed(query)
    scopes = [f"%|{point_id or ''}"] if point_id else None
    with connect(db_path) as c:
        if scopes:
            rows = c.execute("SELECT * FROM vectors WHERE scope LIKE ? ORDER BY ts DESC LIMIT 2000",
                             (f"%|{point_id}",)).fetchall()
        else:
            rows = c.execute("SELECT * FROM vectors ORDER BY ts DESC LIMIT 2000").fetchall()
    scored = []
    for r in rows:
        try:
            v = json.loads(r["vec"])
        except Exception:
            continue
        scored.append({"score": round(_cos(q, v), 4), "text": r["text"], "refId": r["ref_id"],
                       "scope": r["scope"], "ts": r["ts"]})
    scored.sort(key=lambda x: -x["score"])
    return scored[:k]


def point_context(point_id: str, days: int = 180, db_path=None) -> dict:
    """同点位历史上下文（避免重复计算，也给反思环节做基线对比）。"""
    with connect(db_path) as c:
        rows = c.execute("""SELECT ts, verdict, score, result_json FROM analyses
                            WHERE point_id=? ORDER BY ts DESC LIMIT 30""", (point_id,)).fetchall()
        alerts = c.execute("""SELECT level, reason, created_at FROM alerts
                              WHERE point_id=? ORDER BY created_at DESC LIMIT 10""", (point_id,)).fetchall()
        reviews = c.execute("""SELECT status, reason, created_at FROM reviews
                               WHERE point_id=? ORDER BY created_at DESC LIMIT 10""", (point_id,)).fetchall()
    hist = []
    for r in rows:
        try:
            res = json.loads(r["result_json"] or "{}")
        except Exception:
            res = {}
        hist.append({"ts": r["ts"], "verdict": r["verdict"], "score": r["score"],
                     "bleaching": (res.get("bleaching") or {}).get("label"),
                     "bleachConf": (res.get("bleaching") or {}).get("confidence"),
                     "alivePct": (res.get("cover") or {}).get("alivePct"),
                     "species": (res.get("species") or {}).get("top1", {}).get("scientificName")
                     if isinstance(res.get("species"), dict) else None})
    scores = [h["score"] for h in hist if h.get("score") is not None]
    return {
        "pointId": point_id,
        "count": len(hist),
        "recent": hist[:10],
        "baselineScore": round(sum(scores) / len(scores), 1) if scores else None,
        "lastVerdict": hist[0]["verdict"] if hist else None,
        "alerts": [dict(a) for a in alerts],
        "reviews": [dict(r) for r in reviews],
    }


# ---------------------------------------------------------------- 热胁迫台账
def upsert_thermal(point_id: str, rows: Iterable[dict], db_path=None) -> int:
    n = 0
    with connect(db_path) as c:
        for r in rows:
            c.execute("""INSERT OR REPLACE INTO thermal_ledger
                         (point_id,year,dhw_max,days4,days8,baa_max,source,updated_at)
                         VALUES(?,?,?,?,?,?,?,?)""",
                      (point_id, r.get("year"), r.get("dhwMax"), r.get("daysDhw4"),
                       r.get("daysDhw8"), r.get("baaMax"), r.get("source"), _now()))
            n += 1
    return n


def thermal(point_id: str, db_path=None) -> list[dict]:
    with connect(db_path) as c:
        rows = c.execute("SELECT * FROM thermal_ledger WHERE point_id=? ORDER BY year",
                         (point_id,)).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- 工单 / 告警
def add_review(analysis_id: str, point_id: str, reason: str, payload: dict, db_path=None) -> dict:
    rid = _uid("rev")
    with connect(db_path) as c:
        c.execute("""INSERT INTO reviews(id,analysis_id,point_id,status,reason,payload_json,created_at)
                     VALUES(?,?,?,?,?,?,?)""",
                  (rid, analysis_id, point_id, "open", reason,
                   json.dumps(payload, ensure_ascii=False, default=str), _now()))
    return {"id": rid, "status": "open", "reason": reason, "pointId": point_id,
            "analysisId": analysis_id}


def resolve_review(rid: str, resolution: dict, assignee: str = "", db_path=None) -> dict | None:
    with connect(db_path) as c:
        c.execute("""UPDATE reviews SET status='closed', resolution_json=?, resolved_at=?, assignee=?
                     WHERE id=?""",
                  (json.dumps(resolution, ensure_ascii=False, default=str), _now(), assignee, rid))
        row = c.execute("SELECT * FROM reviews WHERE id=?", (rid,)).fetchone()
    if not row:
        return None
    d = dict(row)
    # 人工修正结果入样本库 → 供后续权重/提示词迭代（⑩）
    with connect(db_path) as c:
        c.execute("""INSERT INTO samples(id,analysis_id,point_id,kind,payload_json,note,created_at)
                     VALUES(?,?,?,?,?,?,?)""",
                  (_uid("smp"), d["analysis_id"], d["point_id"], "human_fix",
                   json.dumps(resolution, ensure_ascii=False, default=str), "人工复核回传", _now()))
    remember("human_fix", rid, json.dumps(resolution, ensure_ascii=False), d["point_id"])
    return d


def list_reviews(status: str = "open", limit: int = 100, db_path=None) -> list[dict]:
    with connect(db_path) as c:
        if status:
            rows = c.execute("SELECT * FROM reviews WHERE status=? ORDER BY created_at DESC LIMIT ?",
                             (status, limit)).fetchall()
        else:
            rows = c.execute("SELECT * FROM reviews ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["payload"] = json.loads(d.pop("payload_json") or "{}")
        except Exception:
            d["payload"] = {}
        d.pop("resolution_json", None)
        out.append(d)
    return out


def add_alert(point_id: str, analysis_id: str, level: str, reason: str, advice: str,
              payload: dict | None = None, db_path=None) -> dict:
    aid = _uid("alr")
    with connect(db_path) as c:
        c.execute("""INSERT INTO alerts(id,point_id,analysis_id,level,reason,advice,status,
                     payload_json,created_at) VALUES(?,?,?,?,?,?,?,?,?)""",
                  (aid, point_id, analysis_id, level, reason, advice, "open",
                   json.dumps(payload or {}, ensure_ascii=False, default=str), _now()))
    remember("alert", aid, f"{level} {reason} {advice}", point_id)
    return {"id": aid, "pointId": point_id, "level": level, "reason": reason,
            "advice": advice, "status": "open"}


def list_alerts(status: str = "", limit: int = 100, db_path=None) -> list[dict]:
    with connect(db_path) as c:
        if status:
            rows = c.execute("SELECT * FROM alerts WHERE status=? ORDER BY created_at DESC LIMIT ?",
                             (status, limit)).fetchall()
        else:
            rows = c.execute("SELECT * FROM alerts ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def close_alert(aid: str, note: str = "", by: str = "", db_path=None) -> dict | None:
    with connect(db_path) as c:
        c.execute("UPDATE alerts SET status='closed', closed_at=?, closed_by=?, close_note=? WHERE id=?",
                  (_now(), by, note, aid))
        row = c.execute("SELECT * FROM alerts WHERE id=?", (aid,)).fetchone()
    return dict(row) if row else None


# ---------------------------------------------------------------- 任务检查点
def save_task(t: dict, db_path=None) -> str:
    tid = t.get("id") or _uid("task")
    with connect(db_path) as c:
        c.execute("""INSERT OR REPLACE INTO tasks
                     (id,point_id,kind,status,question,plan_json,state_json,error,created_at,updated_at)
                     VALUES(?,?,?,?,?,?,?,?,?,?)""",
                  (tid, t.get("point_id"), t.get("kind"), t.get("status") or "running",
                   t.get("question"), json.dumps(t.get("plan") or [], ensure_ascii=False, default=str),
                   json.dumps(t.get("state") or {}, ensure_ascii=False, default=str),
                   t.get("error"), t.get("created_at") or _now(), _now()))
    return tid


def get_task(tid: str, db_path=None) -> dict | None:
    with connect(db_path) as c:
        r = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    if not r:
        return None
    d = dict(r)
    try:
        d["plan"] = json.loads(d.pop("plan_json") or "[]")
    except Exception:
        d["plan"] = []
    try:
        d["state"] = json.loads(d.pop("state_json") or "{}")
    except Exception:
        d["state"] = {}
    return d


def add_sample(analysis_id: str, point_id: str, kind: str, payload: dict, note: str = "",
               db_path=None) -> str:
    sid = _uid("smp")
    with connect(db_path) as c:
        c.execute("""INSERT INTO samples(id,analysis_id,point_id,kind,payload_json,note,created_at)
                     VALUES(?,?,?,?,?,?,?)""",
                  (sid, analysis_id, point_id, kind,
                   json.dumps(payload, ensure_ascii=False, default=str), note, _now()))
    return sid


def stats(db_path=None) -> dict:
    with connect(db_path) as c:
        def n(t):
            try:
                return c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            except Exception:
                return 0
        return {"points": n("points"), "observations": n("observations"), "analyses": n("analyses"),
                "reviews_open": c.execute("SELECT COUNT(*) FROM reviews WHERE status='open'").fetchone()[0],
                "alerts_open": c.execute("SELECT COUNT(*) FROM alerts WHERE status='open'").fetchone()[0],
                "samples": n("samples"), "vectors": n("vectors")}


def get_thresholds() -> dict:
    from . import config as C
    base = dict(C.ALERT_RULES)
    with connect() as c:
        for r in c.execute("SELECT key,value FROM thresholds").fetchall():
            base[r["key"]] = r["value"]
    return base


def set_threshold(key: str, value: float) -> dict:
    with connect() as c:
        c.execute("INSERT OR REPLACE INTO thresholds(key,value,updated_at) VALUES(?,?,?)",
                  (key, float(value), _now()))
    return get_thresholds()


init()
