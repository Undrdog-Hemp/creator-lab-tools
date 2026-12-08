#!/usr/bin/env python3
"""Preview and export explicitly approved, clean local A-roll source ranges.

Python 3.9+, FFmpeg and ffprobe. No network, installation, media upload, or
automatic take selection. See save-aroll.md. Preview makes no durable changes.
Save requires the exact preview fingerprint and reserves a new destination.
"""

import argparse
import ctypes
from datetime import datetime, timezone
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

VERSION = "2026-11-19.1"
MAX_JSON = 2 * 1024 * 1024
MAX_PROCESS_OUTPUT = 16 * 1024 * 1024
INPUT_OPTIONS = ["-protocol_whitelist", "file,pipe", "-format_whitelist", "mov,matroska,webm,avi"]
DOMAIN = b"undrdog-clean-aroll-v1\n"
REVIEW_REQUIRED = ["Watch each complete saved clip and listen to its original camera audio.",
                   "Confirm natural word boundaries, the intended take, sync and the supplied transcript."]


class ArollError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def require(condition, code, message):
    if not condition:
        raise ArollError(code, message)


def fields(value, allowed, required=()):
    require(isinstance(value, dict) and not (set(value) - set(allowed)) and not (set(required) - set(value)),
            "invalid_fields", "A plan entry has missing or unsupported fields.")


def number(value, minimum=0, maximum=86400):
    require(type(value) in (int, float) and math.isfinite(value) and minimum <= value <= maximum,
            "invalid_number", "A value is outside the supported finite numeric range.")
    return float(value)


def integer(value, minimum, maximum):
    require(type(value) is int and minimum <= value <= maximum, "invalid_integer", "An index or count is outside its supported integer range.")
    return value


def text(value, maximum, empty=False):
    require(isinstance(value, str) and len(value) <= maximum and (empty or value.strip()) and
            not any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value),
            "invalid_text", "Use bounded plain text without control characters.")
    return value


def hash_value(value):
    require(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None,
            "invalid_hash", "Supply an exact lowercase SHA-256 fingerprint.")
    return value


def local_path(value, kind=None):
    require(isinstance(value, (str, Path)), "invalid_path", "Select an absolute local path.")
    value = str(value)
    require(0 < len(value) <= 4096 and not any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value),
            "invalid_path", "Select a valid absolute local path.")
    require(not value.replace("\\", "/").startswith(("//", "/??/")), "invalid_path", "Network shares and device paths are not supported.")
    tail = value[2:] if re.match(r"^[A-Za-z]:", value) else value
    require(not (":" in tail and (os.name == "nt" or re.match(r"^[A-Za-z]:", value))),
            "invalid_path", "Windows alternate data streams are not supported.")
    path = Path(value)
    require(path.is_absolute() and ".." not in path.parts, "invalid_path", "Use an absolute local path without parent traversal.")
    for part in (path, *path.parents):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        require(not stat.S_ISLNK(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & 0x400),
                "redirected_path", "Selected paths cannot contain symlinks or reparse points.")
    if kind == "file":
        require(path.is_file(), "missing_file", "A selected input is missing or is not a regular file.")
    elif kind == "directory":
        require(path.is_dir(), "missing_directory", "A selected parent directory is missing.")
    return path


def destination(value):
    path = local_path(value)
    blocked = {".undrdog-work", "undrdog ads", "creator-tools", ".codex-plugin", ".claude-plugin", "plugins"}
    require(not any(part.casefold() in blocked for part in path.parts), "unsafe_destination", "Save the reusable library outside work, ads and plugin folders.")
    helper_parent = Path(__file__).resolve().parent
    require(helper_parent != path and helper_parent not in path.parents,
            "unsafe_destination", "Save the reusable library outside the helper folder.")
    require(path.parent.is_dir() and not path.exists(), "destination_exists", "Choose a new shoot folder in an existing local parent; existing folders are never reused or replaced.")
    return path


def private_directory(path):
    if os.name != "nt":
        path.mkdir(mode=0o700)
        return
    from ctypes import wintypes
    class SecurityAttributes(ctypes.Structure):
        _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p), ("bInheritHandle", wintypes.BOOL)]
    advapi, kernel = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    convert = advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    convert.restype = wintypes.BOOL
    kernel.CreateDirectoryW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(SecurityAttributes)]
    kernel.CreateDirectoryW.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    descriptor = ctypes.c_void_p()
    require(convert("D:P(A;OICI;FA;;;OW)(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)", 1, ctypes.byref(descriptor), None),
            "private_directory_failed", "Private library permissions could not be prepared.")
    try:
        attributes = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
        require(kernel.CreateDirectoryW(str(path), ctypes.byref(attributes)), "destination_exists", "The new private shoot folder could not be reserved; choose another new folder.")
    finally:
        kernel.LocalFree(descriptor)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate_json_key", "JSON contains duplicate fields.")
        result[key] = value
    return result


def parse_json(raw):
    try:
        result = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_object,
                            parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        pending = [(result, 0)]
        while pending:
            item, depth = pending.pop()
            require(depth <= 16, "invalid_json", "JSON nesting exceeds the supported limit.")
            if isinstance(item, dict):
                pending.extend((v, depth + 1) for v in item.values())
            elif isinstance(item, list):
                pending.extend((v, depth + 1) for v in item)
        return result
    except (UnicodeError, ValueError, RecursionError):
        raise ArollError("invalid_json", "Use bounded UTF-8 JSON with finite numbers.") from None


def read_json(path):
    path = local_path(path, "file")
    with path.open("rb") as stream:
        raw = stream.read(MAX_JSON + 1)
    require(len(raw) <= MAX_JSON, "input_too_large", "The selected JSON input exceeds the 2 MiB limit.")
    return parse_json(raw), hashlib.sha256(raw).hexdigest()


def sha(path):
    path = local_path(path, "file")
    digest, started = hashlib.sha256(), time.monotonic()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            require(time.monotonic() - started < 600, "hash_timeout", "A selected file could not be verified within the bounded hashing time.")
            digest.update(block)
    return digest.hexdigest()


def child_environment():
    # Media tools do not need the parent's service keys or cloud credentials.
    allowed = {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "PATH", "PATHEXT", "HOME", "USERPROFILE", "LOCALAPPDATA"}
    return {k: v for k, v in os.environ.items() if k.upper() in allowed}


def stop_tree(process):
    if os.name == "nt":
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetSystemDirectoryW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint]
        kernel.GetSystemDirectoryW.restype = ctypes.c_uint
        directory = ctypes.create_unicode_buffer(32768)
        length = kernel.GetSystemDirectoryW(directory, len(directory))
        stopped = False
        try:
            if 0 < length < len(directory):
                killer = subprocess.Popen([str(Path(directory.value) / "taskkill.exe"), "/PID", str(process.pid), "/T", "/F"],
                                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=child_environment())
                try:
                    stopped = killer.wait(timeout=5) == 0
                except subprocess.TimeoutExpired:
                    killer.kill()
                    killer.wait(timeout=2)
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=2)
        require(stopped, "command_timeout", "A media command timed out; process-tree cleanup could not be verified. Inspect local processes before retrying.")
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=2)


def run_command(argv, timeout=300, max_output=MAX_PROCESS_OUTPUT):
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=output, stderr=errors,
                                   env=child_environment(), start_new_session=os.name != "nt")
        try:
            code = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                stop_tree(process)
            except (OSError, subprocess.TimeoutExpired):
                raise ArollError("command_timeout", "A media command timed out and process cleanup could not be verified.") from None
            raise ArollError("command_timeout", "A bounded media command timed out; the library is not complete.") from None
        output.seek(0)
        errors.seek(0)
        data, diagnostic = output.read(max_output + 1), errors.read(1024 * 1024 + 1)
    require(len(data) <= max_output and len(diagnostic) <= 1024 * 1024, "command_output_limit", "A media command exceeded its diagnostic limit.")
    require(code == 0, "media_command_failed", "A media command failed; no completed library is reported. Existing inputs remain untouched.")
    return data


def executables():
    selected = os.environ.get("UNDRDOG_FFMPEG_DIR")
    suffix = ".exe" if os.name == "nt" else ""
    if selected:
        directory = local_path(selected, "directory")
    else:
        search_path = []
        for entry in os.environ.get("PATH", "").split(os.pathsep)[:512]:
            try:
                search_path.append(str(local_path(entry.strip('"'))))
            except ArollError:
                continue
        found = shutil.which("ffmpeg", path=os.pathsep.join(search_path))
        require(found is not None, "missing_media_tools", "Run media setup first, then select its verified FFmpeg directory.")
        # Never combine an FFmpeg build with an unrelated ffprobe elsewhere
        # on PATH, or resolve a redirected binary before examining the path.
        directory = local_path(found, "file").parent
    paths = [local_path(directory / (name + suffix), "file") for name in ("ffmpeg", "ffprobe")]
    require(all(os.access(p, os.X_OK) for p in paths), "missing_media_tools", "The selected media directory must contain both executable FFmpeg and ffprobe.")
    return tuple(str(p.resolve()) for p in paths)


def stream_duration(stream):
    try:
        duration = float(stream.get("duration", 0))
        if not math.isfinite(duration) or duration <= 0:
            duration = float(stream.get("duration_ts", 0)) * float(Fraction(stream.get("time_base", "0")))
        if not math.isfinite(duration) or duration <= 0:
            match = re.fullmatch(r"(\d+):([0-5]\d):([0-5]\d(?:\.\d+)?)", str(stream.get("tags", {}).get("DURATION", "")))
            duration = (int(match[1]) * 3600 + int(match[2]) * 60 + float(match[3]) - max(0, float(stream.get("start_time", 0)))) if match else 0
    except (ValueError, TypeError, ZeroDivisionError):
        duration = 0
    require(math.isfinite(duration) and duration > 0, "unknown_stream_duration", "Every selected stream needs its own measured duration; container duration cannot authorize extra footage.")
    return duration


class Media:
    def __init__(self):
        self.ffmpeg, self.ffprobe = executables()
        self.cache = {}
        self.frame_points = {}
        self.probe_seconds = 0.0

    def get(self, path):
        path = str(local_path(path, "file"))
        if path not in self.cache:
            started = time.perf_counter()
            info = parse_json(run_command([self.ffprobe, "-v", "error", *INPUT_OPTIONS, "-show_streams", "-show_format", "-of", "json", path], timeout=60, max_output=MAX_JSON))
            require(isinstance(info, dict) and isinstance(info.get("streams"), list), "invalid_media", "The selected input has no readable stream metadata.")
            videos = [s for s in info["streams"] if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")]
            audios = [s for s in info["streams"] if s.get("codec_type") == "audio"]
            self.cache[path] = {"path": path, "info": info, "video": videos[0] if videos else None, "audio": audios[0] if audios else None}
            self.probe_seconds += time.perf_counter() - started
        return self.cache[path]

    def frames(self, source, start, stop):
        key = (source["path"], start, stop)
        if key in self.frame_points:
            return self.frame_points[key]
        started = time.perf_counter()
        video = source["video"]
        origin = float(video.get("start_time", 0))
        interval = f"{origin + start:.9f}%{origin + stop + 0.1:.9f}"
        info = parse_json(run_command([self.ffprobe, "-v", "error", *INPUT_OPTIONS, "-read_intervals", interval,
                                      "-select_streams", str(video["index"]), "-show_frames", "-show_entries",
                                      "frame=best_effort_timestamp_time,width,height", "-of", "json", source["path"]]))
        require(isinstance(info, dict) and isinstance(info.get("frames"), list), "invalid_frames", "Cannot inspect the selected source frames.")
        points = []
        for frame in info["frames"]:
            try:
                at = float(frame["best_effort_timestamp_time"]) - origin
            except (KeyError, TypeError, ValueError):
                raise ArollError("unknown_frame_timing", "Every selected frame needs a known presentation timestamp.") from None
            require(math.isfinite(at), "unknown_frame_timing", "Frame timing must be finite.")
            if start - 0.0000001 <= at < stop - 0.0000001:
                require(frame.get("width") == video["width"] and frame.get("height") == video["height"], "changing_geometry", "Sources with changing picture dimensions require separate reviewed preparation.")
                points.append(at)
        require(0 < len(points) <= 72000, "invalid_frame_count", "A selected range must contain a bounded number of decodable source frames.")
        self.frame_points[key] = points
        self.probe_seconds += time.perf_counter() - started
        return points


def source_description(source, start, stop, media):
    video, audio = source["video"], source["audio"]
    require(video is not None and audio is not None, "missing_camera_audio", "Clean A-roll needs the selected original picture and its embedded camera audio; there is no substitute-track fallback.")
    integer(video.get("index"), 0, 10000)
    integer(audio.get("index"), 0, 10000)
    require(stop <= stream_duration(video) + .00001 and stop <= stream_duration(audio) + .00001,
            "source_range_exceeded", "A selected range exceeds its picture or original camera audio.")
    try:
        v_start, a_start = float(video.get("start_time", 0)), float(audio.get("start_time", 0))
        rate = Fraction(video.get("avg_frame_rate", "0"))
        nominal = Fraction(video.get("r_frame_rate", "0"))
        sample_rate, channels = int(audio.get("sample_rate", 0)), int(audio.get("channels", 0))
        rotation = float(next((x["rotation"] for x in video.get("side_data_list", []) if "rotation" in x), video.get("tags", {}).get("rotate", 0)))
    except (ValueError, TypeError, ZeroDivisionError):
        raise ArollError("unsupported_source", "The source has unsupported cadence, audio or display metadata.") from None
    require(math.isfinite(v_start) and math.isfinite(a_start) and abs(v_start - a_start) <= .002,
            "camera_audio_offset", "Original camera audio and picture do not have matching starts; supply a reviewed synchronized original rather than silently shifting voice.")
    require(1 <= float(rate) <= 120 and abs(float(rate) - float(nominal)) < .00001,
            "unsupported_cadence", "This exporter requires verified constant frame cadence; variable-rate sources need separate reviewed preparation.")
    require(video.get("sample_aspect_ratio", "1:1") in ("1:1", "0:1", "N/A"), "unsupported_aspect", "Non-square-pixel sources need separately reviewed preparation.")
    require(math.isfinite(rotation) and abs(rotation / 90 - round(rotation / 90)) < .00001,
            "unsupported_rotation", "Only ordinary right-angle portrait/landscape orientation is supported.")
    require(video.get("pix_fmt") == "yuv420p" and video.get("color_transfer") not in ("smpte2084", "arib-std-b67") and video.get("color_primaries") != "bt2020",
            "unsupported_color", "This version supports 8-bit SDR yuv420p sources; HDR or other pixel formats need an explicitly reviewed preservation workflow.")
    width, height = integer(video.get("width"), 2, 8192), integer(video.get("height"), 2, 8192)
    require(width % 2 == 0 and height % 2 == 0, "unsupported_geometry", "Odd source dimensions are not silently padded or cropped.")
    require(sample_rate in (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000, 64000, 88200, 96000) and channels in (1, 2),
            "unsupported_audio", "This version preserves supported mono/stereo camera audio rates; other audio layouts need separate reviewed preparation.")
    points = media.frames(source, start, stop)
    interval = 1 / float(rate)
    require(all(abs((b - a) - interval) <= .000003 for a, b in zip(points, points[1:])),
            "unsupported_cadence", "The selected source frames do not have constant cadence; no frames will be silently duplicated or dropped.")
    require(-.000001 <= points[0] - start < interval + .000003 and 0 < stop - points[-1] <= interval + .000003,
            "incomplete_frame_probe", "Frame inspection did not cover the approved range boundaries.")
    dimensions = [height, width] if round(rotation / 90) % 2 else [width, height]
    relative = [round(point - start, 6) for point in points]
    picture_end = relative[-1] + interval
    tail_hold = max(0, picture_end - (stop - start))
    require(tail_hold < interval + .000003, "invalid_frame_tail", "The selected final picture extends beyond one source frame of quantization.")
    return {"source_dimensions": [width, height], "output_dimensions": dimensions,
            "rotation_degrees": rotation, "frame_rate": str(rate), "first_frame_offset_s": round(points[0] - start, 6),
            "expected_frames": len(points), "sample_rate": sample_rate, "channels": channels,
            "last_frame_timestamp_s": relative[-1],
            "expected_picture_end_s": round(picture_end, 6), "expected_tail_hold_s": round(tail_hold, 6),
            "frame_timestamps_sha256": hashlib.sha256(json.dumps(relative, separators=(",", ":")).encode("ascii")).hexdigest()}


def fingerprint(value):
    return hashlib.sha256(DOMAIN + json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def inspect_plan(plan_path, recheck=True):
    started = time.perf_counter()
    identity_seconds = [0.0]
    plan_path = local_path(plan_path, "file")
    plan, plan_hash = read_json(plan_path)
    keys = {"version", "revisions", "destination_dir", "product", "audio_policy", "original_camera_voice_reviewed", "clips"}
    fields(plan, keys, keys)
    require(type(plan["version"]) is int and plan["version"] == 1, "invalid_version", "Use clean A-roll plan version 1.")
    require(plan["audio_policy"] == "original_camera" and plan["original_camera_voice_reviewed"] is True,
            "camera_voice_review_required", "Review and explicitly select the original camera voice before preparing clean A-roll.")
    dest = destination(plan["destination_dir"])
    product = text(plan["product"], 160)
    require(isinstance(plan["revisions"], list) and 1 <= len(plan["revisions"]) <= 20, "invalid_revisions", "Select one through twenty reviewed revision receipts.")
    require(isinstance(plan["clips"], list) and 1 <= len(plan["clips"]) <= 400, "invalid_clips", "Select one through four hundred complete receipt ranges.")
    media, inputs, revisions, warnings = Media(), {str(plan_path): plan_hash}, [], []
    def bind(path, expected):
        path = str(local_path(path, "file"))
        expected = hash_value(expected)
        if path in inputs:
            require(inputs[path] == expected, "conflicting_identity", "One file has conflicting approved identities.")
        else:
            hash_started = time.perf_counter()
            require(sha(path) == expected, "input_hash_mismatch", "A selected input differs from its approved fingerprint; review the current files again.")
            identity_seconds[0] += time.perf_counter() - hash_started
            inputs[path] = expected
        return path
    for entry in plan["revisions"]:
        fields(entry, ("receipt_path", "receipt_sha256", "reviewed_output_sha256"), ("receipt_path", "receipt_sha256", "reviewed_output_sha256"))
        receipt_path = bind(entry["receipt_path"], entry["receipt_sha256"])
        receipt, receipt_hash = read_json(receipt_path)
        require(receipt_hash == entry["receipt_sha256"] and isinstance(receipt, dict) and receipt.get("ok") is True and receipt.get("status") == "rendered_needs_review",
                "invalid_receipt", "Select an unchanged successful renderer receipt for the exact reviewed export.")
        require(receipt.get("output_sha256") == hash_value(entry["reviewed_output_sha256"]), "wrong_reviewed_output", "The selected receipt does not identify the reviewed export.")
        output = bind(receipt.get("output"), entry["reviewed_output_sha256"])
        sources = receipt.get("sources")
        require(isinstance(sources, list) and 1 <= len(sources) <= 1205, "invalid_receipt", "The receipt has no bounded source identities.")
        source_map = {}
        for item in sources:
            require(isinstance(item, dict), "invalid_receipt", "Receipt source entries are invalid.")
            source_path = bind(item.get("path"), item.get("sha256"))
            require(source_path not in source_map, "invalid_receipt", "Receipt source identities are duplicated.")
            source_map[source_path] = item
        mapping = receipt.get("source_map")
        require(isinstance(mapping, dict) and isinstance(mapping.get("a_roll"), list) and 1 <= len(mapping["a_roll"]) <= 400,
                "invalid_receipt", "The receipt has no bounded A-roll source mapping.")
        if mapping.get("voice_track") is not None:
            warnings.append("An accepted ad uses a separate voice track. Saved clips use the explicitly reviewed original embedded camera voice, which may sound different.")
        revisions.append({"receipt_path": receipt_path, "receipt_sha256": receipt_hash, "output": output,
                          "output_sha256": entry["reviewed_output_sha256"], "source_map": source_map, "ranges": mapping["a_roll"]})
    output_hashes = {r["output_sha256"] for r in revisions}
    clips, dedupe, total_duration = [], {}, 0.0
    for selection in plan["clips"]:
        fields(selection, ("revision_index", "a_roll_index", "transcript", "original_source"), ("revision_index", "a_roll_index"))
        ri = integer(selection["revision_index"], 0, len(revisions) - 1)
        revision = revisions[ri]
        ai = integer(selection["a_roll_index"], 0, len(revision["ranges"]) - 1)
        span = revision["ranges"][ai]
        require(isinstance(span, dict), "invalid_receipt", "A receipt A-roll range is invalid.")
        mapped_path = str(local_path(span.get("path"), "file"))
        require(mapped_path in revision["source_map"], "invalid_receipt", "A receipt range has no matching source identity.")
        mapped_id = revision["source_map"][mapped_path]
        mapped = media.get(mapped_path)
        require(type(mapped_id.get("video_stream_index")) is int and
                (mapped_id.get("audio_stream_index") is None or type(mapped_id.get("audio_stream_index")) is int) and
                mapped["video"] is not None and mapped_id.get("video_stream_index") == mapped["video"]["index"] and
                mapped_id.get("audio_stream_index") == (mapped["audio"]["index"] if mapped["audio"] else None),
                "stream_identity_changed", "The source stream selection differs from the renderer receipt.")
        start, stop = number(span.get("source_in")), number(span.get("source_out"))
        require(0 < stop - start <= 600 and abs(number(span.get("duration"), maximum=600) - (stop - start)) <= .00001,
                "invalid_receipt_range", "The complete receipt range must have a consistent positive duration of at most ten minutes.")
        path, source_hash, mapping_label = mapped_path, mapped_id["sha256"], "receipt_source"
        if "original_source" in selection:
            original = selection["original_source"]
            fields(original, ("path", "sha256", "same_time_mapping_reviewed"), ("path", "sha256", "same_time_mapping_reviewed"))
            require(original["same_time_mapping_reviewed"] is True, "original_mapping_review_required", "Explicitly review that the original uses the same source times; offsets are never inferred.")
            path, source_hash = bind(original["path"], original["sha256"]), original["sha256"]
            mapping_label = "caller_reviewed_same_time"
        require(source_hash not in output_hashes, "mixed_ad_source", "A finished reviewed ad cannot be used as a clean A-roll source.")
        transcript = text(selection["transcript"], 8000, empty=True) if "transcript" in selection else None
        ref = {"revision_index": ri, "a_roll_index": ai, "receipt_sha256": revision["receipt_sha256"], "output_sha256": revision["output_sha256"],
               "mapped_source_path": mapped_path, "mapped_source_sha256": mapped_id["sha256"], "original_source_mapping": mapping_label}
        key = (source_hash, start, stop)
        if key in dedupe:
            existing = dedupe[key]
            require(existing.get("transcript") == transcript, "conflicting_transcript", "Repeated identical source spans have different transcripts; resolve them before approval.")
            if ref not in existing["revision_refs"]:
                existing["revision_refs"].append(ref)
            continue
        source = media.get(path)
        details = source_description(source, start, stop, media)
        total_duration += stop - start
        require(total_duration <= 7200, "library_too_long", "One save is limited to two hours of selected A-roll; approve a separate library for more.")
        clip = {"file": f"clip-{len(clips) + 1:03d}.mp4", "source": {"path": path, "sha256": source_hash, "in": start, "out": stop,
                "video_stream_index": source["video"]["index"], "audio_stream_index": source["audio"]["index"]},
                "revision_refs": [ref], "original_source_mapping": mapping_label, "duration": stop - start, "warnings": [], **details}
        if transcript is not None:
            clip["transcript"] = transcript
        if mapping_label == "caller_reviewed_same_time":
            clip["warnings"].append("Original-to-proxy same-time equivalence is the caller's reviewed assertion, not machine proof.")
        if details["first_frame_offset_s"] > .000003:
            clip["warnings"].append("The first complete source frame follows the exact audio start; its offset is recorded without inserting earlier picture or speech.")
        if details["expected_tail_hold_s"] > .000003:
            clip["warnings"].append("The final retained picture holds for less than one source frame beyond the approved audio end; the expected extension is recorded for review.")
        clips.append(clip)
        dedupe[key] = clip
    if recheck:
        hash_started = time.perf_counter()
        for path, expected in inputs.items():
            require(sha(path) == expected, "input_changed", "An approved input changed during inspection; review a fresh preview.")
        identity_seconds[0] += time.perf_counter() - hash_started
    summary = {"ok": True, "status": "aroll_preview", "tool_version": VERSION, "plan_sha256": plan_hash,
               "destination_dir": str(dest), "product": product, "audio_policy": "original_camera", "original_camera_voice_reviewed": True,
               "revisions": [{k: v for k, v in r.items() if k not in ("source_map", "ranges")} for r in revisions],
               "clips": clips, "warnings": list(dict.fromkeys(warnings)), "review_required": REVIEW_REQUIRED, "uploaded": False}
    summary["reviewed_sha256"] = fingerprint({"preview": summary, "inputs": inputs})
    summary["stage_seconds"] = {"identity": round(identity_seconds[0], 3), "probe": round(media.probe_seconds, 3),
                                "plan_validation": round(max(0, time.perf_counter() - started - identity_seconds[0] - media.probe_seconds), 3)}
    summary["elapsed_seconds"] = round(time.perf_counter() - started, 3)
    return summary, inputs, media


def preview(plan_path):
    return inspect_plan(plan_path)[0]


def export_clip(clip, output, media):
    source = media.get(clip["source"]["path"])
    start, stop = clip["source"]["in"], clip["source"]["out"]
    video, audio = source["video"], source["audio"]
    video_start, audio_start = float(video.get("start_time", 0)), float(audio.get("start_time", 0))
    v_in, v_out = video_start + start, video_start + stop
    a_in, a_out = audio_start + start, audio_start + stop
    vf = f"trim=start={v_in:.9f}:end={v_out:.9f},settb=expr=1/1000000,setpts=PTS-({v_in:.9f})/TB"
    af = f"atrim=start={a_in:.9f}:end={a_out:.9f},asetpts=PTS-({a_in:.9f})/TB"
    # Older MP4 muxers default to a 1000 Hz movie/edit-list timebase even
    # with a microsecond video track. That rounds the first picture offset;
    # explicitly retain microseconds in both track and movie timing.
    argv = [media.ffmpeg, "-hide_banner", "-v", "error", "-xerror", "-nostdin", "-copyts", *INPUT_OPTIONS,
            "-i", source["path"], "-map", f"0:{video['index']}", "-map", f"0:{audio['index']}",
            "-vf", vf, "-af", af, "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-bf", "0",
            "-pix_fmt", "+yuv420p", "-fps_mode", "passthrough", "-enc_time_base:v", "1:1000000", "-video_track_timescale", "1000000",
            "-movie_timescale", "1000000",
            "-c:a", "aac", "-b:a", "192k", "-ar", str(clip["sample_rate"]), "-ac", str(clip["channels"]),
            "-map_metadata", "-1", "-map_chapters", "-1", "-metadata:s:v:0", "rotate=0", "-movflags", "+faststart", "-f", "mp4", "-n", str(output)]
    run_command(argv, timeout=1800)


def verify_clip(clip, path, media):
    run_command([media.ffmpeg, "-v", "error", "-xerror", "-nostdin", *INPUT_OPTIONS, "-i", str(path), "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-"], timeout=600)
    info = parse_json(run_command([media.ffprobe, "-v", "error", *INPUT_OPTIONS, "-count_frames", "-show_streams", "-show_format", "-of", "json", str(path)], timeout=600, max_output=MAX_JSON))
    streams = info.get("streams", [])
    require(len(streams) == 2 and streams[0].get("codec_type") == "video" and streams[1].get("codec_type") == "audio", "output_streams", "The saved clip must contain only original-picture and camera-voice streams.")
    video, audio = streams
    rotation = float(next((x["rotation"] for x in video.get("side_data_list", []) if "rotation" in x), video.get("tags", {}).get("rotate", 0)))
    require(math.isfinite(rotation) and abs(rotation % 360) < .00001 and video.get("sample_aspect_ratio", "1:1") in ("1:1", "0:1", "N/A") and
            video.get("codec_name") == "h264" and audio.get("codec_name") == "aac" and int(audio.get("nb_read_frames", 0)) > 0,
            "output_display_or_audio", "Saved display orientation or decodable audio differs from the clean export contract.")
    require([video.get("width"), video.get("height")] == clip["output_dimensions"] and int(video.get("nb_read_frames", 0)) == clip["expected_frames"],
            "output_geometry", "Saved picture geometry or frame count differs from the approved source range.")
    require(int(audio.get("sample_rate", 0)) == clip["sample_rate"] and int(audio.get("channels", 0)) == clip["channels"], "output_audio", "Saved camera audio rate or channel count changed.")
    frames = parse_json(run_command([media.ffprobe, "-v", "error", *INPUT_OPTIONS, "-select_streams", "v:0", "-show_frames", "-show_entries", "frame=best_effort_timestamp_time", "-of", "json", str(path)], timeout=300))
    actual = [float(f["best_effort_timestamp_time"]) for f in frames.get("frames", [])]
    expected_points = [point - clip["source"]["in"] for point in media.frame_points[(clip["source"]["path"], clip["source"]["in"], clip["source"]["out"])]]
    require(len(actual) == len(expected_points) and all(abs(a - b) <= .000004 for a, b in zip(actual, expected_points)),
            "output_frame_timing", "Saved frame timestamps differ from the approved source timing; no completed library is reported.")
    require(abs(float(audio.get("start_time", 0))) <= .002 and abs(stream_duration(audio) - clip["duration"]) <= .002,
            "output_audio_timing", "Saved audio does not cover the approved interval with the expected timing.")
    picture_end = float(video.get("start_time", 0)) + stream_duration(video)
    container_end = float(info.get("format", {}).get("duration", 0))
    audio_end = float(audio.get("start_time", 0)) + stream_duration(audio)
    source_frame = 1 / float(Fraction(clip["frame_rate"]))
    require(math.isfinite(picture_end) and math.isfinite(container_end) and
            abs(picture_end - clip["expected_picture_end_s"]) <= .000004 and
            abs(container_end - max(picture_end, audio_end)) <= .0011 and
            picture_end - clip["duration"] < source_frame + .000004 and
            container_end - clip["duration"] < source_frame + .0011,
            "output_picture_tail", "Saved picture or container end differs from the previewed frame hold; no completed library is reported.")
    return {"sha256": sha(path), "decoded_frames": len(actual), "verified": True,
            "encoded_duration": container_end, "picture_end_s": picture_end,
            "tail_hold_s": max(0, picture_end - clip["duration"]), "audio_duration": stream_duration(audio)}


def save(plan_path, reviewed_sha256, approve=False):
    started = time.perf_counter()
    require(approve is True, "approval_required", "Explicit approval of the exact local preview is required before exporting A-roll.")
    hash_value(reviewed_sha256)
    summary, inputs, media = inspect_plan(plan_path, recheck=False)
    require(summary["reviewed_sha256"] == reviewed_sha256, "preview_changed", "The plan, files or destination differ from the approved preview; show and approve a fresh preview.")
    dest = destination(summary["destination_dir"])
    private_directory(dest)
    directory_identity = (dest.stat().st_dev, dest.stat().st_ino)
    def reserved_directory():
        current = local_path(dest, "directory").stat()
        require((current.st_dev, current.st_ino) == directory_identity, "destination_changed", "The reserved library directory changed; no completed library is reported.")
    saved, export_seconds, verify_seconds = [], 0.0, 0.0
    for clip in summary["clips"]:
        reserved_directory()
        temporary = dest / ("." + clip["file"] + ".partial")
        target = dest / clip["file"]
        require(not temporary.exists() and not target.exists(), "output_exists", "A library clip path already exists; existing content is never replaced.")
        phase = time.perf_counter()
        export_clip(clip, temporary, media)
        export_seconds += time.perf_counter() - phase
        reserved_directory()
        phase = time.perf_counter()
        result = verify_clip(clip, temporary, media)
        verify_seconds += time.perf_counter() - phase
        local_path(temporary, "file")
        local_path(target)
        os.link(temporary, target)
        temporary.unlink()
        saved.append({**clip, **result})
    phase = time.perf_counter()
    for path, expected in inputs.items():
        require(sha(path) == expected, "input_changed", "An approved input changed during export; the partial library is not complete.")
    for clip in saved:
        require(sha(dest / clip["file"]) == clip["sha256"], "saved_clip_changed", "A saved clip changed before library publication.")
    reserved_directory()
    summary["stage_seconds"].update({"export": round(export_seconds, 3), "verify": round(verify_seconds, 3),
                                     "final_identity": round(time.perf_counter() - phase, 3)})
    summary["elapsed_seconds"] = round(time.perf_counter() - started, 3)
    index = {**summary, "status": "aroll_saved_needs_review", "index_version": 1, "clips": saved,
             "created_at": datetime.now(timezone.utc).isoformat(), "input_identities": [{"path": p, "sha256": h} for p, h in inputs.items()],
             "machine_checks": {"full_decode": True, "source_geometry_and_frame_timing": True, "original_audio_rate_channels_and_duration": True,
                                "inputs_unchanged": True, "saved_files_unchanged": True},
             "quality": "human_review_required", "encoding": {"video": "H.264 CRF 18", "audio": "AAC 192 kbps", "bit_perfect": False}}
    index_path = dest / "index.json"
    temporary_index = dest / ".index.partial.json"
    descriptor = os.open(str(temporary_index), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
        json.dump(index, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    index_hash = sha(temporary_index)
    reserved_directory()
    local_path(index_path)
    os.link(temporary_index, index_path)
    temporary_index.unlink()
    return {"ok": True, "status": "aroll_saved_needs_review", "tool_version": VERSION, "destination_dir": str(dest),
            "index": str(index_path), "index_sha256": index_hash, "clips_saved": len(saved), "reviewed_sha256": reviewed_sha256,
            "stage_seconds": summary["stage_seconds"], "elapsed_seconds": round(time.perf_counter() - started, 3),
            "review_required": REVIEW_REQUIRED, "uploaded": False}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ArollError("invalid_arguments", "Use preview --plan, or save --plan --reviewed-sha256 --approve; paths must be absolute.")


def main(argv=None):
    parser = Parser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("preview", "save"):
        command = sub.add_parser(name)
        command.add_argument("--plan", required=True)
        if name == "save":
            command.add_argument("--reviewed-sha256", required=True)
            command.add_argument("--approve", action="store_true")
    try:
        args = parser.parse_args(argv)
        result = preview(args.plan) if args.command == "preview" else save(args.plan, args.reviewed_sha256, args.approve)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0
    except ArollError as error:
        result = {"ok": False, "status": "aroll_failed", "code": error.code, "error": str(error)}
    except (OSError, ValueError, KeyError, TypeError, OverflowError, subprocess.SubprocessError):
        result = {"ok": False, "status": "aroll_failed", "code": "local_operation_failed", "error": "A local file or media operation failed. Inputs were not replaced; do not treat a partial folder as a completed library."}
    print(json.dumps(result))
    return 2


if __name__ == "__main__":
    sys.exit(main())
