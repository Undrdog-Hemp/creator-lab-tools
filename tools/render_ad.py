#!/usr/bin/env python3
"""Render an approved local Creator Lab edit plan with FFmpeg; never edit sources.

Python 3.9+, FFmpeg/ffprobe, and libass for requested text. No shell,
transcription, automatic take decisions or generated art. Optional local person
segmentation requires the separately verified runtime and model.
See render-ad.md for the versioned input contract and remaining review duties.
"""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time

VERSION = "2026-11-19.6"
W, H, FPS = 1080, 1920, 30
PERSON_VERSION = "1.2.3"
PERSON_MODEL_SHA = "191ac9529ae506ee0beefa6b2c945a172dab9d07d1e802a290a4e4038226658b"
PERSON_WIDTH, PERSON_HEIGHT = 360, 640
FORMATS = "mov,matroska,webm,wav,mp3,flac,ogg,avi,aiff"
INPUT_OPTIONS = ["-protocol_whitelist", "file,pipe", "-format_whitelist", FORMATS]
MAX_PLAN_BYTES = 1024 * 1024
# libass font size is not visible cap height. Verified against the bundled font:
# these produce approximately 48 px caption / 65 px headline caps at this canvas.
CAPTION_SIZE, HEADLINE_SIZE = 106, 144
FAMILY = "Montserrat ExtraBold"


class RenderError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise RenderError(message)


def fields(value, allowed, required=()):
    require(isinstance(value, dict), "Plan entries must be JSON objects.")
    require(not (set(value) - set(allowed)) and not (set(required) - set(value)), "A plan entry has missing or unsupported fields.")


def number(value, label, minimum=0, maximum=600):
    require(type(value) in (int, float) and math.isfinite(value) and minimum <= value <= maximum, label + " is outside its finite supported range.")
    return float(value)


def path_value(value, existing=True):
    require(isinstance(value, str) and value and len(value) <= 4096 and not any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value), "Use a valid absolute local file path.")
    path = Path(value)
    require(path.is_absolute() and ".." not in path.parts, "Paths must be absolute and contain no parent traversal.")
    if existing:
        require(path.is_file(), "A selected local input file is missing or not a regular file.")
        path = path.resolve(strict=True)
    return path


def safe_output(path):
    for part in (path,) + tuple(path.parents):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        require(not stat.S_ISLNK(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & 0x400), "Output paths cannot contain symlinks or redirected directories.")
    require(path.parent.is_dir(), "Create the output directory before rendering.")
    require(path.suffix.lower() == ".mp4" and not path.exists(), "Choose a new .mp4 output; existing videos are never overwritten.")


def unique_object(pairs):
    value = {}
    for key, item in pairs:
        require(key not in value, "JSON must not contain duplicate fields.")
        value[key] = item
    return value


def read_plan(path, capture_hash=False):
    with path.open("rb") as stream:
        raw = stream.read(MAX_PLAN_BYTES + 1)
    require(len(raw) <= MAX_PLAN_BYTES, "Render plan exceeds the 1 MiB limit.")
    try:
        plan = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_object,
                          parse_constant=lambda _: (_ for _ in ()).throw(RenderError("JSON values must be finite.")))
        return (plan, hashlib.sha256(raw).hexdigest()) if capture_hash else plan
    except (UnicodeError, ValueError, RecursionError):
        raise RenderError("Render plan must contain valid UTF-8 JSON.")


def executable(name):
    selected = os.environ.get("UNDRDOG_FFMPEG_DIR")
    if selected and name in ("ffmpeg", "ffprobe"):
        directory = Path(selected)
        require(directory.is_absolute() and ".." not in directory.parts and directory.is_dir(),
                "UNDRDOG_FFMPEG_DIR must name the absolute media-tool directory verified by setup.")
        suffix = ".exe" if os.name == "nt" else ""
        for required in ("ffmpeg", "ffprobe"):
            candidate = directory / (required + suffix)
            require(candidate.is_file() and os.access(candidate, os.X_OK),
                    "The selected media-tool directory must contain executable ffmpeg and ffprobe; rerun media setup.")
        return str((directory / (name + suffix)).resolve())
    found = shutil.which(name)
    for candidate in ([found] if found else []) + [str(Path(root) / name) for root in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin")]:
        if Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return str(Path(candidate).resolve())
    raise RenderError(name + " is missing; install the supported media dependencies first.")


def command(args, cwd=None, binary=False, timeout=1800):
    result = subprocess.run(args, cwd=cwd, capture_output=True, timeout=timeout)
    error = result.stderr.decode("utf-8", "replace")
    require(result.returncode == 0, "Media command failed: " + error[-1800:])
    return (result.stdout if binary else result.stdout.decode("utf-8", "replace")), error


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def stream_duration(info, stream):
    # Container duration may describe a different, longer stream. It cannot
    # authorize picture/audio ranges on the stream the editor actually chose.
    try:
        result = float(stream.get("duration", 0))
    except (ValueError, TypeError):
        result = 0
    if not math.isfinite(result) or result <= 0:
        try:
            numerator, denominator = (float(value) for value in stream["time_base"].split("/"))
            result = float(stream["duration_ts"]) * numerator / denominator
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            result = 0
    if not math.isfinite(result) or result <= 0:
        duration_tag = stream.get("tags", {}).get("DURATION", "")
        match = re.fullmatch(r"(\d+):([0-5]\d):([0-5]\d(?:\.\d+)?)", str(duration_tag))
        result = int(match[1]) * 3600 + int(match[2]) * 60 + float(match[3]) if match else 0
        # FFmpeg's Matroska DURATION tag is the end timestamp, including a
        # positive stream offset. Negative codec lead is not usable picture.
        try:
            start = float(stream.get("start_time", 0))
            result = result - max(start, 0) if math.isfinite(start) else 0
        except (ValueError, TypeError):
            result = 0
    require(math.isfinite(result) and result > 0, "Every selected stream needs a known positive stream duration; container duration cannot authorize source ranges. Prepare a verified source with per-stream timing.")
    return result


class Media:
    def __init__(self, ffmpeg, ffprobe):
        self.ffmpeg, self.ffprobe, self.cache = ffmpeg, ffprobe, {}
        self.filters = command([ffmpeg, "-hide_banner", "-filters"], timeout=30)[0]
        self.filter_file_option = "-filter_complex_script" if "-filter_complex_script" in command([ffmpeg, "-hide_banner", "-h", "full"], timeout=30)[0] else "-/filter_complex"

    def get(self, path, video=False, audio=False):
        path = path_value(path)
        if str(path) not in self.cache:
            data = json.loads(command([self.ffprobe, "-v", "error", *INPUT_OPTIONS, "-show_streams", "-show_format", "-of", "json", str(path)], timeout=60)[0])
            videos = [s for s in data["streams"] if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")]
            audios = [s for s in data["streams"] if s["codec_type"] == "audio"]
            require(all(type(s.get("index")) is int and s["index"] >= 0 for s in videos + audios), "Cannot identify the selected media stream indexes.")
            self.cache[str(path)] = {"path": str(path), "info": data, "video": videos[0] if videos else None,
                                     "audio": audios[0] if audios else None, "sha256": sha(path)}
        item = self.cache[str(path)]
        require(not video or item["video"] is not None, "A selected picture input has no video stream.")
        require(not audio or item["audio"] is not None, "A selected voice or music input has no audio stream.")
        return item


def frame_time(value, label):
    value = number(value, label)
    require(abs(value * FPS - round(value * FPS)) < 0.0001, label + " must be on the 30 fps output frame grid; do not silently round approved cuts.")
    return value


def ranges(items, media, label, contiguous=False, body=None, audio=False):
    require(isinstance(items, list) and len(items) <= 400 and (items or not contiguous), label + " must be a bounded list of approved source ranges.")
    result, end = [], 0.0
    source_ranges = {}
    for item in items:
        fields(item, ("path", "source_in", "source_out", "output_in", "focal_x", "focal_y"), ("path", "source_in", "source_out", "output_in"))
        source = media.get(item["path"], video=True, audio=audio)
        start = number(item["source_in"], label + " source_in", maximum=86400)
        stop = number(item["source_out"], label + " source_out", maximum=86400)
        duration = frame_time(stop - start, label + " duration")
        require(duration >= 1 / FPS, "Every picture range must contain at least one output frame.")
        at = frame_time(item["output_in"], label + " output_in")
        require(abs(at - end) < 0.00001 if contiguous else at >= end - 0.00001, label + " output ranges overlap or leave an unsupported gap.")
        require(stop <= stream_duration(source["info"], source["video"]) + 0.002, label + " exceeds the selected video duration.")
        if audio:
            require(stop <= stream_duration(source["info"], source["audio"]) + 0.002, "A-roll range exceeds its recorded audio duration.")
            video_start = float(source["video"].get("start_time", 0))
            audio_start = float(source["audio"].get("start_time", 0))
            require(abs(video_start - audio_start) <= .002, "Source audio/video start offsets differ; prepare and verify a synchronized source or supply the approved aligned voice_track before rendering.")
        if label == "A-roll":
            prior = source_ranges.setdefault(source["path"], [])
            require(all(stop <= old_start + .00001 or start >= old_stop - .00001 for old_start, old_stop in prior), "A-roll repeats an overlapping source range; revise the approved edit plan.")
            prior.append((start, stop))
        end = at + duration
        require(body is None or end <= body + 0.00001, label + " cannot extend into the end card.")
        result.append({"path": source["path"], "source_in": start, "source_out": stop, "output_in": at, "output_out": end,
                       "duration": duration, "focal_x": number(item.get("focal_x", .5), "focal_x", maximum=1),
                       "focal_y": number(item.get("focal_y", .5), "focal_y", maximum=1)})
    require(not contiguous or body is None or abs(end - body) < .00001, label + " must cover the complete body duration.")
    return result, end


def text(value, label, multiline=False):
    require(isinstance(value, str) and 0 < len(value) <= 500, label + " must be nonempty approved text.")
    require(not any(c in "{}\\" or 0xD800 <= ord(c) <= 0xDFFF or (ord(c) < 32 and not (multiline and c == "\n")) for c in value), label + " contains unsupported control or subtitle markup characters.")
    require(value == value.strip(), label + " must have no surrounding whitespace.")
    return value


def motion_choice(value, overlays):
    fields(value, ("preference", "resolved", "reason"), ("preference", "resolved"))
    preference, resolved = value["preference"], value["resolved"]
    require(preference in ("simple", "light", "more", "choose"), "Unsupported motion-graphics preference.")
    require(resolved in ("simple", "light", "more"), "Motion graphics must resolve to simple, light or more before rendering.")
    require(preference == "choose" or preference == resolved,
            "The resolved motion-graphics choice must match the creator's explicit preference.")
    if preference == "choose":
        require("reason" in value, "Choose for me needs a short reason for the resolved motion-graphics choice.")
    if "reason" in value:
        reason = value["reason"]
        require(isinstance(reason, str) and 0 < len(reason) <= 300 and reason == reason.strip()
                and not any(ord(c) < 32 or 127 <= ord(c) <= 159 or 0xD800 <= ord(c) <= 0xDFFF for c in reason),
                "The motion-graphics reason must be nonblank text of at most 300 characters without control characters.")
    if resolved == "simple":
        require(not overlays, "Simple motion graphics cannot include extra overlays; requested captions and headline remain separate choices.")
    else:
        require(overlays, "Light or more motion graphics needs at least one composed overlay; visual intensity still needs local review.")
    return {**value, "overlay_count": len(overlays), "intensity": "unverified", "review_required": True}


def validate(plan, media):
    fields(plan, ("version", "layout", "a_roll", "broll", "voice_track", "music", "captions", "headline", "green_screen", "end_card", "font_file", "overlays", "motion_graphics"), ("version", "layout", "a_roll", "captions", "headline", "end_card"))
    require(type(plan["version"]) is int and plan["version"] == 1, "Unsupported render plan version.")
    require(plan["layout"] in ("talking_head", "green_screen", "split_screen"), "Unsupported presentation layout.")
    a_roll, body = ranges(plan["a_roll"], media, "A-roll", contiguous=True, audio="voice_track" not in plan)
    require(body <= 600, "Body duration exceeds ten minutes; split the requested output.")
    broll, _ = ranges(plan.get("broll", []), media, "B-roll", contiguous=plan["layout"] != "talking_head", body=body)
    overlays, _ = ranges(plan.get("overlays", []), media, "Overlay", body=body)
    motion = motion_choice(plan["motion_graphics"], overlays) if "motion_graphics" in plan else None
    for clip in overlays:
        pix = media.get(clip["path"])["video"].get("pix_fmt", "")
        require(pix.startswith(("yuva", "gbrap")) or pix in ("rgba", "bgra", "argb", "abgr", "rgba64le", "rgba64be"), "Transparent overlays require a decoded alpha-channel format.")
    fields(plan["end_card"], ("path",), ("path",))
    card = media.get(plan["end_card"]["path"], video=True)
    video = card["video"]
    sar = video.get("sample_aspect_ratio", "1:1")
    try:
        n, d = [float(value) for value in (sar if sar not in ("N/A", "0:1") else "1:1").split(":")]
        ratio = video["width"] * n / (video["height"] * d)
    except (ValueError, ZeroDivisionError):
        raise RenderError("The end-card pixel aspect ratio is invalid.")
    rotation = float(next((x["rotation"] for x in video.get("side_data_list", []) if "rotation" in x), video.get("tags", {}).get("rotate", 0)))
    if abs(rotation) % 180 == 90:
        ratio = 1 / ratio
    require(abs(ratio - W / H) < .002, "The supplied registered end card must already have the approved 9:16 aspect treatment; never crop or redraw it.")
    card_duration = stream_duration(card["info"], video)
    require(card_duration <= 60, "End-card duration exceeds the supported one-minute bound.")
    if card["audio"]:
        require(abs(float(card["audio"].get("start_time", 0)) - float(video.get("start_time", 0))) <= .002,
                "End-card audio/video start offsets differ; supply a verified synchronized registered card rather than shifting its approved soundtrack.")
        require(stream_duration(card["info"], card["audio"]) <= card_duration + .05,
                "End-card audio outlasts its picture; supply the verified complete card rather than truncating its approved soundtrack.")
    for key in ("voice_track", "music"):
        if key in plan:
            entry = plan[key]
            fields(entry, ("path", "source_in", "gain_db") if key == "music" else ("path", "source_in"), ("path", "source_in", "gain_db") if key == "music" else ("path", "source_in"))
            source = media.get(entry["path"], audio=True)
            start = number(entry["source_in"], key + " source_in", maximum=86400)
            require(start + body <= stream_duration(source["info"], source["audio"]) + .002, key + " is shorter than the body; audio is never looped or silently padded.")
            if key == "music":
                number(entry["gain_db"], "music gain_db", minimum=-60, maximum=0)
    captions, headline = plan["captions"], plan["headline"]
    fields(captions, ("style", "cards", "timings_measured"), ("style",))
    require(captions["style"] in ("off", "organic", "karaoke"), "Unsupported caption style.")
    cards = captions.get("cards", [])
    require(isinstance(cards, list) and len(cards) <= 600, "Caption cards must be a list of at most 600 measured cards.")
    if captions["style"] == "off":
        require(not cards, "No captions must not carry active caption cards.")
    else:
        require(cards and captions.get("timings_measured") is True, "Requested captions need explicitly measured and proofread word timings.")
    last = 0
    for caption in cards:
        fields(caption, ("start", "end", "words"), ("start", "end", "words"))
        start, end = number(caption["start"], "Caption start"), number(caption["end"], "Caption end")
        require(last <= start < end <= body, "Caption cards overlap, have no duration or enter the end card.")
        require(isinstance(caption["words"], list) and 1 <= len(caption["words"]) <= 5, "A caption card must contain one to five words.")
        last_word = start
        for word in caption["words"]:
            fields(word, ("text", "start", "end"), ("text", "start", "end"))
            require(len(text(word["text"], "Caption word").split()) == 1, "Each measured word must be one text token.")
            word_start, word_end = number(word["start"], "Word start"), number(word["end"], "Word end")
            require(last_word <= word_start < word_end <= end and word_end - word_start >= .02, "Measured words must be ordered, nonoverlapping and inside their caption card.")
            last_word = word_end
        last = end
    fields(headline, ("mode", "text", "start", "end"), ("mode",))
    require(headline["mode"] in ("off", "on"), "Headline mode must be on or off.")
    if headline["mode"] == "off":
        require(set(headline) == {"mode"}, "No headline must not carry an active text interval.")
    else:
        fields(headline, ("mode", "text", "start", "end"), ("mode", "text", "start", "end"))
        wording = text(headline["text"], "Headline", multiline=True)
        case_checked = wording.replace("UndrDog.com", "UNDRDOG.COM")
        require(case_checked == case_checked.upper(), "Approve an uppercase headline before rendering; preserve the canonical UndrDog.com casing if present.")
        require(4 <= len(wording.split()) <= 10 and len(wording.splitlines()) <= 2, "Headline needs four to ten words and at most two intentional lines.")
        start, end = number(headline["start"], "Headline start"), number(headline["end"], "Headline end")
        require(start <= .5 and start < end <= body, "Headline must begin by 0.5 seconds and clear before the end card.")
        require(end - start >= .4 + .3 * len(wording.split()), "Headline interval is too short to read; revise the approved timing.")
        if plan["layout"] == "split_screen":
            require(all(c["start"] >= end for c in cards), "Split-screen headline and captions share the full-canvas center; captions must start after the headline clears.")
    if captions["style"] != "off" or headline["mode"] != "off":
        require("font_file" in plan and re.search(r"\bass\s+V->V", media.filters), "Requested text needs the explicit Montserrat ExtraBold font file and FFmpeg ass/libass support.")
        path_value(plan["font_file"])
    if plan["layout"] == "green_screen":
        key = plan.get("green_screen")
        require(isinstance(key, dict), "Green screen needs explicit physical-backdrop or person-segmentation settings.")
        if key.get("mode") == "person":
            fields(key, ("mode", "model_path"), ("mode", "model_path"))
            verify_person_model(key["model_path"])
        else:
            fields(key, ("color", "similarity", "blend", "physical_backdrop_confirmed"), ("color", "similarity", "blend", "physical_backdrop_confirmed"))
            require(key["physical_backdrop_confirmed"] is True, "Physical keying requires a confirmed backdrop; use the separately installed person mode for ordinary footage.")
            require(isinstance(key["color"], str) and re.fullmatch(r"0x[0-9A-Fa-f]{6}", key["color"]), "Key color must be a six-digit 0xRRGGBB value.")
            number(key["similarity"], "Key similarity", minimum=.01, maximum=.3)
            number(key["blend"], "Key blend", minimum=0, maximum=.2)
    else:
        require("green_screen" not in plan, "Keying options apply only to the selected green-screen layout.")
    return {"a_roll": a_roll, "broll": broll, "overlays": overlays, "motion_graphics": motion, "body_duration": body,
            "end_card": card, "end_card_duration": card_duration}


def font_names(path):
    require(12 <= path.stat().st_size < 10 * 1024 * 1024, "Font file is not a supported bounded OpenType/TrueType font.")
    with path.open("rb") as stream:
        raw = stream.read(10 * 1024 * 1024)
    try:
        count = struct.unpack_from(">H", raw, 4)[0]
        tables = {raw[12 + n * 16:16 + n * 16]: struct.unpack_from(">II", raw, 20 + n * 16) for n in range(count)}
        offset, length = tables[b"name"]
        _, records, storage = struct.unpack_from(">HHH", raw, offset)
        names = []
        for n in range(records):
            platform, _, _, name_id, size, position = struct.unpack_from(">HHHHHH", raw, offset + 6 + n * 12)
            if name_id in (1, 2, 4, 6, 16, 17):
                value = raw[offset + storage + position:offset + storage + position + size]
                names.append(value.decode("utf-16-be" if platform in (0, 3) else "mac_roman"))
    except (KeyError, struct.error, UnicodeError):
        raise RenderError("Cannot verify the supplied font metadata.")
    joined = re.sub(r"[^a-z]", "", " ".join(names).lower())
    require("montserrat" in joined and "extrabold" in joined, "Use the bundled Montserrat ExtraBold font; silent font substitution is not supported.")
    return sorted(set(names))


def timestamp(seconds):
    centiseconds = int(round(seconds * 100))
    hours, centiseconds = divmod(centiseconds, 360000)
    minutes, centiseconds = divmod(centiseconds, 6000)
    secs, cs = divmod(centiseconds, 100)
    return f"{hours}:{minutes:02d}:{secs:02d}.{cs:02d}"


def ass_header(mask=False):
    white, ink = "&H00FFFFFF", "&H00212121"
    return f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
YCbCr Matrix: TV.709
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,{FAMILY},{CAPTION_SIZE},{white},{white},{white if mask else ink},{white if mask else '&H80212121'},0,0,0,0,100,100,0,0,1,6,3,5,0,0,0,1
Style: Headline,{FAMILY},{HEADLINE_SIZE},{white if mask else ink},{white},{white},{white},0,0,0,0,100,100,0,0,3,12,0,5,0,0,0,1
Style: Cap,{FAMILY},{HEADLINE_SIZE},{white},{white},{white},{white},0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def ass_event(start, end, style, wording, y=960, extra=""):
    return f"Dialogue: 0,{timestamp(start)},{timestamp(end)},{style},,0,0,0,,{{\\an5\\pos(540,{y}){extra}}}" + wording.replace("\n", "\\N")


def verify_font_log(log):
    selected = [line.lower() for line in log.splitlines() if "fontselect:" in line]
    require(selected and all("montserrat" in line.split("->")[-1] for line in selected), "FFmpeg did not use the supplied Montserrat font for all text.")
    require(not re.search(r"glyph.+not found|failed to find.+fallback", log, re.I), "A requested glyph is unavailable in the supplied font; do not substitute silently.")


def mask_bounds(raw):
    require(len(raw) == W * H, "Text measurement returned an incomplete frame.")
    # libass mask on black: include antialiased outline/shadow pixels above 8/255.
    mask = raw.translate(bytes(0 if n <= 8 else 255 for n in range(256)))
    xs, ys = [], []
    for y in range(H):
        row = mask[y * W:(y + 1) * W]
        if row.strip(b"\0"):
            ys.append(y)
            xs.extend((W - len(row.lstrip(b"\0")), len(row.rstrip(b"\0")) - 1))
    require(xs and ys, "Requested text produced no visible glyphs.")
    return [min(xs), min(ys), max(xs) + 1, max(ys) + 1]


def build_text(plan, media, work):
    captions, headline = plan["captions"], plan["headline"]
    if captions["style"] == "off" and headline["mode"] == "off":
        return {"enabled": False, "events": [], "font": None}
    font = path_value(plan["font_file"])
    names = font_names(font)
    (work / "fonts").mkdir()
    shutil.copyfile(font, work / "fonts" / "Montserrat-ExtraBold.ttf")
    measures = [("Caption", " ".join(w["text"] for w in c["words"])) for c in captions.get("cards", [])]
    measures.append(("Caption", "MMMMM"))  # unburned band when captions are off
    measures.append(("Cap", "H"))
    if headline["mode"] == "on":
        measures.append(("Headline", headline["text"]))
    measures = list(dict.fromkeys(measures))
    measured, events = {}, []
    # One mask-render command measures the actual requested glyphs and box extents.
    mask_script = ass_header(True) + "\n".join(ass_event(i / 10, (i + 1) / 10, style, value) for i, (style, value) in enumerate(measures)) + "\n"
    (work / "measure.ass").write_text(mask_script, encoding="utf-8")
    args = [media.ffmpeg, "-hide_banner", "-v", "verbose", "-f", "lavfi", "-i", f"color=c=black:s={W}x{H}:r=10",
            "-vf", "ass=measure.ass:fontsdir=fonts,format=gray", "-frames:v", str(len(measures)), "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1"]
    # Stream fixed-size frames instead of retaining a long caption rail in memory.
    with (work / "measure.log").open("wb") as log_file:
        process = subprocess.Popen(args, cwd=work, stdout=subprocess.PIPE, stderr=log_file)
        def timeout_measurement():
            try:
                if process.poll() is None:
                    process.kill()
            except OSError:
                pass
        watchdog = threading.Timer(120, timeout_measurement)
        watchdog.start()
        try:
            for key in measures:
                raw = bytearray()
                while len(raw) < W * H:
                    block = process.stdout.read(W * H - len(raw))
                    if not block:
                        break
                    raw.extend(block)
                measured[key] = mask_bounds(bytes(raw))
            require(process.wait(timeout=120) == 0, "Text measurement failed; inspect the local font and libass capability.")
        finally:
            watchdog.cancel()
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdout.close()
    verify_font_log((work / "measure.log").read_text(encoding="utf-8", errors="replace"))
    for (style, _), box in measured.items():
        require(box[2] - box[0] <= .85 * W, "Text exceeds 85% of the canvas; shorten or rebreak the approved wording rather than shrinking it.")
        require(box[0] > 0 and box[2] < W and box[1] > 0 and box[3] < H, "Text measurement reached the canvas edge and may be clipped.")
    cap = measured[("Cap", "H")]
    require(cap[3] - cap[1] >= .032 * H, "Measured headline cap height is below the 3.2% readability floor.")
    y = 960 if plan["layout"] == "split_screen" else 1056
    bottom = max(box[3] + y - 960 for (style, _), box in measured.items() if style == "Caption")
    headline_y = 960
    if headline["mode"] == "on":
        box = measured[("Headline", headline["text"])]
        if plan["layout"] != "split_screen":
            headline_y = int(math.ceil(bottom + .05 * H + 960 - box[1]))
        require(box[3] + headline_y - 960 <= .9 * H, "Headline would cross the 90% height limit; revise the text or layout.")
        events.append({"kind": "headline", "start": headline["start"], "end": headline["end"], "anchor": [540, headline_y],
                       "box": [box[0], box[1] + headline_y - 960, box[2], box[3] + headline_y - 960], "text": headline["text"]})
    lines = []
    if headline["mode"] == "on":
        lines.append(ass_event(headline["start"], headline["end"], "Headline", headline["text"], headline_y, "\\fad(0,300)"))
    for card in captions.get("cards", []):
        words = card["words"]
        wording = " ".join(word["text"] for word in words)
        box = measured[("Caption", wording)]
        events.append({"kind": "caption", "start": card["start"], "end": card["end"], "anchor": [540, y],
                       "box": [box[0], box[1] + y - 960, box[2], box[3] + y - 960], "text": wording,
                       "words": words, "style": captions["style"]})
        if captions["style"] == "organic":
            lines.append(ass_event(card["start"], card["end"], "Caption", wording, y))
        else:
            boundaries = sorted(set([card["start"], card["end"]] + [v for word in words for v in (word["start"], word["end"])]))
            for start, end in zip(boundaries, boundaries[1:]):
                active = next((i for i, word in enumerate(words) if word["start"] <= start < word["end"]), None)
                highlighted = " ".join(("{\\c&H002A61EC&}" + word["text"] + "{\\c&H00FFFFFF&}") if i == active else word["text"] for i, word in enumerate(words))
                lines.append(ass_event(start, end, "Caption", highlighted, y))
    (work / "captions.ass").write_text(ass_header() + "\n".join(lines) + "\n", encoding="utf-8")
    return {"enabled": True, "events": events, "font": {"sha256": sha(font), "names": names},
            "headline_cap_height_px": cap[3] - cap[1], "measurement": "actual libass masks at 1080x1920, including outline/shadow/boxes"}


def verify_person_model(value):
    path = path_value(value)
    require(path.stat().st_size == 249537 and sha(path) == PERSON_MODEL_SHA,
            "Person model differs from the reviewed model. Run the separate person setup check; no model is downloaded during rendering.")
    return {"model": "selfie_segmenter-float16-v1", "model_sha256": PERSON_MODEL_SHA,
            "runtime": "mediapipe", "runtime_version": PERSON_VERSION}


def check_person_runtime():
    try:
        import importlib.metadata
        require(importlib.metadata.version("mediapipe") == PERSON_VERSION,
                "Person mode needs the reviewed MediaPipe runtime; run person setup check with its isolated Python.")
    except importlib.metadata.PackageNotFoundError as error:
        raise RenderError("Person mode needs its separately installed local runtime. Run person setup and use its Python executable.") from error


def _create_person_segmenter_local(model_path):
    """Only the isolated worker imports native inference dependencies."""
    check_person_runtime()
    try:
        import mediapipe as mp
        import numpy as np
        from mediapipe.tasks import python
        from mediapipe.tasks.python import vision
    except ImportError as error:
        raise RenderError("Person mode needs its separately installed local runtime. Run person setup and use its Python executable.") from error

    class Segmenter:
        def __init__(self):
            try:
                model_bytes = path_value(model_path).read_bytes()
                require(len(model_bytes) == 249537 and hashlib.sha256(model_bytes).hexdigest() == PERSON_MODEL_SHA,
                        "Person model changed before loading; no output was published.")
                options = vision.ImageSegmenterOptions(
                    base_options=python.BaseOptions(model_asset_buffer=model_bytes, delegate=python.BaseOptions.Delegate.CPU),
                    running_mode=vision.RunningMode.VIDEO, output_confidence_masks=True,
                    output_category_mask=False)
                self.engine = vision.ImageSegmenter.create_from_options(options)
            except Exception as error:
                raise RenderError("The local person model could not start; no layout substitution was made.") from error

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.engine.close()

        def segment(self, raw, width, height, timestamp_ms):
            try:
                pixels = np.frombuffer(raw, dtype=np.uint8).reshape(height, width, 3)
                result = self.engine.segment_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=pixels), timestamp_ms)
                require(result.confidence_masks is not None and len(result.confidence_masks) == 1,
                        "Person model returned an unexpected mask; no output was published.")
                confidence = result.confidence_masks[0].numpy_view()
                require(confidence.size == width * height and np.isfinite(confidence).all(),
                        "Person model returned an invalid mask; no output was published.")
                return (np.clip(confidence, 0, 1) * 255).round().astype(np.uint8).tobytes()
            except RenderError:
                raise
            except Exception as error:
                raise RenderError("Person segmentation failed; inspect the selected runtime and footage before retrying.") from error

    return Segmenter()


class PersonWorker:
    """Native inference lives in a child so startup and frame hangs are killable."""
    def __init__(self, model_path, startup_timeout=60, frame_timeout=60):
        self.log = tempfile.TemporaryFile()
        self.child = None
        self.timer = None
        self.timed_out = threading.Event()
        self.frame = 0
        self.frame_timeout = frame_timeout
        try:
            self.child = subprocess.Popen([sys.executable, "-I", "-B", str(Path(__file__).resolve()),
                                           "--person-worker", str(path_value(model_path))],
                                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log)
            self.arm(startup_timeout)
            require(read_frame(self.child.stdout, 4) == b"RDY1" and not self.timed_out.is_set(),
                    "Person model startup failed or timed out; check the separate runtime setup.")
            self.timer.cancel()
        except Exception:
            self.close()
            raise

    def cancel(self):
        self.timed_out.set()
        if self.child is not None and self.child.poll() is None:
            self.child.kill()

    def arm(self, seconds):
        if self.timer is not None:
            self.timer.cancel()
        self.timer = threading.Timer(seconds, self.cancel)
        self.timer.daemon = True
        self.timer.start()

    def __enter__(self):
        return self

    def segment(self, raw, width, height, timestamp_ms):
        require((width, height) == (PERSON_WIDTH, PERSON_HEIGHT) and len(raw) == width * height * 3
                and timestamp_ms == round(self.frame * 1000 / FPS), "Person worker frame order/geometry is invalid.")
        self.arm(self.frame_timeout)
        try:
            self.child.stdin.write(raw)
            self.child.stdin.flush()
            result = read_frame(self.child.stdout, width * height)
            require(len(result) == width * height and not self.timed_out.is_set(),
                    "Person inference failed or timed out; no output was published.")
            self.frame += 1
            return result
        except (BrokenPipeError, OSError) as error:
            raise RenderError("Person inference process failed; no output was published.") from error
        finally:
            self.timer.cancel()

    def close(self):
        if self.timer is not None:
            self.timer.cancel()
        if self.child is not None:
            if self.child.poll() is None:
                self.child.kill()
            self.child.wait(timeout=30)
            for stream in (self.child.stdin, self.child.stdout):
                if stream is not None and not stream.closed:
                    try:
                        stream.close()
                    except BrokenPipeError:
                        pass
        self.log.close()

    def __exit__(self, *args):
        self.close()


def create_person_segmenter(model_path):
    check_person_runtime()
    return PersonWorker(model_path)


def person_worker(model_path):
    """Private binary protocol. Worker diagnostics belong only on stderr."""
    try:
        verify_person_model(model_path)
        with _create_person_segmenter_local(model_path) as engine:
            sys.stdout.buffer.write(b"RDY1")
            sys.stdout.buffer.flush()
            frame = 0
            while True:
                raw = read_frame(sys.stdin.buffer, PERSON_WIDTH * PERSON_HEIGHT * 3)
                if not raw:
                    return 0
                require(len(raw) == PERSON_WIDTH * PERSON_HEIGHT * 3, "Incomplete worker frame.")
                result = engine.segment(raw, PERSON_WIDTH, PERSON_HEIGHT, round(frame * 1000 / FPS))
                sys.stdout.buffer.write(result)
                sys.stdout.buffer.flush()
                frame += 1
    except Exception as error:
        print(str(error), file=sys.stderr)
        return 2


def read_frame(stream, size):
    """Pipe reads may be partial even before EOF, particularly on Windows."""
    result = bytearray()
    while len(result) < size:
        block = stream.read(size - len(result))
        if not block:
            break
        result.extend(block)
    return bytes(result)


def prepare_person_masks(plan, validated, media, work):
    if plan["layout"] != "green_screen" or plan["green_screen"].get("mode") != "person":
        return None
    started = time.perf_counter()
    model_path = plan["green_screen"]["model_path"]
    metadata = verify_person_model(model_path)
    require(re.search(r"\balphamerge\s+VV->V", media.filters) is not None,
            "Person layout needs FFmpeg alphamerge; rerun media setup with a suitable build.")
    paths, reports = [], []
    pixels = PERSON_WIDTH * PERSON_HEIGHT
    # Per-range sessions reset VIDEO timestamps at each approved cut. Decode the
    # same normalized cover crop/cadence used by the compositor, then downscale.
    for index, clip in enumerate(validated["a_roll"]):
        source = media.get(clip["path"])
        expected = round(clip["duration"] * FPS)
        mask_path = work / ("person-mask-" + str(index) + ".mkv")
        vf = picture_filter(clip, source, media, W, H)
        vf += f",scale={PERSON_WIDTH}:{PERSON_HEIGHT},format=rgb24"
        decoder_args = [media.ffmpeg, "-v", "error", "-nostdin", *INPUT_OPTIONS,
                        "-ss", str(clip["source_in"]), "-t", str(clip["duration"]), "-i", clip["path"],
                        "-map", f"0:{source['video']['index']}", "-an", "-sn", "-dn", "-vf", vf,
                        "-frames:v", str(expected), "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"]
        encoder_args = [media.ffmpeg, "-v", "error", "-nostdin", "-f", "rawvideo", "-pix_fmt", "gray",
                        "-s", f"{PERSON_WIDTH}x{PERSON_HEIGHT}", "-r", str(FPS), "-i", "pipe:0",
                        "-an", "-c:v", "ffv1", "-pix_fmt", "gray", "-n", str(mask_path)]
        decoder = encoder = timer = None
        timed_out = threading.Event()
        try:
            with create_person_segmenter(model_path) as segmenter, tempfile.TemporaryFile() as decode_log, tempfile.TemporaryFile() as encode_log:
                decoder = subprocess.Popen(decoder_args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=decode_log)
                encoder = subprocess.Popen(encoder_args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=encode_log)
                def expire():
                    timed_out.set()
                    if hasattr(segmenter, "cancel"):
                        segmenter.cancel()
                    for child in (decoder, encoder):
                        if child.poll() is None:
                            child.kill()
                timer = threading.Timer(min(1800, max(180, clip["duration"] * 30)), expire)
                timer.daemon = True
                timer.start()
                for frame in range(expected):
                    raw = read_frame(decoder.stdout, pixels * 3)
                    require(len(raw) == pixels * 3, "Person source decode ended before the approved frame count; no video was published.")
                    mask = segmenter.segment(raw, PERSON_WIDTH, PERSON_HEIGHT, round(frame * 1000 / FPS))
                    require(isinstance(mask, bytes) and len(mask) == pixels, "Person model returned malformed mask bytes; no video was published.")
                    encoder.stdin.write(mask)
                require(not decoder.stdout.read(1), "Person source decode exceeded the approved frame count.")
                encoder.stdin.close()
                require(decoder.wait(timeout=30) == 0 and encoder.wait(timeout=60) == 0 and not timed_out.is_set(),
                        "Person mask decoding or encoding failed; no video was published.")
        except (BrokenPipeError, subprocess.TimeoutExpired) as error:
            raise RenderError("Person mask processing failed or timed out; no output was published.") from error
        finally:
            if timer is not None:
                timer.cancel()
            for child in (decoder, encoder):
                if child is not None:
                    if child.poll() is None:
                        child.kill()
                    child.wait(timeout=30)
                    for stream in (child.stdin, child.stdout):
                        if stream is not None and not stream.closed:
                            stream.close()
        info = json.loads(command([media.ffprobe, "-v", "error", "-count_frames", "-show_streams", "-of", "json", str(mask_path)], timeout=120)[0])
        streams = info.get("streams", [])
        require(len(streams) == 1 and streams[0].get("codec_type") == "video"
                and streams[0].get("width") == PERSON_WIDTH and streams[0].get("height") == PERSON_HEIGHT
                and streams[0].get("pix_fmt") == "gray" and int(streams[0].get("nb_read_frames", 0)) == expected,
                "Encoded person mask differs from the approved geometry/frame count.")
        paths.append(str(mask_path))
        reports.append({"source_sha256": source["sha256"], "source_in": clip["source_in"], "source_out": clip["source_out"],
                        "output_in": clip["output_in"], "frames": expected})
    verify_person_model(model_path)
    validated["person_masks"] = paths
    return {**metadata, "mask_dimensions": [PERSON_WIDTH, PERSON_HEIGHT], "fps": FPS, "ranges": reports,
            "review_required": True, "quality": "unverified", "elapsed_seconds": round(time.perf_counter() - started, 3),
            "privacy": "Images and video are processed locally. The MediaPipe dependency may send performance/utilization metrics; no telemetry opt-out is provided by this helper."}


def green_check(plan, validated, media):
    if plan["layout"] != "green_screen" or plan["green_screen"].get("mode") == "person":
        return []
    color = bytes.fromhex(plan["green_screen"]["color"][2:])
    samples = []
    for clip in validated["a_roll"]:
        for fraction in (.05, .5, .95):
            at = clip["source_in"] + clip["duration"] * fraction
            video_index = media.get(clip["path"])["video"]["index"]
            raw, _ = command([media.ffmpeg, "-v", "error", *INPUT_OPTIONS, "-ss", str(at), "-i", clip["path"], "-map", f"0:{video_index}", "-vf", "scale=64:64", "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"], binary=True, timeout=60)
            require(len(raw) == 64 * 64 * 3, "Cannot inspect the selected key backdrop.")
            pixels = [(x, y) for y in range(64) for x in range(64) if y < 8 or x < 6 or x >= 58]
            matched = sum(sum((raw[(y * 64 + x) * 3 + c] - color[c]) ** 2 for c in range(3)) < 110 ** 2 for x, y in pixels)
            share = matched / len(pixels)
            require(share >= .6, "Green-screen sample failed the physical backdrop check. Use suitable keyed footage or select another layout; no arbitrary segmentation is attempted.")
            samples.append({"path": clip["path"], "source_time": at, "key_border_share": round(share, 4)})
    return samples


def alpha_check(validated, media):
    samples = []
    for clip in validated["overlays"]:
        at = clip["source_in"] + clip["duration"] / 2
        video_index = media.get(clip["path"])["video"]["index"]
        raw, _ = command([media.ffmpeg, "-v", "error", *INPUT_OPTIONS, "-ss", str(at), "-i", clip["path"],
                          "-map", f"0:{video_index}", "-vf", "alphaextract,scale=64:64", "-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1"], binary=True, timeout=60)
        require(len(raw) == 64 * 64 and min(raw) < 250 and max(raw) > 5,
                "An overlay must contain both visible pixels and actual transparency in its selected interval; an alpha format alone is insufficient.")
        samples.append({"path": clip["path"], "source_time": at, "alpha_min": min(raw), "alpha_max": max(raw)})
    return samples


def normalize_video(source, media, width, height, focal_x=.5, focal_y=.5, alpha=False, endcard=False):
    video = source["video"]
    hdr = video.get("color_transfer") in ("smpte2084", "arib-std-b67")
    if hdr:
        require("zscale" in media.filters and "tonemap" in media.filters, "HDR sources require real zscale/tonemap support.")
        color = "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,"
    elif alpha:
        color = ""
    else:
        known = video.get("color_space") not in (None, "unknown", "reserved") and video.get("color_primaries") not in (None, "unknown", "reserved") and video.get("color_transfer") not in (None, "unknown", "reserved")
        color = "colorspace=all=bt709" + ("" if known else ":iall=bt709") + ","
    square = "scale=w='trunc(iw*sar/2)*2':h=ih,setsar=1,"
    geometry = f"scale={width}:{height}" if endcard else f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}:(iw-ow)*{focal_x}:(ih-oh)*{focal_y}"
    return f"{color}{square}{geometry},setsar=1,fps={FPS},format={'rgba' if alpha else 'yuv420p'},setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv"


def mean_volume(media, path, start, duration):
    source = media.get(path, audio=True)
    _, log = command([media.ffmpeg, "-hide_banner", "-v", "info", *INPUT_OPTIONS, "-ss", str(start), "-i", path,
                      "-map", f"0:{source['audio']['index']}", "-t", str(duration), "-vn", "-sn", "-dn", "-af", "volumedetect", "-f", "null", "-"], timeout=180)
    match = re.search(r"mean_volume:\s*(-?[0-9.]+) dB", log)
    require(match is not None, "Cannot measure the selected audio level.")
    return float(match.group(1))


def picture_filter(clip, source, media, width, height, alpha=False):
    return (f"trim=duration={clip['duration']},setpts=PTS-STARTPTS,"
            + normalize_video(source, media, width, height, clip["focal_x"], clip["focal_y"], alpha))


def compile_graph(plan, validated, media, work, preview):
    inputs, graph = [], []
    def add(path, start=None, duration=None):
        index = sum(token == "-i" for token in inputs)
        inputs.extend(INPUT_OPTIONS)
        if start is not None:
            inputs.extend(("-ss", str(start)))
        if duration is not None:
            inputs.extend(("-t", str(duration)))
        inputs.extend(("-i", path))
        return index
    def picture(clip, width, height, name, alpha=False):
        index = add(clip["path"], clip["source_in"], clip["duration"])
        source = media.get(clip["path"])
        vf = picture_filter(clip, source, media, width, height, alpha)
        graph.append(f"[{index}:{source['video']['index']}]{vf}[{name}]")
        return index
    audio_labels, video_labels = [], []
    for i, clip in enumerate(validated["a_roll"]):
        index = picture(clip, W, H // 2 if plan["layout"] == "split_screen" else H, f"av{i}")
        video_labels.append(f"[av{i}]")
        if "voice_track" not in plan:
            audio_index = media.get(clip["path"])["audio"]["index"]
            graph.append(f"[{index}:{audio_index}]atrim=duration={clip['duration']},asetpts=PTS-STARTPTS,aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[aa{i}]")
            audio_labels.append(f"[aa{i}]")
    graph.append("".join(video_labels) + f"concat=n={len(video_labels)}:v=1:a=0[creator]")
    if "voice_track" in plan:
        voice = plan["voice_track"]
        idx = add(str(path_value(voice["path"])), voice["source_in"], validated["body_duration"])
        audio_index = media.get(voice["path"])["audio"]["index"]
        graph.append(f"[{idx}:{audio_index}]atrim=duration={validated['body_duration']},asetpts=PTS-STARTPTS,aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[voice]")
    else:
        graph.append("".join(audio_labels) + f"concat=n={len(audio_labels)}:v=0:a=1[voice]")
    current = "creator"
    if plan["layout"] == "talking_head":
        for i, clip in enumerate(validated["broll"]):
            picture(clip, W, H, f"bv{i}")
            graph.append(f"[bv{i}]setpts=PTS+{clip['output_in']}/TB[bt{i}]")
            graph.append(f"[{current}][bt{i}]overlay=eof_action=pass:repeatlast=0:enable='gte(t,{clip['output_in']})*lt(t,{clip['output_out']})'[body{i}]")
            current = f"body{i}"
    else:
        for i, clip in enumerate(validated["broll"]):
            picture(clip, W, H // 2 if plan["layout"] == "split_screen" else H, f"bv{i}")
        graph.append("".join(f"[bv{i}]" for i in range(len(validated["broll"]))) + f"concat=n={len(validated['broll'])}:v=1:a=0[background]")
        if plan["layout"] == "split_screen":
            graph.append("[creator][background]vstack=inputs=2[layout]")
        else:
            key = plan["green_screen"]
            if key.get("mode") == "person":
                for i, path in enumerate(validated["person_masks"]):
                    idx = add(path)
                    graph.append(f"[{idx}:0]setpts=PTS-STARTPTS,fps={FPS},format=gray[pm{i}]")
                graph.append("".join(f"[pm{i}]" for i in range(len(validated["person_masks"])))
                             + f"concat=n={len(validated['person_masks'])}:v=1:a=0,scale={W}:{H}:flags=bilinear,format=gray[personmask]")
                graph.append("[creator][personmask]alphamerge[keyed]")
            else:
                graph.append(f"[creator]chromakey={key['color']}:{key['similarity']}:{key['blend']}[keyed]")
            graph.append("[background][keyed]overlay=shortest=1[layout]")
        current = "layout"
    for i, clip in enumerate(validated["overlays"]):
        picture(clip, W, H, f"ov{i}", alpha=True)
        graph.append(f"[ov{i}]setpts=PTS+{clip['output_in']}/TB[ot{i}]")
        graph.append(f"[{current}][ot{i}]overlay=eof_action=pass:repeatlast=0:enable='gte(t,{clip['output_in']})*lt(t,{clip['output_out']})'[overlay{i}]")
        current = f"overlay{i}"
    if (work / "captions.ass").exists():
        graph.append(f"[{current}]ass=captions.ass:fontsdir=fonts[textbody]")
        current = "textbody"
    body = validated["body_duration"]
    if "music" in plan:
        music = plan["music"]
        idx = add(str(path_value(music["path"])), music["source_in"], body)
        audio_index = media.get(music["path"])["audio"]["index"]
        fade = min(.5, body / 2)
        graph.append(f"[{idx}:{audio_index}]atrim=duration={body},asetpts=PTS-STARTPTS,aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,volume={music['gain_db']}dB,afade=t=in:d={fade},afade=t=out:st={body-fade}:d={fade}[music]")
        graph.append("[voice][music]amix=inputs=2:duration=first:normalize=0[bodyaudio]")
    else:
        graph.append("[voice]anull[bodyaudio]")
    card = validated["end_card"]
    idx = add(card["path"])
    vf = normalize_video(card, media, W, H, endcard=True)
    graph.append(f"[{idx}:{card['video']['index']}]setpts=PTS-STARTPTS,{vf}[endv]")
    end_duration = validated["end_card_duration"]
    if card["audio"]:
        graph.append(f"[{idx}:{card['audio']['index']}]asetpts=PTS-STARTPTS,aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,apad,atrim=duration={end_duration}[enda]")
    else:
        graph.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={end_duration}[enda]")
    graph.append(f"[{current}]trim=duration={body},setpts=PTS-STARTPTS[bodyfinal]")
    graph.append(f"[bodyfinal][bodyaudio][endv][enda]concat=n=2:v=1:a=1[wholev][audio]")
    graph.append("[wholev]" + ("scale=360:640," if preview else "") + "format=yuv420p[video]")
    (work / "filter.txt").write_text(";\n".join(graph), encoding="utf-8")
    return inputs


def render(plan_path, output, preview=False):
    started = time.perf_counter()
    stage_seconds = {}
    safe_output(output)
    receipt_path = output.with_suffix(output.suffix + ".json")
    require(not receipt_path.exists(), "Choose a new output name; its review receipt already exists.")
    plan, plan_hash = read_plan(plan_path, capture_hash=True)
    ffmpeg, ffprobe = executable("ffmpeg"), executable("ffprobe")
    media = Media(ffmpeg, ffprobe)
    validated = validate(plan, media)
    require(str(output.resolve()) not in media.cache, "Output cannot replace an input.")
    stage_seconds["probe_validate"] = round(time.perf_counter() - started, 3)
    lock_path = output.with_suffix(output.suffix + ".render.lock")
    lock = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(lock)
    try:
        with tempfile.TemporaryDirectory(prefix=".creator-render-", dir=output.parent) as temporary:
            work = Path(temporary)
            stage_start = time.perf_counter()
            text_report = build_text(plan, media, work)
            key_report = green_check(plan, validated, media)
            person_report = prepare_person_masks(plan, validated, media, work)
            if person_report is not None:
                stage_seconds["person_segmentation"] = person_report["elapsed_seconds"]
            alpha_report = alpha_check(validated, media)
            audio_report = {"voice_content": "approved source audio; no automatic speech cleanup or normalization", "music": None}
            if "music" in plan:
                if "voice_track" in plan:
                    voice = plan["voice_track"]
                    voice_mean = mean_volume(media, voice["path"], voice["source_in"], validated["body_duration"])
                else:
                    levels = [(mean_volume(media, clip["path"], clip["source_in"], clip["duration"]), clip["duration"]) for clip in validated["a_roll"]]
                    voice_mean = 10 * math.log10(sum(10 ** (level / 10) * duration for level, duration in levels) / validated["body_duration"])
                music = plan["music"]
                music_mean = mean_volume(media, music["path"], music["source_in"], validated["body_duration"])
                relative = music_mean + music["gain_db"] - voice_mean
                audio_report["music"] = {"gain_db": music["gain_db"], "voice_mean_dbfs": voice_mean, "music_source_mean_dbfs": music_mean,
                                         "relative_to_voice_db_before_fades": round(relative, 2), "target_relative_db": -18,
                                         "level_adjustment_review_required": abs(relative + 18) > 2, "body_only": True}
            inputs = compile_graph(plan, validated, media, work, preview)
            stage_seconds["text_key_audio_prepare"] = round(max(0, time.perf_counter() - stage_start - (person_report["elapsed_seconds"] if person_report else 0)), 3)
            stage_start = time.perf_counter()
            _, log = command([ffmpeg, "-hide_banner", "-v", "verbose", "-nostdin", *inputs, media.filter_file_option, "filter.txt",
                              "-map", "[video]", "-map", "[audio]", "-c:v", "libx264", "-preset", "fast", "-crf", "18",
                              "-maxrate", "20M", "-bufsize", "40M", "-profile:v", "high",
                              "-pix_fmt", "yuv420p", "-r", str(FPS), "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                              "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv",
                              "-movflags", "+faststart", "-n", "result.mp4"], cwd=work)
            stage_seconds["encode"] = round(time.perf_counter() - stage_start, 3)
            stage_start = time.perf_counter()
            if text_report["enabled"]:
                verify_font_log(log)
            final = work / "result.mp4"
            encoded_info, decode_errors = command([ffprobe, "-v", "error", "-count_frames", "-show_streams", "-show_format", "-of", "json", str(final)], timeout=600)
            require(not decode_errors.strip(), "The encoded output has decoding errors.")
            final_info = json.loads(encoded_info)
            video = next(stream for stream in final_info["streams"] if stream["codec_type"] == "video")
            expected_size = (360, 640) if preview else (W, H)
            require((video["width"], video["height"]) == expected_size and video["r_frame_rate"] == "30/1", "Encoded geometry or frame cadence differs from the render contract.")
            actual = float(final_info["format"]["duration"])
            expected = validated["body_duration"] + validated["end_card_duration"]
            require(abs(actual - expected) <= .1, "Encoded duration differs from the approved body plus complete end card.")
            expected_frames = round(validated["body_duration"] * FPS) + int(math.floor(validated["end_card_duration"] * FPS + .5))
            require(int(video.get("nb_read_frames", 0)) == expected_frames, "Decoded frame count differs from the approved body and frame-conformed full end card.")
            for source in media.cache.values():
                require(sha(Path(source["path"])) == source["sha256"], "An input changed during rendering; no output was published.")
            require(sha(plan_path) == plan_hash, "The approved plan changed during rendering; no output was published.")
            if person_report is not None:
                verify_person_model(plan["green_screen"]["model_path"])
            receipt = {"ok": True, "status": "rendered_needs_review", "tool_version": VERSION, "plan_sha256": plan_hash,
                       "output": str(output), "output_sha256": sha(final), "preview": preview, "layout": plan["layout"],
                       "body_duration": validated["body_duration"], "duration": actual, "dimensions": list(expected_size), "fps": FPS,
                       "sources": [{"path": s["path"], "sha256": s["sha256"],
                                    "video_stream_index": s["video"]["index"] if s["video"] else None,
                                    "audio_stream_index": s["audio"]["index"] if s["audio"] else None} for s in media.cache.values()],
                       "source_map": {"a_roll": validated["a_roll"], "broll": validated["broll"], "overlays": validated["overlays"], "voice_track": plan.get("voice_track")},
                       "end_card": {"path": validated["end_card"]["path"], "sha256": validated["end_card"]["sha256"],
                                    "output_in": validated["body_duration"], "duration": validated["end_card_duration"],
                                    "full_canvas": True, "source_has_audio": validated["end_card"]["audio"] is not None, "registration_verified": False},
                       "text": text_report, "motion_graphics": validated["motion_graphics"], "key_samples": key_report, "person_segmentation": person_report, "alpha_samples": alpha_report, "audio": audio_report,
                       "machine_checks": {"decoded": True, "decoded_video_frames": int(video["nb_read_frames"]), "expected_video_frames": expected_frames,
                                          "dimensions_and_cadence": True, "duration": True, "sources_unchanged": True, "plan_unchanged": True},
                       "review_required": ["actual frames and text legibility/contrast", "motion-graphics intensity and placement when selected", "speech boundaries, sync and final listening", "encoded loudness and true peak", "product and registered end-card identity", "green matte edges when selected"],
                       "render_seconds": stage_seconds["encode"]}
            # A same-volume hard link publishes only if the final filename is absent.
            safe_output(output)
            os.link(final, output)
            stage_seconds["verify_publish"] = round(time.perf_counter() - stage_start, 3)
            receipt["stage_seconds"] = stage_seconds
            receipt["elapsed_seconds"] = round(time.perf_counter() - started, 3)
            try:
                with receipt_path.open("x", encoding="utf-8") as stream:
                    json.dump(receipt, stream, ensure_ascii=False, indent=2, allow_nan=False)
                    stream.write("\n")
            except Exception:
                output.unlink()
                raise
            return receipt
    finally:
        lock_path.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--preview", action="store_true", help="Render the same timeline at 360x640; final composition is downscaled after all layers.")
    try:
        args = parser.parse_args()
        receipt = render(path_value(args.plan), path_value(args.output, existing=False), args.preview)
        print(json.dumps(receipt, ensure_ascii=True, allow_nan=False))
        return 0
    except (RenderError, OSError, subprocess.TimeoutExpired, ValueError) as error:
        print(json.dumps({"ok": False, "status": "failed", "error": str(error)}))
        return 2


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--person-worker":
        sys.exit(person_worker(sys.argv[2]))
    sys.exit(main())
