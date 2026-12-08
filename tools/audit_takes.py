#!/usr/bin/env python3
"""Local take audit: speech boundaries from the waveform, and repeats a single
transcription pass hides.

Python 3.9+, standard library only. Reads the prepared 16-bit PCM speech.wav
from prepare_media.py; never changes it, never uploads, never installs software.

Two steps, with the creator's own verified transcription engine in between:

  windows  Measures speech and pauses from the waveform (20 ms frames; speech
           is above the take's noise floor + 9 dB) and writes short,
           non-overlapping window WAVs for each candidate range. Window edges
           snap to the quietest nearby frame so words are rarely split.
  audit    Reads one transcript per window, stitches them in order, and flags
           repeated word runs, restarts and filler. A repeat cannot hide across
           a short window boundary the way it can inside one long pass.

Results locate problems; they do not approve joins. Listening stays required.
See audit-takes.md for the versioned contract.
"""

import argparse
from array import array
import hashlib
import json
import math
from operator import mul
import os
from pathlib import Path
import re
import sys
import wave

VERSION = "2026-11-19.1"

FRAME_S = 0.020          # analysis frame
SPEECH_OVER_FLOOR_DB = 9.0
FLOOR_PERCENTILE = 0.10  # quietest 10% of frames estimate the room
MIN_SILENCE_S = 0.25     # shorter dips stay inside one speech segment
MIN_SPEECH_S = 0.10      # shorter blips are clicks, not words
CUT_CLEARANCE_S = 0.030  # suggested cut edges sit this far outside speech
LONG_PAUSE_S = 0.60      # Lane 6 bar: longer interior gaps need a reason or a trim
DEFAULT_WINDOW_S = 2.5
SNAP_RADIUS_S = 0.5
MIN_LAST_WINDOW_S = 0.8
SPAN_GAP_S = 1.0         # longer silences split windows into separate speech spans
SPAN_PAD_S = 0.15        # room either side of a span so first/last words stay whole
MIN_SPAN_SPEECH_S = 0.30
MIN_REPEAT_WORDS = 3
NEAR_REPEAT_MIN_WORDS = 4  # with exactly one interior word different
FILLERS = frozenset({"um", "umm", "uh", "uhh", "uhm", "erm", "er", "ah", "hmm", "mm", "mhm"})
# Stock text Whisper-family engines produce for breaths and room noise. A window
# whose whole text is made only of these is set aside and reported, never
# stitched in: on the 18 Nov footage they formed false "thanks for watching"
# repeats. A real "thank you" inside other speech is untouched.
STOCK_PHRASES = (
    ("thank", "you", "so", "much", "for", "watching"), ("thank", "you", "for", "watching"),
    ("thanks", "for", "watching"), ("please", "subscribe"), ("thank", "you"), ("thanks",),
    ("bye",), ("you",), ("subscribe",),
)


class AuditError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def require(condition, code, message):
    if not condition:
        raise AuditError(code, message)


def absolute(path, label):
    path = Path(path)
    require(path.is_absolute() and ".." not in path.parts, "invalid_path", f"Use an absolute {label} path without '..'.")
    return path


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def r3(value):
    return round(value + 0.0, 3)


# ---------------------------------------------------------------- audio

def read_pcm(path):
    """Mono 16-bit samples. Stereo is averaged; other sample widths are refused."""
    try:
        with wave.open(str(path), "rb") as source:
            channels, width, rate, count = source.getnchannels(), source.getsampwidth(), source.getframerate(), source.getnframes()
            require(width == 2, "unsupported_audio", "Use the 16-bit PCM speech.wav written by prepare_media.py.")
            require(channels in (1, 2), "unsupported_audio", "Use mono or stereo speech audio.")
            require(rate >= 8000 and count > 0, "unsupported_audio", "The speech audio is empty or has an unusable sample rate.")
            raw = source.readframes(count)
    except wave.Error:
        raise AuditError("unsupported_audio", "The speech file is not a readable PCM WAV.")
    samples = array("h")
    samples.frombytes(raw)
    if sys.byteorder == "big":
        samples.byteswap()
    if channels == 2:
        samples = array("h", ((samples[i] + samples[i + 1]) // 2 for i in range(0, len(samples) - 1, 2)))
    return samples, rate


def frame_db(samples, rate):
    """RMS level of each 20 ms frame, in dBFS, floored at -100."""
    size = max(1, int(round(rate * FRAME_S)))
    levels = []
    for start in range(0, len(samples) - size + 1, size):
        chunk = samples[start:start + size]
        power = sum(map(mul, chunk, chunk)) / size
        levels.append(-100.0 if power <= 0 else max(-100.0, 10 * math.log10(power / (32768.0 ** 2))))
    return levels


def noise_floor(levels):
    ordered = sorted(levels)
    return ordered[min(len(ordered) - 1, int(len(ordered) * FLOOR_PERCENTILE))]


def speech_segments(levels, threshold):
    """Merged speech runs in seconds, from frames above the threshold."""
    runs, start = [], None
    for index, level in enumerate(levels + [-1000.0]):
        if level > threshold and start is None:
            start = index
        elif level <= threshold and start is not None:
            runs.append([start * FRAME_S, index * FRAME_S])
            start = None
    merged = []
    for run in runs:
        if merged and run[0] - merged[-1][1] < MIN_SILENCE_S:
            merged[-1][1] = run[1]
        else:
            merged.append(run)
    return [run for run in merged if run[1] - run[0] >= MIN_SPEECH_S]


# ---------------------------------------------------------------- windows

def parse_range(text, duration):
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*:\s*(\d+(?:\.\d+)?)\s*", text)
    require(match, "invalid_range", f"Write ranges as START:END in seconds, for example 150.5:160. Got {text!r}.")
    start, end = float(match.group(1)), float(match.group(2))
    require(end > start, "invalid_range", f"Range {text!r} ends before it starts.")
    require(start < duration, "invalid_range", f"Range {text!r} starts after the audio ends at {r3(duration)}s.")
    return start, min(end, duration)


def quietest_edge(levels, target, low, high):
    """Frame boundary nearest the quietest frame within the snap radius."""
    first = max(int(math.ceil(max(low, target - SNAP_RADIUS_S) / FRAME_S)), 0)
    last = min(int(math.floor(min(high, target + SNAP_RADIUS_S) / FRAME_S)), len(levels) - 1)
    if last < first:
        return target
    best = min(range(first, last + 1), key=lambda i: (levels[i], abs(i * FRAME_S - target)))
    return best * FRAME_S + FRAME_S / 2


def speech_spans(segments, start, end):
    """Group speech into spans so silence is never sent to transcription.

    Whisper invents text ("thanks for watching") on silent audio, so windows
    cover measured speech only. Segments closer than SPAN_GAP_S share a span.
    A span with less than MIN_SPAN_SPEECH_S of sound is a click or breath; it
    is skipped and reported, never silently dropped.
    """
    spans, skipped, group = [], [], []
    for segment in segments + [None]:
        if group and (segment is None or segment[0] - group[-1][1] >= SPAN_GAP_S):
            sound = sum(b - a for a, b in group)
            if sound >= MIN_SPAN_SPEECH_S:
                spans.append((max(start, group[0][0] - SPAN_PAD_S), min(end, group[-1][1] + SPAN_PAD_S)))
            else:
                skipped.append((group[0][0], group[-1][1]))
            group = []
        if segment is not None:
            group.append(segment)
    return spans, skipped


def window_edges(levels, start, end, width):
    edges, cursor = [start], start
    while end - cursor > width + MIN_LAST_WINDOW_S:
        edge = quietest_edge(levels, cursor + width, cursor + width / 2, end - MIN_LAST_WINDOW_S)
        edges.append(edge)
        cursor = edge
    edges.append(end)
    return edges


def in_speech(levels, threshold, seconds):
    index = min(max(int(seconds / FRAME_S), 0), len(levels) - 1)
    return levels[index] > threshold


def write_wav(path, samples, rate):
    data = array("h", samples)
    if sys.byteorder == "big":
        data.byteswap()
    with wave.open(str(path), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(rate)
        target.writeframes(data.tobytes())


def make_windows(audio, out_dir, ranges, width=DEFAULT_WINDOW_S):
    audio, out_dir = absolute(audio, "audio"), absolute(out_dir, "output")
    require(audio.is_file(), "missing_audio", "The speech audio file does not exist.")
    require(DEFAULT_WINDOW_S / 2 <= width <= 6.0, "invalid_window", "Use a window between 1.25 and 6 seconds; 2.5 is the tested default.")
    require(not out_dir.exists() or (out_dir.is_dir() and not any(out_dir.iterdir())), "output_not_empty",
            "Choose a new, empty output folder; existing audits are preserved.")
    samples, rate = read_pcm(audio)
    duration = len(samples) / rate
    levels = frame_db(samples, rate)
    require(levels, "unsupported_audio", "The speech audio is shorter than one analysis frame.")
    floor = noise_floor(levels)
    threshold = floor + SPEECH_OVER_FLOOR_DB
    segments = speech_segments(levels, threshold)
    chosen = [parse_range(text, duration) for text in ranges] if ranges else [(0.0, duration)]

    windows_dir = out_dir / "windows"
    windows_dir.mkdir(parents=True, exist_ok=True)
    plan_ranges = []
    for r_index, (start, end) in enumerate(chosen):
        inside = [[max(a, start), min(b, end)] for a, b in segments if b > start and a < end]
        pauses = [{"start": r3(inside[i][1]), "end": r3(inside[i + 1][0]), "seconds": r3(inside[i + 1][0] - inside[i][1]),
                   "long": inside[i + 1][0] - inside[i][1] > LONG_PAUSE_S} for i in range(len(inside) - 1)]
        spans, skipped = speech_spans(inside, start, end)
        windows = []
        for span_start, span_end in spans:
            edges = window_edges(levels, span_start, span_end, width)
            for w_index in range(len(edges) - 1):
                a, b = edges[w_index], edges[w_index + 1]
                name = f"r{r_index:02d}-w{len(windows):03d}.wav"
                write_wav(windows_dir / name, samples[int(a * rate):int(b * rate)], rate)
                windows.append({"file": name, "start": r3(a), "end": r3(b),
                                "edge_in_speech": w_index > 0 and in_speech(levels, threshold, a)})
        plan_ranges.append({
            "index": r_index, "start": r3(start), "end": r3(end),
            "speech": [{"start": r3(a), "end": r3(b),
                        "cut_in": r3(max(start, a - CUT_CLEARANCE_S)), "cut_out": r3(min(end, b + CUT_CLEARANCE_S))} for a, b in inside],
            "pauses": pauses, "windows": windows,
            "skipped_short_sounds": [{"start": r3(a), "end": r3(b)} for a, b in skipped],
        })
    plan = {
        "tool": "audit_takes", "tool_version": VERSION, "step": "windows",
        "audio": {"path": str(audio), "sha256": sha256(audio), "sample_rate": rate, "duration_s": r3(duration)},
        "levels": {"frame_s": FRAME_S, "noise_floor_db": round(floor, 1), "speech_threshold_db": round(threshold, 1)},
        "window_s": width, "windows_dir": str(windows_dir), "ranges": plan_ranges,
    }
    (out_dir / "plan.json").write_text(json.dumps(plan, indent=2, ensure_ascii=True), encoding="utf-8")
    total = sum(len(r["windows"]) for r in plan_ranges)
    return {"ok": True, "status": "windows_ready", "tool_version": VERSION, "plan": str(out_dir / "plan.json"),
            "windows_dir": str(windows_dir), "window_count": total, "ranges": len(plan_ranges),
            "next": "Transcribe every WAV in windows_dir with the verified local engine in one batch, writing <name>.txt or "
                    "<name>.json beside each WAV, then run: audit --plan <plan>."}


# ---------------------------------------------------------------- audit

def transcript_text(windows_dir, name):
    """Text from <stem>.txt, an openai-whisper JSON, or a whisper.cpp JSON."""
    stem = windows_dir / Path(name).stem
    candidates = [stem.with_suffix(".txt"), stem.with_suffix(".json"), windows_dir / (name + ".txt"), windows_dir / (name + ".json")]
    for path in candidates:
        if not path.is_file():
            continue
        raw = path.read_text(encoding="utf-8", errors="replace")
        if path.suffix == ".txt":
            return raw
        try:
            data = json.loads(raw)
        except ValueError:
            raise AuditError("invalid_transcript", f"{path.name} is not valid JSON.")
        if isinstance(data, dict) and isinstance(data.get("text"), str):
            return data["text"]
        if isinstance(data, dict) and isinstance(data.get("transcription"), list):
            return " ".join(str(part.get("text", "")) for part in data["transcription"] if isinstance(part, dict))
        if isinstance(data, dict) and isinstance(data.get("segments"), list):
            return " ".join(str(part.get("text", "")) for part in data["segments"] if isinstance(part, dict))
        raise AuditError("invalid_transcript", f"{path.name} has no recognizable transcript text.")
    return None


def tokens(text):
    cleaned = text.lower().replace("’", "'")
    return re.findall(r"[a-z0-9]+(?:'[a-z0-9]+)*", cleaned)


def only_stock_phrases(words):
    """True when a window's words are nothing but stock noise transcriptions."""
    index = 0
    while index < len(words):
        for phrase in STOCK_PHRASES:
            if tuple(words[index:index + len(phrase)]) == phrase:
                index += len(phrase)
                break
        else:
            return False
    return bool(words)


def find_repeats(words, min_len=MIN_REPEAT_WORDS):
    """Maximal non-overlapping repeated word runs, longest first.

    Runs of min_len+ words anywhere are repeats. Two-word runs count only when
    the second copy follows within one word: a restart such as "and the, and the".
    """
    n = len(words)
    longest = {}
    for i in range(n - 1, -1, -1):
        for j in range(n - 1, i, -1):
            if words[i] == words[j]:
                longest[(i, j)] = longest.get((i + 1, j + 1), 0) + 1
    found = []
    for (i, j), length in longest.items():
        if i > 0 and words[i - 1] == words[j - 1] and (i - 1, j - 1) in longest:
            continue  # not maximal on the left
        length = min(length, j - i)  # copies must not overlap
        restart = length == 2 and j - (i + 2) <= 1
        if length >= min_len or restart:
            found.append((length, i, j, "repeat" if length >= min_len else "restart"))
    found.sort(key=lambda item: (-item[0], item[1], item[2]))
    kept, covered = [], set()
    for length, i, j, kind in found:
        span = set(range(i, i + length)) | set(range(j, j + length))
        if span <= covered:
            continue
        covered |= span
        kept.append({"kind": kind, "words": length, "phrase": " ".join(words[i:i + length]), "first_word": i, "second_word": j})
    kept.extend(find_near_repeats(words, covered))
    return kept


def find_near_repeats(words, covered, min_len=NEAR_REPEAT_MIN_WORDS):
    """Runs that match except for one interior word.

    A smaller model can mishear one word of a false start ("and the kind gives
    you that" before "and the cotton gives it that softness") and break an
    exact match. Such a run is reported as near_repeat with both readings.
    """
    n, found = len(words), []
    for i in range(n - min_len + 1):
        for j in range(i + min_len, n - min_len + 1):
            if words[i] != words[j]:
                continue
            miss, length = None, 0
            while i + length < j and j + length < n:
                if words[i + length] == words[j + length]:
                    length += 1
                elif miss is None and length > 0:
                    miss, length = length, length + 1
                else:
                    break
            if miss is not None and miss == length - 1:
                length -= 1  # the mismatch must be interior, not the last word
                miss = None if length < min_len else miss
            if miss is None or length < min_len:
                continue
            span = set(range(i, i + length)) | set(range(j, j + length))
            if span & covered:
                continue
            covered |= span
            found.append({"kind": "near_repeat", "words": length, "phrase": " ".join(words[i:i + length]),
                          "second_reading": " ".join(words[j:j + length]), "first_word": i, "second_word": j})
    return found


def audit_plan(plan_path):
    plan_path = absolute(plan_path, "plan")
    require(plan_path.is_file(), "missing_plan", "Run the windows step first; its plan.json was not found.")
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except ValueError:
        raise AuditError("invalid_plan", "plan.json is not valid JSON.")
    require(plan.get("tool") == "audit_takes" and plan.get("step") == "windows", "invalid_plan", "That file is not an audit_takes windows plan.")
    windows_dir = absolute(plan["windows_dir"], "windows")
    audio = Path(plan["audio"]["path"])
    audio_changed = not audio.is_file() or sha256(audio) != plan["audio"]["sha256"]

    results = []
    for rng in plan["ranges"]:
        words, owners, missing, stock = [], [], [], []
        for w_index, window in enumerate(rng["windows"]):
            text = transcript_text(windows_dir, window["file"])
            if text is None:
                missing.append(window["file"])
                continue
            found = tokens(text)
            if only_stock_phrases(found):
                stock.append({"text": " ".join(found), "near_s": [window["start"], window["end"]]})
                continue
            words.extend(found)
            owners.extend([w_index] * len(found))

        def near(word_index):
            window = rng["windows"][owners[word_index]]
            return [window["start"], window["end"]]

        repeats = find_repeats(words)
        for item in repeats:
            item["first_near_s"] = near(item.pop("first_word"))
            item["second_near_s"] = near(item.pop("second_word"))
        fillers = [{"word": words[i], "near_s": near(i)} for i in range(len(words)) if words[i] in FILLERS]
        split_edges = [w["start"] for w in rng["windows"] if w.get("edge_in_speech")]
        long_pauses = [p for p in rng["pauses"] if p["long"]]
        if missing:
            status = "unverified"
        elif repeats or fillers:
            status = "needs_review"
        else:
            status = "no_repeats_found"
        results.append({
            "index": rng["index"], "start": rng["start"], "end": rng["end"], "status": status,
            "text": " ".join(words), "word_count": len(words), "repeats": repeats, "fillers": fillers,
            "long_pauses": long_pauses, "speech": rng["speech"], "windows_split_in_speech_at": split_edges,
            "missing_transcripts": missing, "set_aside_stock_text": stock,
        })
    statuses = {r["status"] for r in results}
    overall = "unverified" if "unverified" in statuses or audio_changed else ("needs_review" if "needs_review" in statuses else "no_repeats_found")
    report = {
        "ok": True, "status": overall, "tool_version": VERSION, "audio_changed_since_windows": audio_changed,
        "ranges": results,
        "review": "Window text locates repeats and filler; it does not prove clean joins, natural delivery or the right take. "
                  "Cut at the reported cut_in/cut_out edges, then listen to every join. A window edge marked in speech may "
                  "have split a word; check that spot by ear.",
    }
    (plan_path.parent / "audit.json").write_text(json.dumps(report, indent=2, ensure_ascii=True), encoding="utf-8")
    return report


# ---------------------------------------------------------------- cli

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    win = sub.add_parser("windows", help="Measure speech and write window WAVs")
    win.add_argument("--audio", required=True, help="Absolute path to prepared speech.wav")
    win.add_argument("--out-dir", required=True, help="New, empty absolute output folder")
    win.add_argument("--range", action="append", default=[], help="START:END seconds; repeat per candidate take. Default: whole file")
    win.add_argument("--window", type=float, default=DEFAULT_WINDOW_S, help="Window length in seconds (default 2.5)")
    aud = sub.add_parser("audit", help="Stitch window transcripts and flag repeats")
    aud.add_argument("--plan", required=True, help="Absolute path to the windows step's plan.json")
    args = parser.parse_args(argv)
    try:
        if args.command == "windows":
            result = make_windows(args.audio, args.out_dir, args.range, args.window)
        else:
            result = audit_plan(args.plan)
        print(json.dumps(result, ensure_ascii=True, allow_nan=False))
        return 0
    except AuditError as error:
        print(json.dumps({"ok": False, "status": "take_audit_failed", "error": {"code": error.code, "message": str(error)}}))
    except OSError:
        print(json.dumps({"ok": False, "status": "take_audit_failed", "error": {"code": "local_io_error",
              "message": "A selected local file could not be read or written. Check the path and permissions."}}))
    return 2


if __name__ == "__main__":
    sys.exit(main())
