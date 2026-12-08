# Creator-reviewed feedback report

`feedback_report.py` version **2026-11-18.5** prepares a local report, displays
every field for review, and creates a submission file only after explicit
approval of that exact report. It does not submit reports, contact a service,
read credentials or profiles, scan home folders, or install anything.

Use the creator ID and display name confirmed by the authenticated Creator
Lab context. The server binds submissions to the authenticated creator ID;
the local name is a review label, not authority to impersonate another account.
Never put an API key, transcript, prompt history, local path, private document,
raw error log, or unreviewed personal details into a report.

## Prepare and show the complete report

Create an explicitly selected draft JSON file with the version 1 fields below.
Verify the downloaded helper against the deployment's helper manifest. Then:

```text
python feedback_report.py prepare --input ABS_DRAFT_JSON --creator-id CREATOR_ID --creator-name "Creator name" --output ABS_NEW_BUNDLE_JSON
python feedback_report.py preview --input ABS_BUNDLE_JSON
```

The preview shows creator name and ID, run ID, report ID, outcome, all report
fields as readable JSON, the complete exact `report_json` string, and its
SHA-256 fingerprint. It displays this sharing notice:

> Visible to authorized UndrDog reviewers, retained until authorized removal.

Show the whole preview and sharing notice to the creator. Let them correct or
remove anything before approval. To edit, change the source draft and prepare
a new bundle at a new filename. Do not edit the prepared bundle or carry an
earlier approval over to changed content or another creator ID.

## Approve the exact reviewed version

After the creator explicitly approves the displayed report and sharing notice:

```text
python feedback_report.py approve --input ABS_BUNDLE_JSON --reviewed-sha256 HASH_FROM_REVIEWED_PREVIEW --approve --output ABS_NEW_SUBMISSION_JSON
```

The approved file contains exactly:

```json
{
  "report_json": "the frozen exact report JSON string",
  "approved_sha256": "the reviewed SHA-256",
  "opt_in": true,
  "report_reviewed": true
}
```

This remains a local file. Submit these exact four values through the
authenticated Creator Lab feedback tool only when the creator has authorized
that submission. Do not reserialize the report or infer approval from a
completed edit. The flags record the caller's approval assertion; the helper
cannot independently prove a human reviewed or clicked anything.

## Draft schema

All objects are strict. Required empty objects/arrays are valid; unknown
measurements are omitted rather than converted to zero. Example:

```json
{
  "schema_version": 1,
  "report_id": "1eb1cd1f-6744-4a3b-bd66-4b77cbd7685e",
  "run_id": "shoot.1",
  "outcome": "completed",
  "environment": {},
  "metrics": {"render_s": 12.5},
  "issues": [],
  "revisions": [],
  "creator_comments": "The second opening worked better."
}
```

Use a fresh UUID for each distinct report; the example ID is illustrative.

| Field | Allowed content |
|---|---|
| `schema_version` | Required literal `1`. |
| `report_id` | Required UUID. |
| `run_id` | Required existing run ID, 1–120 characters: letters, digits, dot, underscore or hyphen. |
| `outcome` | Required `completed`, `blocked` or `stopped`. |
| `environment` | Required object. Optional nonblank labels `os`, `architecture`, `assistant_model`, `transcription_model`, `mcp_version`, `media_tool_version`; each at most 120 Unicode code points. A label such as `provider/model` is allowed. |
| `metrics` | Required object. Optional seconds `duration_s`, `elapsed_s`, `first_preview_s`, `preparation_s`, `transcription_s`, `render_s`, `qa_s`, `audio_mix_s`, `setup_s`, `selection_s`, `retrieval_s`: finite numbers from 0 through 604800. Optional integer counts `cuts`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `revision_count`, `error_count`: 0 through 1000000000. Booleans are not numbers. |
| `issues` | Required array, at most 10. Each entry has exactly `stage`, `category`, `summary`, `status`. |
| `revisions` | Required array, at most 12. Each entry has exactly `version_number` (integer 1–1000), `category`, `summary`, `status`. |
| `creator_comments` | Optional, at most 2000 Unicode code points; may be empty and may contain newlines/tabs. |
| `review` | Optional object; when present, all six explicit booleans are required: `joins_listened`, `cuts_passed`, `broll_passed`, `correct_full_endcard`, `copy_and_offer_verified`, `creator_approved`. This records reported checks without asserting that the helper inspected the ad. |

Issue/revision categories and issue stages are lowercase identifiers of 1–40
characters: start with a letter, then letters, digits or underscores. Summaries
are nonblank and at most 400 Unicode code points. Status is `resolved` or
`unresolved`. Unknown fields, nulls, duplicate JSON keys, excessive nesting,
invalid Unicode and unsupported controls fail validation. Newlines/tabs are
allowed only in creator comments.

Recognizable credentials, URLs and local file locations are rejected rather
than silently redacted. These checks are safeguards, not a complete detector
of sensitive content. The creator still needs to read the entire report.

## File and approval integrity

Inputs and outputs must be ordinary absolute local paths. UNC shares, Windows
device paths, Windows alternate data streams, parent traversal and
symlink/reparse redirects are refused.
Inputs are bounded to 64 KiB; the exact submitted report is bounded to 32 KiB.
Output parents must exist and each output filename must be new. New files
have private permissions (owner on Unix; owner/system/administrators on
Windows). Original drafts, bundles and prior submissions are preserved.
Input bytes are checked again immediately before publishing a new file;
detected changes fail without publishing that result.

The server fingerprint is SHA-256 of UTF-8 bytes:

```text
undrdog-feedback-v1\n + creator_id + \n + report_json
```

Here `\n` means a newline character. `report_json` is the exact frozen string
from the prepared bundle. Approval copies it unchanged, preserving Unicode,
whitespace and fractional-number spellings. The server hashes those raw bytes
before parsing/validating. A separate local bundle hash also binds the display
name and metadata to detect an edited bundle; it is not a signature or a server
authorization credential.

`prepare` returns `prepared_for_review`; `preview` prints the readable review;
`approve` returns `approved_locally`. All stages report or state that nothing
was uploaded. Errors return JSON with `status: feedback_failed`, an error
code, and a nonzero exit code. Filesystem errors omit local filenames and
raw operating-system details. No failed validation or changed fingerprint
becomes approval.
