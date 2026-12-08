# Save clean A-roll for future ads

`save_aroll.py` version **2026-11-19.1** exports selected source ranges from
reviewed Creator Lab edits into a new local shoot folder. It uses the original
camera picture and embedded voice, including talking that was covered by B-roll
in the ad. It adds no captions, headline, music, graphics, layout, background
removal or end card. Existing background sound in the camera recording remains.

Ask **Would you like to save your A-roll clips for future ads?** after requested
revisions and selected variations. On Yes, ask where to save them and show the
exact proposed clips. Offer a new shoot folder inside `UndrDog A-Roll/`, beside
`UndrDog Ads/`. A No makes no copies. No answer leaves saving unresolved.

This helper requires Python 3.9 or newer and the FFmpeg/ffprobe build checked by
media setup. Verify its download against the current helper manifest. Reuse the
selected `UNDRDOG_FFMPEG_DIR` for this process. It installs nothing, makes no
network requests and uploads no media, transcripts, paths or index. No HQ
workspace or service credential is required.

The selected directory must contain both actual executables. PATH discovery
also requires a pair in one local directory and rejects redirected binaries.
If a package manager exposes only shortcuts or symlinks on PATH, use the actual
paired directory returned by media setup; do not change a shell profile.

## Preview the exact selection

The local editing agent prepares the version 1 plan below from the accepted
renderer receipts. It must review the original camera voice with the creator.
An ad may use a separate edited voice track; that track is deliberately excluded
from reusable camera clips. The preview warns when this choice changes the
voice heard in the ad. Missing or misaligned camera audio stops the export.

```text
python save_aroll.py preview --plan ABS_PLAN_JSON
```

Preview reads the selected files and checks their identities and media timing.
It creates no library or durable output. It returns `aroll_preview`, the exact
`reviewed_sha256`, destination, product, source ranges, transcripts when supplied,
revision references, picture dimensions, cadence and frame-boundary notices.
Show these details to the creator before approval. The fingerprint binds the
exact plan bytes, receipts, reviewed exports, source identities and destination.
It is an integrity check, not proof of a human click or a signed receipt.

```json
{
  "version": 1,
  "revisions": [
    {
      "receipt_path": "/Users/creator/shoot/UndrDog Ads/accepted.mp4.json",
      "receipt_sha256": "REPLACE_WITH_64_LOWERCASE_HEX_CHARACTERS",
      "reviewed_output_sha256": "REPLACE_WITH_64_LOWERCASE_HEX_CHARACTERS"
    }
  ],
  "destination_dir": "/Users/creator/shoot/UndrDog A-Roll/new-shoot",
  "product": "Blank Tee",
  "audio_policy": "original_camera",
  "original_camera_voice_reviewed": true,
  "clips": [
    {"revision_index": 0, "a_roll_index": 0, "transcript": "The approved spoken words."},
    {"revision_index": 0, "a_roll_index": 2}
  ]
}
```

The sample fingerprints must be replaced with measured hashes. All objects
have strict fields. The plan and each receipt are limited to 2 MiB; duplicate
keys, invalid Unicode and nonfinite numbers are refused.

| Field | Meaning |
|---|---|
| `version` | Integer `1`. |
| `revisions` | One to twenty exact successful `render_ad.py` receipts. Every receipt hash, reviewed export hash and referenced source hash is checked. A receipt's machine checks do not establish human acceptance. |
| `destination_dir` | A new absolute local shoot folder whose parent already exists. Use a durable location outside work, finished ads and plugin/helper directories. |
| `product` | Approved product name, at most 160 plain-text characters. |
| `audio_policy` | Exactly `original_camera`. |
| `original_camera_voice_reviewed` | Explicit `true` only after the original camera voice has been reviewed. This records the caller's assertion. |
| `clips` | One to four hundred selections. Each `revision_index` selects a receipt, and `a_roll_index` selects one whole range from its `source_map.a_roll`. Both indexes start at zero. Omit unwanted ranges. One save may contain up to two hours of unique ranges. |
| `transcript` | Optional plain text up to 8000 characters per selection. Supplied by the editor; this helper does not transcribe or verify the words. |
| `original_source` | Optional reviewed original replacement for a working source, with the exact shape below. |

Identical original-file hashes and source in/out ranges are saved once, while
all selected revision references remain in the index. Reordered versions can
therefore reuse one saved clip. Conflicting transcripts for an identical range
must be resolved before approval. Partly overlapping ranges remain separate;
the helper does not merge takes or extend them through rejected speech.

If a receipt refers to a working proxy, the editor can explicitly select a
same-time original for that one clip:

```json
{
  "revision_index": 0,
  "a_roll_index": 0,
  "original_source": {
    "path": "/Users/creator/shoot/camera-original.MOV",
    "sha256": "REPLACE_WITH_64_LOWERCASE_HEX_CHARACTERS",
    "same_time_mapping_reviewed": true
  }
}
```

The helper copies the receipt's source in/out times exactly and checks the
replacement's bytes, picture, embedded audio and bounds. The editor must have
verified that those times mean the same moments in both files. This assertion
is recorded as `caller_reviewed_same_time`; the helper does not prove their
content matches or infer an offset. A finished reviewed ad cannot be selected
as the clean source.

## Approve and save

After the creator approves the displayed clips, original voice and destination:

```text
python save_aroll.py save --plan ABS_PLAN_JSON --reviewed-sha256 HASH_FROM_PREVIEW --approve
```

Any changed plan, input identity or destination requires another preview and
approval. The destination is reserved exclusively; an existing folder is
refused, even if empty. Originals, receipts and delivered ads are never altered.

The helper writes separate `clip-001.mp4`, `clip-002.mp4` files and publishes
`index.json` only after every saved clip passes the checks. It returns
`aroll_saved_needs_review`, the index path/hash, clip count, measured stage times
and the outstanding human review. A nonzero exit or a folder without the final
index is not a completed library. A failure can leave an incomplete newly
reserved folder for inspection; retry in a new folder. No cleanup is performed.

The durable index includes relative saved-clip filenames, their SHA-256 hashes,
source paths/hashes/ranges, selected stream indexes, transcripts when supplied,
product and accepted revision identities. It also records source-to-original
assertions, measured picture/audio properties, frame quantization, encoding
settings, unchanged input identities and the exact approved fingerprint.
The saved files are self-contained and play without the originals or work
folder. Preserve the index alongside them; it contains private local paths.

## What is preserved and checked

The export keeps source display dimensions and verified constant cadence.
It does not crop, resize or force the ad's 30 fps. Common 90-degree phone
orientation is applied to the pixels while retaining the displayed portrait
geometry. The original mono/stereo camera audio keeps its sample rate and
channel count. H.264 CRF 18 and AAC 192 kbps are new encodes, not bit-perfect
copies. No speech cleanup, normalization or substitute voice is applied.

Fractional speech cuts do not always fall on a video frame. Only decoded frames
whose source timestamps are inside the approved interval are retained. The
audio uses the exact interval, subject to audio sample precision. The first
picture can follow the audio start by less than one source frame; the index
records `first_frame_offset_s` and checks every retained frame timestamp.
Both the video track and MP4 movie/edit-list timing explicitly use microsecond
units so older FFmpeg builds cannot round that offset to milliseconds.
The preview also shows `expected_picture_end_s` and `expected_tail_hold_s`.
The final retained frame's normal display hold can extend beyond the selected
audio interval by less than one source frame. The saved picture and container
end are checked against that preview, allowing only timestamp precision. No
earlier frame or rejected speech is inserted to hide this quantization.

This version supports bounded constant-rate 8-bit SDR `yuv420p` sources with
square pixels and ordinary right-angle orientation. Variable cadence, HDR,
other pixel formats, changing dimensions, unusual rotation, non-square pixels
or unsupported audio layouts fail explicitly. Use a separately reviewed
preservation workflow for those sources; do not silently convert them or claim
the original was preserved. The frame inspection is bounded for long files.

The helper fully decodes every output and verifies dimensions, frame count,
frame timestamps, audio timing/rate/channels and hashes. It checks selected
inputs again before publishing the index. Subprocesses have time limits and
bounded diagnostics, with process-tree termination on timeout. Paths reject
parent traversal, symlinks/reparse redirects, network shares, Windows device
namespaces and alternate data streams. New libraries have private permissions.

Watch and listen to every saved clip before treating reuse as complete. Confirm
the intended take, natural word boundaries, original voice, sync and transcript.
Those human checks remain required even when all machine checks pass. Do not
delete originals, earlier edits or work that another run still needs.

Timing behavior follows the official [FFmpeg frame-rate and timestamp options](https://ffmpeg.org/ffmpeg.html#Advanced-options).
The preview and index distinguish machine checks from the creator's approval.
