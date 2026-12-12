# PermStore

Keep the parts of a project you want to recover years later. Publish a complete revision to one site, copy it to a second site when connectivity allows, then verify what each site can restore. Home holds ordinary files. The server side uses a versioned Hetzner Object Storage bucket.

**0.1.0a2 · Public alpha.** Designed for one operator and trusted workspaces. Use disposable data or data already protected elsewhere while evaluating it. Keep your existing backups. No delete, prune or automatic repair command is included.

[Agent instructions](AGENTS.md) · [Operator guide](docs/operations.md) · [Command reference](docs/cli.md) · [Storage format and recovery](DESIGN.md)

## Try it without a cloud account

Use Python 3.13 or later. From the root of a fresh checkout, make a virtual environment and run these commands. They work in PowerShell and POSIX shells with the environment activated. The first run needs three unused paths inside `demo/`.

```sh
python -m pip install .
permstore project plan examples/survey --json
permstore store init demo/worker.json --home demo/home --mirror demo/server
permstore project register examples/survey --store demo/worker.json --origin home
permstore project publish examples/survey --store demo/worker.json --origin home
permstore store sync demo/worker.json
permstore store audit demo/worker.json
permstore project restore studies/harbour-survey --store demo/worker.json --from server --to demo/restored
```

Look in `demo/restored/`. You should see four files, including the SQL query, notes, declaration and README. The preview and staged draft stay in the workspace. Two folders on one drive exercise the protocol but provide no protection from losing that drive.

To simulate a disconnected site, edit a sentence in `examples/survey/README.md`, publish again and run `permstore store status demo/worker.json`. The new revision is available at home. The last common revision is still 1. Exit 1 signals a backlog. Run sync, then audit. Both sites should now show revision 2.

## Finding your files

For a fresh store the example above places the selected files directly in `demo/home/content/studies/harbour-survey/` and `demo/server/content/studies/harbour-survey/`. The equivalent S3 key for the README is `<prefix>/content/studies/harbour-survey/README.md`. Keep working directories separate from the managed replicas. Edit the working project, then publish. Use restore for a consistent copy during changes.

Each project owns its entire path. Siblings such as `studies/harbour-survey` and `studies/tides` can coexist. Registering `studies` as a project would overlap both and is refused. Register from one operator worker at a time.

**Upgrading from alpha 1.** Alpha 2 opens existing stores in their original layout with no conversion. New stores use format 2, which requires alpha 2 on all workers. See the [format notes](DESIGN.md#store-versions).

## Working with S3

Install the optional SDK with `python -m pip install ".[s3]"`. Follow the [two-machine walkthrough](docs/operations.md) to register a home project and a server project, schedule publication and recover using just one site. You supply an existing private versioned bucket, a fresh prefix, an empty home directory and an SDK profile. PermStore never purchases storage or changes a bucket policy, retention rule or credential.

### Project declaration

The filename is exactly `PermStore.json` on all platforms. An import project might use this declaration.

```json
{
  "project": "imports/batch-001",
  "include": ["README.md", "keep/**"],
  "add_only": ["keep/**"]
}
```

The declaration is always preserved. Include a README explaining the contents. Only matched files enter the selection. Build related files in an excluded `stage/` directory, finish writing them, then move the complete directory into `keep/` on the same filesystem. Once accepted as add-only, a path cannot be changed even by dropping the pattern from a later declaration.

A script, a person or an agent can make these decisions. Omitting a path on the next run leaves the previously preserved file in place. An unselected working file can still be irreplaceable.

### What a successful command means

| Command | Evidence |
| --- | --- |
| `project plan` | Current local selection, matched rules and sizes. No transfer. |
| `project publish` | A revision installed on its registered origin. Repeating an unchanged selection adds no revision. |
| `store sync` | Outstanding revisions copied in the direction registered for each project. |
| `store status` | Which installation records were observable at the requested sites. |
| `store audit` | Historical manifest checks and a fresh read of current payload bytes. |
| `project restore` | Verified files in a new directory, with no publishing authority. |

Append `--json` to the command. Exit 0 means the requested operation completed without a reported issue, 1 means examine the backlog, hold or conflict, and 2 means invalid input or an execution failure. Exit 0 on a publication does not indicate that both sites have the revision.

## Boundaries of this preview

- One publisher per project, one replication worker per store. Use the same worker configuration for overlapping scheduled invocations on one machine. There is no distributed lock or online ownership transfer. The operator must control access to the configuration, storage and credentials.
- One home directory per store. This version retains transition copies of changed local files. Account for disk space before replacing large objects. There is no automatic collection of old files.
- Current-file restores only. History preserves declarations and manifests. References in `inputs` are descriptive. External projects or repositories require separate verification.
- Only trusted, quiescent inputs are supported. There is no filesystem snapshot or hostile-workspace sandbox. This is a preview of the storage protocol. Production retention enforcement, power-loss guarantees and automatic conflict resolution are out of scope.

## Development

```sh
python -B -m unittest discover -s tests -v
```

The suite uses temporary directories and an in-process S3 test double. No network or credentials are required. The small [release monitor](examples/release_check.py) demonstrates how an acquisition service can identify an edition that never arrived, even if every preserved object already has two copies. It is outside the installed CLI.

Licensed under the [Mozilla Public License 2.0](LICENSE).
