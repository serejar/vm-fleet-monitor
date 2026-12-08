"""SQLite storage: one file, created on first use, safe to share between the server and the analyst."""
import json
import sqlite3
import threading
import time

SCHEMA = """
PRAGMA journal_mode=WAL;
-- the latest beat of every VM
CREATE TABLE IF NOT EXISTS agent_state (vm TEXT PRIMARY KEY, ts INTEGER NOT NULL, beat TEXT NOT NULL);
-- every beat, kept for BEAT_RETENTION_S: the load around a crash or a slow spell
CREATE TABLE IF NOT EXISTS agent_beat (vm TEXT NOT NULL, ts INTEGER NOT NULL, beat TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_agent_beat_vm_ts ON agent_beat(vm, ts);
-- process starts / exits and VM stalls; the id comes from the agent, so a resent event is stored once
CREATE TABLE IF NOT EXISTS agent_event (
    id TEXT PRIMARY KEY, vm TEXT NOT NULL, ts INTEGER NOT NULL, kind TEXT NOT NULL, proc TEXT, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_agent_event_vm_ts ON agent_event(vm, ts);
-- analyst bookkeeping: when an alert key was last sent, and which events were already read
CREATE TABLE IF NOT EXISTS alert_sent (key TEXT PRIMARY KEY, ts INTEGER NOT NULL, text TEXT);
CREATE TABLE IF NOT EXISTS event_seen (vm TEXT PRIMARY KEY, last_event_ts INTEGER NOT NULL);
"""

BEAT_RETENTION_S = 48 * 3600
MAX_EVENTS_PER_POST = 200

_lock = threading.Lock()


def connect(path):
    conn = sqlite3.connect(path, check_same_thread=False, timeout=30)
    conn.executescript(SCHEMA)
    return conn


def store_agent_post(conn, payload, now=None):
    """Store one POST from an agent. Returns (http_status, response_dict)."""
    now = int(now or time.time())
    vm = str(payload.get("vm") or "")[:64]
    if not vm:
        return 400, {"error": "vm is required"}
    beat = payload.get("beat")
    events = payload.get("events") or []
    if not isinstance(events, list) or len(events) > MAX_EVENTS_PER_POST:
        return 400, {"error": "events must be a list of up to %d" % MAX_EVENTS_PER_POST}
    rows = []
    for e in events:
        if not isinstance(e, dict) or not e.get("id"):
            continue
        rows.append((vm + ":" + str(e["id"])[:80], vm, int(e.get("ts") or now), str(e.get("kind") or "?")[:24],
                     str(e.get("proc") or "")[:40], json.dumps(e)[:60000]))
    with _lock:
        if isinstance(beat, dict):
            beat["_received"] = now
            raw = json.dumps(beat)[:8000]
            conn.execute("INSERT OR REPLACE INTO agent_state VALUES (?,?,?)", (vm, now, raw))
            conn.execute("INSERT INTO agent_beat VALUES (?,?,?)", (vm, now, raw))
            if now % 600 < 25:                      # prune now and then, not on every beat
                conn.execute("DELETE FROM agent_beat WHERE ts < ?", (now - BEAT_RETENTION_S,))
        before = conn.total_changes
        if rows:
            conn.executemany("INSERT OR IGNORE INTO agent_event VALUES (?,?,?,?,?,?)", rows)
        conn.commit()
        stored = conn.total_changes - before
    return 200, {"ok": 1, "events_stored": stored}


def states(conn):
    out = []
    for vm, ts, raw in conn.execute("SELECT vm, ts, beat FROM agent_state ORDER BY vm"):
        try:
            out.append((vm, ts, json.loads(raw)))
        except ValueError:
            pass
    return out


def beats(conn, vm, since):
    out = []
    for ts, raw in conn.execute("SELECT ts, beat FROM agent_beat WHERE vm=? AND ts>=? ORDER BY ts", (vm, since)):
        try:
            out.append((ts, json.loads(raw)))
        except ValueError:
            pass
    return out


def recent_events(conn, limit=30):
    return conn.execute("SELECT vm, ts, kind, proc, data FROM agent_event WHERE kind != 'start' "
                        "ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
