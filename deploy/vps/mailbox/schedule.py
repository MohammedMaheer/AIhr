"""Run as a root-owned systemd oneshot on the SmartHR host."""

import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parent
STATE = Path("/var/lib/smarthr-mailbox")
INTERVAL = dt.timedelta(days=3)
UTC = dt.timezone.utc


def iso(time):
    return time.astimezone(UTC).isoformat().replace("+00:00", "Z")


def window(state, now):
    # Ignore systemd wake-up jitter so each completed window stays on the hour.
    now = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    last = dt.datetime.fromisoformat(state["until"].replace("Z", "+00:00"))
    if last > now:
        raise ValueError("Invalid checkpoint")
    if now - last < INTERVAL and not state.get("backlog"):
        return None
    end = min(now, last + dt.timedelta(days=7))
    return iso(last - dt.timedelta(days=1)), iso(end), end < now


def atomic(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as tmp:
        json.dump(data, tmp)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, path)


def execute(args, **kwargs):
    return subprocess.run(args, text=True, capture_output=True, check=True, **kwargs).stdout


def run(config, work, preview):
    live = json.loads(execute(["docker", "inspect", "smarthr-app"], timeout=20))[0]
    if live["State"]["Health"]["Status"] != "healthy":
        raise RuntimeError("Application unavailable")
    mounts = {item["Destination"]: item["Source"] for item in live["Mounts"]}
    allow = {
        "SECRET_KEY",
        "MS_TENANT_ID",
        "MS_CLIENT_ID",
        "MS_CLIENT_SECRET",
        "MS_REDIRECT_URI",
        "DB_HOST",
        "DB_USER",
        "DB_PASSWORD",
        "DB_NAME",
        "DB_PORT",
    }
    env = dict(item.split("=", 1) for item in live["Config"]["Env"] if item.split("=", 1)[0] in allow)
    (network,) = live["NetworkSettings"]["Networks"]
    recovery = json.loads(
        execute(["docker", "image", "inspect", config.pop("worker_image")], timeout=20)
    )[0]
    if recovery["Config"]["User"] != "appuser" or live["Config"]["User"] != "appuser":
        raise RuntimeError("Service identity changed")
    for sub in ("downloads", "results"):
        (work / sub).mkdir(mode=0o700)
        os.chown(work / sub, 999, 999)
    os.chown(work, 999, 999)

    def phase(name):
        print("Starting", name, flush=True)
        offline = name == "offline"
        label = "smarthr-intake-" + uuid.uuid4().hex
        cmd = [
            "docker",
            "run",
            "--rm",
            "--no-healthcheck",
            "-i",
            "--name",
            label,
            "--network",
            "none" if offline else network,
            "--user",
            "999:999",
            "--cpus",
            "1",
            "--cpu-shares",
            "128",
            "--memory",
            "2g" if offline else "768m",
            "--pids-limit",
            "128",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,size=384m",
            "-e",
            "SMARTHR_LOCAL_MODE=0",
            "-e",
            "PYTHONDONTWRITEBYTECODE=1",
            "-e",
            "HF_HUB_OFFLINE=1",
            "-e",
            "TRANSFORMERS_OFFLINE=1",
            "-e",
            "PYTHONPATH=/app",
            "-e",
            "SMARTHR_EMBED_MODEL=sentence-transformers/all-MiniLM-L6-v2",
        ]

        def mount(source, target, write=False):
            cmd.extend(
                ["--mount", f"type=bind,src={source},dst={target}" + ("" if write else ",readonly")]
            )

        if offline:
            mount(work / "downloads", "/app/storage")
            mount(work / "snapshot.json", "/snapshot.json")
            mount(work / "results", "/output", True)
            mount(mounts["/app/.st_cache"], "/app/.st_cache")
            for module in ("resume_filters.py", "recovery_quality.py"):
                mount(ROOT / module, "/app/services/" + module)
            mount(ROOT / "offline.py", "/worker.py")
            cmd.extend([recovery["Id"], "python", "/worker.py"])
        else:
            mount(work, "/work", name == "scan")
            mount(mounts["/app/storage"], "/app/storage", name == "publish")
            mount(mounts["/app/config.json"], "/app/config.json")
            mount(ROOT / "intake.py", "/intake.py")
            for key in env:
                cmd.extend(["--env", key])
            cmd.extend([live["Image"], "python", "/intake.py", name])
        try:
            return execute(
                cmd,
                input=json.dumps(config) if not offline else "",
                timeout=3600 if offline else 1800,
                env=os.environ if offline else {**os.environ, **env},
            )
        except subprocess.CalledProcessError as error:
            # Traceback lines only: never log provider responses, addresses, SQL or CV content.
            import re

            print(
                "Failure locations:",
                re.findall(r'File "/(intake|worker).py", line (\d+)', error.stderr),
                flush=True,
            )
            raise RuntimeError("Intake phase failed") from None
        finally:
            subprocess.run(["docker", "rm", "-f", label], capture_output=True, timeout=30)

    phase("scan")
    if json.loads((work / "snapshot.json").read_text()):
        phase("offline")
    report = phase("preview" if preview else "publish")
    (result,) = [json.loads(line[7:]) for line in report.splitlines() if line.startswith("REPORT ")]
    return result


def tick(root, now, *, preview=False, runner=run):
    config = json.loads((root / "config.json").read_text())
    identity = {k: config[k] for k in ("company", "user", "mailbox", "bucket")}
    state = json.loads((root / "checkpoint.json").read_text())
    if state["identity"] != identity:
        raise ValueError("Scope changed; provision a separate checkpoint")
    bounds = window(state, now)
    if not bounds:
        return
    start, end, backlog = bounds
    with tempfile.TemporaryDirectory(dir=root, prefix="job-") as folder:
        result = runner(dict(config, start=start, end=end), Path(folder), preview)
    review = result.pop("review")
    if (
        result["verified"] + result["duplicates"] + len(review) != result["attachments"]
        or result["duplicates"] < 0
    ):
        raise ValueError("Incomplete accounting")
    summary = dict(result, held=len(review), start=start, until=end, backlog=backlog, preview=preview)
    if not preview:
        atomic(root / ("receipt-" + end.replace(":", "") + ".json"), dict(summary, review=review))
        atomic(root / "checkpoint.json", dict(identity=identity, until=end, backlog=backlog))
    print(json.dumps(summary), flush=True)
    return summary


if __name__ == "__main__":
    import fcntl

    os.umask(0o077)
    if sys.argv[1:] not in ([], ["--preview"]):
        raise SystemExit("Only --preview or no arguments supported")
    with (STATE / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        tick(STATE, dt.datetime.now(UTC), preview="--preview" in sys.argv)
