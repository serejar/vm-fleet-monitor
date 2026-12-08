"""Pure diagnostic rules: no I/O, so they are easy to test (see tests/).

Each rule turns raw agent data into a plain-words finding. The thresholds come from watching a real fleet;
the comments say why each one is where it is.
"""


def avg(vals):
    vals = [v for v in vals if v is not None]
    return sum(vals) / len(vals) if vals else None


def dur(sec):
    sec = int(sec or 0)
    if sec < 90:
        return "%d s" % sec
    if sec < 5400:
        return "%d min" % (sec // 60)
    return "%d h %02d min" % (sec // 3600, (sec // 60) % 60)


def _crash_field(message, name):
    for line in message.split("\n"):
        if line.lower().startswith(name):
            return line.split(":", 1)[1].strip()
    return None


def cause_of_exit(event):
    """Best guess at why a process exited, from the ~2 minutes of beats before it and Windows' crash report.

    Returns (reasons, crash_text): reasons is a list of resource problems seen just before the exit,
    crash_text is what Windows said (faulting module and exception code) or that it said nothing.
    """
    last = (event.get("recent") or [])[-12:]                  # ~2 min at a 10-s beat
    sysv = [b.get("sys") or {} for b in last]
    avail = [s["avail_mb"] for s in sysv if s.get("avail_mb") is not None]
    pages = avg([s.get("pages_s") for s in sysv])
    cpu = avg([s.get("cpu") for s in sysv])
    queue = avg([s.get("cpu_queue") for s in sysv])

    reasons = []
    if avail and min(avail) < 300:
        reasons.append("almost no free memory (down to %d MB available)" % min(avail))
    # pages/s alone is not swapping: memory-mapped file reads count as pages too (a big app loading its
    # data showed ~1000 pages/s with 2.7 GB free). Swapping = many pages/s AND little free memory.
    if pages is not None and pages > 1000 and avail and min(avail) < 400:
        reasons.append("heavy swapping (~%d pages/s)" % pages)
    if cpu is not None and cpu > 90:
        reasons.append("CPU maxed out (~%d%%)" % cpu)
    if queue is not None and queue > 8:
        reasons.append("CPU queue ~%d" % queue)
    if any(e.get("id") == 4101 for e in event.get("system_errors") or []):
        reasons.append("the display driver was reset (event 4101)")

    crash = event.get("crash") or []
    if crash:
        msg = crash[0].get("message") or ""
        module = _crash_field(msg, "faulting module name")
        code = _crash_field(msg, "exception code")
        crash_text = "Windows: " + ("module %s, code %s" % (module, code) if module or code else msg.split("\n")[0][:150])
    else:
        crash_text = "no Windows crash report (closed normally or killed)"
    return reasons, crash_text


def is_swapping(window_beats):
    """10 minutes of beats: (True, avg_pages_s, avg_avail_mb) when the VM really swaps."""
    sysv = [(b.get("sys") or {}) for _, b in window_beats]
    pages = avg([s.get("pages_s") for s in sysv])
    avail = avg([s.get("avail_mb") for s in sysv])
    return (pages is not None and pages > 1000 and avail is not None and avail < 400), pages, avail


def memory_slope_mb_per_h(points):
    """Least-squares slope of [(unix_ts, private_mb), ...] in MB per hour."""
    n = len(points)
    if n < 2:
        return 0.0
    mx = sum(t for t, _ in points) / n
    my = sum(v for _, v in points) / n
    sxx = sum((t - mx) ** 2 for t, _ in points)
    if not sxx:
        return 0.0
    return sum((t - mx) * (v - my) for t, v in points) / sxx * 3600


def leak_finding(points, up_s, warmup_s=45 * 60, min_after_warmup_s=75 * 60, min_points=60, threshold_mb_h=150):
    """Is a process leaking memory? Returns its growth in MB/h, or None.

    Many applications fill their caches for the first part of a run (one grew 1.7 -> 2.7 GB in ~45 min and
    then stayed flat for hours). Counting that warm-up as a leak gives false alarms, so only data after the
    warm-up is used, and only once there is enough of it.
    """
    if up_s <= warmup_s + min_after_warmup_s or len(points) < min_points:
        return None
    slope = memory_slope_mb_per_h(points)
    return slope if slope > threshold_mb_h else None
