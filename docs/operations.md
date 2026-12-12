# Operating a home and server store

This walkthrough uses fictional names. Replace the bucket, region, profile, directories and project IDs with your own. Run the offline example in the [README](../README.md) before trying a network backend.

## Prepare the sites

Use Python 3.13+ and install the same release on both machines. From a checkout use `python -m pip install ".[s3]"`. [Create a private bucket](https://docs.hetzner.com/storage/object-storage/getting-started/creating-a-bucket/) in a dedicated project. Enable [versioning](https://docs.hetzner.com/storage/object-storage/howto-protect-objects/protect-versioning/). If you need [Object Lock](https://docs.hetzner.com/storage/object-storage/howto-protect-objects/protect-object-lock-retention/), enable it at creation and decide on retention separately. Verify the actual retention of test versions before relying on it. Charges may continue for retained versions. Avoid lifecycle expiration of any version referenced by a receipt.

Configure a named S3 profile using your normal credential manager or SDK configuration. [Hetzner credentials](https://docs.hetzner.com/storage/object-storage/faq/s3-credentials/) may span all buckets in a project. Restrict credentials and use dedicated service users. PermStore uses bucket versioning checks, listing keys and versions, HEAD, GET including version-specific reads, PUT, multipart creation, upload, completion and abort. The CLI has no operation to delete a completed object. Test read, list and abort permissions with your own access policy.

Keep the operator's configuration and credentials outside agent-writable project directories. Give editing agents ordinary project write access. Run publication as a trusted worker. A worker ID enforces application routing and confers no cryptographic authority. Anyone with direct storage write credentials can bypass the CLI.

### First installation at home

Use a dedicated directory on the correct volume. Keep pending imports and disposable scratch work outside this directory. Check the actual mount before initialisation. The parent of the worker config must be writable.

```sh
permstore store init admin/home.json --home archive/permstore --bucket example-private-bucket --region nbg1 --prefix my-store --profile archive
```

This creates the markers and worker identity. A new store reports `format: 2`. Keep working projects in a sibling directory such as `archive/projects/`. PermStore owns both `archive/permstore/content/` and `archive/permstore/_permstore/`. Preserve the operator configuration privately. Do not repeat init after interruption. Check both markers and the config. A partially initialised store needs operator inspection. Use fresh empty locations for a new trial.

### A project published from home

Prepare a directory `work/import` with the README example declaration and a README. Keep unreviewed material under `stage/`. Add completed files to `keep/`.

```sh
permstore project register work/import --store admin/home.json --origin home
permstore project plan work/import --json
permstore project publish work/import --store admin/home.json --origin home --json
permstore store sync admin/home.json --project imports/batch-001 --json
permstore store audit admin/home.json --project imports/batch-001 --json
```

Publish can finish while the network is down. Sync requires the network. This preview verifies an upload by downloading the exact version at the machine performing the upload. Budget for that read-back traffic. A separate server-side verifier would save home bandwidth in a later release.

### A project published from the server

1. On the server, attach to the cloud alone. Record its returned `instance`. Keep this worker config on the server. Do not clone a home worker's identity.

```sh
permstore store attach admin/server.json --bucket example-private-bucket --region nbg1 --prefix my-store --profile archive
```

2. On the home worker with both sites available, use a template checkout with the intended declaration and README. Register the server's instance ID. Substitute the actual 32-character value for `SERVER_INSTANCE`. Both checkouts can use the included `examples/survey` project for a trial.

```sh
permstore project register examples/survey --store admin/home.json --origin server --writer SERVER_INSTANCE
```

3. On the server, bind the real working root and publish it.

```sh
permstore project bind examples/survey --store admin/server.json --origin server
permstore project publish examples/survey --store admin/server.json --origin server --json
permstore store status admin/server.json --site server --json
```

4. On the home worker, pull from S3. The publishing machine can be switched off now.

```sh
permstore store sync admin/home.json --json
permstore store audit admin/home.json --json
```

A remote change to a README produces a new manifest. The previous declaration and manifest remain available. The worker replays pending revisions in order. It copies changed payloads and can reuse unchanged pinned versions. This preview keeps internal transition copies under `_permstore/prior/`. Monitor their size. No automatic pruning is implemented.

## Scheduling and reporting

Use one scheduled publishing job for each writer and one sync job on the worker that sees both sites. A typical starting interval is five minutes. Use absolute paths for the executable, worker configuration and project. Run under the same service identity as the interactive trial. Configure your scheduler to skip overlapping invocations. Configure file count and byte limits that make sense for each project.

```sh
permstore project publish work/import --store admin/home.json --origin home --max-files 2000 --max-file-bytes 80000000000 --max-bytes 300000000000 --json
permstore store sync admin/home.json --json
permstore store status admin/home.json --json
```

Preserve the process exit code and append each JSON result with its time to an operator log. Monitor missing runs, age of the oldest change, failure to make progress and fresh audit failures. Status reads installation records and can succeed even if the underlying content has changed. Periodically run a full audit, or rotate through project IDs with `--project` to limit the bandwidth of each run. Schedule a restoration exercise as well. No daemon or scheduled task is installed automatically.

## Recovery on an empty machine

Use a new worker config and a destination that does not yet exist. The first example needs only the surviving disk and the base Python package.

```sh
permstore store attach recovery.json --home archive/permstore
permstore store audit recovery.json --site home --project studies/harbour-survey
permstore project restore studies/harbour-survey --from home --store recovery.json --to restored/home
```

To recover from the bucket alone, install the S3 extra and obtain separate recovery credentials.

```sh
permstore store attach cloud-recovery.json --bucket example-private-bucket --region nbg1 --prefix my-store --profile archive
permstore store audit cloud-recovery.json --site server --project studies/harbour-survey
permstore project restore studies/harbour-survey --from server --store cloud-recovery.json --to restored/server
```

Verify that a restored project works, including any referenced materials. A single surviving site may have been behind. Review its timestamps and compare them with independent logs if available. Restoration creates an ordinary working copy. It cannot take over publishing.

## When something fails

| Symptom | Action |
| --- | --- |
| Wrong disk, missing marker or disconnected site | Stop. Check the mount and profile. Do not initialise a substitute at the missing path. |
| Interruption while copying | Keep both roots intact. Retry with the same stable inputs. A matching incomplete transfer can be reused. A multipart upload left by a process kill may need operator cleanup. |
| Unexpected bytes, add-only error or history disagreement | Pause that project. Audit separately and recover into fresh locations. Preserve both candidates for review. |
| Unavailable owner | Work on an independent draft and record the base revision. Let the authorised publisher integrate it later. |
| Lost worker identity | Recover the files first. There is no safe automatic reassignment command in this alpha. Keep the old project intact. If a new writer is essential, retire the previous grants externally and register a distinct successor project with explicit provenance. |

Do not reclaim a working directory until a two-site audit and an independent review of excluded files and external inputs are complete.
