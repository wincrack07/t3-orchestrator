#!/usr/bin/env python3
"""Model profiles for t3-orchestrator: which tier each model is, and how we know.

Model ids are often codenames that say nothing about strength. This script reads
the descriptions the providers already keep on this machine and saves a tier for
each model, so the orchestrator only has to look up the ones nobody describes:

    ~/.local/state/t3-orchestrator/model-profiles.json

Commands:

    profiles.py refresh                  read local sources and update the profiles
    profiles.py list [--driver codex] [--all]   tier and source of each current model
    profiles.py show MODEL               one profile
    profiles.py set MODEL --tier top|mid|fast --source URL [--driver D] [--strengths TEXT]
                                         record what you confirmed in the provider's docs

Tiers: `top` (most capable), `mid` (strong everyday coder), `fast` (quick and cheap).
`list` marks a model `unclassified` when no local source says, and `stale` when
its profile is older than 30 days: check those in the provider's documentation,
then save the answer with `set`.

What `refresh` reads, and nothing else in those folders:
  - T3's model manifest: names, aliases, status and the provider's default.
  - Each Codex home's models_cache.json: the `models` list only
    (slug, name, description, reasoning levels, context window).
  - T3's settings.json: only the `homePath` of Codex instances, to find those homes.

Standard library only.
"""
import argparse
import datetime as dt
import json
import os
import pathlib
import re
import sys
import tempfile

TIERS = ("top", "mid", "fast")
STALE_AFTER = dt.timedelta(days=30)

# Checked in order: the first rule that matches decides.
DESCRIPTION_RULES = (
    ("top", r"most capable|most intelligent|most powerful|flagship|frontier|complex (coding|reasoning|tasks)"),
    ("fast", r"affordable|fastest|simpler tasks|easier tasks|lightweight|low[- ]latency|cheap"),
    ("mid", r"everyday|go-to|balanced|efficient|general[- ]purpose"),
)
NAME_RULES = (
    ("top", r"(^|[-_. ])(opus|fable|mythos|pro|ultra)($|[-_. \d])"),
    ("mid", r"(^|[-_. ])sonnet($|[-_. \d])"),
    ("fast", r"(^|[-_. ])(haiku|flash|mini|lite|nano)($|[-_. \d])"),
)
OLD = r"legacy|previous generation|deprecated"


def state_dir(override=None):
    path = override or os.environ.get("T3_ORCHESTRATOR_STATE") or "~/.local/state/t3-orchestrator"
    return pathlib.Path(path).expanduser()


def now_utc():
    return dt.datetime.now(dt.timezone.utc)


def read_json(path):
    try:
        return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def classify(description, name):
    """Return (tier, how) from a provider description first, then from the name."""
    text = (description or "").lower()
    for tier, pattern in DESCRIPTION_RULES:
        if re.search(pattern, text):
            return tier, "description"
    label = (name or "").lower()
    for tier, pattern in NAME_RULES:
        if re.search(pattern, label):
            return tier, "name"
    return None, None


def from_codex_home(home):
    """Profiles from one Codex home. Reads only the `models` list of models_cache.json."""
    data = read_json(pathlib.Path(home).expanduser() / "models_cache.json")
    found = {}
    for model in (data or {}).get("models") or []:
        slug = model.get("slug")
        if not slug or model.get("visibility") == "hide":
            continue
        description = model.get("description") or ""
        tier, how = classify(description, slug)
        found[slug] = {
            "driver": "codex",
            "name": model.get("display_name") or slug,
            "tier": tier,
            "current": not re.search(OLD, description.lower()),
            "description": description,
            "efforts": [level.get("effort") for level in model.get("supported_reasoning_levels") or [] if level.get("effort")],
            "contextWindow": model.get("context_window"),
            "source": f"codex models_cache ({how})" if how else "codex models_cache (no tier in the description)",
        }
    return found


def from_manifest(path):
    """Profiles from T3's model manifest: names, aliases, status and the provider default."""
    data = read_json(path) or {}
    manifest = data.get("manifest") or data
    found = {}
    for driver, provider in (manifest.get("providers") or {}).items():
        default = (provider.get("defaults") or {}).get("chat")
        for model in provider.get("models") or []:
            slug = model.get("slug")
            if not slug:
                continue
            label = " ".join([slug, model.get("name") or ""] + list(model.get("aliases") or []))
            tier, how = classify("", label)
            found[slug] = {
                "driver": driver,
                "name": model.get("name") or slug,
                "tier": tier,
                "current": model.get("status", "current") == "current",
                "providerDefault": slug == default,
                "source": "t3 manifest (name)" if how else "t3 manifest (the name does not say)",
            }
    return found


def codex_homes(settings_path, extra):
    homes = [pathlib.Path(home).expanduser() for home in extra]
    if os.environ.get("CODEX_HOME"):
        homes.append(pathlib.Path(os.environ["CODEX_HOME"]).expanduser())
    homes.append(pathlib.Path("~/.codex").expanduser())
    settings = read_json(settings_path) or {}
    for instance in (settings.get("providerInstances") or {}).values():
        if isinstance(instance, dict) and instance.get("driver") == "codex":
            home = (instance.get("config") or {}).get("homePath")  # the only key read from config
            if home:
                homes.append(pathlib.Path(home).expanduser())
    unique = []
    for home in homes:
        if home not in unique and (home / "models_cache.json").exists():
            unique.append(home)
    return unique


def load(folder):
    data = read_json(folder / "model-profiles.json") or {}
    data.setdefault("models", {})
    return data


def save(folder, data):
    folder.mkdir(parents=True, exist_ok=True)
    data["updatedAt"] = now_utc().isoformat(timespec="seconds")
    fd, temp = tempfile.mkstemp(dir=str(folder), prefix="model-profiles.", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        json.dump(data, out, indent=2, ensure_ascii=False)
        out.write("\n")
    os.replace(temp, folder / "model-profiles.json")


def is_manual(profile):
    return str(profile.get("source", "")).startswith("manual")


def flags(profile, now):
    marks = []
    if not profile.get("tier"):
        marks.append("unclassified")
    verified = profile.get("verifiedAt")
    if verified and now - dt.datetime.fromisoformat(verified) > STALE_AFTER:
        marks.append("stale")
    if profile.get("current") is False:
        marks.append("old")
    if profile.get("providerDefault"):
        marks.append("provider default")
    return marks


def refresh(args, folder):
    data = load(folder)
    models = data["models"]
    found = from_manifest(args.manifest)
    homes = codex_homes(args.settings, args.codex_home)
    for home in homes:
        for slug, profile in from_codex_home(home).items():
            # A provider's own description says more than a name in the manifest.
            found[slug] = dict(found.get(slug, {}), **profile)
    stamp = now_utc().isoformat(timespec="seconds")
    kept = 0
    for slug, profile in found.items():
        if slug in models and is_manual(models[slug]) and not args.force:
            kept += 1
            continue
        models[slug] = dict(profile, verifiedAt=stamp)
    save(folder, data)
    unclassified = sorted(
        slug for slug, profile in models.items() if not profile.get("tier") and profile.get("current") is not False
    )
    summary = {
        "file": str(folder / "model-profiles.json"),
        "models": len(models),
        "refreshed": len(found) - kept,
        "manualKept": kept,
        "codexHomesRead": len(homes),
        "unclassified": unclassified,
    }
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(f"{summary['models']} models in {summary['file']} ({summary['refreshed']} refreshed, {kept} manual kept).")
        if unclassified:
            print("No local source gives a tier for these current models: " + ", ".join(unclassified))
            print("Check each in its provider's documentation, then: profiles.py set MODEL --tier ... --source URL")
    return 0


def show_list(args, folder):
    models = load(folder)["models"]
    now = now_utc()
    rows = []
    for slug in sorted(models, key=lambda item: (models[item].get("driver", ""), item)):
        profile = models[slug]
        if args.driver and profile.get("driver") != args.driver:
            continue
        if profile.get("current") is False and not args.all:
            continue
        rows.append(dict(profile, model=slug, flags=flags(profile, now)))
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return 0
    if not rows:
        print("No profiles yet. Run: profiles.py refresh")
        return 0
    for row in rows:
        marks = f" [{', '.join(row['flags'])}]" if row["flags"] else ""
        note = row.get("strengths") or row.get("description") or ""
        print(f"{row.get('driver', '?'):<12} {row['model']:<28} {row.get('tier') or '?':<5}{marks}  {note}".rstrip())
    return 0


def show_one(args, folder):
    profile = load(folder)["models"].get(args.model)
    if not profile:
        print(f"No profile for {args.model}. Run `profiles.py refresh`, or check the docs and use `set`.", file=sys.stderr)
        return 1
    print(json.dumps(dict(profile, model=args.model, flags=flags(profile, now_utc())), indent=2, ensure_ascii=False))
    return 0


def set_profile(args, folder):
    data = load(folder)
    profile = data["models"].get(args.model, {})
    profile.update({
        "tier": args.tier,
        "source": "manual: " + args.source,
        "verifiedAt": now_utc().isoformat(timespec="seconds"),
    })
    if args.driver:
        profile["driver"] = args.driver
    if args.strengths:
        profile["strengths"] = args.strengths
    data["models"][args.model] = profile
    save(folder, data)
    print(json.dumps(dict(profile, model=args.model), indent=2, ensure_ascii=False))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--state-dir", help="Folder for model-profiles.json (default: ~/.local/state/t3-orchestrator)")
    parser.add_argument("--json", action="store_true", help="Print JSON")
    commands = parser.add_subparsers(dest="command", required=True)

    refresh_cmd = commands.add_parser("refresh", help="Read local sources and update the profiles")
    refresh_cmd.add_argument("--manifest", default="~/.t3/userdata/model-manifest.json")
    refresh_cmd.add_argument("--settings", default="~/.t3/userdata/settings.json")
    refresh_cmd.add_argument("--codex-home", action="append", default=[], help="Extra Codex home to read (repeatable)")
    refresh_cmd.add_argument("--force", action="store_true", help="Also overwrite profiles saved with `set`")

    list_cmd = commands.add_parser("list", help="Tier and source of each current model")
    list_cmd.add_argument("--driver")
    list_cmd.add_argument("--all", action="store_true", help="Include old models")

    show_cmd = commands.add_parser("show", help="One profile")
    show_cmd.add_argument("model")

    set_cmd = commands.add_parser("set", help="Record what you confirmed in the provider's docs")
    set_cmd.add_argument("model")
    set_cmd.add_argument("--tier", choices=TIERS, required=True)
    set_cmd.add_argument("--source", required=True, help="URL of the page that says so")
    set_cmd.add_argument("--driver")
    set_cmd.add_argument("--strengths", help="One line on what it is good at")

    args = parser.parse_args(argv)
    folder = state_dir(args.state_dir)
    if args.command == "refresh":
        args.manifest = pathlib.Path(args.manifest).expanduser()
        args.settings = pathlib.Path(args.settings).expanduser()
        return refresh(args, folder)
    if args.command == "list":
        return show_list(args, folder)
    if args.command == "show":
        return show_one(args, folder)
    return set_profile(args, folder)


if __name__ == "__main__":
    sys.exit(main())
