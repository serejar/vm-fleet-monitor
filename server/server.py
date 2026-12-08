"""HTTP server: receives agent beats and shows the fleet on one page. Python standard library only.

    python server.py               - listen on the host/port from config.json

    POST /api/agent   {"token", "vm", "beat": {...}, "events": [...]}   - from the agents
    GET  /            the dashboard (refreshes itself every 15 s)
    GET  /api/fleet   the latest beat of every VM as JSON
"""
import html
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rules  # noqa: E402
import store  # noqa: E402

MAX_BODY = 2 * 1024 * 1024
SILENT_AFTER_S = 180          # same threshold as the analyst

with open(os.path.join(HERE, "config.json"), encoding="utf-8") as f:
    CFG = json.load(f)
CONN = store.connect(os.path.join(HERE, CFG.get("db_path", "fleet.db")))

PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="15">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>VM fleet</title><style>
body{font:14px system-ui,sans-serif;margin:24px;color:#1d2433;background:#f7f8fa}
h1{font-size:20px;margin:0 0 16px}h2{font-size:15px;margin:24px 0 8px}
table{border-collapse:collapse;background:#fff;box-shadow:0 1px 2px #0001;width:100%%}
th,td{padding:6px 10px;border-bottom:1px solid #e6e8ec;text-align:left;vertical-align:top}
th{font-weight:600;color:#59607a;font-size:12px;text-transform:uppercase;letter-spacing:.03em}
td.num{text-align:right;font-variant-numeric:tabular-nums}
.ok{color:#1a7f37}.warn{color:#b26b00}.bad{color:#c62828;font-weight:600}.muted{color:#8a90a2}
</style></head><body><h1>VM fleet</h1>%s<h2>Recent events</h2>%s
<p class="muted">Updated %s</p></body></html>"""


def _cls(value, warn, bad, higher_is_worse=True):
    if value is None:
        return ""
    if higher_is_worse:
        return "bad" if value >= bad else "warn" if value >= warn else ""
    return "bad" if value <= bad else "warn" if value <= warn else ""


def _cell(value, cls="", num=True):
    text = "–" if value is None else html.escape(str(value))
    return '<td class="%s%s">%s</td>' % ("num " if num else "", cls, text)


def render_dashboard():
    now = int(time.time())
    rows = []
    for vm, ts, beat in store.states(CONN):
        s = beat.get("sys") or {}
        age = now - ts
        status = ('<td class="ok">online</td>' if age < 60 else
                  '<td class="warn">late %s</td>' % rules.dur(age) if age <= SILENT_AFTER_S else
                  '<td class="bad">silent %s</td>' % rules.dur(age))
        procs = []
        for name, p in sorted((beat.get("procs") or {}).items()):
            flag = "" if p.get("responding", True) else ' <span class="bad">not responding</span>'
            procs.append("%s: %s%% CPU, %s MB, up %s%s" % (html.escape(name), p.get("cpu"), p.get("private_mb", p.get("mem_mb")),
                                                         rules.dur(p.get("up_s")), flag))
        rows.append("<tr><td>%s</td>%s%s%s%s%s%s<td>%s</td></tr>" % (
            html.escape(vm), status,
            _cell(s.get("cpu"), _cls(s.get("cpu"), 80, 95)),
            _cell(s.get("avail_mb"), _cls(s.get("avail_mb"), 800, 300, higher_is_worse=False)),
            _cell(s.get("pages_s"), _cls(s.get("pages_s") if (s.get("avail_mb") or 9999) < 400 else 0, 500, 1000)),
            _cell(s.get("c_free_gb"), _cls(s.get("c_free_gb"), 10, 3, higher_is_worse=False)),
            _cell(rules.dur(s.get("uptime_s"))),
            "<br>".join(procs) or '<span class="muted">no watched process running</span>'))
    fleet = ("<table><tr><th>VM</th><th>Status</th><th>CPU %%</th><th>Avail MB</th><th>Pages/s</th><th>C: free GB</th>"
             "<th>Uptime</th><th>Watched processes</th></tr>%s</table>" % "".join(rows)) if rows else \
        '<p class="muted">No agent has reported yet.</p>'

    ev_rows = []
    for vm, ts, kind, proc, data in store.recent_events(CONN):
        detail = ""
        if kind == "exit":
            try:
                reasons, crash_text = rules.cause_of_exit(json.loads(data))
                detail = crash_text + ("; " + "; ".join(reasons) if reasons else "")
            except ValueError:
                pass
        elif kind == "stall":
            detail = "VM frozen"
        ev_rows.append("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            time.strftime("%d.%m %H:%M:%S", time.localtime(ts)), html.escape(vm), kind, html.escape(proc or ""),
            html.escape(detail)))
    events = ("<table><tr><th>Time</th><th>VM</th><th>Kind</th><th>Process</th><th>Details</th></tr>%s</table>"
              % "".join(ev_rows)) if ev_rows else '<p class="muted">Nothing yet.</p>'
    return PAGE % (fleet, events, time.strftime("%H:%M:%S"))


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            return self._send(200, render_dashboard(), "text/html; charset=utf-8")
        if self.path == "/api/fleet":
            return self._send(200, json.dumps({vm: {"ts": ts, "beat": b} for vm, ts, b in store.states(CONN)}))
        self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        if self.path != "/api/agent":
            return self._send(404, json.dumps({"error": "not found"}))
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY:
            return self._send(413, json.dumps({"error": "body too large or empty"}))
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8-sig"))
        except ValueError:
            return self._send(400, json.dumps({"error": "invalid JSON"}))
        if payload.get("token") != CFG["token"]:
            return self._send(403, json.dumps({"error": "bad token"}))
        code, body = store.store_agent_post(CONN, payload)
        self._send(code, json.dumps(body))

    def log_message(self, fmt, *args):  # keep the console quiet: one line per beat from every VM is noise
        pass


def main():
    host, port = CFG.get("host", "127.0.0.1"), int(CFG.get("port", 8765))
    print("listening on http://%s:%d" % (host, port))
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()
