# vm-fleet-monitor

Small self-hosted monitoring for a fleet of Windows virtual machines that run long-lived applications 24/7.
It tells you **when something breaks and why**, in a plain-words Telegram message, instead of a wall of graphs.

![Dashboard](docs/dashboard.png)

I built it for my own fleet of VMs running automation workloads around the clock. The problems it solves are
real ones I hit: applications crashing with no trace, VMs silently freezing when the host ran short of
resources, and slow memory leaks that only showed after hours.

## What it does

- **Agent** on every VM (PowerShell 5.1, no install beyond a scheduled task) sends a beat every 10 s:
  CPU, available memory, swapping, disk, GPU and, for each watched process, CPU / private memory / handles /
  whether it responds.
- When a watched process **exits**, the agent attaches Windows' own crash report (faulting module, exception
  code), System log errors from the same minutes, the last ~5 minutes of beats and the tail of the app's log.
- A VM **freeze** is detected from the agent's own loop timing: if a 10-s sleep took 40 s, the host starved it.
- Events wait in an on-disk queue, so a network outage or a restart loses nothing; the server deduplicates
  resent events by id.
- **Server** (Python standard library only, SQLite) stores beats for 48 h and shows the fleet on one page.
- **Analyst** turns the data into alerts with a cause:

```
🔴 VM-03: app exited after 5 h 00 min.
Windows: module app.exe, code 0xc0000005
The load before it was normal.

🐢 VM-02: swapping for 10 min (~2400 pages/s, ~260 MB available of 4096 MB). Expect slowdowns; ...

📈 VM-01: worker grows ~298 MB/h (now 1870 MB, running 4 h 09 min).
At this rate the commit headroom (2400 MB) runs out in ~8 h 02 min. Looks like a leak - ...

⚠️ VM-04: no word from the agent for 10 min - the VM is off, frozen or offline.
```

Every alert has a key and a cooldown, so a lasting problem is reported once (and again only if it is still
there hours later), and a short "back to normal" follows when it clears.

## Design notes (lessons from a real fleet)

- **The heartbeat lives outside the application.** A crashed process cannot report its own crash, and an
  in-process watchdog dies with it.
- **Pages/s alone is not swapping.** Memory-mapped file reads count as pages too: an application loading its
  data showed ~1000 pages/s with 2.7 GB free. The analyst calls it swapping only with *both* many pages/s and
  little available memory. This removed a whole class of false alarms.
- **Warm-up is not a leak.** Many applications fill caches for the first part of a run (one grew 1.7 → 2.7 GB
  in ~45 minutes, then stayed flat for hours). The leak check fits a least-squares slope only to data after
  the warm-up, and only once there is more than an hour of it.
- **Counter names come from WMI classes**, not `Get-Counter` paths, so the agent works on any Windows display
  language.
- **Rules are pure functions** (`server/rules.py`) with unit tests; I/O stays in the analyst and the server.

## Layout

```
agent/    agent.ps1, install.ps1, agent.config.example.json    - runs on each VM
server/   server.py (HTTP + dashboard), analyst.py (alerts), rules.py, store.py (SQLite)
scripts/  demo_data.py - a made-up fleet to try everything without VMs
tests/    unit tests for the rules, the storage and the dashboard
```

## Quick start

Server (any machine the VMs can reach, Python 3.8+):

```
cd server
cp config.example.json config.json     # set a token; Telegram bot token and chat id for alerts
python server.py                       # dashboard on http://<host>:8765
python analyst.py run                  # alerts loop (python analyst.py once = dry run)
```

Each VM (elevated PowerShell):

```
cd agent
copy agent.config.example.json agent.config.json   # server address, same token, processes to watch
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

Try it without VMs:

```
python scripts/demo_data.py server/fleet.db
python server/analyst.py once
python -m unittest discover -s tests
```

## Built with

Python standard library (http.server, sqlite3, urllib), Windows PowerShell 5.1, WMI performance classes,
Windows Event Log, Telegram Bot API. Developed with an AI coding agent (Claude Code): I set the requirements,
reviewed every change and tested it on the live fleet.

## License

MIT
