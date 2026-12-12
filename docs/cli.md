# Command reference · 0.1.0a2

The grammar is `permstore SCOPE VERB TARGET [options]`. Use `--help` after the verb. Paths are local to the calling process. There is no parent search, inferred store or network service. `CONFIG` is the operator's worker JSON file. Output with `--json` is a single JSON object. Sizes are bytes. Times are UTC.

## Project commands

| Invocation | Behaviour |
| --- | --- |
| `project plan PATH` | Read the declaration and show the selected paths, matched rules, requested add-only flags and holds. No credentials required. |
| `project register PATH --origin SITE --store CONFIG [--writer ID]` | Write the same registration at both sites. Bind the path on this worker if it is the selected writer. A new registration requires access to both sites. |
| `project bind PATH --origin SITE --store CONFIG` | Bind a project to its already registered writer on the origin machine. A different working root will be refused. |
| `project publish PATH --origin SITE --store CONFIG` | Read the current selection, retain prior files, check sticky restrictions, install changed content on the origin and issue a receipt. No contact with the peer is required. |
| `project restore ID --from SITE --store CONFIG --to NEW_PATH` | Check one site's history and restore the latest accepted files into a new path. A restore never registers a writer. |

`SITE` is `home` or `server`. All project verbs taking a working path accept optional `--max-file-bytes N`, `--max-bytes N` and `--max-files N`. These limits include the declaration. No implicit limits are applied when flags are omitted. A hold blocks that entire publication. Configure limits on scheduled jobs too.

### Declaration fields

| Field | Meaning |
| --- | --- |
| `project` | Required portable logical path. Slash-separated lowercase components beginning with an ASCII letter or digit. Later characters can also include periods, hyphens and underscores. |
| `include` | Required nonempty list of relative, case-sensitive slash-separated patterns using Python 3.13 `PurePosixPath.full_match`. A double star can match nested directories. Overlapping rules select a path only once. |
| `add_only` | Optional patterns protecting selected files against future byte changes. These patterns select no additional files by themselves. The plan shows requested rules. The publisher also enforces the stored restrictions. |
| `inputs` | Optional descriptive JSON, preserved with the declaration. External dependencies are not downloaded or checked. |

The literal declaration filename is `PermStore.json`. A selected `README.md` is required. Use relative paths with no parent traversal. Avoid links, junctions, Windows device names, drive prefixes and case collisions. The selector always omits components named `stage`, `.git` and `__pycache__`, case-insensitively. A declaration cannot authorise a destination or a writer.

## Store commands

New stores use format 2. An ID such as `studies/2026/run-01` maps to `content/studies/2026/run-01/` on each site. No ancestor or descendant of a registered ID can also be a project. For a collection overview you can use a sibling project such as `studies/2026/index`. A local plan cannot check the remote registry for conflicts. Keep registration serialised. Existing format 1 stores retain their layout.

| Invocation | Behaviour |
| --- | --- |
| `store init NEW_CONFIG --home EMPTY_DIR (--bucket BUCKET or --mirror EMPTY_DIR)` | Initialise two fresh roots. S3 must be versioned. The prefix must have no objects, prior versions or delete markers. Keep the config outside both roots. |
| `store attach NEW_CONFIG [--home DIR] [--bucket BUCKET or --mirror DIR]` | Connect a new worker to existing markers at one or both sites. Requiring matching identities prevents an accidental pairing. At least one site is required. |
| `store status CONFIG [--site SITE]` | Compare known registrations, revision chains and latest receipts. Reads metadata. Missing access and unverified bytes are different conditions. |
| `store sync CONFIG` | Copy pending revisions to the registered peer. A no-op if already current. Requires both sites. |
| `store audit CONFIG [--site SITE]` | Validate the history and hash the currently installed payloads. Can be expensive. Output contains the observation time. Save it externally to maintain an audit log. |
| `store repair CONFIG --plan` | Run a non-writing assessment. A backlog calls for sync. Suspected loss calls for a separate restore and operator review. No repair is applied. |
| `store status --report FILE` | Inspect a saved observation report in the format of `examples/observations.json`. This legacy input has its own schema. A live status result is not an input report. |

For init and attach, S3 options are `--region nbg1|fsn1|hel1`, `--prefix PATH` and `--profile NAME`. Defaults are `nbg1`, `permstore` and the SDK credential chain. Specify your named profile explicitly. `--mirror` simulates the server with a second directory. Do not combine it with `--bucket`.

For live status, audit, sync and repair, `--project ID` limits the project scope. A missing requested registration is an issue. Site selection defaults to `both` on status and audit. A single-site result reports `common_revision: null`.

## Automation contract

| Exit | Meaning | Agent response |
| --- | --- | --- |
| 0 | Operation succeeded within its scope | Check the revision and requested scope before relying on the result. |
| 1 | Review required | Examine `error`, `holds`, `issues` and `pending`. Unrelated projects may already have succeeded. |
| 2 | Invalid invocation, input or runtime failure | Correct the cause. Recheck actual state before retrying. |

The `schema` field is 1. Successful or reviewable results expose a boolean `review`. Failures can contain only `schema`, `error` and `review`. Never infer correctness from a process starting. Do not parse human output.

For live reports, read `projects[]`. Each row has a `project`, a map of observed `sites` and a `common_revision`, which is zero before the first common installation. `installed` is receipt time. Only an audit or repair assessment supplies fresh `verified_now` evidence. A lagging row also has `waiting_for`, `pending_revisions`, `oldest_pending_utc` and `pending_payload_bytes` when no sync was attempted. Byte counts exclude bookkeeping and retries. A successful sync reports `copied_revisions` for each changed project.
