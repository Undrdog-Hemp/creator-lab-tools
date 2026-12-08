#!/usr/bin/env python3
"""Map local revision notes between hash-identified renderer exports.

Python 3.9+ standard library only. Usage: map_revisions.py --plan ABS_JSON
This reads receipts and exports, emits mapping advice, and writes nothing.
Original source files are never opened. See map-revisions.md for the trust
boundary, half-open ranges, explicit anchors, and required human review.
"""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import time

VERSION = "2026-11-19.2"
MAX_PLAN = 256 * 1024
MAX_RECEIPT = 2 * 1024 * 1024
MAX_OUTPUT = 8 * 1024 * 1024
EPS = 1e-8
ANCHORS = ("a_roll", "broll", "voice", "end_card")
DOMAIN = b"undrdog-revision-map-v1\n"


class MappingError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def require(condition, code, message):
    if not condition:
        raise MappingError(code, message)


def fields(value, allowed, required=()):
    require(isinstance(value, dict) and not (set(value) - set(allowed)) and not (set(required) - set(value)),
            "invalid_fields", "A mapping entry has missing or unsupported fields.")


def number(value, minimum=0, maximum=86400):
    require(type(value) in (int, float) and minimum <= value <= maximum and math.isfinite(value),
            "invalid_number", "Use a finite number within the supported time range.")
    return float(value)


def integer(value, minimum, maximum):
    require(type(value) is int and minimum <= value <= maximum,
            "invalid_integer", "A stream index or count is outside the supported integer range.")
    return value


def text(value, maximum, multiline=False):
    require(isinstance(value, str) and 0 < len(value) <= maximum and bool(value.strip()) and
            not any((ord(c) < 32 and not (multiline and c in "\n\t")) or 0xD800 <= ord(c) <= 0xDFFF for c in value),
            "invalid_text", "Use bounded text without unsupported control characters.")
    return value


def hash_value(value):
    require(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None,
            "invalid_hash", "Supply an exact lowercase SHA-256 fingerprint.")
    return value


def timestamp(value):
    if type(value) in (int, float):
        return number(value)
    require(isinstance(value, str) and len(value) <= 16 and
            re.fullmatch(r"(?:0|[1-9][0-9]*):[0-5][0-9](?:\.[0-9]{1,3})?|(?:0|[1-9][0-9]*):[0-5][0-9]:[0-5][0-9](?:\.[0-9]{1,3})?", value) is not None,
            "invalid_timestamp", "Use seconds, M:SS(.sss), or H:MM:SS(.sss); ambiguous shorthand must be clarified first.")
    parts = value.split(":")
    seconds = float(parts[-1]) + 60 * int(parts[-2])
    if len(parts) == 3:
        seconds += 3600 * int(parts[0])
    return number(seconds)


def local_path(value):
    require(isinstance(value, (str, Path)), "invalid_path", "Select an absolute local file path.")
    value = str(value)
    text(value, 4096)
    require(not value.replace("\\", "/").startswith(("//", "/??/")), "invalid_path", "Network shares and device paths are not supported.")
    tail = value[2:] if re.match(r"^[A-Za-z]:", value) else value
    require(not (":" in tail and (os.name == "nt" or re.match(r"^[A-Za-z]:", value))),
            "invalid_path", "Windows alternate data streams are not supported.")
    path = Path(value)
    require(path.is_absolute() and ".." not in path.parts, "invalid_path", "Use an absolute local path without parent traversal.")
    for part in (path, *path.parents):
        info = part.lstat()
        require(not stat.S_ISLNK(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & 0x400),
                "redirected_path", "Selected files cannot contain symlinks or reparse points.")
    require(path.is_file(), "missing_file", "A selected input is missing or is not a regular file.")
    return path


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate_json_key", "JSON contains duplicate fields.")
        result[key] = value
    return result


def read_json(path, maximum):
    path = local_path(path)
    with path.open("rb") as stream:
        raw = stream.read(maximum + 1)
    require(len(raw) <= maximum, "input_too_large", "A selected JSON input exceeds its supported size limit.")
    try:
        result = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_object,
                            parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        pending = [(result, 0)]
        while pending:
            value, depth = pending.pop()
            require(depth <= 16, "invalid_json", "JSON nesting exceeds the supported limit.")
            if isinstance(value, dict):
                pending.extend((v, depth + 1) for v in value.values())
            elif isinstance(value, list):
                pending.extend((v, depth + 1) for v in value)
            elif type(value) is float:
                require(math.isfinite(value), "invalid_json", "JSON numbers must be finite.")
        return result, hashlib.sha256(raw).hexdigest()
    except (UnicodeError, ValueError, RecursionError):
        raise MappingError("invalid_json", "Use bounded UTF-8 JSON with finite numbers.") from None


def sha(path):
    path = local_path(path)
    require(path.stat().st_size <= 16 * 1024 ** 3, "file_too_large", "A selected export exceeds the 16 GiB verification limit.")
    digest, started = hashlib.sha256(), time.monotonic()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            require(time.monotonic() - started <= 600, "hash_timeout", "A selected file could not be hashed within the bounded verification time.")
            digest.update(block)
    return digest.hexdigest()


def close(a, b):
    return abs(a - b) <= EPS


def clean(value):
    return round(value, 12)


def interval(start, end=None):
    result = {"start": clean(start)}
    if end is not None:
        result["end"] = clean(end)
    return result


def source_identity(span, start, end=None):
    return {"sha256": span["sha256"], "stream_index": span["stream_index"], **interval(start, end)}


def same_source(a, b):
    return a["sha256"] == b["sha256"] and a["stream_index"] == b["stream_index"]


def table_span(source, stream, source_in, source_out, output_in, index):
    require(source.get(stream) is not None, "missing_stream_identity", "An anchor has no recorded identity for its selected media stream.")
    return {"sha256": source["sha256"], "stream_index": source[stream], "source_in": source_in,
            "source_out": source_out, "output_in": output_in, "output_out": output_in + source_out - source_in,
            "range_index": index}


def validate_receipt(receipt):
    require(isinstance(receipt, dict) and receipt.get("ok") is True and receipt.get("status") == "rendered_needs_review",
            "invalid_receipt", "Select a successful Creator Lab renderer receipt for the viewed export.")
    require(receipt.get("layout") in ("talking_head", "green_screen", "split_screen"), "invalid_receipt", "The receipt uses an unsupported layout.")
    fps = integer(receipt.get("fps"), 30, 30)
    body = number(receipt.get("body_duration"), minimum=1 / fps, maximum=600)
    duration = number(receipt.get("duration"), minimum=body, maximum=660.1)
    require(abs(body * fps - round(body * fps)) < .0001, "invalid_receipt", "The receipt body is not on its output frame grid.")
    sources = receipt.get("sources")
    require(isinstance(sources, list) and 1 <= len(sources) <= 1205, "invalid_receipt", "The receipt needs bounded recorded source identities.")
    identities = {}
    for source in sources:
        fields(source, ("path", "sha256", "video_stream_index", "audio_stream_index"), ("path", "sha256", "video_stream_index", "audio_stream_index"))
        # Source paths are opaque receipt labels. Do not stat, resolve, or open
        # them: an original may have moved or been removed since rendering.
        path = text(source["path"], 4096)
        hash_value(source["sha256"])
        for key in ("video_stream_index", "audio_stream_index"):
            if source[key] is not None:
                integer(source[key], 0, 65535)
        require(source["video_stream_index"] is not None or source["audio_stream_index"] is not None,
                "invalid_receipt", "A source identity has no selected media stream.")
        require(path not in identities, "invalid_receipt", "Receipt source labels must be unique.")
        identities[path] = source
    mapping = receipt.get("source_map")
    fields(mapping, ("a_roll", "broll", "overlays", "voice_track"), ("a_roll", "broll", "overlays", "voice_track"))
    tables = {}
    for layer in ("a_roll", "broll", "overlays"):
        entries = mapping[layer]
        require(isinstance(entries, list) and len(entries) <= 400 and (entries or layer != "a_roll"),
                "invalid_receipt", "Receipt picture ranges must be bounded lists with at least one A-roll range.")
        table, previous = [], 0.0
        for index, entry in enumerate(entries):
            fields(entry, ("path", "source_in", "source_out", "output_in", "output_out", "duration", "focal_x", "focal_y"),
                   ("path", "source_in", "source_out", "output_in", "output_out", "duration"))
            path = text(entry["path"], 4096)
            require(path in identities, "invalid_receipt", "A mapped range has no matching recorded source identity.")
            start, stop = number(entry["source_in"]), number(entry["source_out"])
            at, until, length = number(entry["output_in"], maximum=600), number(entry["output_out"], maximum=600), number(entry["duration"], maximum=600)
            require(stop > start and length >= 1 / fps - EPS and close(stop - start, length) and close(until - at, length),
                    "invalid_receipt", "Receipt source and output range durations disagree.")
            require(abs(length * fps - round(length * fps)) < .0001 and abs(at * fps - round(at * fps)) < .0001,
                    "invalid_receipt", "Receipt picture ranges are not on the output frame grid.")
            contiguous = layer == "a_roll" or (layer == "broll" and receipt["layout"] != "talking_head")
            require((close(at, previous) if contiguous else at >= previous - EPS) and until <= body + EPS,
                    "invalid_receipt", "Receipt picture ranges overlap or have unsupported timeline gaps.")
            for focal in ("focal_x", "focal_y"):
                if focal in entry:
                    number(entry[focal], maximum=1)
            table.append(table_span(identities[path], "video_stream_index", start, stop, at, index))
            previous = until
        if layer == "a_roll" or (layer == "broll" and receipt["layout"] != "talking_head"):
            require(close(previous, body), "invalid_receipt", "A required picture layer does not cover the complete body.")
        tables[layer] = table
    voice = mapping["voice_track"]
    if voice is not None:
        fields(voice, ("path", "source_in"), ("path", "source_in"))
        path = text(voice["path"], 4096)
        require(path in identities, "invalid_receipt", "The voice track has no recorded source identity.")
        start = number(voice["source_in"])
        require(start + body <= 87000, "invalid_receipt", "The voice track source interval exceeds the supported bound.")
        tables["voice"] = [table_span(identities[path], "audio_stream_index", start, start + body, 0, 0)]
    else:
        tables["voice"] = [table_span(identities[entry["path"]], "audio_stream_index", span["source_in"], span["source_out"], span["output_in"], index)
                           for index, (entry, span) in enumerate(zip(mapping["a_roll"], tables["a_roll"]))]
    card = receipt.get("end_card")
    require(isinstance(card, dict) and card.get("full_canvas") is True, "invalid_receipt", "The receipt needs the complete end-card identity.")
    path = text(card.get("path"), 4096)
    require(path in identities and hash_value(card.get("sha256")) == identities[path]["sha256"], "invalid_receipt", "End-card identities disagree.")
    card_duration = number(card.get("duration"), minimum=1 / fps / 2, maximum=60)
    require(close(number(card.get("output_in"), maximum=600), body), "invalid_receipt", "The end card does not start at the body boundary.")
    checks = receipt.get("machine_checks")
    require(isinstance(checks, dict) and all(checks.get(k) is True for k in ("decoded", "dimensions_and_cadence", "duration", "sources_unchanged", "plan_unchanged")),
            "invalid_receipt", "The receipt lacks the renderer's completed machine checks.")
    frame_count = integer(checks.get("decoded_video_frames"), 1, 19800)
    require(integer(checks.get("expected_video_frames"), 1, 19800) == frame_count == round(body * fps) + math.floor(card_duration * fps + .5),
            "invalid_receipt", "Recorded frame counts disagree with the body and full end card.")
    picture_end = frame_count / fps
    require(abs(duration - picture_end) <= .11, "invalid_receipt", "Recorded export and picture durations disagree.")
    # Do not claim the rounded final held frame or audio/container padding has
    # an exact source-time correspondence beyond the original card picture.
    retained_card = min(card_duration, picture_end - body)
    tables["end_card"] = [table_span(identities[path], "video_stream_index", 0, retained_card, body, 0)]
    return {"tables": tables, "body": body, "duration": duration, "picture_end": picture_end,
            "layout": receipt["layout"], "external_voice": voice is not None,
            "text_present": bool(isinstance(receipt.get("text"), dict) and receipt["text"].get("enabled")),
            "end_card_quantized": not close(retained_card, picture_end - body)}


class Budget:
    def __init__(self):
        self.remaining = 20000

    def use(self, count=1):
        self.remaining -= count
        require(self.remaining >= 0, "mapping_too_large", "Mapping has too many fragments or candidate occurrences; split the note batch.")


def current_candidates(span, start, stop, target, budget, side=None):
    identity_matches = [item for item in target if same_source(item, span)]
    selected = []
    for item in identity_matches:
        if stop is not None:
            # All target source boundaries were inserted before this call.
            # Midpoint membership avoids using a tolerance to fill tiny gaps.
            middle = (start + stop) / 2
            hit = item["source_in"] <= middle < item["source_out"]
        elif side == "before":
            hit = item["source_in"] < start - EPS and start <= item["source_out"] + EPS
        else:
            hit = item["source_in"] <= start + EPS and start < item["source_out"] - EPS
        if hit:
            at = item["output_in"] + start - item["source_in"]
            selected.append({**interval(at, None if stop is None else at + stop - start), "range_index": item["range_index"]})
    budget.use(len(selected))
    status = "ambiguous" if len(selected) > 1 else "mapped" if selected else "removed" if identity_matches else "unmatched_source"
    return status, selected


def outside_reason(at, reviewed, anchor):
    if at >= reviewed["picture_end"] - EPS:
        return "outside_picture_or_container_padding"
    if at >= reviewed["body"] - EPS and anchor != "end_card":
        return "end_card_requires_end_card_anchor"
    if anchor == "end_card":
        return "outside_recorded_end_card_source_time"
    return "anchor_not_present_at_reviewed_time"


def current_boundary_contexts(span, source_time, candidates, target, budget):
    """Retain matching occurrences and their actual current-timeline neighbors.

    The shot before a target cut need not have the note's source identity or
    adjacent source time. Its identity is context, never another inferred
    match. Source-end-only occurrences retain the existing removed-edge
    boundary behavior even when no half-open point candidate remains.
    """
    occurrences = list(candidates)
    for item in target:
        if same_source(item, span) and close(item["source_out"], source_time):
            occurrence = {"start": clean(item["output_out"]), "range_index": item["range_index"]}
            if occurrence not in occurrences:
                occurrences.append(occurrence)
    neighbors = []
    for occurrence in occurrences:
        at = occurrence["start"]
        before = [item for item in target if close(item["output_out"], at)]
        after = [item for item in target if close(item["output_in"], at)]
        neighbors.append((occurrence, before, after))
    if not any(before for _, before, _ in neighbors):
        return None
    contexts = []
    for occurrence, before, after in neighbors:
        at = occurrence["start"]
        if not before:
            # Another occurrence lands at a cut, but this candidate remains
            # inside a shot (or at the beginning of this anchor's coverage).
            item = next(item for item in target if item["range_index"] == occurrence["range_index"])
            budget.use(2)
            contexts.append({"side": "at", "context_only": True, "occurrence": occurrence,
                             "current": occurrence, "source": source_identity(item, source_time),
                             "status": "mapped", "candidates": [occurrence]})
            continue
        for side, spans in (("before", before), ("after", after)):
            if not spans:
                budget.use()
                contexts.append({"side": side, "context_only": True, "occurrence": occurrence,
                                 "current": interval(at), "status": "outside_anchor", "candidates": [],
                                 "reason": "current_anchor_gap_or_end"})
            for item in spans:
                source_at = item["source_out"] if side == "before" else item["source_in"]
                candidate = {**interval(at), "range_index": item["range_index"]}
                budget.use(2)
                contexts.append({"side": side, "context_only": True, "occurrence": occurrence,
                                 "current": candidate, "source": source_identity(item, source_at),
                                 "status": "mapped", "candidates": [candidate]})
    return contexts


def point_fragment(at, anchor, reviewed, current, budget):
    table, target = reviewed["tables"][anchor], current["tables"][anchor]
    before = [item for item in table if close(item["output_out"], at)]
    after = [item for item in table if close(item["output_in"], at)]
    budget.use()
    if before:
        contexts = []
        for side, spans in (("before", before), ("after", after)):
            for span in spans:
                source_time = span["source_out"] if side == "before" else span["source_in"]
                status, candidates = current_candidates(span, source_time, None, target, budget, side)
                contexts.append({"side": side, "source": source_identity(span, source_time), "status": status, "candidates": candidates})
        return [{"status": "boundary", "reviewed": interval(at), "candidates": [], "boundary_contexts": contexts,
                 "reason": "reviewed_cut_or_anchor_end_choose_the_intended_side"}]
    spans = [item for item in table if item["output_in"] <= at < item["output_out"]]
    if not spans:
        return [{"status": "outside_anchor", "reviewed": interval(at), "candidates": [], "reason": outside_reason(at, reviewed, anchor)}]
    span = spans[0]
    source_time = span["source_in"] + at - span["output_in"]
    status, candidates = current_candidates(span, source_time, None, target, budget)
    fragment = {"status": status, "reviewed": interval(at), "source": source_identity(span, source_time), "candidates": candidates}
    contexts = current_boundary_contexts(span, source_time, candidates, target, budget)
    if contexts is not None:
        fragment.update(status="boundary", candidates=[], boundary_contexts=contexts,
                        reason="current_cut_or_anchor_end_choose_the_intended_side")
    return [fragment]


def range_fragments(at, end, anchor, reviewed, current, budget):
    table, target = reviewed["tables"][anchor], current["tables"][anchor]
    edges = sorted({at, end, *(t for span in table for t in (span["output_in"], span["output_out"]) if at < t < end),
                    *(t for t in (reviewed["body"], reviewed["picture_end"]) if at < t < end)})
    result = []
    for left, right in zip(edges, edges[1:]):
        middle = (left + right) / 2
        span = next((item for item in table if item["output_in"] <= middle < item["output_out"]), None)
        if span is None:
            budget.use()
            result.append({"status": "outside_anchor", "reviewed": interval(left, right), "candidates": [], "reason": outside_reason(middle, reviewed, anchor)})
            continue
        source_left = span["source_in"] + left - span["output_in"]
        source_right = span["source_in"] + right - span["output_in"]
        source_edges = sorted({source_left, source_right, *(t for item in target if same_source(item, span)
                                                          for t in (item["source_in"], item["source_out"]) if source_left < t < source_right)})
        for start, stop in zip(source_edges, source_edges[1:]):
            budget.use()
            status, candidates = current_candidates(span, start, stop, target, budget)
            original_at = span["output_in"] + start - span["source_in"]
            result.append({"status": status, "reviewed": interval(original_at, original_at + stop - start),
                           "source": source_identity(span, start, stop), "candidates": candidates})
    return result


def overlaps(span, at, end):
    return span["output_in"] <= at < span["output_out"] if end is None else span["output_in"] < end and span["output_out"] > at


def note_warnings(note, reviewed, current, fragments):
    warnings = ["Mapping identifies recorded source time only. Review the intended change, picture and listening context before editing."]
    anchor, at, end = note["anchor"], timestamp(note["at"]), timestamp(note["end"]) if "end" in note else None
    if anchor == "a_roll":
        warnings.append("A-roll is the timing anchor; the requested editing layer remains in the note text.")
        if reviewed["layout"] != "talking_head" or any(overlaps(span, at, end) for span in reviewed["tables"]["broll"]):
            warnings.append("The viewed moment also contains B-roll. An A-roll anchor does not identify the visible B-roll asset.")
        if current["layout"] != "talking_head" or any(overlaps(span, candidate["start"], candidate.get("end"))
                                                     for fragment in fragments for candidate in fragment["candidates"]
                                                     for span in current["tables"]["broll"]):
            warnings.append("A current candidate also contains B-roll. Review that visible asset separately from the A-roll timing anchor.")
    if reviewed["external_voice"] or current["external_voice"]:
        warnings.append("A version uses a separate voice track. Picture timing does not prove spoken-word alignment; a voice anchor matches only recorded audio identities.")
    if reviewed["layout"] != current["layout"]:
        warnings.append("The layout changed between versions; inspect the mapped composition.")
    if reviewed["tables"]["overlays"] or current["tables"]["overlays"] or reviewed["text_present"] or current["text_present"]:
        warnings.append("Text or overlays may cover this moment. Their appearance and timing are not mapped by this helper.")
    if anchor == "end_card" and (reviewed["end_card_quantized"] or current["end_card_quantized"]):
        warnings.append("End-card frame rounding may hold the final picture beyond recorded source time; that tail is not given an exact source mapping.")
    mapped = [fragment["candidates"][0] for fragment in fragments if fragment["status"] == "mapped"]
    if any(fragment["status"] != "mapped" for fragment in fragments):
        warnings.append("Some timing is unresolved. Keep the missing, ambiguous or boundary fragments visible and clarify them before editing.")
    if len(mapped) > 1 and any(not close(a.get("end", a["start"]), b["start"]) for a, b in zip(mapped, mapped[1:])):
        warnings.append("Mapped pieces are separated or reordered in the current export. Keep each fragment separate; do not use their outer timestamp envelope.")
    return warnings


def map_plan(plan_path):
    plan_path = local_path(plan_path)
    plan, plan_hash = read_json(plan_path, MAX_PLAN)
    fields(plan, ("version", "reviewed", "current", "notes"), ("version", "reviewed", "current", "notes"))
    require(type(plan["version"]) is int and plan["version"] == 1, "invalid_version", "Use revision mapping plan version 1.")
    require(isinstance(plan["notes"], list) and 1 <= len(plan["notes"]) <= 100, "invalid_notes", "Map one through one hundred notes per request.")
    seen_ids = set()
    for note in plan["notes"]:
        fields(note, ("id", "text", "at", "end", "anchor"), ("id", "text", "at", "anchor"))
        note_id = text(note["id"], 80)
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", note_id) is not None and note_id not in seen_ids,
                "invalid_note_id", "Note IDs must be unique short tokens containing letters, digits, dots, underscores or hyphens.")
        seen_ids.add(note_id)
        text(note["text"], 2000, multiline=True)
        require(isinstance(note["anchor"], str) and note["anchor"] in ANCHORS, "invalid_anchor", "Select the explicit A-roll, B-roll, voice or end-card anchor.")
        at = timestamp(note["at"])
        if "end" in note:
            require(timestamp(note["end"]) > at, "invalid_interval", "A note range must end after it starts.")
    identities = {str(plan_path): plan_hash}
    versions = {}
    result = {"ok": True, "status": "revision_map_needs_review", "tool_version": VERSION, "plan_sha256": plan_hash,
              "source_identity_basis": "recorded_receipts", "source_files_revalidated": False,
              "edits_applied": False, "review_required": True}
    for key in ("reviewed", "current"):
        entry = plan[key]
        fields(entry, ("receipt_path", "receipt_sha256", "output_sha256"), ("receipt_path", "receipt_sha256", "output_sha256"))
        receipt_path = local_path(entry["receipt_path"])
        receipt, receipt_hash = read_json(receipt_path, MAX_RECEIPT)
        require(receipt_hash == hash_value(entry["receipt_sha256"]), "receipt_hash_mismatch", "A selected receipt changed; identify the viewed and current versions again.")
        versions[key] = validate_receipt(receipt)
        output_hash = hash_value(entry["output_sha256"])
        require(receipt.get("output_sha256") == output_hash, "output_identity_mismatch", "A receipt does not identify the selected export fingerprint.")
        output_path = local_path(receipt.get("output"))
        for path, expected in ((receipt_path, receipt_hash), (output_path, output_hash)):
            label = str(path)
            if label in identities:
                require(identities[label] == expected, "conflicting_identity", "One selected input has conflicting fingerprints.")
            else:
                require(sha(path) == expected, "input_hash_mismatch", "A selected file differs from its recorded fingerprint.")
                identities[label] = expected
        result[key] = {"receipt_sha256": receipt_hash, "output_sha256": output_hash}
    budget = Budget()
    notes = []
    for note in plan["notes"]:
        at, end = timestamp(note["at"]), timestamp(note["end"]) if "end" in note else None
        fragments = point_fragment(at, note["anchor"], versions["reviewed"], versions["current"], budget) if end is None else range_fragments(at, end, note["anchor"], versions["reviewed"], versions["current"], budget)
        mapped = sum(fragment["status"] == "mapped" for fragment in fragments)
        status = "mapped" if mapped == len(fragments) else "partial" if mapped else "unresolved"
        output_note = {**note, "at_s": at, "status": status, "fragments": fragments,
                       "warnings": note_warnings(note, versions["reviewed"], versions["current"], fragments), "review_required": True}
        if end is not None:
            output_note["end_s"] = end
        notes.append(output_note)
    result["notes"] = notes
    result["summary"] = {status: sum(note["status"] == status for note in notes) for status in ("mapped", "partial", "unresolved")}
    result["warnings"] = ["Receipts and selected exports are hash-verified local evidence, not signed proof of source provenance or creator approval.",
                          "Original media is not reopened. Source identities and timing are taken from the recorded receipts; verify the proposed edit in the current video.",
                          "Notes remain local. This helper does not apply edits, render, upload, or save a report."]
    encoded = json.dumps(result, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    require(len(encoded) <= MAX_OUTPUT, "mapping_too_large", "Mapping output exceeds its supported limit; split the note batch.")
    result["report_sha256"] = hashlib.sha256(DOMAIN + encoded).hexdigest()
    # Recheck every selected input after all mapping. Source media is
    # deliberately absent from identities and is never touched here.
    for path, expected in identities.items():
        require(sha(path) == expected, "input_changed", "A selected plan, receipt or export changed during mapping; rerun with the intended version identities.")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True)
    try:
        args = parser.parse_args()
        # Console encodings on Windows may be cp1252. JSON escapes preserve
        # Unicode notes on every stdout encoding; the report digest above
        # still uses the documented literal UTF-8 canonical bytes.
        print(json.dumps(map_plan(args.plan), ensure_ascii=True, allow_nan=False))
        return 0
    except MappingError as error:
        print(json.dumps({"ok": False, "status": "revision_map_failed", "error": {"code": error.code, "message": str(error)}}))
    except OSError:
        print(json.dumps({"ok": False, "status": "revision_map_failed", "error": {"code": "local_io_error", "message": "A selected local file could not be read safely. Verify its availability and permissions."}}))
    return 2


if __name__ == "__main__":
    sys.exit(main())
