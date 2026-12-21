"""Daily macOS LaunchAgent. Never modify the user's checkout."""
import contextlib
import datetime as dt
import fcntl
import hashlib
import re
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.request

LABEL = "com.garychen.taiwan-credit-card-promotions"
HOME = Path.home()
APP = HOME / "Library/Application Support" / LABEL
LOG = HOME / "Library/Logs" / LABEL
PLIST = HOME / "Library/LaunchAgents" / (LABEL + ".plist")
REPO = "garychen-soc/taiwan-credit-card-promotions"
SITE = "https://garychen-soc.github.io/taiwan-credit-card-promotions/"
FILES = ("docs/data/release.json", "docs/data/promotions.json", "docs/calendars/registration.ics")
DELAYS = (60, 300, 900)


def run(*args, timeout=600, capture=False, allowed=(0,)):
    result = subprocess.run(args, timeout=timeout, stdout=subprocess.PIPE if capture else None)
    if result.returncode not in allowed:
        raise RuntimeError(f"{args[0]} {args[1]} exited {result.returncode}")
    if capture:
        return result.stdout.decode().strip()


def agent():
    return dict(Label=LABEL, ProgramArguments=[sys.executable, str(APP / "daily.py")],
                StartCalendarInterval=dict(Hour=8, Minute=0), RunAtLoad=True,
                EnvironmentVariables=dict(PATH=os.environ["PATH"], GIT_TERMINAL_PROMPT="0",
                                          GIT_SSH_COMMAND="ssh -o BatchMode=yes"),
                StandardOutPath=str(LOG / "agent.log"), StandardErrorPath=str(LOG / "agent.log"))


def install():
    if sys.platform != "darwin" or sys.version_info < (3, 11):
        raise SystemExit("Requires macOS with Python 3.11+")
    remote = run("git", "remote", "get-url", "origin", capture=True)
    if remote.removesuffix(".git") not in ("https://github.com/" + REPO, "git@github.com:" + REPO):
        raise SystemExit("Expected the official GitHub HTTPS or SSH origin without embedded credentials")
    run("node", "--test", "--help", capture=True)
    run("git", "push", "--dry-run", "origin", "HEAD:main")
    for folder in (APP, LOG, PLIST.parent):
        folder.mkdir(parents=True, exist_ok=True)
    domain = f"gui/{os.getuid()}"
    if subprocess.run(["launchctl", "print", domain + "/" + LABEL], stdout=subprocess.DEVNULL,
                      stderr=subprocess.DEVNULL).returncode == 0:
        run("launchctl", "bootout", domain + "/" + LABEL)
    shutil.copyfile(__file__, APP / "daily.py")
    (APP / "origin").write_text(remote)
    PLIST.write_bytes(plistlib.dumps(agent()))
    run("plutil", "-lint", PLIST)
    run("launchctl", "bootstrap", domain, PLIST)
    run("launchctl", "print", domain + "/" + LABEL, capture=True)
    print("Installed. Logs:", LOG)


def validate(previous):
    report = json.loads(Path("reports/latest.json").read_bytes())
    guard = report["publish_guard"]
    print(guard)
    if (guard["status"] != "passed" or guard["blocked"] or guard["reason_codes"]
            or guard["dns_failures"] or guard["source_failed"] > 2):
        raise ValueError("Unsafe candidate")
    stamp = report["generated_at"]
    if (dt.datetime.fromisoformat(stamp) <= dt.datetime.fromisoformat(previous)
            or any(json.loads(Path(p).read_bytes())["generated_at"] != stamp for p in FILES[:2])):
        raise ValueError("Stale or mismatched snapshot")
    run(sys.executable, "-m", "unittest", "discover", "-s", "tests")
    run(sys.executable, "scripts/validate_public_artifacts.py")
    for js in sorted(Path("docs/assets").glob("*.js")):
        run("node", "--check", js)
    run("node", "--test", *sorted(Path("tests").glob("test_*.js")))
    run("git", "add", "-A", "--", "docs/data", FILES[2], "data/activity_cache.json")
    run("git", "diff", "--cached", "--check")
    return stamp


def prepare_documents():
    """Only reuse detail fingerprints backed by an available source body."""
    ledger = Path("data/activity_cache.json")
    cache = json.loads(ledger.read_bytes())
    root = Path("data/source_documents")
    root.mkdir(exist_ok=True)
    saved = APP / "documents"
    count = 0
    for key, entry in cache["activities"].items():
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", key):
            raise ValueError("Invalid activity id")
        detail = Path("docs/data/activities") / (key + ".json")
        row = json.loads(detail.read_bytes()) if detail.is_file() else {}
        digest = (row.get("source_document") or {}).get("content_hash", "")
        if re.fullmatch(r"[0-9a-f]{64}", digest):
            target = root / (digest + ".json")
            source = saved / target.name
            if not target.exists() and source.is_file():
                body = json.loads(source.read_bytes())["body"]
                if hashlib.sha256(body.encode()).hexdigest() == digest:
                    shutil.copyfile(source, target)
            if target.is_file():
                continue
        if entry.get("fingerprint"):
            count += 1
            entry["fingerprint"] = ""
    ledger.write_text(json.dumps(cache))
    print("Missing source documents, invalidated fingerprints:", count, flush=True)


def save_documents():
    """Keep raw bodies private and expire unused ones after a cache cycle."""
    saved = APP / "documents"
    saved.mkdir(exist_ok=True)
    for path in Path("data/source_documents").glob("*.json"):
        target = saved / path.name
        tmp = target.with_suffix(".tmp")
        shutil.copyfile(path, tmp)
        tmp.replace(target)
    for path in saved.glob("*.json"):
        if time.time() - path.stat().st_mtime > 35 * 86400:
            path.unlink()


def publish():
    with tempfile.TemporaryDirectory(dir=APP) as folder, contextlib.chdir(folder):
        run("git", "clone", "--depth=1", "--branch=main", (APP / "origin").read_text(), ".")
        run("git", "config", "--local", "user.name", "garychen-soc")
        run("git", "config", "--local", "user.email", "64972768+garychen-soc@users.noreply.github.com")
        previous = json.loads(Path(FILES[1]).read_bytes())["generated_at"]
        prepare_documents()
        run(sys.executable, "scripts/update_data.py", timeout=7200, allowed=(0, 2))
        stamp = validate(previous)
        save_documents()
        run("git", "commit", "-m", "Refresh credit card promotions " + stamp)
        sha = run("git", "rev-parse", "HEAD", capture=True)
        expected = {path: Path(path).read_bytes() for path in FILES}
        run("git", "push", "origin", "HEAD:main")
        return sha, expected


def get(url):
    with urllib.request.urlopen(url, timeout=30) as response:
        return response.read()


def verify(sha, expected):
    url = f"https://api.github.com/repos/{REPO}/actions/workflows/pages.yml/runs?head_sha={sha}"
    for _ in range(20):
        try:
            runs = json.loads(get(url))["workflow_runs"]
            if any(r["conclusion"] == "success" and r["head_sha"] == sha for r in runs):
                if all(get(SITE + path[5:] + "?v=" + sha) == data for path, data in expected.items()):
                    print("Pages, index and ICS verified", sha)
                    return
        except (OSError, ValueError) as error:
            print(error)
        time.sleep(30)
    raise RuntimeError("Deployment unconfirmed for " + sha)


def daily():
    pushed = None
    for attempt in range(1 + len(DELAYS)):
        try:
            print(dt.datetime.now(), "attempt", attempt + 1)
            if pushed is None:
                pushed = publish()
            verify(*pushed)
            return
        except Exception:
            traceback.print_exc()
            if attempt == len(DELAYS):
                raise
            time.sleep(DELAYS[attempt])


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1:] == ["install"]:
        install()
    else:
        os.environ["PYTHONPATH"] = "src"
        with (APP / "lock").open("a") as lock, (LOG / f"{dt.date.today()}.log").open("a", buffering=1) as log:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                os.dup2(log.fileno(), 1)
                os.dup2(log.fileno(), 2)
                daily()
