#!/usr/bin/env python3
"""smallh/gwt/bus.py -- Global Workspace bus for smallH (standalone port of frank3_gwt.py)."""
import json
import math
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

PENDING_MAX = 32
PAYLOAD_SHOW = 110  # characters of a payload that reach the injected line
PAYLOAD_MAX = 600
DAY_CAP = int(os.environ.get("SMALLH_DBW_CAP", str(50 * 1024 * 1024)))
WIRE_FIELDS = ("v", "id", "kind", "source", "goal_ref", "payload", "salience", "confidence",
               "urgency", "origin", "trust", "producer", "cost", "ts")

PRODUCERS = {"hook", "memory", "thalamus", "epq", "router", "connector",
             "regelkreis", "agent", "organ", "peer"}

ROUTES: Dict[str, str] = {
    "publish": "gwt.publish() -> gwt_pending (envelope: producer, age, cost)",
}

KIND_CELL = {
    "strain_state": "G3", "strain": "G3", "reflection": "G5", "tool": "G6",
    "grid_state": "G7", "goal": "G7", "db_event": "G8", "improver_event": "G8",
    "anomaly": "G9", "scope": "G10",
    "memory": "G1", "thalamus": "G2", "epq": "G4", "connector": "G11",
}

DDL = [
    """CREATE TABLE IF NOT EXISTS gwt_pending(
         seq INTEGER PRIMARY KEY AUTOINCREMENT,
         ts REAL NOT NULL, producer TEXT NOT NULL, cid TEXT NOT NULL,
         kind TEXT NOT NULL, source TEXT NOT NULL, goal_ref TEXT NOT NULL DEFAULT '',
         payload TEXT NOT NULL, salience REAL NOT NULL, confidence REAL NOT NULL,
         urgency REAL NOT NULL, origin TEXT NOT NULL, trust TEXT NOT NULL,
         cost INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS gwt_ledger(
         route TEXT NOT NULL, prefix TEXT NOT NULL, n INTEGER NOT NULL DEFAULT 0,
         PRIMARY KEY(route, prefix))""",
    """CREATE TABLE IF NOT EXISTS gwt_counter(
         name TEXT PRIMARY KEY, v INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS gwt_broadcast(
         id INTEGER PRIMARY KEY AUTOINCREMENT,
         ts REAL NOT NULL, session TEXT, cids TEXT NOT NULL, kinds TEXT NOT NULL,
         line TEXT NOT NULL, tokens INTEGER NOT NULL, injected INTEGER NOT NULL,
         n_cand INTEGER NOT NULL, us INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS gwt_boost(
         kind TEXT PRIMARY KEY, a REAL NOT NULL DEFAULT 1, b REAL NOT NULL DEFAULT 1)""",
    """CREATE TABLE IF NOT EXISTS gwt_config(
         key TEXT PRIMARY KEY, value TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS gwt_cells(
         name TEXT PRIMARY KEY, v REAL NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS gwt_dbw_day(
         day TEXT PRIMARY KEY, bytes INTEGER NOT NULL DEFAULT 0,
         writes INTEGER NOT NULL DEFAULT 0, denied INTEGER NOT NULL DEFAULT 0)""",
]

_ready: set = set()
_PIX = re.compile(r"data:image/|^\x89PNG|^GIF8|^\xff\xd8\xff")
_SECRET = re.compile(
    r"(?i)(sk-[A-Za-z0-9_\-]{12,}|gsk_\S+|nvapi-\S+|Bearer\s+\S+|"
    r"(api[_-]?key|token|secret|passw\w*)\s*[=:]\s*\S+)"
)

def _half_life_s() -> float:
    return float(os.environ.get("SMALLH_GWT_HALFLIFE", "600"))

def default_db() -> Path:
    data = os.environ.get("SMALLH_DATA")
    if data:
        return Path(data) / "gwt.db"
    return Path.home() / ".local" / "share" / "smallh" / "gwt.db"

def connect(db: Optional[Union[str, Path]] = None, timeout: float = 0.8) -> sqlite3.Connection:
    path = str(db or default_db())
    c = sqlite3.connect(path, timeout=timeout)
    c.execute(f"pragma busy_timeout={int(timeout * 1000)}")
    if path not in _ready:
        c.execute("pragma journal_mode=wal")
        for d in DDL:
            c.execute(d)
        c.commit()
        _ready.add(path)
    return c

def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    try:
        return lo if x < lo else hi if x > hi else float(x)
    except Exception:
        return lo

def _clamp_cell(x: float, lo: float = 0.0, hi: float = 2.0) -> float:
    try:
        return lo if x < lo else hi if x > hi else float(x)
    except Exception:
        return lo

def prefix(src: str) -> str:
    s = (src or "").split(":", 1)[0] or "(none)"
    return s[:24]

def _count(c: sqlite3.Connection, name: str, n: int = 1) -> None:
    c.execute(
        "insert into gwt_counter(name,v) values(?,?) on conflict(name) do update set v=v+?",
        (name, n, n),
    )

def _note(c: sqlite3.Connection, route: str, cands: List[Dict[str, Any]]) -> None:
    for x in cands:
        c.execute(
            "insert into gwt_ledger(route,prefix,n) values(?,?,1) on conflict(route,prefix) do update set n=n+1",
            (route, prefix(x.get("source", ""))),
        )

def _budget(c: sqlite3.Connection, n: int) -> bool:
    day = time.strftime("%Y-%m-%d", time.gmtime())
    c.execute("insert or ignore into gwt_dbw_day(day,bytes,writes,denied) values(?,0,0,0)", (day,))
    row = c.execute("select bytes from gwt_dbw_day where day=?", (day,)).fetchone()
    used = row[0] if row else 0
    if used + n > DAY_CAP:
        c.execute("update gwt_dbw_day set denied=denied+1 where day=?", (day,))
        return False
    c.execute("update gwt_dbw_day set bytes=bytes+?, writes=writes+1 where day=?", (n, day))
    return True

def mode(conn: sqlite3.Connection) -> str:
    try:
        row = conn.execute("select value from gwt_config where key='kill'").fetchone()
        if row and row[0] == "1":
            return "off"
        row = conn.execute("select value from gwt_config where key='mode'").fetchone()
        return row[0] if row else "shadow"
    except Exception:
        return "off"

def set_mode(conn: sqlite3.Connection, md: str) -> None:
    if md not in ("off", "shadow", "active"):
        raise ValueError(f"invalid mode: {md!r}")
    conn.execute(
        "insert into gwt_config(key,value) values('mode',?) on conflict(key) do update set value=?",
        (md, md),
    )
    conn.commit()

def get_cells(conn: sqlite3.Connection) -> Dict[str, float]:
    rows = conn.execute("select name, v from gwt_cells").fetchall()
    return {name: _clamp_cell(v) for name, v in rows}

def set_cells(conn: sqlite3.Connection, cells: Dict[str, float]) -> None:
    for name, v in cells.items():
        vv = _clamp_cell(v)
        conn.execute(
            "insert into gwt_cells(name,v) values(?,?) on conflict(name) do update set v=?",
            (name, vv, vv),
        )
    conn.commit()

def publish(
    producer: str,
    cand: Dict[str, Any],
    cost_tokens: int = 0,
    conn: Optional[sqlite3.Connection] = None,
) -> bool:
    own = conn is None
    c = conn
    try:
        c = c or connect()
        if producer not in PRODUCERS or not isinstance(cand, dict) or mode(c) == "off":
            _count(c, "published_missed")
            c.commit()
            return False
        pay = str(cand.get("payload", ""))
        if _PIX.search(pay):
            _count(c, "published_missed")
            c.commit()
            return False
        pay = _SECRET.sub("<redacted>", pay)[:PAYLOAD_MAX]
        row = (
            time.time(),
            producer,
            str(cand.get("id") or f"{producer}:{hash(pay) & 0xffffffff:08x}")[:80],
            str(cand.get("kind", "event"))[:40],
            str(cand.get("source", producer))[:80],
            str(cand.get("goal_ref", ""))[:60],
            pay,
            _clamp(cand.get("salience", 0.3)),
            _clamp(cand.get("confidence", 0.8)),
            _clamp(cand.get("urgency", 0.0)),
            str(cand.get("origin") or "body")[:20],
            str(cand.get("trust") or "measured")[:20],
            int(cost_tokens),
        )
        if not _budget(c, len(pay) + 120):
            _count(c, "published_missed")
            c.commit()
            return False
        c.execute(
            "insert into gwt_pending(ts,producer,cid,kind,source,goal_ref,payload,salience,confidence,urgency,origin,trust,cost) "
            "values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            row,
        )
        over = c.execute("select count(*) from gwt_pending").fetchone()[0] - PENDING_MAX
        if over > 0:
            c.execute(
                "delete from gwt_pending where seq in (select seq from gwt_pending order by seq limit ?)",
                (over,),
            )
            _count(c, "pending_dropped", over)
        _count(c, "published_ok")
        _note(c, "publish", [{"source": row[4]}])
        c.commit()
        return True
    except Exception:
        try:
            c.rollback()
            _count(c, "published_missed")
            c.commit()
        except Exception:
            pass
        return False
    finally:
        if own and c is not None:
            try:
                c.close()
            except Exception:
                pass

def _row_to_cand(row: Tuple, now: float) -> Dict[str, Any]:
    ts, producer, cid, kind, source, goal_ref, payload, sal, conf, urg, origin, trust, cost = row
    age = max(0.0, now - ts)
    return {
        "id": cid, "kind": kind, "source": source, "goal_ref": goal_ref,
        "payload": payload, "salience": sal * math.pow(0.5, age / _half_life_s()),
        "confidence": conf, "urgency": urg, "origin": origin, "trust": trust,
        "producer": producer, "cost": cost, "ts": ts, "age": age,
    }

def drain(conn: sqlite3.Connection, now: Optional[float] = None) -> List[Dict[str, Any]]:
    now = now or time.time()
    rows = conn.execute(
        "select ts,producer,cid,kind,source,goal_ref,payload,salience,confidence,urgency,origin,trust,cost "
        "from gwt_pending order by seq"
    ).fetchall()
    conn.execute("delete from gwt_pending")
    _count(conn, "drained", len(rows))
    return [_row_to_cand(r, now) for r in rows]

def register_route(name: str, description: str) -> None:
    if not name.startswith("extra:"):
        raise ValueError(f"route name must start with 'extra:', got {name!r}")
    ROUTES[name] = description

def _boost(conn: sqlite3.Connection, kind: str) -> float:
    row = conn.execute("select a,b from gwt_boost where kind=?", (kind,)).fetchone()
    return (row[0] / (row[0] + row[1])) if row else 0.5

def compete(
    conn: sqlite3.Connection,
    cands: List[Dict[str, Any]],
    session: str = "",
    budget_tokens: int = 60,
    max_n: int = 2,
    min_score: float = 0.2,
) -> List[Dict[str, Any]]:
    cells = get_cells(conn)
    recent: Dict[str, int] = {}
    for (cids,) in conn.execute(
        "select cids from gwt_broadcast order by id desc limit 20"
    ).fetchall():
        for x in cids.split(","):
            if x:
                recent[x] = recent.get(x, 0) + 1
    scored = []
    for x in cands:
        cell_name = KIND_CELL.get(x["kind"], "")
        cell_val = _clamp_cell(cells.get(cell_name, 0.0))
        gain = 1.0 + 0.25 * cell_val
        s = (
            x["salience"]
            * (1 + 0.5 * x["urgency"])
            * gain
            / (1 + recent.get(x["id"], 0))
            * (0.75 + 0.5 * _boost(conn, x["kind"]))
        )
        scored.append((s, x))
    scored.sort(key=lambda t: -t[0])
    win, used, seen = [], 0, set()
    for s, x in scored:
        t = max(1, min(len(x["payload"]), PAYLOAD_SHOW) // 4)  # the budget counts what is injected
        if s >= min_score and x["id"] not in seen and used + t <= budget_tokens and len(win) < max_n:
            win.append(x)
            used += t
            seen.add(x["id"])
    return win

def format_line(win: List[Dict[str, Any]]) -> str:
    if not win:
        return ""
    return ("GWT: " + " | ".join(f"[{x['kind']}] {x['payload'][:PAYLOAD_SHOW]}" for x in win))[:260]

def cycle(
    session: str = "",
    prompt: str = "",
    db: Optional[Union[str, Path]] = None,
    now: Optional[float] = None,
    sources: Optional[Dict[str, Callable[[sqlite3.Connection, float], List[Dict[str, Any]]]]] = None,
) -> Tuple[str, Dict[str, Any]]:
    t0 = time.perf_counter()
    c = connect(db)
    try:
        md = mode(c)
        if md == "off":
            return "", {"mode": "off"}
        now = now or time.time()
        cands = drain(c, now)
        if sources:
            for route, src_fn in sources.items():
                try:
                    cs = src_fn(c, now)
                    if cs:
                        cands.extend(cs)
                        _note(c, route, cs)
                except Exception:
                    pass
        win = compete(c, cands, session)
        line = format_line(win)
        tokens = (len(line) + 3) // 4 if line else 0
        inj = 1 if (md == "active" and line) else 0
        us = int((time.perf_counter() - t0) * 1e6)
        c.execute(
            "insert into gwt_broadcast(ts,session,cids,kinds,line,tokens,injected,n_cand,us) "
            "values(?,?,?,?,?,?,?,?,?)",
            (
                time.time(),
                session[:40],
                ",".join(x["id"] for x in win),
                ",".join(x["kind"] for x in win),
                line,
                tokens,
                inj,
                len(cands),
                us,
            ),
        )
        c.execute(
            "delete from gwt_broadcast where id < (select max(id) from gwt_broadcast) - 500"
        )
        _count(c, "broadcasts")
        c.commit()
        return (line if inj else ""), {
            "mode": md, "n_cand": len(cands), "winners": [x["id"] for x in win],
            "tokens": tokens, "us": us, "injected": inj,
        }
    except Exception as e:
        return "", {"error": str(e)[:80]}
    finally:
        c.close()

def credit(conn: sqlite3.Connection, kind: str, value: float) -> None:
    v = _clamp(value)
    conn.execute(
        "insert into gwt_boost(kind,a,b) values(?,1+?,1+?) on conflict(kind) do update set a=a+?, b=b+?",
        (kind, v, 1 - v, v, 1 - v),
    )
    conn.commit()

def ledger_snapshot(conn: sqlite3.Connection) -> Dict[str, Any]:
    routes: Dict[str, Dict[str, int]] = {}
    for r, p, n in conn.execute("select route,prefix,n from gwt_ledger").fetchall():
        routes.setdefault(r, {})[p] = n
    counters = dict(conn.execute("select name,v from gwt_counter").fetchall())
    pending = conn.execute("select count(*) from gwt_pending").fetchone()[0]
    return {"routes": routes, "counters": counters, "pending": pending}

def unregistered_routes(conn: sqlite3.Connection) -> List[str]:
    return sorted(
        r for (r,) in conn.execute("select distinct route from gwt_ledger").fetchall()
        if r not in ROUTES
    )

def conservation(conn: sqlite3.Connection) -> Dict[str, Any]:
    s = ledger_snapshot(conn)
    k = s["counters"]
    ok_pub = k.get("published_ok", 0)
    led_pub = sum(s["routes"].get("publish", {}).values())
    accounted = k.get("drained", 0) + k.get("pending_dropped", 0) + s["pending"]
    return {
        "published_ok": ok_pub, "ledger_publish": led_pub, "accounted": accounted,
        "missed": k.get("published_missed", 0), "pending_dropped": k.get("pending_dropped", 0),
        "holds": ok_pub == led_pub == accounted and not unregistered_routes(conn),
        "unregistered": unregistered_routes(conn),
    }

def export_jsonl(cands: List[Dict[str, Any]], path: Optional[Union[str, Path]] = None) -> None:
    if path is None:
        data = os.environ.get("SMALLH_DATA")
        if data:
            path = Path(data) / "gwt_outbox.jsonl"
        else:
            path = Path.home() / ".local" / "share" / "smallh" / "gwt_outbox.jsonl"
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for x in cands:
            d = {k: x.get(k) for k in WIRE_FIELDS if k != "v"}
            d["v"] = 1
            f.write(json.dumps(d, ensure_ascii=False) + "\n")

def inbox_source(
    path: Union[str, Path], max_bytes: int = 262144, max_age_s: float = 3600
) -> Callable[[sqlite3.Connection, float], List[Dict[str, Any]]]:
    path = Path(path)
    def _src(conn: sqlite3.Connection, now: float) -> List[Dict[str, Any]]:
        cs: List[Dict[str, Any]] = []
        try:
            if not path.exists() or path.stat().st_size > max_bytes:
                return cs
            lines = path.read_text(encoding="utf-8").splitlines()[-16:]
            for ln in lines:
                try:
                    j = json.loads(ln)
                    if j.get("v") != 1:
                        continue
                    payload = j.get("payload")
                    if not isinstance(payload, str):
                        continue
                    ts = float(j.get("ts", 0))
                    if now - ts >= max_age_s:
                        continue
                    cid = str(j.get("id", "peer"))[:60]
                    kind = str(j.get("kind", "event"))[:30]
                    source = "peer:" + str(j.get("source", "x"))[:40]
                    cs.append({
                        "id": cid, "kind": kind, "source": source, "goal_ref": "",
                        "payload": payload[:PAYLOAD_MAX],
                        "salience": min(0.6, _clamp(float(j.get("salience", 0.3)))),
                        "confidence": 0.5, "urgency": _clamp(float(j.get("urgency", 0.0))),
                        "origin": "peer", "trust": "advisory", "producer": "peer",
                        "cost": 0, "ts": ts, "age": now - ts,
                    })
                except Exception:
                    continue
        except Exception:
            pass
        return cs
    return _src

if __name__ == "__main__":
    import sys
    c = connect()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "status":
        print(json.dumps({"mode": mode(c), **ledger_snapshot(c), "conservation": conservation(c)}))
    elif cmd == "publish" and len(sys.argv) >= 5:
        sal = float(sys.argv[5]) if len(sys.argv) > 5 else 0.5
        print(publish(sys.argv[2], {"kind": sys.argv[3], "payload": sys.argv[4], "salience": sal}, conn=c))
        c.commit()
    elif cmd == "cycle":
        line, info = cycle(session="cli")
        print(json.dumps({"line": line, **info}))
    elif cmd == "tail":
        for r in c.execute(
            "select ts,kinds,line,tokens,injected,n_cand,us from gwt_broadcast order by id desc limit 10"
        ):
            print(r)
    elif cmd == "mode" and len(sys.argv) >= 3:
        set_mode(c, sys.argv[2])
        print(f"mode set to {sys.argv[2]}")
    elif cmd == "cells" and len(sys.argv) >= 3:
        cells = {}
        for i in range(2, len(sys.argv), 2):
            if i + 1 < len(sys.argv):
                cells[sys.argv[i]] = float(sys.argv[i + 1])
        set_cells(c, cells)
        print(json.dumps(get_cells(c)))
    else:
        print("usage: gwt status|publish|cycle|tail|mode|cells", file=sys.stderr)
        sys.exit(1)
