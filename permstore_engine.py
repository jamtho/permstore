# SPDX-License-Identifier: MPL-2.0
"""Operator-owned registration, single-writer publication and receipt exchange."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import uuid

from permstore_storage import (Cloud, Disk, Conflict, check, consume, encoded, fingerprint,
                               expected, portable, safe, save, write_json, LIMIT)

SITES = ("home", "server")
MARKER = "_permstore/store.json"
DECL = "PermStore.json"
CURRENT_FORMAT = 2


def store_format(marker):
    version = marker["format"]
    check(type(version) is int and version in (1, 2), "unknown store format")
    return version


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def uid():
    return uuid.uuid4().hex


def project_id(name):
    portable(name)
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*(/[a-z0-9][a-z0-9._-]*)*", name):
        raise ValueError("use lowercase portable project names, e.g. studies/harbour")
    return name


def registration(pid):
    return "_permstore/registry/" + project_id(pid) + "/owner.json"


def history(pid):
    return "_permstore/history/" + project_id(pid) + "/_revisions/"


def data_key(db, pid, path):
    pid, path = project_id(pid), portable(path)
    if db.layout == 1:
        return f"projects/{pid}/_files/{path}"
    check(db.layout == 2, "unknown store format")
    return f"content/{pid}/{path}"


def check_roots(ids):
    """No project may own a file underneath another project's root."""
    for name in sorted(ids):
        for i, c in enumerate(name):
            if c == "/" and name[:i] in ids:
                raise Conflict(f"overlapping project roots: {name[:i]} and {name}")


def locations(cfg):
    for key in ("home", "mirror"):
        if cfg.get(key):
            yield Path(cfg[key]).resolve()


def separate(*paths):
    for i, p in enumerate(paths):
        for other in paths[i+1:]:
            check(not (p.is_relative_to(other) or other.is_relative_to(p)),
                  f"paths must be separate: {p}, {other}")


@contextmanager
def mutex(config):
    """Advisory OS lock, released on process exit. Use one config per worker."""
    with config.with_suffix(config.suffix + ".lock").open("a+b") as fd:
        if not fd.tell():
            fd.write(b"0")
            fd.flush()
        fd.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fd.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            raise Conflict("another command holds this configuration") from e
        yield


def backend(cfg, site, *, new=False, writing=False):
    if site == "home" or cfg.get("mirror"):
        path = cfg.get("home" if site == "home" else "mirror")
        check(path, f"{site} is not attached")
        db = Disk(path)
    else:
        check(cfg.get("remote"), f"{site} is not attached")
        db = Cloud(cfg["remote"], cfg.get("profile"))
        if writing:
            db.versioned()
    if not new:
        marker = db.read(MARKER)
        check(marker == {"site": site, "store": cfg["store"]}, f"{site} store identity mismatch")
        db.layout = store_format(marker["store"])
    return db


def initialize(a, path):
    check(not path.exists(), "configuration exists")
    spec = {"bucket": a.bucket, "prefix": a.prefix, "region": a.region} if a.bucket else None
    if spec:
        portable(a.prefix)
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", a.bucket):
            raise ValueError("invalid bucket name")
    cfg = dict(home=str(a.home.resolve()) if a.home else None,
               mirror=str(a.mirror.resolve()) if a.mirror else None,
               remote=spec, profile=a.profile, instance=uid(), bindings={})
    separate(path, *locations(cfg))
    sites = [s for s, present in zip(SITES, (a.home, a.mirror or spec)) if present]
    if a.verb == "init":
        check(sites == list(SITES), "init requires --home and either --bucket or --mirror")
        roots = {}
        for site in sites:
            db = roots[site] = backend(cfg, site, new=True, writing=True)
            if isinstance(db, Disk):
                check(not db.root.exists() or not any(db.root.iterdir()), "use an empty directory")
            else:
                versions = db.client.list_object_versions(Bucket=db.bucket, Prefix=db.prefix, MaxKeys=1)
                check(not versions.get("Versions") and not versions.get("DeleteMarkers"),
                      "use a fresh bucket prefix with no prior versions")
        cfg["store"] = {"format": CURRENT_FORMAT, "id": uid(), "sites": list(SITES), "remote": spec}
        # Preserve the identity for diagnosis even if the second marker write fails.
        write_json(path, cfg)
        for site, db in roots.items():
            db.record(MARKER, {"site": site, "store": cfg["store"]})
    else:
        check(sites, "attach requires at least one existing site")
        for site in sites:
            marker = backend(cfg, site, new=True).read(MARKER)
            check(marker["site"] == site, "incorrect site")
            store_format(marker["store"])
            check(marker["store"] == cfg.setdefault("store", marker["store"]), "different stores")
        check(not spec or spec == cfg["store"]["remote"], "bucket identity mismatch")
        check(not a.mirror or cfg["store"]["remote"] is None, "wrong backend type")
        write_json(path, cfg)
    return {"store_id": cfg["store"]["id"], "instance": cfg["instance"], "sites": sites,
            "format": cfg["store"]["format"]}


def owner(db, cfg, pid):
    r = db.read(registration(pid))
    check(r["store"] == cfg["store"]["id"] and r["project"] == pid and
          r["origin"] in SITES and r["generation"] == 1, "invalid registration")
    return r


def registered(db):
    prefix, suffix = "_permstore/registry/", "/owner.json"
    ids = {project_id(k[len(prefix):-len(suffix)]) for k in db.keys(prefix) if k.endswith(suffix)}
    if db.layout == 2:
        check_roots(ids)
    return ids


def register(a, path, cfg, root, pid):
    actor = a.writer or cfg["instance"]
    if actor == cfg["instance"]:
        current = cfg["bindings"].get(pid)
        check(not current or current == str(root), "project already bound to a different directory")
    check(re.fullmatch("[0-9a-f]{32}", actor), "invalid writer instance")
    record = dict(store=cfg["store"]["id"], project=pid, writer=actor,
                  generation=1, origin=a.origin)
    pair = [backend(cfg, site, writing=True) for site in SITES]
    key = registration(pid)
    for db in pair:
        if db.layout == 2:
            check_roots(registered(db) | {pid})
        if db.has(key):
            check(owner(db, cfg, pid) == record, "project already has a different registration")
        else:
            check(not db.keys(history(pid)), "registration missing for existing history")
            if db.layout == 2:
                check(not db.keys(f"content/{pid}/"), "unregistered content at project root")
    for db in pair:
        db.record(key, record)
    if actor == cfg["instance"]:
        bind(path, cfg, root, pid)
    return {"registration": record, "bound": actor == cfg["instance"]}


def bind(path, cfg, root, pid):
    current = cfg["bindings"].get(pid)
    check(not current or current == str(root), "project already bound to a different directory")
    cfg["bindings"][pid] = str(root)
    write_json(path, cfg, replace=True)


def validate_paths(entries):
    components, names = {}, set()
    for name in entries:
        pieces = portable(name).split("/")
        for n in range(1, len(pieces)+1):
            component = "/".join(pieces[:n])
            folded = component.casefold()
            check(components.setdefault(folded, component) == component, "path case collision")
            if n < len(pieces):
                names.add(folded)
    check(not names.intersection(k.casefold() for k in entries), "file/directory collision")


def chain(db, pid):
    root = history(pid)
    result = []
    for key in db.keys(root):
        match = re.fullmatch(r"(\d{12})-([0-9a-f]{64})\.json", key[len(root):])
        check(match and int(match[1]) == len(result)+1, f"{pid}: revision gap or fork")
        result.append((key, match[2]))
    return result


def receipt(db, who, site, history_list, n=None):
    if not history_list:
        return None
    n = n or len(history_list)
    key, sha = history_list[n-1]
    value = db.read(key)
    m = value["manifest"]
    check(fingerprint(m) == sha and value["site"] == site and m["registration"] == who
          and m["revision"] == n and m["parent"] == (history_list[n-2][1] if n > 1 else None),
          "invalid receipt, parent or manifest")
    validate_paths(m["files"])
    check(DECL in m["files"] and "README.md" in m["files"] and
          hashlib.sha256(m["declaration"].encode()).hexdigest() == m["files"][DECL]["sha256"],
          "missing or inconsistent declaration")
    for name, entry in m["files"].items():
        check(re.fullmatch("[a-f0-9]{64}", entry["sha256"]) and type(entry["bytes"]) is int
              and entry["bytes"] >= 0 and isinstance(entry["add_only"], bool), "invalid file record")
        if isinstance(db, Cloud):
            check(value["versions"].get(name) not in ("null", None, ""), "missing version ID")
    return value


def extends(old, files):
    for path, entry in old.items():
        check(path in files, f"implicit removal: {path}")
        if entry["add_only"]:
            check(entry == files[path], f"add-only conflict: {path}")


def verify_set(db, info):
    for name, entry in info["manifest"]["files"].items():
        key = data_key(db, info["manifest"]["registration"]["project"], name)
        db.audit_file(key, entry, info["versions"].get(name))


def install(db, site, m, previous, reader):
    """Install a generation. The receipt is published last, after read-back."""
    pid = m["registration"]["project"]
    old = previous["manifest"]["files"] if previous else {}
    extends(old, m["files"])
    versions = {}
    for name, entry in m["files"].items():
        key = data_key(db, pid, name)
        if name in old and expected(old[name]) == expected(entry):
            # Reuse only the checked version. Disk bytes have no version ID.
            if isinstance(db, Cloud):
                versions[name] = previous["versions"][name]
                head = db.head(key)
                check(head and head.get("VersionId") == versions[name], f"unexpected version: {name}")
            else:
                db.audit_file(key, entry, None)
            continue
        version = db.store(key, entry, lambda: reader(name), old.get(name))
        if version:
            versions[name] = version
    info = {"manifest": m, "site": site, "versions": versions, "installed": now()}
    prior_chain = chain(db, pid)
    check(len(prior_chain) == m["revision"]-1 and
          (prior_chain[-1][1] if prior_chain else None) == m["parent"], "history moved")
    key = f"{history(pid)}{m['revision']:012}-{fingerprint(m)}.json"
    db.record(key, info)
    return info


def publish(a, cfg, root, pid, selection, raw, rules):
    site = a.origin
    db = backend(cfg, site, writing=True)
    if db.layout == 2:
        check(pid in registered(db), "missing registration")
    who = owner(db, cfg, pid)
    check(who["origin"] == site and who["writer"] == cfg["instance"], "wrong publisher or origin")
    check(cfg["bindings"].get(pid) == str(root), "working directory is not registered here")
    history_list = chain(db, pid)
    prior = receipt(db, who, site, history_list)
    old = prior["manifest"]["files"] if prior else {}
    files = dict(old)
    for item in selection["files"]:
        name = item["path"]
        file = safe(root, name)
        with file.open("rb") as f:
            sha, size = consume(f)
        check(size == item["bytes"], f"size changed during planning: {name}")
        if name == DECL:
            check(sha == hashlib.sha256(raw).hexdigest(), "declaration changed during planning")
        fixed = old.get(name, {}).get("add_only", False) or any(
            PurePosixPath(name).full_match(rule, case_sensitive=True) for rule in rules)
        files[name] = {"bytes": size, "sha256": sha, "add_only": fixed}
    validate_paths(files)
    extends(old, files)
    changed = [k for k, v in files.items() if v != old.get(k)]
    if changed:
        m = {"registration": who, "revision": len(history_list)+1,
             "parent": history_list[-1][1] if history_list else None, "files": files,
             "declaration": raw.decode("utf-8"), "created": now()}
        check(len(encoded(m)) < LIMIT, "manifest exceeds size limit")
        install(db, site, m, prior, lambda name: safe(root, name).open("rb"))
    return {"project": pid, "published_at": site, "revision": len(history_list)+bool(changed),
            "changed": changed, "replication": "check store status", "retained": len(files)}


def report_error(exc):
    if type(exc).__module__.startswith(("botocore", "boto3")):
        code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
        return (type(exc).__name__ + " " + str(code)).strip()
    return f"{type(exc).__name__}: {exc}"


def validate_history(db, who, site, seq):
    old = {}
    for n in range(1, len(seq)+1):
        entry = receipt(db, who, site, seq, n)["manifest"]
        extends(old, entry["files"])
        old = entry["files"]


def sync_one(pid, peers, owners, chains, tips):
    origin = next(iter(owners.values()))["origin"]
    other = next(s for s in SITES if s != origin)
    source, dest = peers[origin], peers[other]
    check(len(chains[origin]) >= len(chains[other]), "publisher history behind replica")
    check(chains[origin][:len(chains[other])] == chains[other], "divergent histories")
    previous = tips[other]
    for n in range(len(chains[other])+1, len(chains[origin])+1):
        info = receipt(source, owners[origin], origin, chains[origin], n)
        m = info["manifest"]

        def reader(name):
            return source.recoverable(data_key(source, pid, name), m["files"][name], info["versions"].get(name))

        previous = install(dest, other, m, previous, reader)
    return other, previous


def inspect_store(a, cfg):
    action = a.verb
    wanted = getattr(a, "site", "both")
    peers, listings, errors, results = {}, {}, [], []
    for site in SITES:
        if wanted not in (site, "both"):
            continue
        try:
            db = backend(cfg, site)
            listings[site] = registered(db)
            peers[site] = db
        except Exception as exc:
            errors.append({"site": site, "problem": report_error(exc)})
    projects = set().union(*listings.values())
    if a.project:
        projects = {project_id(a.project)}
    for pid in sorted(projects):
        row = {"project": pid, "sites": {}, "common_revision": None}
        results.append(row)
        try:
            owners, seqs, tips = {}, {}, {}
            for site, db in peers.items():
                check(pid in listings[site], f"{site}: missing registration")
                who = owners[site] = owner(db, cfg, pid)
                seq = seqs[site] = chain(db, pid)
                info = tips[site] = receipt(db, who, site, seq)
                summary = row["sites"][site] = {"revision": len(seq),
                                                 "installed": info and info["installed"]}
                if action in ("audit", "repair"):
                    validate_history(db, who, site, seq)
                    if info:
                        verify_set(db, info)
                        summary["verified_now"] = True
            if len(peers) == 2:
                check(owners["home"] == owners["server"], "inconsistent ownership")
                origin = owners["home"]["origin"]
                other = "home" if origin == "server" else "server"
                shorter = len(seqs[other])
                check(seqs[origin][:shorter] == seqs[other], "divergent or regressed history")
                row["common_revision"] = shorter
                row["origin"] = origin
                lag = len(seqs[origin]) - shorter
                if lag:
                    if action == "sync":
                        if isinstance(peers[other], Cloud):
                            peers[other].versioned()
                        target, installed = sync_one(pid, peers, owners, seqs, tips)
                        row["sites"][target] = {"revision": len(seqs[origin]),
                                                "installed": installed["installed"]}
                        row["common_revision"] = len(seqs[origin])
                        row["copied_revisions"] = lag
                    else:
                        row["waiting_for"] = other
                        row["pending_revisions"] = lag
                        prior = tips[other]["manifest"]["files"] if tips[other] else {}
                        pending = 0
                        for n in range(shorter + 1, len(seqs[origin]) + 1):
                            m = receipt(peers[origin], owners[origin], origin, seqs[origin], n)["manifest"]
                            row.setdefault("oldest_pending_utc", m["created"])
                            pending += sum(f["bytes"] for k, f in m["files"].items()
                                           if k not in prior or expected(f) != expected(prior[k]))
                            prior = m["files"]
                        row["pending_payload_bytes"] = pending
                        if action == "repair":
                            row["recommendation"] = "Ordinary backlog. Run store sync."
        except Exception as exc:
            row["problem"] = report_error(exc)
            if action == "repair":
                row["recommendation"] = "Stop. Audit each site independently. Restore into a new directory."
            errors.append({"project": pid, "problem": row["problem"]})
    return {"operation": action, "as_of": now(), "store_id": cfg["store"]["id"],
            "instance": cfg["instance"], "projects": results, "issues": errors,
            "pending": any("waiting_for" in row for row in results)}


def restore(a, cfg):
    pid = project_id(a.target)
    db = backend(cfg, a.source)
    who = owner(db, cfg, pid)
    seq = chain(db, pid)
    check(seq, "nothing published")
    validate_history(db, who, a.source, seq)
    info = receipt(db, who, a.source, seq)
    out = a.to.resolve()
    separate(out, a.store.resolve(), *locations(cfg), *(Path(p) for p in cfg["bindings"].values()))
    check(not a.to.is_symlink() and not a.to.is_junction() and not out.exists(),
          "restore requires a new path")
    out.parent.mkdir(parents=True, exist_ok=True)
    import tempfile
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".permstore-restore-") as tmp:
        tree = Path(tmp) / "files"
        files = info["manifest"]["files"]
        for name, entry in files.items():
            with db.recoverable(data_key(db, pid, name), entry, info["versions"].get(name)) as stream:
                save(safe(tree, name), stream, entry)
            Disk(tree).audit_file(name, entry, None)
        check(not out.exists(), "restore destination appeared during transfer")
        tree.rename(out)
    return {"project": pid, "restored_from": a.source, "revision": len(seq),
            "files_verified": len(files), "destination": str(out)}


def run(a, plan):
    config = a.store if a.scope == "project" else a.config
    check(not config.is_symlink() and not config.is_junction(), "linked config refused")
    path = config.resolve()
    if a.verb in ("init", "attach"):
        return initialize(a, path)
    if not path.is_file():
        raise ValueError(f"no worker configuration at {path}")
    with mutex(path):
        cfg = json.loads(path.read_bytes())
        store_format(cfg["store"])
        if a.scope == "store":
            return inspect_store(a, cfg)
        if a.verb == "restore":
            return restore(a, cfg)
        root = a.path.resolve()
        separate(root, path, *locations(cfg))
        raw = safe(root, DECL).read_bytes()
        selection = plan(a)
        check(raw == safe(root, DECL).read_bytes(), "declaration changed while planning")
        pid = project_id(selection["project"])
        if selection["holds"]:
            return {"project": pid, "holds": selection["holds"]}
        if a.verb == "register":
            return register(a, path, cfg, root, pid)
        if a.verb == "bind":
            who = owner(backend(cfg, a.origin), cfg, pid)
            check(who["writer"] == cfg["instance"] and who["origin"] == a.origin, "wrong writer")
            bind(path, cfg, root, pid)
            return {"project": pid, "bound": str(root)}
        return publish(a, cfg, root, pid, selection, raw, json.loads(raw).get("add_only", []))
