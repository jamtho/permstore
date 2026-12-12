# Storage format and failure model · alpha 1

PermStore is a single-writer project publisher. The working project, the home replica and the server replica are three separate locations. Only the latter two count towards the two-site objective. A project can originate at either site. It keeps that assignment across outages.

## Records

The home directory and bucket prefix share the following logical names. The example ID is `studies/survey`.

```text
_permstore/store.json
_permstore/registry/studies/survey/owner.json
_permstore/history/studies/survey/_revisions/000000000001-DIGEST.json
projects/studies/survey/_files/PermStore.json
projects/studies/survey/_files/README.md
projects/studies/survey/_files/query.sql
```

- The marker identifies the store, site, format and remote connection location. The worker config is local and contains its instance ID, named profile, site paths and writer bindings. Never give it to untrusted project code.
- The registry is independent of the payload tree. Each project has an origin and writer instance. Registration currently has generation 1. There is no unattended ownership transfer or lease expiry.
- Each site writes its own installation receipt last. Its body embeds the shared manifest, installation time, site identity and any version IDs needed there. The filename contains the sequence and SHA-256 of the manifest encoded with the exact JSON routine in `permstore_storage.encoded`. Receipts differ between sites. The digest and manifest must agree.
- The manifest includes the predecessor digest, registration, file records, UTC creation time and exact declaration string. Each file record contains SHA-256, length and effective add-only status. Every revision has a full logical inventory. Removed selection rules and partial working copies imply no deletion.
- On disk, changed files are staged in the destination directory, checked, flushed and installed individually. The previous bytes are saved by digest under `_permstore/prior/`. A reader can recover the last accepted revision during a partial replacement. These protected transition files currently accumulate. Raw directory listings can expose a mixture of revisions during a transfer.
- In S3, each receipt pins the exact returned object version for each file. Single uploads and each multipart part carry Content-MD5. Above 8 MiB the client uses multipart transfer. On completion the worker streams back the stored version and compares the source SHA-256 before accepting the new bytes. Unchanged pinned versions may be reused. An ETag alone never establishes integrity.

## Interpreting state

A complete receipt at the origin means published. Matching receipt histories at both required sites establish a common installation. For a fresh integrity claim, also audit the bytes at both sites. A later outage makes current peer health unknown. There is no separate consensus server, inter-site exchange of audit reports or durable job queue in this preview. Compare the two available histories to reconstruct the backlog. A worker connected to only one site cannot establish a common revision.

Each copied revision is installed before advancing to the next. Interrupted copies can leave unreferenced objects or transition bytes. Restore follows the receipt and verifies the content before exposing a new directory. Audit checks current files and linked manifests, including sticky replacement rules. It does not verify all historical payloads. A failed transfer without a receipt is never evidence of a successful publication.

The current prototype checks histories by sequence and digest. The absence of an entire project registry or a consistent rollback of both stores cannot be distinguished from a store that never held the project without external evidence. Keep independent inventory reports. Hash chains detect accidental inconsistencies. They do not authenticate a malicious rewrite by a party with storage credentials.

## Operational assumptions

Use one trusted writer per project and a single replication worker for each pair. Commands using the same worker configuration acquire an OS file lock. The lock is local. A cloud PUT has no distributed compare-and-swap protection. A copied worker config or independent processes with raw storage write access can violate these assumptions. Never run two competing writers. The register and attach commands are operator functions.

Limit inputs to ordinary, stable files and use same-filesystem atomic replacement for completed outputs. Links and common non-portable names are rejected. The scanner cannot protect against adversarial concurrent directory manipulation. Local flush and rename behaviour depends on the filesystem and hardware. Back up access credentials separately. Verify retention and test recovery before trusting a deployment.

## Limits and further work

The alpha targets small to moderate file inventories (32 MiB maximum serialised record) and large individual files. Every selected file is hashed on publish. Full history checks and audits can be expensive. There is no automatic retention configuration, pruning, bandwidth control, distributed fencing, transactional multi-file filesystem view, repair application, dependency resolver, multi-volume routing or persistent scheduler. The layout may evolve before a stable release.
