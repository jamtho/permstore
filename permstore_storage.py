# SPDX-License-Identifier: MPL-2.0
"""Streaming local and versioned S3 storage for PermStore."""
from base64 import b64encode
from contextlib import contextmanager, closing
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile

CHUNK = 1024 * 1024
PART = 8 * CHUNK
LIMIT = 32 * CHUNK


class Conflict(Exception):
    """Action needs operator review."""


def check(ok, reason):
    if not ok:
        raise Conflict(reason)


def encoded(value):
    return (json.dumps(value, ensure_ascii=True, sort_keys=True, indent=2) + "\n").encode()


def fingerprint(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def portable(name):
    if not isinstance(name, str) or not name:
        raise ValueError("expected a non-empty relative path")
    for part in name.split("/"):
        if (not part or part.endswith((".", " ")) or len(part.encode("utf8")) > 255
                or re.search(r'[\x00-\x1f\\:*?"<>|]', part)
                or re.fullmatch(r"CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³]|CONIN\$|CONOUT\$",
                                part.split(".")[0].rstrip(), re.I)):
            raise ValueError(f"non-portable path: {name!r}")
    return name


def safe(root, key):
    path = root
    for part in portable(key).split("/"):
        path = path / part
        check(not path.is_symlink() and not path.is_junction(), f"link refused: {key}")
    return path


def consume(stream, output=None):
    h = hashlib.sha256()
    size = 0
    while block := stream.read(CHUNK):
        if output:
            output.write(block)
        h.update(block)
        size += len(block)
    return h.hexdigest(), size


def expected(entry):
    return entry["sha256"], entry["bytes"]


def verify(stream, entry, key, output=None):
    check(consume(stream, output) == expected(entry), f"content mismatch: {key}")


def save(path, stream, entry=None, replace=False):
    """Publish only a completed, flushed file. New-path writes never clobber."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".permstore-", delete=False) as tmp:
        scratch = Path(tmp.name)
        try:
            if entry:
                verify(stream, entry, str(path), tmp)
            else:
                consume(stream, tmp)
            tmp.flush()
            os.fsync(tmp.fileno())
        except BaseException:
            tmp.close()
            scratch.unlink(missing_ok=True)
            raise
    try:
        if replace:
            os.replace(scratch, path)
        elif os.name == "nt":
            # On Windows rename fails when the destination already exists.
            os.rename(scratch, path)
        else:
            os.link(scratch, path)
    finally:
        scratch.unlink(missing_ok=True)
    if os.name == "posix":
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def write_json(path, obj, replace=False):
    save(path, io.BytesIO(encoded(obj)), replace=replace)


class Backend:
    def read(self, key):
        with self.open(key) as stream:
            raw = stream.read(LIMIT + 1)
            check(len(raw) <= LIMIT, "record larger than 32 MiB")
            return json.loads(raw)

    def record(self, key, obj):
        raw = encoded(obj)
        check(len(raw) <= LIMIT, "record larger than 32 MiB")
        if self.has(key):
            check(self.read(key) == obj, f"record already differs: {key}")
            return
        self.write_record(key, raw)
        check(self.read(key) == obj, f"record verification failed: {key}")

    def audit_file(self, key, entry, version):
        with self.open(key, version) as stream:
            verify(stream, entry, key)


class Disk(Backend):
    def __init__(self, root):
        self.root = Path(root)
        check(not self.root.is_symlink() and not self.root.is_junction(), "linked disk root")

    def has(self, key):
        return safe(self.root, key).is_file()

    def keys(self, prefix):
        directory = safe(self.root, prefix.rstrip("/"))
        if not directory.exists():
            return []
        check(directory.is_dir(), f"invalid directory: {directory}")
        files = []
        for parent, dirs, names in directory.walk(on_error=raise_io):
            for name in dirs + names:
                key = (parent / name).relative_to(self.root).as_posix()
                safe(self.root, key)
                if name in names and not name.startswith(".permstore-"):
                    files.append(key)
        return sorted(files)

    def open(self, key, version=None):
        return safe(self.root, key).open("rb")

    def write_record(self, key, data):
        save(safe(self.root, key), io.BytesIO(data))

    def store(self, key, entry, source, previous=None):
        path = safe(self.root, key)
        present = path.exists()
        if present:
            with path.open("rb") as f:
                actual = consume(f)
            if actual == expected(entry):
                return None
            check(previous and actual == expected(previous), f"unexpected existing bytes: {key}")
            # A transition copy protects the previous readable revision on interruption.
            slot = safe(self.root, "_permstore/prior/" + previous["sha256"])
            if slot.exists():
                with slot.open("rb") as f:
                    verify(f, previous, key)
            else:
                with path.open("rb") as f:
                    save(slot, f, previous)
        else:
            check(not previous, f"previous file missing: {key}")
        with source() as stream:
            save(path, stream, entry, replace=present)
        self.audit_file(key, entry, None)
        return None

    @contextmanager
    def recoverable(self, key, entry, version=None):
        path = safe(self.root, key)
        if path.is_file():
            with path.open("rb") as f:
                if consume(f) == expected(entry):
                    f.seek(0)
                    yield f
                    return
        # Only a matching previous copy can be used for a restore or a retry.
        with self.open("_permstore/prior/" + entry["sha256"]) as f:
            yield f


def raise_io(error):
    raise error


def md5(data):
    return b64encode(hashlib.md5(data, usedforsecurity=False).digest()).decode("ascii")


class Cloud(Backend):
    def __init__(self, spec, profile):
        import boto3
        from botocore.config import Config
        self.bucket = spec["bucket"]
        self.prefix = portable(spec["prefix"]) + "/"
        region = spec["region"]
        if region not in ("nbg1", "fsn1", "hel1"):
            raise ValueError("unknown region")
        self.client = boto3.Session(profile_name=profile).client(
            "s3", region_name=region, endpoint_url=f"https://{region}.your-objectstorage.com",
            config=Config(signature_version="s3v4", request_checksum_calculation="when_required",
                          response_checksum_validation="when_required", connect_timeout=8,
                          read_timeout=120, retries={"mode": "standard", "total_max_attempts": 3}))

    def versioned(self):
        data = self.client.get_bucket_versioning(Bucket=self.bucket)
        check(data.get("Status") == "Enabled", "bucket versioning must be enabled")

    def params(self, key):
        return dict(Bucket=self.bucket, Key=self.prefix + portable(key))

    def head(self, key):
        from botocore.exceptions import ClientError
        try:
            return self.client.head_object(**self.params(key))
        except ClientError as exc:
            if exc.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
                return None
            raise

    def has(self, key):
        return self.head(key) is not None

    def keys(self, prefix):
        pages = self.client.get_paginator("list_objects_v2").paginate(
            Bucket=self.bucket, Prefix=self.prefix + prefix)
        return sorted(obj["Key"][len(self.prefix):] for p in pages for obj in p.get("Contents", []))

    @contextmanager
    def open(self, key, version=None):
        params = self.params(key)
        if version:
            params["VersionId"] = version
        response = self.client.get_object(**params)
        with closing(response["Body"]) as stream:
            check(not version or response.get("VersionId") == version, f"wrong version: {key}")
            yield stream

    def recoverable(self, key, entry, version):
        # The receiving side verifies the stream against the manifest entry.
        return self.open(key, version)

    def write_record(self, key, data):
        result = self.client.put_object(**self.params(key), Body=data, ContentMD5=md5(data),
                                        ContentType="application/json")
        require_version(result)

    def store(self, key, entry, source, previous=None):
        # Observe the live object before touching the logical path. Never blindly
        # overwrite bytes that cannot be accounted for by the last commit.
        prior = self.head(key)
        if prior:
            version = require_version(prior)
            with self.open(key, version) as stream:
                actual = consume(stream)
            if actual == expected(entry):
                return version
            check(previous and actual == expected(previous), f"unexpected existing bytes: {key}")
        else:
            check(not previous, f"previous object missing: {key}")
        args = self.params(key)
        with source() as stream:
            if entry["bytes"] <= PART:
                body = stream.read(PART + 1)
                verify(io.BytesIO(body), entry, key)
                result = self.client.put_object(**args, Body=body, ContentMD5=md5(body))
            else:
                result = self.multipart(args, stream, entry)
        version = require_version(result)
        self.audit_file(key, entry, version)
        return version

    def multipart(self, args, stream, entry):
        size = max(PART, (entry["bytes"] + 9999) // 10000)
        check(size <= 512 * CHUNK, "file exceeds supported multipart size")
        upload = self.client.create_multipart_upload(**args)
        params = dict(args, UploadId=upload["UploadId"])
        parts, h, total = [], hashlib.sha256(), 0
        try:
            while data := stream.read(size):
                total += len(data)
                check(total <= entry["bytes"], "source grew during upload")
                h.update(data)
                n = len(parts) + 1
                reply = self.client.upload_part(**params, PartNumber=n, Body=data, ContentMD5=md5(data))
                parts.append(dict(PartNumber=n, ETag=reply["ETag"]))
            check((h.hexdigest(), total) == expected(entry), "source changed during upload")
            return self.client.complete_multipart_upload(**params, MultipartUpload={"Parts": parts})
        except BaseException:
            try:
                self.client.abort_multipart_upload(**params)
            except Exception:
                import warnings
                warnings.warn("Check incomplete multipart uploads for this project")
            raise


def require_version(result):
    ver = result.get("VersionId")
    check(isinstance(ver, str) and ver and ver != "null", "no valid object version returned")
    return ver
