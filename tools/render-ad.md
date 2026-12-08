# Local Creator Lab renderer

`render_ad.py` version **2026-11-18.7** composes an already approved local edit
plan. It renders Talking head, Green screen and Split screen with the original
voice or an explicitly supplied edited voice track, optional music, Organic or
Karaoke captions, an optional opening headline and the supplied full-screen
product end card. It does not select takes, transcribe speech, decide licensing
or verify that an end card belongs to the product.

Download this helper and check its SHA-256 against `manifest.json`. For text,
download and verify `motion-graphics-code.zip`, then use the font at
`motion-graphics-code/knowledge/reference-code/web/assets/Montserrat-ExtraBold.ttf`
inside its extracted folder. The archive includes the font licence. The helper
checks the actual font identity, libass font selection and rendered text sizes;
it fails instead of substituting a different face.

## Run locally

Python 3.9 or newer and FFmpeg/ffprobe are required. Requested text needs FFmpeg
with the `ass` filter. No dependency, model or asset is installed or fetched by
the renderer. Ordinary-background person mode also needs the separately checked
runtime/model described in `person-setup.md`. Images and video are processed
locally; that optional MediaPipe dependency may send performance/utilization
metrics and supplies no supported opt-out here. Do not describe this mode as
enforced offline or telemetry-free. Paths and media are not sent to the MCP.

After `media_setup.py` verifies a build, set its `UNDRDOG_FFMPEG_DIR` for the
local preparation/render subprocesses and prepend that directory to their
existing PATH for transcription. The selected directory must contain both
executables. An invalid explicit selection fails instead of falling back to
another build. No shell profile or permanent system PATH change is required.

```text
python render_ad.py --plan <absolute-plan.json> --output <absolute-new-ad.mp4>
python render_ad.py --plan <absolute-plan.json> --output <absolute-sample.mp4> --preview
```

Use a short approved plan for a quick sample. `--preview` runs the same
1080×1920 composition and downsizes the final picture to 360×640. Both use
30 fps, H.264, BT.709, AAC 48 kHz, and the same timing, text, keying and audio
logic. Preview is not a different editor or a complete visual acceptance test.
Final delivery is 1080×1920. The encoder uses CRF 18, high profile and a
20 Mbps ceiling with a 40 Mbps buffer.

The output folder must already exist. Use a new filename for every revision.
Existing videos, receipts and selected original media are never replaced.
Successful output has a sibling `<output>.mp4.json` receipt. Failure returns
JSON with `ok: false`, a nonzero exit code and no published video.

## Version 1 plan

All fields are strict: unsupported fields are rejected. Paths are absolute
regular files. JSON is limited to 1 MiB. Example timings are illustrative;
replace them with the accepted edit and measured speech boundaries.

```json
{
  "version": 1,
  "layout": "talking_head",
  "a_roll": [
    {"path": "/Users/creator/shoot/prepared.mp4", "source_in": 0, "source_out": 3, "output_in": 0}
  ],
  "broll": [
    {"path": "/Users/creator/selected-proof.mp4", "source_in": 2, "source_out": 3, "output_in": 1}
  ],
  "captions": {"style": "off"},
  "headline": {"mode": "off"},
  "motion_graphics": {"preference": "simple", "resolved": "simple"},
  "end_card": {"path": "/Users/creator/approved-product-end-card.mp4"}
}
```

| Field | Contract |
|---|---|
| `version` | Integer `1`. |
| `layout` | `talking_head`, `green_screen` or `split_screen`. |
| `a_roll` | Approved source ranges in output order. Each has `path`, `source_in`, `source_out`, `output_in`. Output starts at zero and is contiguous. Distinct nonoverlapping source ranges may be reordered only when the creator approved that version; the renderer does not choose an opening. |
| `broll` | Same range shape. Talking-head cutaways replace the picture while the creator's voice continues. Green/split screen require contiguous B-roll covering the complete body. B-roll audio is ignored. |
| `focal_x`, `focal_y` | Optional on picture ranges, normalized `0`–`1`, default `0.5`. These choose the cover crop's position; select a framing that retains the face/product. |
| `voice_track` | Optional `{ "path": "…", "source_in": 0 }`. A previously approved edited voice track aligned to body time zero. Otherwise audio comes from each A-roll source range. No transcription, speech cleanup or voice normalization is performed. |
| `music` | Optional `{ "path": "…", "source_in": 0, "gain_db": -18 }`. Explicit finite gain from `-60` to `0` dB. The selected track must cover the body without looping. No music means omit this field. |
| `captions` | `{ "style": "off" }`, or the measured caption object below. Off must not carry active cards. |
| `headline` | `{ "mode": "off" }`, or `{ "mode": "on", "text": "FOUR TO TEN APPROVED WORDS", "start": 0, "end": 2 }`. Off cannot carry an active text interval. |
| `motion_graphics` | Optional declared preference and resolved choice; see below. Simple permits the separately requested captions and headline, but no extra overlays. Light and more each require at least one composed overlay. |
| `font_file` | Explicit path to the supplied Montserrat ExtraBold TTF, required only if captions or headline are on. |
| `green_screen` | Required only for the green-screen layout; see below. |
| `overlays` | Optional nonoverlapping range list for full-canvas motion graphics with real transparency. Same source/output fields as B-roll. Local alpha-channel video only; an alpha format with no actual transparency is rejected. Overlay audio is ignored. |
| `end_card` | `{ "path": "…" }` for the complete, exact approved product card supplied through the MCP. A 9:16 card is required; the helper never crops it into a replacement. |

Each picture duration (`source_out - source_in`) and output position must land
on the 30 fps frame grid. Source in-points can use the approved measured
fractional time. The renderer rejects ambiguous frame rounding instead of
extending approved source bounds. Body duration is limited to ten minutes.
Source ranges cannot exceed their selected streams. The first non-attached
video stream and first audio stream are explicitly selected and their indexes
are recorded; container default flags do not switch the render or audio
measurement to another stream. If a different track is wanted, prepare that
approved track as a separate source. Bounds use per-stream duration, timing
units or the selected Matroska stream's end-time tag after its positive start
offset. Unknown stream duration fails; the container's longer duration cannot
authorize extra footage. A-roll source audio/video
start offsets must agree within 2 ms; otherwise prepare and verify a
synchronized source or supply the approved aligned voice track. The renderer
does not silently move audio to conceal an offset.

The original end-card picture runs after the entire body, with its own audio.
Creator panels, B-roll, motion overlays, headline and speech captions end
before the card. Music fades out in the body and does not change the card's
approved mix. A shorter card soundtrack is padded with silence; a soundtrack
that materially outlasts its picture, or has a different stream start offset,
requires a corrected approved card. Final cadence can conform the last frame
to the closest 30 fps boundary; that count is checked and recorded.

## Motion-graphics choice

Carry the creator's preflight answer into `motion_graphics.preference` as
`simple`, `light`, `more` or `choose`. Set `resolved` to `simple`, `light` or
`more`. An explicit preference must match the resolved choice. For Choose for
me, decide before rendering and include a short reason. For example,

```json
{
  "preference": "choose",
  "resolved": "light",
  "reason": "One brief callout supports the demonstrated detail."
}
```

This is the complete `motion_graphics` object. `reason` is required for
`choose` and optional for the other preferences. When present, it must contain
1 to 300 characters, without surrounding whitespace or control characters.
Choose for me can resolve to simple when the footage needs no extra effects.

Simple rejects every extra `overlays` entry. It still renders the requested
Organic or Karaoke captions and opening headline. Light and more each require
at least one valid alpha overlay in the approved plan; choosing either does
not generate an effect automatically. Neither choice enables captions, a
headline or music that the creator turned off.

The helper checks declared overlays and their transparency. Creative intensity
and effects already baked into a source need local review. Watch the render to
decide whether it matches light or more and keeps the creator/product visible.
The receipt records the preference, resolved choice, any reason and overlay
count, with intensity `unverified` and review still required. Older plans that
omit `motion_graphics` retain their existing behavior and record this field as
`null`; absence does not mean the creator chose simple.

## Measured captions and headline placement

```json
{
  "style": "karaoke",
  "timings_measured": true,
  "cards": [
    {
      "start": 2.0,
      "end": 2.8,
      "words": [
        {"text": "REAL", "start": 2.0, "end": 2.4},
        {"text": "FOOTAGE", "start": 2.4, "end": 2.8}
      ]
    }
  ]
}
```

Cards contain one to five proofread words. All times refer to the approved
**output body**, not the original recording. Words must be measured, ordered,
nonoverlapping and inside their card. Cards cannot overlap one another or the
end card. `timings_measured` records the editor's assertion; the renderer
cannot verify it from audio. Organic displays the whole card without a word
highlight. Karaoke highlights only the word during its supplied interval;
gaps carry the plain card. Copy is never rewritten or retranscribed.

Headlines need four to ten approved uppercase words, at most two intentional
lines (a JSON `\n` is allowed), and a readable hold. `UndrDog.com` keeps its
canonical case. The opening starts by 0.5 seconds; select its end from the
actual first setup change. The last 0.3 seconds fade out. Text that exceeds
85% width is rejected for a rewrite/rebreak, never silently shrunk. The
actual rendered headline cap height must meet the 3.2% canvas-height floor.
Copy strategy, supported claims and the headline-to-footage relationship
remain the editor's responsibility and must pass the bundled headline rules.

Talking head and Green screen keep captions center-aligned at 55% height.
The headline's box starts 5% canvas height below the lowest measured caption
pixel, including outlines and shadows; when captions are off, an unburned
reference band supplies that measurement. Its bottom stays above 90% height.

Split-screen caption and headline alignment anchors are exactly **(540, 960)**
on the complete 1080×1920 canvas. The headline clears before captions begin;
overlapping intervals fail. Do not hide captions automatically: the accepted
plan must record any opening caption interval replaced by the headline.
The receipt includes logical anchors and measured visible bounds separately;
glyph bearings/shadows can make ink bounds slightly asymmetric around a
centered typographic anchor.

## Green screen from ordinary footage

For an ordinary room background, first download and verify `person_setup.py`
and read `person-setup.md`. Show its installation preview and obtain approval
for any new local environment/model. Reuse its `check` result on later runs.
Run this renderer with the returned `runtime_python`, preserving the verified
`UNDRDOG_FFMPEG_DIR`, and supply:

```json
{
  "mode": "person",
  "model_path": "/Users/creator/local-models/selfie_segmenter.tflite"
}
```

This is the complete `green_screen` object for person mode. Do not combine it
with chromakey settings. A missing or different runtime/model fails without
silently switching layouts. The pinned model and MediaPipe runtime are separate
from the motion archive; no HQ access or service account is required.

First render a short approved sample containing the creator's hair, clothing,
hands and movement. Inspect it before processing the full edit. This small
person-segmentation model can struggle with thin features, low light, motion
blur and fast movement. It does not guarantee clean mattes or temporal stability.
Use another approved approach when the preview is poor; do not report success
from a process exit code or change the creator's chosen layout automatically.

The model processes every frame of only the approved A-roll ranges. Masks use
the same cover crop and 30 fps cadence as the picture, at 360x640 before scaling
to the final canvas. Each cut starts a new model session. Temporary lossless
masks are frame-count checked, applied only to the body and removed with the
render scratch directory. Original sources, selected voice and full end card
remain unchanged. Model identity, source hashes/ranges, mask frame counts and
separate segmentation time appear in `person_segmentation`; quality remains
`unverified` and the output remains `rendered_needs_review`.

This implementation has no speed claim. Model processing adds work; compare
actual short samples on the creator's machine. `--preview` retains the same
mask process and downsizes the composed picture at the end. Native inference
runs in a separate process with a 60-second startup limit and 60-second limit
per frame; each range also has an overall processing limit. Timeout or failure
stops the render and publishes no video.

## Physical green screen and overlays

```json
{
  "color": "0x00FF00",
  "similarity": 0.15,
  "blend": 0.05,
  "physical_backdrop_confirmed": true
}
```

The physical-keying option requires actual keyable backdrop footage. The helper checks the
top/side borders at three times in every selected creator range and refuses
unkeyable sources. It keeps the keyed creator in front of B-roll for the whole
body. These settings select chromakey; ordinary footage uses person mode above. Background
checks do not prove clean hair/clothing edges; inspect an actual sample and
adjust the approved key settings. No automatic style substitution occurs.

Optional motion overlays come from the separately bundled current motion
toolkit, rendered locally with its craft and review rules. The helper accepts
the completed alpha video; it does not create effects from a free-form prompt.
The supplied interval needs visible pixels and real transparency. Review the
entire overlay interval, since a sampled alpha check does not establish every
frame. No overlay survives into the end card.

## Evidence and remaining review

The JSON receipt binds the original plan bytes, input hashes, approved
source/output ranges, measured text bounds, key/alpha samples, optional person
model processing, any declared motion-graphics choice and output hash.
It checks decoding, dimensions, cadence, decoded frame count and duration,
and verifies the sources and plan did not change while rendering. Stage times
separate probe/validation, text/key/audio preparation, encoding and final
verification/publication; `render_seconds` is encoding time only.

Music gain is measured against the selected voice; subtracting 18 dB from an
arbitrary music file does not guarantee it is 18 dB under speech. The receipt
records measured relative level and flags an adjustment review outside a
2 dB tolerance of the -18 dB target. This check is an average-level guide,
not an intelligibility or loudness approval. Listen to the complete mix and
measure final LUFS/true peak before delivery. The helper applies no surprise
voice normalization or automatic limiter.

Success remains `rendered_needs_review`. Review actual frames, crop/face and
product visibility, text legibility/contrast, headline transition, matte edges,
speech boundaries and sync, audio levels, and the correct registered full-screen
end card. The helper never turns an assertion or synthetic test into a creator
quality approval. Preserve the creator's originals and the viewed export while
making revisions with new output names.
