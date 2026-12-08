# Keep revision notes tied to the video you watched

`map_revisions.py` helps the local editing agent carry timestamped feedback from a viewed export to a later version. If an earlier trim moved a moment, the helper finds its recorded source time in the newer edit. It shows removed footage, repeated footage and cut boundaries for review.

The helper is read-only. It writes no files, applies no edits and sends nothing over the network. It runs with Python 3.9 or later and the standard library; FFmpeg, HQ and access to the original camera files are not required. This is release `2026-11-19.2`.

## Creator flow

1. Name the exact version you watched and give your feedback. For example, “In V1, at 0:05, use B-roll of the tee spinning.” Keep V1 and its renderer receipt together.
2. The local editing agent identifies that export and the current export by their file fingerprints. It chooses an explicit timing anchor for each note. If “this clip” could mean either your delivery or the B-roll on screen, clarify which moment should stay attached to the note.
3. Review the mapping. A point at 0:05 in V1 might become 0:04.4 in V3 after a trim. A removed pause remains listed as removed. If the same source moment appears twice, both choices remain visible.
4. The editing agent uses the reviewed mapping to plan the change, renders a separate version, and checks its picture and sound. This helper does not perform those steps or mark an edit approved.

Every note starts from the version you watched. An earlier note that requests a cut does not shift the timestamps of later notes in the same feedback batch.

## Choose the anchor separately from the requested change

| Anchor | What stays attached to the note |
|---|---|
| `a_roll` | The recorded camera-picture source moment. Use this when B-roll should change at a particular point in the creator's delivery. B-roll may cover the A-roll picture there. |
| `broll` | The particular B-roll source moment visible in the viewed edit. A replacement with different file bytes has no automatic match. |
| `voice` | The recorded audio source moment. A separate voice track is matched by its own file fingerprint and selected audio stream. Otherwise, the helper uses the embedded A-roll audio mapping. |
| `end_card` | The recorded end-card source moment. The card moves with the body length; it is not treated as A-roll. |

The requested change stays in the note text. The helper does not interpret editing instructions, identify words, find replacement footage or judge whether the new context makes sense. Picture and voice anchors can disagree when an edit uses a separate voice track. Listen before changing speech.

## Local plan and command

The local editing agent prepares a UTF-8 JSON plan. Use absolute paths for the plan and receipts. Each receipt identifies its export through its own `output` path, so that export must still be available there. Source camera files may have moved or been removed; their paths are only labels inside the receipt and are never opened.

```json
{
  "version": 1,
  "reviewed": {
    "receipt_path": "/Users/creator/Desktop/shoot/UndrDog Ads/V1.mp4.json",
    "receipt_sha256": "<exact lowercase SHA-256 of V1 receipt bytes>",
    "output_sha256": "<exact lowercase SHA-256 of the V1 export>"
  },
  "current": {
    "receipt_path": "/Users/creator/Desktop/shoot/UndrDog Ads/V3.mp4.json",
    "receipt_sha256": "<exact lowercase SHA-256 of V3 receipt bytes>",
    "output_sha256": "<exact lowercase SHA-256 of the V3 export>"
  },
  "notes": [
    {
      "id": "note-1",
      "text": "Use B-roll of the tee spinning at this point in my delivery.",
      "at": "0:05",
      "anchor": "a_roll"
    },
    {
      "id": "note-2",
      "text": "Tighten this pause.",
      "at": 1.8,
      "end": 2.4,
      "anchor": "voice"
    }
  ]
}
```

Replace every fingerprint placeholder with the actual 64-character lowercase SHA-256. On Windows, use escaped backslashes or forward slashes in JSON paths, such as `C:/Users/creator/Desktop/shoot/UndrDog Ads/V1.mp4.json`.

```text
python map_revisions.py --plan /absolute/path/revision-notes.json
```

The command prints one JSON result. There is no save, approve, upload or edit command. If the editing agent keeps the result, it should save it in the creator's local work folder and keep the note text private.

## Timestamps and split ranges

`at` accepts a nonnegative finite number of seconds, `M:SS`, or `H:MM:SS`; strings may include one to three decimal places on the seconds. Examples: `5`, `"0:05.250"`, `"1:02:03.500"`. Shorthand such as `:014` must be clarified before creating the plan. The original value and note text are preserved in the result.

Adding `end` makes a half-open range. The start is included and the end is excluded. A range crossing several cuts is returned as separate fragments, in the order those moments appeared in the viewed version. A fragment may have moved earlier, moved later, disappeared, or have more than one possible occurrence. Do not combine disjoint fragments into one larger time range; that could include footage the creator did not reference.

A point exactly at a cut or an anchor's ending boundary is unresolved. This includes a point inside a viewed shot that lands on an internal cut in the current export. The result shows the actual shots before and after that current cut, even if they came from different files or distant source times. The editor must choose the intended placement. A range ending at a cut remains half-open and does not include the following shot. An explicit end-card anchor at the start of the card can map to source time zero. The end of the video is exclusive and is never extrapolated into later footage.

End-card picture is frame-conformed by the renderer. The mapper limits source correspondence to both the recorded card duration and its encoded picture duration. A rounded held frame beyond the original card time, or trailing audio/container padding, receives no invented source-time match.

## Result contract

A successful operation returns `ok: true`, `status: "revision_map_needs_review"`, and `tool_version`. This means the mapping calculation completed, even if some or all notes remain unresolved.

Each note retains `id`, `text`, `anchor`, `at`, and optional `end`. Parsed seconds are in `at_s` and optional `end_s`. Its `status` describes how much of the note mapped.

| Note status | Meaning |
|---|---|
| `mapped` | Every fragment has exactly one recorded current occurrence. Context still needs review. |
| `partial` | At least one fragment maps uniquely and at least one remains unresolved. |
| `unresolved` | No fragment maps uniquely. |

Each `fragments` entry contains a `reviewed` point or range, optional `source` identity, and a `candidates` array. Points have `start`; ranges have `start` and `end`. Source identities contain `sha256`, `stream_index`, and the source point/range. Candidate entries contain current-export timestamps and `range_index` in the corresponding current anchor table. For a separate voice track or end card, that index is zero. Embedded voice uses the A-roll range index.

| Fragment status | Meaning |
|---|---|
| `mapped` | Exactly one candidate matches source bytes, selected stream and source time. |
| `removed` | The source identity exists in that current anchor, but the referenced time does not. |
| `unmatched_source` | The source identity is absent from that current anchor. A proxy, re-encoded file or different recording is not assumed equivalent. |
| `ambiguous` | More than one current occurrence matches. All candidates remain listed. |
| `outside_anchor` | The viewed time does not contain the requested anchor, or is outside its recorded picture/source coverage. A `reason` explains the gap. |
| `boundary` | A point falls on a cut or an anchor's ending edge. Main candidates are empty; `boundary_contexts` retain the available before/after advice. |

For a current-cut boundary, each context has `context_only: true`, the actual adjacent shot's `source`, and its `current` timestamp/range index. The `occurrence` field groups contexts around the matching candidate that led to that cut. A neighbor's source is shown to explain the cut; it is not another claimed match to the note. If repeated source footage produces both a cut-boundary occurrence and an ordinary occurrence, the latter is retained with `side: "at"`. It is an unambiguous occurrence within that group, while the note still has multiple choices overall. No occurrence or cut side is selected automatically. An absent neighbor is shown as `outside_anchor` with no candidates.

`summary` counts mapped, partial and unresolved notes. Every result and note has `review_required: true`; `edits_applied` is always false. Warnings call out B-roll coverage, layout changes, separate voice tracks, overlays and unresolved timing. They are metadata-based warnings, not claims that frames were watched or audio was heard.

`plan_sha256` identifies the exact input bytes. `reviewed` and `current` retain their receipt and export fingerprints. `report_sha256` fingerprints the result before that field is added. It uses SHA-256 of `undrdog-revision-map-v1\n` followed by UTF-8 JSON with sorted keys, compact separators, literal Unicode and finite numbers. It identifies this local report; it is not an approval token or a server signature.

Errors return `ok: false`, `status: "revision_map_failed"`, and `error: {code, message}`, with exit code 2. Messages describe the problem without echoing note text, media paths or file contents. An unavailable original camera file is not an error because it is never opened. A missing or changed selected export or receipt is an error.

## Evidence and limits

The helper checks the exact plan, both receipts and both exports again before returning. Receipts must describe successful renderer output with consistent source ranges, selected stream indices, body/end-card timing and recorded machine checks. Duplicate JSON keys, malformed ranges, boolean stream indices and nonfinite numbers are rejected. Selected input paths must be ordinary absolute local files without traversal, symlinks, reparse points, UNC/device paths or Windows alternate streams.

Across versions, matching uses recorded source SHA-256 plus the appropriate video or audio stream index and source time. Filenames and paths never establish a cross-version match. Identical bytes under two source paths can create two valid current candidates. The helper reports that ambiguity instead of selecting the first occurrence.

The result states its local evidence boundary. `source_identity_basis` is `"recorded_receipts"` and `source_files_revalidated` is false. The helper does not decode video or authenticate who created a receipt. A receipt and export whose fingerprints agree do not prove original-source authenticity, spoken-word alignment, visual quality or creator approval. “Reviewed” means the version used for the creator's feedback; it may still be an unapproved preview.

One plan supports 1 to 100 notes, 80-character unique note IDs, 2,000 characters per note, 256 KiB of plan JSON, 2 MiB per receipt and 400 picture ranges per layer. JSON depth, result size, fragment/candidate counts and file-hashing work are bounded. Each selected file must be at most 16 GiB; hashing has a ten-minute limit per pass. Large exports take time to read twice even though no render or transcription runs. Split a large note batch if its mapping exceeds the result limit.

The mapper handles the renderer's ordinary linear source spans. It does not infer matches across changed file bytes, different streams, retiming, missing provenance or an unrelated editor's timeline. The local editing agent must clarify those cases and verify any resulting revision separately.
