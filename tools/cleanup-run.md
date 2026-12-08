# Review temporary files before cleanup

`cleanup_run.py` removes selected preparation files after the creator has finished reviewing the ad and made the A-roll reuse decision. It first shows the exact files and space involved. Removal requires a separate approval tied to that preview.

This is release `2026-11-19.3`. It runs locally with Python 3.9 or later and the standard library. It uses no network, installs nothing and does not require HQ.

## Creator flow

1. Finish the ad review and any requested revisions or variations. Keep the finished exports and their renderer receipts.
2. Decide whether to save reusable A-roll. If you saved it, review the clips and listen to the original camera voice before cleanup. If you declined, record that choice explicitly.
3. Keep the edit plans, transcript or other durable records needed to understand the finished work. Identify any creator-owned B-roll folders that must be protected.
4. Stop local rendering, transcription, preparation and A-roll export. The editing agent checks known locks, but it cannot detect every program that might still use these files.
5. Review the cleanup preview. Approve only the listed files you want removed. The editing agent then runs cleanup with that exact preview fingerprint.

The user-facing preview should list each selected file, its purpose, its size and the total selected space. It should also identify the retained originals, deliveries, records and saved A-roll library. Do not infer approval from an earlier request to build or test this feature.

## Eligible files

Only preparation jobs that were created with prospective cleanup ownership in this release are eligible. The job must be an immediate child of the exact run folder recorded by `creator_setup.py`.

| Registered filename | Purpose |
|---|---|
| `proxy.mp4` | Prepared working video |
| `speech.wav` | Audio prepared for transcription |
| `speech-sample-60s.wav` | Short audio sample for the transcription benchmark |
| `frame-1.jpg` | First sparse review frame |
| `frame-2.jpg` | Second sparse review frame |
| `frame-3.jpg` | Third sparse review frame |

Select any subset by exact filename. The helper verifies the producer's recorded hashes and sizes before allowing removal. It has no command for registering arbitrary files, selecting wildcards or deleting a folder tree.

Original footage, finished ads, renderer receipts, `run.json`, `preparation.json`, durable records, saved A-roll clips and protected creator B-roll remain. All unselected files and existing directories are retained. Legacy preparation files, downloaded B-roll and shared media are outside this cleanup scope. Do not add ownership records to old receipts to make them eligible.

Removing prepared video or audio can prevent the old working plan from rendering again. For a later edit, initialize a new run, prepare media there and explicitly update the new plan's working paths. Keep the original footage and earlier records. A missing cache artifact is not permission to remove or rewrite its receipt, or to delete other files nearby.

## Local plan

The local editing agent prepares a UTF-8 JSON file. Every path must be absolute. The example uses shortened placeholders that must be replaced with exact lowercase 64-character SHA-256 values.

```json
{
  "version": 1,
  "run_state": {
    "path": "/Users/creator/Desktop/shoot/.undrdog-work/first-ad/run.json",
    "sha256": "<run state SHA-256>"
  },
  "preparations": [
    {
      "receipt_path": "/Users/creator/Desktop/shoot/.undrdog-work/first-ad/0123456789abcdef0123/preparation.json",
      "receipt_sha256": "<preparation receipt SHA-256>",
      "artifacts": ["proxy.mp4", "speech.wav", "speech-sample-60s.wav", "frame-1.jpg", "frame-2.jpg", "frame-3.jpg"]
    }
  ],
  "deliveries": [
    {
      "receipt_path": "/Users/creator/Desktop/shoot/UndrDog Ads/V3.mp4.json",
      "receipt_sha256": "<renderer receipt SHA-256>",
      "output_sha256": "<finished export SHA-256>"
    }
  ],
  "retained_records": [
    {
      "path": "/Users/creator/Desktop/shoot/.undrdog-work/first-ad/final-edit-plan.json",
      "sha256": "<durable record SHA-256>"
    }
  ],
  "protected_broll_roots": ["/Users/creator/Desktop/my-broll"],
  "completion": {
    "review_finished": true,
    "revisions_resolved": true,
    "variations_resolved": true,
    "durable_records_verified": true,
    "no_active_dependents": true
  },
  "a_roll": {"decision": "declined"}
}
```

On Windows, use escaped backslashes or forward slashes in JSON paths, such as `C:/Users/creator/Desktop/shoot/.undrdog-work/first-ad/run.json`.

If A-roll was saved, replace the `a_roll` entry with its saved and reviewed library evidence.

```json
{
  "decision": "saved",
  "reviewed": true,
  "indexes": [
    {
      "path": "/Users/creator/Desktop/A-roll/first-shoot/index.json",
      "sha256": "<saved index SHA-256>"
    }
  ]
}
```

The helper checks every clip named by each index against its recorded hash and completed machine checks. It does not reopen historical source paths from the index or claim that a machine check replaces listening. `reviewed: true` is the creator's explicit review assertion.

The completion fields must all be true. They are explicit workflow assertions, not automatic evidence that the creator watched a video or that every external application is idle. List at least one retained delivery and one durable record. An empty `protected_broll_roots` list is allowed when there are no creator-owned B-roll folders to protect.

## Preview and approve

```text
python cleanup_run.py preview --plan /absolute/path/cleanup-plan.json
```

Preview writes nothing. It checks the plan, run state, selected preparation receipts, selected artifacts, original sources, retained deliveries, durable records and any saved A-roll library. It also checks the relevant directories for known active-operation locks and incomplete cleanup journals.

The result includes `status: "cleanup_preview"`, `reviewed_sha256`, the exact `candidates`, `retained` files, `retained_broll_roots` and `bytes_selected`. Each file has a SHA-256, size and filesystem identity. Paths are local information and should stay local.

After the creator approves that preview, use its exact fingerprint.

```text
python cleanup_run.py clean --plan /absolute/path/cleanup-plan.json --reviewed-sha256 <exact-preview-fingerprint> --approve
```

A changed plan, source, artifact, retained file or directory identity invalidates the preview. Show a new preview and obtain fresh approval before continuing. A filename alone never establishes ownership. A replacement containing identical bytes is still a different filesystem identity and requires another preview.

## What happens during removal

The helper takes an exclusive run cleanup lock and each selected job's preparation lock. An active preparation lock in another immediate job in the same run also blocks cleanup. It rechecks all selected and retained file identities before moving any artifact. Known render locks in the relevant delivery directories also block cleanup.

It creates a private quarantine folder inside the run and a durable JSONL journal under `cleanup-journal`. The journal is outside the disposable preparation jobs. For each selected file, it records staging intent, moves that one file into its private quarantine without replacing an existing destination, and verifies its identity and hash again. It records deletion intent before unlinking the verified file, then records the removal. This is permanent deletion of the selected generated file.

If a replacement or changed file reaches quarantine, it is preserved there for review. The helper does not overwrite the original path while attempting a rollback. Empty job folders, empty quarantine folders and journals are retained. There is no recursive cleanup.

## Read the outcome

| Result | Meaning |
|---|---|
| `cleanup_completed` | Every selected artifact was removed, retained evidence passed the final check and completion was journaled. |
| `cleanup_partial` | The operation started but stopped or could not finish its bookkeeping. Some files may already be removed. Inspect the exact journal and quarantine. |
| `cleanup_failed` | No completed cleanup is reported. A precondition, approval check or early setup step failed. Read the error before retrying. |

The result contains `journal_path`, `removed`, `remaining`, `preserved_quarantine`, `uncertain_paths` and `bytes_removed`. `removed` contains removals confirmed during this process. `remaining` names selected artifacts whose removal was not confirmed; a moved artifact may now be in the listed quarantine location. `uncertain_paths` identifies a location that was absent after an interruption without a confirmed removal result. Do not treat it as safely retained or successfully deleted.

If a journal write fails, the helper stops further deletion and returns `journal_update_failed` where applicable. The journal may end with staging or deletion intent instead of a final result. The helper does not claim rollback or report full success after that interruption.

An incomplete or stopped journal blocks another cleanup. This version has no recovery or bypass command. Preserve the journal, quarantine, receipts and remaining files for a separate local recovery review. Do not delete a lock or journal merely to force a retry, and do not mark an interrupted operation completed without verifying its actual files.

## Filesystem and concurrency limits

All selected paths must be ordinary absolute local paths. Parent traversal, network shares and mapped network drives, device paths, Windows alternate streams or short-name aliases, symlinks, reparse points and hardlinked files are rejected. Candidate file identities are checked against every retained input, and no candidate may be inside a protected creator B-roll root. Protected ancestry is checked by directory identity as well as path. Cleanup cannot target helper or plugin workspaces.

The implementation pins relevant directories. On Windows it keeps directory handles that deny delete sharing and uses a rename operation that fails if the destination exists. On Linux it uses `renameat2` with `RENAME_NOREPLACE`; on macOS it uses `renameatx_np` with `RENAME_EXCL`. POSIX moves and unlinks use pinned directory descriptors, and directory changes are flushed. There is no overwrite fallback when the exclusive move is unavailable. These behaviors follow the [Python filesystem documentation](https://docs.python.org/3/library/os.html#os.rename), [Linux rename documentation](https://www.man7.org/linux/man-pages/man2/renameat.2.html) and [Apple's published rename flags](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/sys/stdio.h).

The workspace must remain quiet during cleanup. The helper coordinates with preparation and checks known locks. The current A-roll exporter has no long-lived operation lock, and an unrelated program may ignore these locks entirely. Stop those operations before approving. Directory pins and repeated identity checks reduce race risk; they do not establish protection against every hostile concurrent writer or every storage failure.

One plan supports 1 to 20 preparation jobs, up to 120 selected artifacts, 1 to 50 retained deliveries, 1 to 100 durable records, up to 20 protected B-roll roots and up to 20 saved A-roll indexes. JSON input and journals are bounded to 2 MiB each; relevant directory listings and hashing time are also bounded. Files larger than 16 GiB require a separately reviewed workflow. Large originals and exports take time to verify even though cleanup performs no rendering or transcription.

Ownership receipts, hashes and completion assertions are local evidence. They do not authenticate who created a receipt or prove creator approval by themselves. Approval is the separate creator decision to remove the exact files shown in the preview.
