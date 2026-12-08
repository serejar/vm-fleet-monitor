"""Fill a database with a made-up fleet to try the dashboard and the analyst without real VMs.

    python scripts/demo_data.py server/fleet.db
    python server/analyst.py once        # shows what it would send
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))
import store  # noqa: E402


def beat(cpu, avail, pages, procs, total=4096, uptime=86400):
    return {"sys": {"cpu": cpu, "avail_mb": avail, "pages_s": pages, "mem_total_mb": total, "uptime_s": uptime,
                    "c_free_gb": 21.4, "commit_mb": 5200, "commit_limit_mb": 7600}, "procs": procs}


def main(path):
    conn = store.connect(path)
    now = int(time.time())
    # VM-01: healthy, its worker grows ~300 MB/h after a long warm-up -> leak alert
    for i in range(0, 4 * 3600 + 1, 60):
        ts = now - 4 * 3600 + i
        mb = 900 + max(0, i - 45 * 60) * 300 / 3600
        store.store_agent_post(conn, {"vm": "VM-01", "beat": beat(35, 2400, 40, {
            "worker": {"pid": 4120, "up_s": i + 600, "cpu": 22.5, "private_mb": int(mb), "responding": True}})}, now=ts)
    # VM-02: swapping hard for the last 10 minutes
    for i in range(0, 900, 10):
        store.store_agent_post(conn, {"vm": "VM-02", "beat": beat(91, 260, 2400, {
            "worker": {"pid": 2208, "up_s": 7200 + i, "cpu": 64.0, "private_mb": 2900, "responding": True}})},
            now=now - 900 + i)
    # VM-03: its app crashed a minute ago with a Windows report
    recent = [beat(40, 1800, 60, {})] * 12
    store.store_agent_post(conn, {"vm": "VM-03", "beat": beat(12, 3100, 20, {}), "events": [{
        "id": "exit-app-777-%d" % (now - 60), "ts": now - 60, "kind": "exit", "proc": "app", "ran_seconds": 5 * 3600,
        "crash": [{"message": "Faulting module name: app.exe\nException code: 0xc0000005"}], "recent": recent}]},
        now=now)
    # VM-04: silent for 10 minutes
    store.store_agent_post(conn, {"vm": "VM-04", "beat": beat(20, 2000, 30, {})}, now=now - 600)
    print("demo fleet written to", path)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join("server", "fleet.db"))
