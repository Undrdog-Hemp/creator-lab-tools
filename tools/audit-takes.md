# Find repeated lines before choosing a take

`audit_takes.py` checks candidate takes for the mistakes one transcription pass hides, and measures where speech starts and stops from the audio itself. This is release `2026-11-19.1`.

It runs with Python 3.9 or later and the standard library. It reads the prepared `speech.wav` from `prepare_media.py` without changing it, writes only into a new output folder, makes no network requests and installs nothing. FFmpeg is not needed for this helper. Audio, windows and transcripts stay on the creator's computer.

## Why one pass is not enough

A transcription engine reading a long take tends to tidy it. In the 18 November test edit, one pass reported a take as "And the cotton gives it that softness." The audio says "And the cotton gives" twice: a false start, then the line. The check could not fail, so the edit was built on that take, rebuilt when the repeat was heard, and rebuilt again for three other lines with the same problem.

Short windows fix this. Each window holds only a couple of seconds of speech, so the engine has nothing to merge. The helper stitches the window text back together in order and looks for a run of words that appears twice.

The same edit also showed that transcription word timestamps make poor cut points. Word starts run late on soft sounds such as f, s and th, so a cut placed on them clips the word. This helper measures speech from the waveform instead, using the house thresholds from `undrdog-lane14-pause-cuts-checked-against-audio`: 20 ms frames, speech above the take's noise floor + 9 dB, and cut edges 30 ms clear of speech.

## Creator flow

1. Prepare media with `prepare_media.py` and run the first transcription pass as usual to find the script sections and candidate takes.
2. Run `windows` with one `--range` per candidate take.
3. Transcribe every WAV in the reported `windows_dir` with the verified local engine, in one batch so the model loads once. Write `<name>.txt` or the engine's JSON beside each WAV.
4. Run `audit`. Fix or explain every repeat, restart and filler before choosing takes and timing the edit.
5. Cut at the reported `cut_in` and `cut_out` edges. Listen to every join.

## Commands

```text
python <absolute-path-to-audit_takes.py> windows --audio <absolute-run-work-dir>/<job>/speech.wav --out-dir <new-absolute-folder> --range 148:160 --range 300:316
python <absolute-path-to-audit_takes.py> audit --plan <new-absolute-folder>/plan.json
```

Ranges are seconds in the source, written `START:END`. Give each candidate take a few seconds of lead-in so the attempt before it is included. Without `--range`, the whole file is audited, which surfaces every retake of every line but takes several times longer (see the proof below). `--window` sets the target window length (default 2.5 seconds, allowed 1.25 to 6).

### Transcribing the windows

Use the engine already verified during setup, with the same explicit model. Any of these outputs is read:

| Engine | Output beside each `rNN-wNNN.wav` |
|---|---|
| OpenAI Whisper | `python -m whisper <all window WAVs> --model <model> --language en --output_format json --output_dir <windows_dir>` |
| whisper.cpp | `whisper-cli -m <model.bin> -l en -oj <window.wav>` per file, or its batch form |
| faster-whisper or any other | a UTF-8 `<name>.txt` holding that window's text |

Do not pass previous-window text as a prompt (`condition_on_previous_text` or similar). Each window must stand alone, or the engine can carry a phrase across and hide the repeat again.

## What the windows step does

- Measures the level of every 20 ms frame and estimates the room's noise floor from the quietest 10% of frames. Speech is anything above the floor + 9 dB. Dips under 0.25 s stay inside one speech segment; blips under 0.10 s are ignored as clicks.
- Groups speech into spans separated by at least 1.0 s of silence. **Silence is never sent to transcription**: engines invent text such as "thanks for watching" on silent audio. A span with under 0.30 s of sound (a breath or bump) is skipped and listed under `skipped_short_sounds`, not dropped silently.
- Splits each span into non-overlapping windows near the target length, moving each edge to the quietest frame within 0.5 s so words are rarely cut in half. An edge that still lands in speech is marked `edge_in_speech`.
- Writes `plan.json` with the speech segments, suggested `cut_in`/`cut_out` edges, every interior pause (pauses over 0.60 s are marked `long`, the Lane 6 bar) and the window list.

## What the audit step reports

| Field | Meaning |
|---|---|
| `status` | `needs_review` when anything was found, `unverified` when a window has no transcript or `speech.wav` changed since the windows step, `no_repeats_found` otherwise. Nothing is ever reported as approved. |
| `repeats` | Word runs of three or more that appear twice (`repeat`); two-word runs said back to back (`restart`, as in "and the, and the cotton"); and runs of four or more that match except for one interior word (`near_repeat`, with both readings), which catches a false start the engine misheard. Each copy carries the window time span it came from. |
| `set_aside_stock_text` | Windows whose whole text was stock noise transcription ("thanks for watching", "thank you", "you"), left out of the stitched text. |
| `fillers` | um, uh, erm and similar, with their window span. |
| `long_pauses` | Interior pauses over 0.60 s. |
| `speech` | Waveform-measured speech segments and their suggested cut edges. |
| `windows_split_in_speech_at` | Window edges that fell inside speech; check those spots by ear. |

The report is printed and also saved as `audit.json` next to the plan.

## What it does not do

It does not choose a take, judge delivery, edit or render anything, or prove that a join sounds natural. A clean audit means no repeated word run was found in the window text. Listening review is still required, and `qa_cuts` still runs on the finished export.

## Proof on real footage

Source: `10_21_26-1-undrdog-blanktee.mov`, the 9:29.89 iPhone take used for the 18 November test edit. Engine: faster-whisper, int8 on CPU (Apple silicon), each window transcribed on its own. The windows and audit steps themselves take under half a second each.

**The cotton line** (range `148:160`), medium model: two speech windows. Stitched text: "and the cotton gives you that and the cotton gives it that softness". Reported `repeat`: "and the cotton gives", first copy near 153.71–156.13 s, second near 156.13–158.67 s. The waveform puts the clean take at 156.56–158.52 s (cut 156.53–158.55). The one-pass transcript from the test edit had shown only the clean line.

**All 14 lines of the delivered ad**, each audited as one candidate range starting about 8 s before the line used, so earlier attempts are included:

| Model | Windows | Transcription | Ranges flagged | Cotton line |
|---|---|---|---|---|
| `medium` | 53 | 218 s | 13 of 14 | `repeat` "and the cotton gives" |
| `small` | 53 | 78 s | 13 of 14 | `near_repeat` "and the kind gives" / "and the cotton gives" |

Both models flag the same 13 ranges; the one clean range is the only line he said once. The `small` model misheard the first attempt's "cotton" as "kind", which is why near repeats exist: one misheard word must not hide a false start. Use the model verified during setup; `small` is about 2.8 times faster here.

**The whole file**, medium model: 146 windows, 9 min 47 s. That surfaces every retake in the shoot, but it is too slow to run routinely. Audit candidate ranges instead.

**Stock text on noise.** With silence included, the cotton range produced "thanks for watching thank you". After windows were limited to measured speech, 22 of the whole file's 146 windows still contained only a breath or room noise and came back as "thanks for watching" or "thank you". A window whose entire text is one of these stock phrases is set aside and listed under `set_aside_stock_text`; it is never stitched into the transcript, where it formed false repeats.
