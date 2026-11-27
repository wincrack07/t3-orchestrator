#!/usr/bin/env python3
"""Provider ledger for t3-orchestrator: which accounts are out of usage, and until when.

The ledger is one JSON file shared by every run on this machine, because quota
belongs to the account and not to the project:

    ~/.local/state/t3-orchestrator/providers.json

Commands (an instance is a T3 `providerInstanceId`, such as `codex-personal`):

    ledger.py status [INSTANCE ...]      what each instance can take right now
    ledger.py limit INSTANCE [--resets-at ISO] [--window 5h|weekly|daily] [--source TEXT]
    ledger.py probe INSTANCE             a limited instance whose wait is over gets one test task
    ledger.py ok INSTANCE                the task finished with no quota notice
    ledger.py broken INSTANCE [--source TEXT]   auth, network or binary failure, not quota
    ledger.py forget INSTANCE            drop the entry

`status` prints one of: available, limited, ready_to_probe, probing, broken.
Give work only to `available`, and one small task to `ready_to_probe` after
running `probe`. Add --json to any command for machine-readable output.

Standard library only. Never put tokens or credentials in --source.
"""
import argparse
import contextlib
import datetime as dt
import json
import math
import os
import pathlib
import sys
import tempfile

try:
    import fcntl
except ImportError:  # Windows: no advisory lock, the atomic rename still applies
    fcntl = None

HOUR = dt.timedelta(hours=1)
WINDOWS = ("5h", "weekly", "daily", "unknown")
SOURCE_LIMIT = 200


def state_dir(override=None):
    path = override or os.environ.get("T3_ORCHESTRATOR_STATE") or "~/.local/state/t3-orchestrator"
    return pathlib.Path(path).expanduser()


def parse_time(text):
    """ISO-8601 with an offset or a trailing Z. A time with no offset is taken as local."""
    value = dt.datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.astimezone()
    return value


def stamp(value):
    return value.astimezone().isoformat(timespec="seconds")


def backoff(failures, window):
    """How long to wait before probing when the provider gave no reset time.

    1 h, 2 h, 4 h, then 24 h. A weekly window starts at 24 h and doubles, up to 7 days.
    """
    step = max(failures, 1) - 1
    if window == "weekly":
        return min(24 * HOUR * (2 ** step), 7 * 24 * HOUR)
    return [1 * HOUR, 2 * HOUR, 4 * HOUR][step] if step < 3 else 24 * HOUR


@contextlib.contextmanager
def locked(folder):
    folder.mkdir(parents=True, exist_ok=True)
    handle = open(folder / "providers.json.lock", "w")
    try:
        if fcntl:
            fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        if fcntl:
            fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


def load(folder):
    path = folder / "providers.json"
    if not path.exists():
        return {"updatedAt": None, "instances": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        sys.exit(f"{path} is not valid JSON. Fix or delete it; it holds no work, only usage state.")
    data.setdefault("instances", {})
    return data


def save(folder, data, now):
    data["updatedAt"] = stamp(now)
    fd, temp = tempfile.mkstemp(dir=str(folder), prefix="providers.", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        json.dump(data, out, indent=2, ensure_ascii=False)
        out.write("\n")
    os.replace(temp, folder / "providers.json")


def effective(entry, now):
    """The state that matters for routing, worked out from the stored one and the clock."""
    status = entry.get("status", "available")
    if status != "limited":
        return status
    due = entry.get("probeAfter") or entry.get("resetsAt")
    if due and parse_time(due) <= now:
        return "ready_to_probe"
    return "limited"


def describe(name, entry, now):
    state = effective(entry, now)
    row = {"instance": name, "state": state}
    for key in ("window", "limitedAt", "resetsAt", "probeAfter", "failures", "source"):
        if entry.get(key) not in (None, "", 0, "unknown"):
            row[key] = entry[key]
    if state == "limited":
        due = parse_time(entry.get("probeAfter") or entry["resetsAt"])
        minutes = max(1, math.ceil((due - now).total_seconds() / 60))
        row["waitMinutes"] = minutes
    return row


def line(row):
    text = f"{row['instance']}: {row['state']}"
    if row["state"] == "limited":
        hours, minutes = divmod(row["waitMinutes"], 60)
        wait = f"{hours} h {minutes} min" if hours else f"{minutes} min"
        text += f" until {row.get('probeAfter') or row.get('resetsAt')} ({wait} left)"
    elif row["state"] == "ready_to_probe":
        text += " (its wait is over: run `probe`, then give it one small task)"
    elif row["state"] == "probing":
        text += " (one small task only; then `ok` or `limit`)"
    if row.get("window"):
        text += f" · window {row['window']}"
    if row.get("failures"):
        text += f" · failures {row['failures']}"
    if row.get("source"):
        text += f" · {row['source']}"
    return text


def emit(rows, as_json):
    if as_json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
    else:
        for row in rows if isinstance(rows, list) else [rows]:
            print(line(row))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--state-dir", help="Folder for providers.json (default: ~/.local/state/t3-orchestrator)")
    parser.add_argument("--now", help=argparse.SUPPRESS)
    parser.add_argument("--json", action="store_true", help="Print JSON")
    commands = parser.add_subparsers(dest="command", required=True)

    status = commands.add_parser("status", help="What each instance can take right now")
    status.add_argument("instances", nargs="*", help="Instances to show; unknown ones are available")

    limit = commands.add_parser("limit", help="This instance ran out of usage")
    limit.add_argument("instance")
    limit.add_argument("--resets-at", help="Reset time the provider reported, ISO-8601")
    limit.add_argument("--window", choices=WINDOWS, default="unknown")
    limit.add_argument("--source", default="", help="Where you saw it: thread id and a short quote")

    probe = commands.add_parser("probe", help="Start testing a limited instance whose wait is over")
    probe.add_argument("instance")
    probe.add_argument("--force", action="store_true", help="Probe even if the wait is not over")

    ok = commands.add_parser("ok", help="The instance works again")
    ok.add_argument("instance")

    broken = commands.add_parser("broken", help="Auth, network or binary failure, not quota")
    broken.add_argument("instance")
    broken.add_argument("--source", default="")

    forget = commands.add_parser("forget", help="Drop the entry")
    forget.add_argument("instance")

    args = parser.parse_args(argv)
    now = parse_time(args.now) if args.now else dt.datetime.now().astimezone()
    folder = state_dir(args.state_dir)

    if args.command == "status":
        entries = load(folder)["instances"]
        names = args.instances or sorted(entries)
        rows = [describe(name, entries.get(name, {}), now) for name in names]
        if not rows and not args.json:
            print("No instance is recorded: all of them are available.")
        else:
            emit(rows, args.json)
        return 0

    with locked(folder):
        data = load(folder)
        entries = data["instances"]
        name = args.instance
        entry = entries.get(name, {})

        if args.command == "limit":
            failures = int(entry.get("failures", 0)) + 1
            resets_at = parse_time(args.resets_at) if args.resets_at else None
            window = args.window if args.window != "unknown" else entry.get("window", "unknown")
            if resets_at and resets_at > now:
                probe_after = resets_at
            else:
                probe_after = now + backoff(failures, window)
            entry = {
                "status": "limited",
                "window": window,
                "limitedAt": stamp(now),
                "resetsAt": stamp(resets_at) if resets_at and resets_at > now else None,
                "probeAfter": stamp(probe_after),
                "failures": failures,
                "source": args.source[:SOURCE_LIMIT],
            }
        elif args.command == "probe":
            state = effective(entry, now)
            if state not in ("ready_to_probe", "probing") and not args.force:
                emit(describe(name, entry, now), args.json)
                print(f"Not probing {name}: it is {state}. Use --force only if the user says it is back.", file=sys.stderr)
                return 1
            entry = dict(entry, status="probing")
        elif args.command == "ok":
            entry = {"status": "available", "failures": 0}
        elif args.command == "broken":
            entry = dict(entry, status="broken", source=args.source[:SOURCE_LIMIT])
        elif args.command == "forget":
            entries.pop(name, None)
            save(folder, data, now)
            if not args.json:
                print(f"{name}: forgotten")
            return 0

        entries[name] = entry
        save(folder, data, now)
        emit(describe(name, entry, now), args.json)
    return 0


if __name__ == "__main__":
    sys.exit(main())
