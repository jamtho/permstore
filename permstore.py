# SPDX-License-Identifier: MPL-2.0
"""Publish, replicate, verify and restore selected project files."""

import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path, PurePosixPath
import re
import sys


DECLARATION = "PermStore.json"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def unique_fields(pairs):
    result = {}
    for name, value in pairs:
        require(name not in result, f"duplicate JSON field: {name}")
        result[name] = value
    return result


def read_object(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_fields)
    require(isinstance(data, dict), "expected a JSON object")
    return data


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def relative(value, *, pattern=False):
    require(nonempty(value) and not any(c in value for c in "\\:\0\n\r"),
            f"expected a relative slash-separated path: {value!r}")
    require(all(part not in ("", ".", "..") for part in value.split("/")),
            f"unsafe or empty path component: {value!r}")
    if not pattern:
        require(not any(c in value for c in "*?[]"), f"unexpected wildcard: {value!r}")
    return value


def regular(path):
    require(not path.is_symlink() and not path.is_junction() and path.is_file(),
            f"expected an ordinary file: {path}")


def walk(root, directory):
    for path in sorted(directory.iterdir(), key=lambda p: p.name):
        if path.name.casefold() in {".git", "stage", "__pycache__"}:
            continue
        require(not path.is_symlink() and not path.is_junction(),
                f"refusing link or junction: {path}")
        if path.is_dir():
            yield from walk(root, path)
        else:
            regular(path)
            yield path, relative(path.relative_to(root).as_posix())


def plan(args):
    root = args.path
    require(root.is_dir() and not root.is_symlink() and not root.is_junction(),
            f"expected a project directory: {root}")
    # Require the same spelling even on case-insensitive filesystems.
    candidates = [p.name for p in root.iterdir()
                  if p.name.casefold() == DECLARATION.casefold()]
    require(candidates == [DECLARATION], f"expected exactly one {DECLARATION} with this spelling")
    declaration = root / DECLARATION
    regular(declaration)
    policy = read_object(declaration)
    require(not set(policy) - {"project", "include", "inputs", "add_only"}, "unknown declaration field")
    project = relative(policy.get("project"))
    rules = policy.get("include")
    require(isinstance(rules, list) and rules, "expected a non-empty include list")
    rules = [relative(rule, pattern=True) for rule in rules]
    from permstore_engine import project_id, validate_paths
    project_id(project)
    fixed = policy.get("add_only", [])
    require(isinstance(fixed, list), "add_only must be a list of patterns")
    fixed = [relative(rule, pattern=True) for rule in fixed]
    items, holds, folded = [], [], set()
    for path, name in walk(root, root):
        matches = [rule for rule in rules
                   if PurePosixPath(name).full_match(rule, case_sensitive=True)]
        if name == DECLARATION:
            matches = ["project declaration"]
        if not matches:
            continue
        require(name.casefold() not in folded, f"case collision: {name}")
        folded.add(name.casefold())
        size = path.stat().st_size
        items.append({"path": name, "bytes": size, "matched": matches,
                      "add_only": any(PurePosixPath(name).full_match(p, case_sensitive=True) for p in fixed)})
        if args.max_file_bytes is not None and size > args.max_file_bytes:
            holds.append(f"{name} exceeds {args.max_file_bytes} bytes")
    items.sort(key=lambda item: item["path"])
    require(any(i["path"] == DECLARATION for i in items), f"missing {DECLARATION}")
    if not any(i["path"] == "README.md" for i in items):
        holds.append("README.md is missing or excluded")
    validate_paths([i["path"] for i in items])
    size = sum(i["bytes"] for i in items)
    if args.max_files is not None and len(items) > args.max_files:
        holds.append(f"{len(items)} files exceed limit of {args.max_files}")
    if args.max_bytes is not None and size > args.max_bytes:
        holds.append(f"{size} bytes exceed batch limit of {args.max_bytes}")
    return {"project": project, "files": items, "count": len(items), "bytes": size,
            "holds": holds}


def digest(value):
    require(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value),
            "expected a lowercase SHA-256 digest")
    return value


def store_status(report):
    sites = report.get("sites")
    require(isinstance(sites, list) and len(sites) >= 2 and all(nonempty(s) for s in sites)
            and len(set(sites)) == len(sites), "expected at least two distinct sites")
    objects = report.get("objects")
    require(isinstance(objects, list) and objects, "empty or invalid object inventory")
    counts, issues, seen = Counter(), [], set()
    for item in objects:
        require(isinstance(item, dict), "expected an object record")
        key = relative(item.get("path"))
        require(key not in seen, f"duplicate path: {key}")
        seen.add(key)
        expected = digest(item.get("sha256"))
        observed = item.get("observed")
        require(isinstance(observed, dict) and set(observed) <= set(sites),
                f"invalid observations: {key}")
        problems = {}
        for site in sites:
            if site not in observed:
                problems[site] = "unknown"
            elif observed[site] is None:
                problems[site] = "missing"
            elif digest(observed[site]) != expected:
                problems[site] = "different"
        if problems:
            issues.append({"path": key, "sites": problems})
            counts.update(problems.values())
    return {"objects": len(objects), "matching": len(objects) - len(issues),
            "exceptions_by_copy": dict(counts), "issues": issues}


def summarise(result):
    if "project" in result:
        yield f"{result['project']}    {result['count']} selected    {result['bytes']:,} bytes"
        for item in result["files"]:
            yield f"  {item['bytes']:>11,}  {item['path']}    ({', '.join(item['matched'])})"
        for message in result["holds"]:
            yield f"  REVIEW  {message}"
        yield "Local selection only. No files published."
        return
    yield f"Saved report    {result['as_of']}"
    yield f"{result['matching']}/{result['objects']} listed objects match at every site"
    for issue in result["issues"]:
        for site, condition in issue["sites"].items():
            yield f"  {condition.upper()}  {site}  {issue['path']}"


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def parser():
    root = Parser(prog="permstore", description=__doc__, allow_abbrev=False)
    root.add_argument("--version", action="version", version="%(prog)s 0.1.0a1")
    scopes = root.add_subparsers(dest="scope", required=True)
    projects = scopes.add_parser("project", help="select, publish or restore a project").add_subparsers(
        dest="verb", required=True)
    stores = scopes.add_parser("store", help="manage sites and replicas").add_subparsers(
        dest="verb", required=True)

    def command(sub, name, description):
        p = sub.add_parser(name, help=description, description=description, allow_abbrev=False)
        p.add_argument("--json", action="store_true", help="machine-readable result")
        return p

    for verb, title in [("plan", "Preview local selection without contacting storage."),
                        ("register", "Register a single writer on both sites."),
                        ("bind", "Bind an authorised writer to its directory."),
                        ("publish", "Publish a completed selection to its first site.")]:
        p = command(projects, verb, title)
        p.add_argument("path", type=Path, help=f"exact root containing {DECLARATION}")
        if verb != "plan":
            p.add_argument("--store", type=Path, required=True, help="worker configuration file")
            p.add_argument("--origin", choices=("home", "server"), required=True)
        if verb == "register":
            p.add_argument("--writer", help="instance ID from the intended publishing worker")
        for flag, label in [("--max-files", "file count"), ("--max-bytes", "batch bytes"),
                            ("--max-file-bytes", "bytes per file")]:
            p.add_argument(flag, type=int, metavar="N", help="hold above this " + label)
    p = command(projects, "restore", "Restore the latest installed revision into a new directory.")
    p.add_argument("target", help="logical project ID")
    p.add_argument("--store", type=Path, required=True)
    p.add_argument("--from", dest="source", choices=("home", "server"), required=True)
    p.add_argument("--to", type=Path, required=True)
    for verb, title in [("init", "Create an empty store and a new worker configuration."),
                        ("attach", "Connect a fresh worker to one or both existing sites.")]:
        p = command(stores, verb, title)
        p.add_argument("config", type=Path, help="new worker configuration file")
        p.add_argument("--home", type=Path, help="dedicated local directory")
        dest = p.add_mutually_exclusive_group()
        dest.add_argument("--mirror", type=Path, help="second directory for offline exercises only")
        dest.add_argument("--bucket", help="existing versioned S3 test bucket")
        p.add_argument("--prefix", default="permstore", help="dedicated S3 prefix")
        p.add_argument("--region", choices=("nbg1", "fsn1", "hel1"), default="nbg1")
        p.add_argument("--profile", help="named profile for the AWS SDK")
    for verb, title in [("status", "Compare installation receipts, or inspect a saved report."),
                        ("sync", "Copy pending revisions in the registered direction."),
                        ("audit", "Re-read installed content and check the history."),
                        ("repair", "Review findings and show a non-writing repair plan.")]:
        p = command(stores, verb, title)
        p.add_argument("config", type=Path, nargs="?" if verb == "status" else None)
        p.add_argument("--project", help="limit work to a project ID")
        if verb in ("status", "audit"):
            p.add_argument("--site", choices=("home", "server", "both"), default="both")
        if verb == "repair":
            p.add_argument("--plan", action="store_true", required=True)
        if verb == "status":
            p.add_argument("--report", type=Path, help="offline observations JSON instead of a live config")
    return root


def main(argv=None):
    import permstore_engine as engine
    argv = sys.argv[1:] if argv is None else argv
    try:
        args = parser().parse_args(argv)
        for field in ("max_files", "max_bytes", "max_file_bytes"):
            limit = getattr(args, field, None)
            require(limit is None or limit >= 0, "limits must be nonnegative")
        legacy = args.verb == "plan" or getattr(args, "report", None)
        if args.verb == "plan":
            result = plan(args)
        elif getattr(args, "report", None):
            require(not args.config and not args.project and args.site == "both",
                    "--report takes no live store options")
            report = read_object(args.report)
            when = report.get("as_of")
            require(nonempty(when) and datetime.fromisoformat(when).tzinfo is not None,
                    "report needs an ISO timestamp with time zone")
            result = store_status(report)
            result["as_of"] = when
        else:
            if args.verb == "status":
                require(args.config, "supply a config path or --report")
            result = engine.run(args, plan)
        review = any(result.get(key) for key in ("issues", "holds", "pending"))
        envelope = {"schema": 1, "scope": args.scope, "verb": args.verb, "review": review, **result}
        if legacy and not args.json:
            print("\n".join(summarise(result)))
        else:
            print(json.dumps(envelope, sort_keys=True, indent=None if args.json else 2))
        return 1 if review else 0
    except Exception as exc:
        review = isinstance(exc, engine.Conflict)
        message = engine.report_error(exc)
        if "--json" in argv:
            print(json.dumps({"schema": 1, "review": review, "error": message}))
        else:
            print(f"permstore: {message}", file=sys.stderr)
        return 1 if review else 2


if __name__ == "__main__":
    raise SystemExit(main())
