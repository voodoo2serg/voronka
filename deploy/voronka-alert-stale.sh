#!/bin/sh
# Host-only collector; fixed command, no credentials or Docker socket in the app.
set -eu
exec python3 - <<'PY'
import json
import math
import os
from pathlib import Path
import stat
import subprocess
import time
from urllib.parse import urlsplit

HOST_DISKS = ("/var/lib/docker", "/opt/voronka")


def config():
    defaults = {"CONNECT_TIMEOUT_SECONDS": 3, "REQUEST_TIMEOUT_SECONDS": 10,
                "COLLECT_TIMEOUT_SECONDS": 20, "METRICS_MAX_AGE_SECONDS": 180,
                "MIN_FREE_BYTES": 2147483648, "MIN_FREE_PERCENT": 10,
                "MIN_FREE_INODE_PERCENT": 10, "MAX_QUEUE_AGE_SECONDS": 900,
                "MAX_PENDING_JOBS": 1000, "MAX_FAILED_JOBS": 0,
                "MAX_HEARTBEAT_AGE_SECONDS": 200}
    cfg = {key: float(os.getenv("VORONKA_ALERT_" + key, str(value))) for key, value in defaults.items()}
    if any(not math.isfinite(v) or v < 0 for v in cfg.values()):
        raise ValueError("invalid_threshold")
    if any(not 0 < cfg[k] <= 60 for k in ("CONNECT_TIMEOUT_SECONDS", "REQUEST_TIMEOUT_SECONDS", "COLLECT_TIMEOUT_SECONDS")):
        raise ValueError("invalid_timeout")
    if cfg["METRICS_MAX_AGE_SECONDS"] <= 0 or any(cfg[k] > 100 for k in ("MIN_FREE_PERCENT", "MIN_FREE_INODE_PERCENT")):
        raise ValueError("invalid_threshold")
    return cfg


def curl(url, cfg, payload=None):
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    if parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}):
        return False
    args = ["curl", "--silent", "--show-error", "--fail", "--connect-timeout", str(cfg["CONNECT_TIMEOUT_SECONDS"]),
            "--max-time", str(cfg["REQUEST_TIMEOUT_SECONDS"]), "--output", os.devnull, "--write-out", "%{http_code}"]
    # Curl config quoting prevents config-line injection. Credentials and payload
    # go only over stdin, never argv, stdout or a temporary file.
    def quoted(value):
        return '"' + value.replace('\\', '\\\\').replace('"', '\\"').replace('\r', '\\r').replace('\n', '\\n').replace('\t', '\\t') + '"'
    settings = "url = " + quoted(url) + "\n"
    if payload is not None:
        settings += 'request = "POST"\nheader = "Content-Type: application/json"\ndata-binary = ' + quoted(payload) + "\n"
    try:
        r = subprocess.run([*args, "--config", "-"], input=settings, capture_output=True, text=True,
                           timeout=cfg["REQUEST_TIMEOUT_SECONDS"] + 2)
        return r.returncode == 0 and r.stdout.strip().isdigit() and 200 <= int(r.stdout.strip()) < 300
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False


def collect(cfg):
    filename = os.getenv("VORONKA_METRICS_FILE")
    if filename:
        path = Path(filename)
        if not path.is_absolute() or path.is_symlink() or not stat.S_ISREG(path.stat().st_mode) or path.stat().st_size > 1048576:
            raise ValueError("invalid_metrics_file")
        raw = path.read_text(encoding="utf8")
    else:
        r = subprocess.run(["docker", "exec", "voronka-api-1", "python", "-m", "app.observability"],
                           capture_output=True, text=True, timeout=cfg["COLLECT_TIMEOUT_SECONDS"])
        if r.returncode or len(r.stdout) > 1048576:
            raise ValueError("collector_failed")
        raw = r.stdout
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("invalid_metrics")
    return value


def host_disks():
    result = []
    for path in HOST_DISKS:
        try:
            fs = os.statvfs(path)
            result.append((fs.f_bavail * fs.f_frsize, fs.f_blocks * fs.f_frsize,
                           fs.f_favail / fs.f_files * 100 if fs.f_files else None))
        except (OSError, AttributeError):
            result.append(None)
    return result


def assess(metrics, cfg, clock, disks):
    alarms, unknown = [], []

    def number(key, nullable=False):
        value = metrics.get(key)
        if value is None and nullable:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            unknown.append("invalid_" + key)
            return None
        return value

    collected = number("collected_at")
    if collected is None or not -30 <= clock - collected <= cfg["METRICS_MAX_AGE_SECONDS"]:
        unknown.append("metrics_not_fresh")
    age = number("worker_heartbeat_age_seconds", nullable=True)
    if age is None:
        unknown.append("heartbeat_missing")
    elif age > cfg["MAX_HEARTBEAT_AGE_SECONDS"]:
        alarms.append("worker_stale")
    if metrics.get("worker_stale") is True:
        alarms.append("worker_stale")
    elif metrics.get("worker_stale") is not False:
        unknown.append("worker_state_unknown")
    queues = [("outbox_pending", "outbox_oldest_pending_age_seconds")]
    queues += [("integration_" + d + "_pending", "integration_" + d + "_oldest_pending_age_seconds") for d in ("solo_pr", "lms_end", "signal")]
    for count_key, age_key in queues:
        count, age = number(count_key), number(age_key, nullable=True)
        if count is not None and count > cfg["MAX_PENDING_JOBS"]:
            alarms.append(count_key)
        if count and age is None:
            unknown.append("missing_" + age_key)
        elif age is not None and age > cfg["MAX_QUEUE_AGE_SECONDS"]:
            alarms.append(age_key)
    for key in ("outbox_failed", "outbox_unknown", "integration_outbox_dead", "entitlement_jobs_failed"):
        value = number(key)
        if value is not None and value > cfg["MAX_FAILED_JOBS"]:
            alarms.append(key)
    value = number("entitlement_jobs_pending")
    if value is not None and value > cfg["MAX_PENDING_JOBS"]:
        alarms.append("entitlement_jobs_pending")

    def disk(prefix, free, total, inodes=None):
        if free is None or total is None or total <= 0 or free > total:
            unknown.append(prefix + "_unknown")
            return
        if free < cfg["MIN_FREE_BYTES"] or free / total * 100 < cfg["MIN_FREE_PERCENT"]:
            alarms.append(prefix + "_low_space")
        if inodes is not None and inodes < cfg["MIN_FREE_INODE_PERCENT"]:
            alarms.append(prefix + "_low_inodes")
    disk("media", number("media_free_bytes"), number("media_total_bytes"))
    for i, value in enumerate(disks):
        prefix = "host_disk_" + str(i)
        if value is None:
            unknown.append(prefix + "_unknown")
        else:
            disk(prefix, *value)
            if value[2] is None:
                unknown.append(prefix + "_inodes_unknown")
    return sorted(set(alarms)), sorted(set(unknown))


def main():
    try:
        cfg = config()
    except (ValueError, OverflowError):
        print(json.dumps({"status": "unknown", "reason": "invalid_configuration", "delivery": "not_attempted"}))
        return 2
    healthy = curl(os.getenv("VORONKA_HEALTH_URL", "http://127.0.0.1:18080/health"), cfg)
    try:
        metrics = collect(cfg)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        metrics = {}
    alarms, unknown = assess(metrics, cfg, time.time(), host_disks())
    if not healthy:
        alarms.append("health_failed")
    state = "alert" if alarms else "unknown" if unknown else "ok"
    result = {"status": state, "alarms": sorted(set(alarms)), "unknown": unknown,
              "checked_at": time.time(), "delivery": "not_needed" if state == "ok" else "not_configured"}
    hook = os.getenv("VORONKA_ALERT_HOOK")
    if state != "ok" and hook:
        payload = json.dumps({"text": "voronka " + state + ": " + ",".join(result["alarms"] + unknown)})
        result["delivery"] = "accepted" if curl(hook, cfg, payload) else "failed"
    print(json.dumps(result, sort_keys=True))
    return 2 if result["delivery"] == "failed" else 1 if alarms else 3 if unknown else 0


if __name__ == "__main__":
    raise SystemExit(main())
PY
