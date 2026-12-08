"""Analyst: reads what the agents report and sends a Telegram message in plain words when there is something
to say - a crash with its likely cause, a frozen or silent VM, heavy swapping, a memory leak.

    python analyst.py run      - loop every 30 s
    python analyst.py once     - one dry pass: print what it would send, send nothing

Every alert has a key and a cooldown (table alert_sent): a problem that lasts is reported once, and again
only if it is still there after the cooldown. When it goes away, a short "back to normal" follows.
"""
import json
import os
import sys
import time
import traceback
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rules  # noqa: E402
import store  # noqa: E402

LOOP_S = 30
SILENT_AFTER_S = 180


def log(msg):
    try:
        with open(os.path.join(HERE, "analyst.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + "  " + msg + "\n")
    except OSError:
        pass


def load_config():
    with open(os.path.join(HERE, "config.json"), encoding="utf-8") as f:
        return json.load(f)


class Notifier:
    def __init__(self, cfg, dry):
        self.tg = cfg.get("telegram") or {}
        self.dry = dry

    def send(self, text):
        if self.dry:
            print("--- would send:\n" + text)
            return True
        if not self.tg.get("token") or not self.tg.get("chat_id"):
            log("telegram not configured: " + text.replace("\n", " | "))
            return False
        data = json.dumps({"chat_id": self.tg["chat_id"], "text": text, "disable_web_page_preview": True}).encode()
        req = urllib.request.Request("https://api.telegram.org/bot%s/sendMessage" % self.tg["token"], data,
                                     {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                r.read()
            log("sent: " + text.replace("\n", " | ")[:300])
            return True
        except Exception as e:  # network errors must not stop the loop
            log("telegram failed: %s" % e)
            return False


def alert(conn, note, key, text, cooldown_s):
    """Send once per key, again only after the cooldown."""
    row = conn.execute("SELECT ts FROM alert_sent WHERE key=?", (key,)).fetchone()
    now = int(time.time())
    if row and now - row[0] < cooldown_s:
        return
    if note.send(text) and not note.dry:
        conn.execute("INSERT OR REPLACE INTO alert_sent VALUES (?,?,?)", (key, now, text[:500]))
        conn.commit()


def resolve(conn, note, key, text):
    """If the alert under this key was raised, clear it and say the problem is gone."""
    if conn.execute("SELECT 1 FROM alert_sent WHERE key=?", (key,)).fetchone():
        if not note.dry:
            conn.execute("DELETE FROM alert_sent WHERE key=?", (key,))
            conn.commit()
        note.send(text)


def check_vm(conn, note, vm, state_ts, beat):
    now = int(time.time())

    # 1. the agent is silent: the VM is off, frozen or cut off from the server
    silent = now - state_ts
    if silent > SILENT_AFTER_S:
        alert(conn, note, "silent:" + vm, "⚠️ %s: no word from the agent for %s - the VM is off, frozen or offline."
              % (vm, rules.dur(silent)), 6 * 3600)
        return
    resolve(conn, note, "silent:" + vm, "✅ %s: the agent is back." % vm)

    # 2. new events: process exits and VM stalls
    row = conn.execute("SELECT last_event_ts FROM event_seen WHERE vm=?", (vm,)).fetchone()
    seen = row[0] if row else now - 300
    newest = seen
    for ts, kind, proc, data in conn.execute(
            "SELECT ts, kind, proc, data FROM agent_event WHERE vm=? AND ts>? ORDER BY ts", (vm, seen)):
        newest = max(newest, ts)
        try:
            event = json.loads(data)
        except ValueError:
            continue
        if kind == "exit":
            reasons, crash_text = rules.cause_of_exit(event)
            text = "🔴 %s: %s exited after %s.\n%s" % (vm, proc, rules.dur(event.get("ran_seconds")), crash_text)
            text += ("\nJust before: " + "; ".join(reasons) + ".") if reasons else "\nThe load before it was normal."
            note.send(text)
        elif kind == "stall":
            note.send("🧊 %s: the VM froze for ~%s (the agent could not run) - is the host short of resources?"
                      % (vm, rules.dur(event.get("gap_s"))))
    if not note.dry:
        conn.execute("INSERT OR REPLACE INTO event_seen VALUES (?,?)", (vm, newest))
        conn.commit()

    # 3. heavy swapping for 10 minutes
    window = store.beats(conn, vm, now - 600)
    if len(window) >= 20:
        swapping, pages, avail = rules.is_swapping(window)
        if swapping:
            alert(conn, note, "swap:" + vm,
                  "🐢 %s: swapping for 10 min (~%d pages/s, ~%d MB available of %s MB). Expect slowdowns; "
                  "more memory for the VM or a restart of the heaviest process will help."
                  % (vm, pages, avail, (beat.get("sys") or {}).get("mem_total_mb", "?")), 2 * 3600)

    # 4. memory leak in a watched process
    for name, p in (beat.get("procs") or {}).items():
        up = p.get("up_s") or 0
        hist = store.beats(conn, vm, now - min(max(up - 45 * 60, 0), 6 * 3600))
        points = [(ts, ((b.get("procs") or {}).get(name) or {}).get("private_mb")) for ts, b in hist]
        points = [(t, v) for t, v in points if v]
        slope = rules.leak_finding(points, up)
        if slope:
            sysb = beat.get("sys") or {}
            left = sysb.get("commit_limit_mb", 0) - sysb.get("commit_mb", 0) if sysb.get("commit_limit_mb") else 0
            eta = (" At this rate the commit headroom (%d MB) runs out in ~%s." % (left, rules.dur(left / slope * 3600))
                   if left > 0 else "")
            alert(conn, note, "leak:%s:%s" % (vm, name),
                  "📈 %s: %s grows ~%d MB/h (now %d MB, running %s).%s Looks like a leak - a periodic restart resets it."
                  % (vm, name, slope, points[-1][1], rules.dur(up), eta), 6 * 3600)


def run_once(conn, note):
    for vm, ts, beat in store.states(conn):
        try:
            check_vm(conn, note, vm, ts, beat)
        except Exception:
            log("check %s failed: %s" % (vm, traceback.format_exc().strip().replace("\n", " | ")))


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "once"
    if hasattr(sys.stdout, "reconfigure"):          # Windows consoles default to cp1252, alerts carry emoji
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    cfg = load_config()
    conn = store.connect(os.path.join(HERE, cfg.get("db_path", "fleet.db")))
    if mode != "run":
        run_once(conn, Notifier(cfg, dry=True))
        return
    log("analyst start")
    while True:
        try:
            run_once(conn, Notifier(load_config(), dry=False))   # config re-read: edits apply without a restart
        except Exception:
            log("error: " + traceback.format_exc().strip().replace("\n", " | "))
        time.sleep(LOOP_S)


if __name__ == "__main__":
    main()
