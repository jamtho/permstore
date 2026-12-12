# SPDX-License-Identifier: MPL-2.0
"""Offline acceptance tests. No user credentials, buckets or real drives."""
from base64 import b64encode
from contextlib import redirect_stdout
import hashlib
from io import BytesIO, StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import permstore
from permstore_storage import Cloud, Disk, PART, Conflict, encoded


class Workflow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.work, self.disk, self.peer, self.cfg = [self.base / p for p in
                                                    ("work", "home", "mirror", "agent.json")]
        self.work.mkdir()
        self.doc = self.work / "README.md"
        self.doc.write_text("first")
        self.policy = self.work / "PermStore.json"
        self.declare()
        self.args = [self.work, "--store", self.cfg, "--origin", "home"]
        self.cli("store", "init", self.cfg, "--home", self.disk, "--mirror", self.peer)
        self.cli("project", "register", *self.args)
        self.files = Path("content/lab/demo")
        self.history = Path("_permstore/history/lab/demo/_revisions")

    def declare(self, fixed=None, include=None):
        self.policy.write_bytes(encoded({"project": "lab/demo", "include": include or
                                         ["README.md", "keep/**"], "add_only": fixed or []}))

    def cli(self, *args, code=0):
        output = StringIO()
        with redirect_stdout(output):
            actual = permstore.main([*map(str, args), "--json"])
        result = json.loads(output.getvalue())
        self.assertEqual(actual, code, (args, result))
        self.assertEqual(result["review"], actual == 1)
        return result

    def publish(self, **kwargs):
        return self.cli("project", "publish", *self.args, **kwargs)

    def sync(self, **kwargs):
        return self.cli("store", "sync", self.cfg, **kwargs)

    def restore(self, site, name, config=None, **kwargs):
        return self.cli("project", "restore", "lab/demo", "--from", site, "--store",
                        config or self.cfg, "--to", self.base / name, **kwargs)

    def test_publication_backlog_and_noop(self):
        self.assertEqual(self.publish()["revision"], 1)
        self.assertEqual(self.publish()["changed"], [])
        row = self.cli("store", "status", self.cfg, code=1)["projects"][0]
        self.assertEqual(row["common_revision"], 0)
        self.assertEqual(row["waiting_for"], "server")
        self.assertEqual(row["pending_payload_bytes"], self.policy.stat().st_size + self.doc.stat().st_size)
        self.assertIn("oldest_pending_utc", row)
        self.assertEqual(self.sync()["projects"][0]["copied_revisions"], 1)
        self.assertNotIn("copied_revisions", self.sync()["projects"][0])
        self.cli("store", "audit", self.cfg)

    def test_content_directly_below_id_and_restored_without_wrappers(self):
        self.assertEqual(json.loads(self.cfg.read_bytes())["store"]["format"], 2)
        self.publish()
        self.sync()
        for site in (self.disk, self.peer):
            self.assertEqual((site / "content/lab/demo/README.md").read_bytes(), b"first")
            self.assertFalse((site / "projects").exists())
            self.assertFalse((site / "content/lab/demo/_files").exists())
        self.restore("server", "output")
        self.assertEqual((self.base / "output/README.md").read_bytes(), b"first")

    def test_refuse_ancestor_and_descendant_allow_sibling(self):
        self.publish()
        for name in ("lab", "lab/demo/other", "lab/demo/sub/nested"):
            self.policy.write_bytes(encoded({"project": name, "include": ["README.md"]}))
            result = self.cli("project", "register", *self.args, code=1)
            self.assertIn("overlapping project roots", result["error"])
            for db in (self.disk, self.peer):
                self.assertFalse((db / "_permstore/registry" / name / "owner.json").exists())
        self.policy.write_bytes(encoded({"project": "lab/demo-2", "include": ["README.md"]}))
        self.cli("project", "register", *self.args)
        self.publish()
        self.sync()
        self.cli("store", "audit", self.cfg)

    def test_existing_unregistered_content_is_not_adopted(self):
        orphan = self.peer / "content/lab/lost/README.md"
        orphan.parent.mkdir(parents=True)
        orphan.write_text("preserve")
        self.policy.write_bytes(encoded({"project": "lab/lost", "include": ["README.md"]}))
        self.cli("project", "register", *self.args, code=1)
        self.assertFalse((self.disk / "_permstore/registry/lab/lost/owner.json").exists())
        self.assertEqual(orphan.read_text(), "preserve")

    def test_detect_overlapping_registry_on_publish_and_sync(self):
        self.publish()
        reg = self.disk / "_permstore/registry/lab/demo"
        nested = reg / "sub/owner.json"
        nested.parent.mkdir()
        nested.write_bytes((reg / "owner.json").read_bytes())
        self.doc.write_text("new value")
        self.assertIn("overlapping", self.publish(code=1)["error"])
        self.assertIn("overlapping", self.sync(code=1)["issues"][0]["problem"])
        self.assertFalse((self.peer / self.files).exists())
        self.assertEqual((self.disk / self.files / "README.md").read_bytes(), b"first")

    def test_v1_keeps_legacy_layout_through_update_and_fresh_attach(self):
        for path in [self.cfg, self.peer / "_permstore/store.json", self.disk / "_permstore/store.json"]:
            value = json.loads(path.read_bytes())
            value["store"]["format"] = 1
            path.write_bytes(encoded(value))
        self.publish()
        self.doc.write_text("old layout")
        self.publish()
        self.sync()
        self.cli("store", "audit", self.cfg)
        for db in (self.disk, self.peer):
            self.assertFalse((db / "content").exists())
            self.assertEqual((db / "projects/lab/demo/_files/README.md").read_text(), "old layout")
        cfg = self.base / "recovery.json"
        self.assertEqual(self.cli("store", "attach", cfg, "--mirror", self.peer)["format"], 1)
        self.restore("server", "recovered", cfg)
        self.assertEqual((self.base / "recovered/README.md").read_text(), "old layout")

    def test_unknown_format_refused_on_open_and_attach(self):
        for path in (self.cfg, self.disk / "_permstore/store.json"):
            item = json.loads(path.read_bytes())
            item["store"]["format"] = 3
            path.write_bytes(encoded(item))
        self.publish(code=1)
        new = self.base / "fresh.json"
        self.cli("store", "attach", new, "--home", self.disk, code=1)
        self.assertFalse(new.exists())

    def test_recover_either_site_without_worker(self):
        self.publish()
        self.sync()
        self.cfg.unlink()
        for site, option, root in [("home", "--home", self.disk), ("server", "--mirror", self.peer)]:
            cfg = self.base / (site + ".json")
            self.cli("store", "attach", cfg, option, root)
            self.restore(site, "copy-" + site, cfg)
            self.assertEqual((self.base / ("copy-" + site) / "README.md").read_text(), "first")
            self.cli("project", "bind", self.work, "--store", cfg, "--origin", site, code=1)

    def test_single_site_does_not_imply_protection(self):
        self.publish()
        cfg = self.base / "reader.json"
        self.cli("store", "attach", cfg, "--home", self.disk)
        result = self.cli("store", "status", cfg, code=1)
        self.assertIn("server is not attached", result["issues"][0]["problem"])
        self.assertIsNone(result["projects"][0]["common_revision"])
        audit = self.cli("store", "audit", cfg, "--site", "home")
        self.assertTrue(audit["projects"][0]["sites"]["home"]["verified_now"])
        self.assertIsNone(audit["projects"][0]["common_revision"])

    def test_sticky_add_only_and_partial_selection(self):
        self.declare(["keep/**"])
        original = self.work / "keep/file"
        original.parent.mkdir()
        original.write_text("original")
        self.publish()
        self.declare()
        self.publish()
        original.write_text("tampered")
        self.assertIn("add-only", self.publish(code=1)["error"])
        original.unlink()
        self.declare(include=["README.md"])
        self.publish()
        self.sync()
        self.restore("server", "restored")
        self.assertEqual((self.base / "restored/keep/file").read_text(), "original")

    def test_offline_edits_replay(self):
        self.publish()
        self.sync()
        self.peer.rename(self.base / "removed")
        self.doc.write_text("second")
        self.publish()
        self.doc.write_text("third")
        self.publish()
        self.sync(code=1)
        self.assertFalse(self.peer.exists())
        (self.base / "removed").rename(self.peer)
        self.assertEqual(self.sync()["projects"][0]["common_revision"], 3)
        self.assertEqual((self.peer / self.files / "README.md").read_text(), "third")
        self.cli("store", "audit", self.cfg)

    def test_corruption_blocks_overwrite_and_repair_is_read_only(self):
        self.publish()
        self.sync()
        peer = self.peer / self.files / "README.md"
        peer.write_text("wrong")
        self.cli("store", "audit", self.cfg, code=1)
        self.doc.write_text("second")
        self.publish()
        self.sync(code=1)
        self.cli("store", "repair", self.cfg, "--plan", code=1)
        self.assertEqual(peer.read_text(), "wrong")
        self.restore("home", "intact")
        self.assertEqual((self.base / "intact/README.md").read_text(), "second")

    def test_other_worker_and_wrong_folder_refused(self):
        self.publish()
        clone = self.base / "copy"
        self.restore("home", "copy")
        self.cli("project", "publish", clone, *self.args[1:], code=1)
        self.cli("project", "publish", *self.args[:-1], "server", code=1)

    def test_interrupted_install_last_receipt_still_recovers(self):
        self.publish()
        self.sync()
        self.doc.write_text("second")
        self.publish()
        with patch.object(Disk, "write_record", side_effect=OSError("simulated power loss")):
            self.sync(code=1)
        self.restore("server", "old")
        self.assertEqual((self.base / "old/README.md").read_text(), "first")
        self.sync()
        self.restore("server", "new")
        self.assertEqual((self.base / "new/README.md").read_text(), "second")

    def test_history_corruption(self):
        self.publish()
        path, = (self.disk / self.history).glob("*.json")
        r = json.loads(path.read_bytes())
        r["manifest"]["revision"] = 4
        path.write_bytes(encoded(r))
        self.sync(code=1)
        self.restore("home", "out", code=1)
        self.assertFalse((self.base / "out").exists())

    def test_refuse_unrelated_volume(self):
        marker = self.disk / "_permstore/store.json"
        marker.write_text("{}")
        self.publish(code=1)
        self.assertFalse((self.disk / self.files).exists())

    def test_refuse_existing_restore_target(self):
        self.publish()
        self.restore("home", "work", code=1)
        self.assertEqual(self.doc.read_text(), "first")

    def test_hold_limit_does_not_publish(self):
        result = self.cli("project", "publish", *self.args, "--max-files", 1, code=1)
        self.assertTrue(result["holds"])
        self.assertFalse((self.disk / self.history).exists())

    def test_registration_from_home_for_server_worker(self):
        worker = self.base / "server.json"
        actor = self.cli("store", "attach", worker, "--mirror", self.peer)["instance"]
        self.policy.write_bytes(encoded({"project": "lab/query", "include": ["README.md"]}))
        self.cli("project", "register", self.work, "--store", self.cfg, "--origin", "server",
                 "--writer", actor)
        flags = (self.work, "--store", worker, "--origin", "server")
        self.cli("project", "bind", *flags)
        self.cli("project", "publish", *flags)
        self.sync()
        self.assertEqual((self.disk / "content/lab/query/README.md").read_text(), "first")

    def test_declaration_path_policy(self):
        self.policy.write_bytes(encoded({"project": "lab/demo", "include": ["README.md"],
                                         "add_only": "README.md"}))
        self.publish(code=2)
        self.assertFalse((self.disk / self.files).exists())

    def test_wrong_marker_on_fresh_worker(self):
        c = self.base / "new-config.json"
        self.cli("store", "attach", c, "--home", self.peer, code=1)
        self.assertFalse(c.exists())

    def test_init_does_not_adopt_populated_directory(self):
        self.cli("store", "init", self.base / "other.json", "--home", self.work,
                 "--mirror", self.base / "empty", code=1)
        self.assertEqual(self.doc.read_text(), "first")

    def test_fork_is_never_auto_merged(self):
        self.publish()
        self.sync()
        m, = (self.peer / self.history).glob("*.json")
        m.rename(m.with_name("000000000001-" + "a"*64 + ".json"))
        self.sync(code=1)
        self.cli("store", "audit", self.cfg, code=1)

    def test_digest_does_not_hide_case_collision(self):
        self.declare(include=["README.md", "**"])
        (self.work / "Other").write_text("a")
        self.publish()
        (self.work / "Other").rename(self.work / "x")
        (self.work / "other").write_text("a")
        self.publish(code=1)


class FakeS3:
    def __init__(self):
        self.parts = []
        self.aborted = False
        self.reads = []

    def head_object(self, **kw):
        return None

    def create_multipart_upload(self, **kw):
        return {"UploadId": "only-our-upload"}

    def put_object(self, Body, ContentMD5, **kw):
        if ContentMD5 != b64encode(hashlib.md5(Body, usedforsecurity=False).digest()).decode():
            raise ValueError("BadDigest")
        self.parts.append(Body)
        return {"VersionId": "pin", "ETag": "opaque"}

    upload_part = put_object

    def complete_multipart_upload(self, **kw):
        return {"VersionId": "pin"}

    def abort_multipart_upload(self, UploadId, **kw):
        self.aborted = UploadId == "only-our-upload"

    def get_object(self, VersionId, **kw):
        self.reads.append(VersionId)
        return {"VersionId": VersionId, "Body": BytesIO(b"".join(self.parts))}


class Checksum(unittest.TestCase):
    def setUp(self):
        self.store = object.__new__(Cloud)
        self.store.bucket = "example"
        self.store.prefix = "demo/"
        self.fake = self.store.client = FakeS3()

    def test_single_and_multipart(self):
        for size in (0, 2048, PART + 3):
            with self.subTest(size=size):
                self.fake.parts.clear()
                body = b"x" * size
                entry = {"bytes": size, "sha256": hashlib.sha256(body).hexdigest()}
                with patch.object(self.store, "head", return_value=None):
                    version = self.store.store("item", entry, lambda: BytesIO(body))
                self.assertEqual(version, "pin")
                self.assertEqual(self.fake.reads[-1], "pin")
                self.assertEqual(len(self.fake.parts), 2 if size > PART else 1)
                with self.store.recoverable("item", entry, version) as f:
                    self.assertEqual(f.read(), body)

    def test_changed_source_aborts_own_upload(self):
        entry = {"bytes": PART + 1, "sha256": "0" * 64}
        with self.assertRaises(Conflict):
            self.store.multipart({}, BytesIO(b"x" * (PART + 1)), entry)
        self.assertTrue(self.fake.aborted)

    def test_wrong_version(self):
        with patch.object(self.fake, "get_object", return_value={"VersionId": "other", "Body": BytesIO()}):
            with self.assertRaises(Conflict):
                with self.store.open("key", "pin"):
                    self.fail("unverified version")


if __name__ == "__main__":
    unittest.main()
