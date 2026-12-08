#!/usr/bin/env python3
"""Preview and explicitly approve removal of registered preparation artifacts.

Python 3.9+ standard library. No network, recursive deletion, registration,
wildcard selection, or original-media cleanup. See cleanup-run.md.
"""

import argparse
import ctypes
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import time
import uuid

VERSION = "2026-11-19.3"
DOMAIN = b"undrdog-cleanup-preview-v1\n"
MAX_JSON = 2 * 1024 * 1024
MAX_FILE = 16 * 1024 ** 3
ROLES = {"proxy.mp4": "prepared_proxy", "speech.wav": "transcription_audio",
         "speech-sample-60s.wav": "benchmark_audio", "frame-1.jpg": "review_frame",
         "frame-2.jpg": "review_frame", "frame-3.jpg": "review_frame"}
ASSERTIONS = ("review_finished", "revisions_resolved", "variations_resolved",
              "durable_records_verified", "no_active_dependents")


class CleanupError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def require(condition, code, message):
    if not condition:
        raise CleanupError(code, message)


def fields(value, allowed, required=()):
    require(isinstance(value, dict) and not (set(value) - set(allowed)) and not (set(required) - set(value)),
            "invalid_fields", "A cleanup entry has missing or unsupported fields.")


def integer(value, minimum=0, maximum=MAX_FILE):
    require(type(value) is int and minimum <= value <= maximum, "invalid_integer", "A size, version or count is outside its supported range.")
    return value


def text(value, maximum=4096):
    require(isinstance(value, str) and 0 < len(value) <= maximum and bool(value.strip()) and
            not any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value),
            "invalid_text", "Use bounded plain text without control characters.")
    return value


def hash_value(value):
    require(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None,
            "invalid_hash", "Supply an exact lowercase SHA-256 fingerprint.")
    return value


def local_path(value, kind=None, missing=False):
    require(isinstance(value, (str, Path)), "invalid_path", "Select an absolute local path.")
    value = text(str(value))
    require(not value.replace("\\", "/").startswith(("//", "/??/")), "invalid_path", "Network shares and device paths are not supported.")
    tail = value[2:] if re.match(r"^[A-Za-z]:", value) else value
    require(not (":" in tail and (os.name == "nt" or re.match(r"^[A-Za-z]:", value))), "invalid_path", "Windows alternate streams are not supported.")
    path = Path(value)
    require(path.is_absolute() and ".." not in path.parts, "invalid_path", "Use an absolute path without parent traversal.")
    if os.name == "nt":
        require(all(not part.endswith((".", " ")) for part in path.parts[1:]), "invalid_path", "Windows path aliases with trailing dots or spaces are not supported.")
        drive_type = ctypes.WinDLL("kernel32", use_last_error=True).GetDriveTypeW
        drive_type.argtypes = [ctypes.c_wchar_p]
        drive_type.restype = ctypes.c_uint
        require(drive_type(path.anchor) in (2, 3, 5, 6), "invalid_path", "Select an available local drive; mapped network drives are not supported.")
    for part in (path, *path.parents):
        try:
            info = part.lstat()
        except FileNotFoundError:
            require(missing and part == path, "missing_path", "A selected local path is missing.")
            continue
        require(not stat.S_ISLNK(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & 0x400),
                "redirected_path", "Selected paths cannot contain symlinks or reparse points.")
    if os.name == "nt":
        require(os.path.normcase(str(path.resolve(strict=not missing))) == os.path.normcase(str(path)),
                "path_alias", "Use the full ordinary Windows path; short-name or redirected aliases are not supported.")
    if path.exists():
        if kind == "file":
            require(path.is_file(), "invalid_path", "A selected input must be a regular file.")
        elif kind == "directory":
            require(path.is_dir(), "invalid_path", "A selected folder must be an ordinary local directory.")
    else:
        require(missing, "missing_path", "A selected local path is missing.")
    return path


def file_id(info):
    require(info.st_ino > 0, "file_identity_unavailable", "The filesystem does not expose a stable local file identity.")
    return {"device": info.st_dev, "inode": info.st_ino}


def directory_record(path):
    path = local_path(path, "directory")
    return {"path": str(path), "file_id": file_id(path.stat())}


def record_file(path, expected_hash=None, expected_bytes=None):
    path = local_path(path, "file")
    before = path.stat()
    require(before.st_nlink == 1, "hardlink_rejected", "Linked or aliased files are not eligible for this cleanup operation.")
    require(before.st_size <= MAX_FILE, "file_too_large", "A selected file exceeds the 16 GiB verification limit.")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(str(path), flags)
    digest, started = hashlib.sha256(), time.monotonic()
    with os.fdopen(descriptor, "rb") as stream:
        opened = os.fstat(stream.fileno())
        require(stat.S_ISREG(opened.st_mode) and file_id(opened) == file_id(before) and opened.st_nlink == 1,
                "input_changed", "A selected file changed while it was being opened.")
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            require(time.monotonic() - started < 600, "hash_timeout", "A selected file exceeded the bounded hashing time.")
            digest.update(block)
        after = os.fstat(stream.fileno())
    actual = local_path(path, "file").stat()
    # Windows Python versions differ on whether stat/fstat ctime means
    # creation or change time. Compare ctime only within the same API.
    signature = lambda info: (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_nlink)
    require(signature(before) == signature(opened) == signature(after) == signature(actual) and
            before.st_ctime_ns == actual.st_ctime_ns and opened.st_ctime_ns == after.st_ctime_ns,
            "input_changed", "A selected file changed while being verified.")
    result = {"path": str(path), "sha256": digest.hexdigest(), "bytes": actual.st_size,
              "file_id": file_id(actual), "mtime_ns": actual.st_mtime_ns}
    if expected_hash is not None:
        require(result["sha256"] == hash_value(expected_hash), "input_hash_mismatch", "A selected file differs from its recorded fingerprint.")
    if expected_bytes is not None:
        require(result["bytes"] == integer(expected_bytes), "input_size_mismatch", "A selected file differs from its registered size.")
    return result


def same_record(actual, expected):
    return all(actual[key] == expected[key] for key in ("sha256", "bytes", "file_id", "mtime_ns"))


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate_json_key", "JSON contains duplicate fields.")
        result[key] = value
    return result


def parse_json(raw):
    try:
        value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_object,
                           parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        pending = [(value, 0)]
        while pending:
            item, depth = pending.pop()
            require(depth <= 16, "invalid_json", "JSON nesting exceeds the supported limit.")
            if isinstance(item, dict):
                pending.extend((v, depth + 1) for v in item.values())
            elif isinstance(item, list):
                pending.extend((v, depth + 1) for v in item)
            elif type(item) is float:
                require(math.isfinite(item), "invalid_json", "JSON numbers must be finite.")
        return value
    except (UnicodeError, ValueError, RecursionError):
        raise CleanupError("invalid_json", "Use bounded UTF-8 JSON with finite numbers.") from None


def read_json(path):
    path = local_path(path, "file")
    with path.open("rb") as stream:
        raw = stream.read(MAX_JSON + 1)
    require(len(raw) <= MAX_JSON, "input_too_large", "A selected JSON input exceeds 2 MiB.")
    return parse_json(raw), hashlib.sha256(raw).hexdigest()


def entries(value, minimum, maximum, label):
    require(isinstance(value, list) and minimum <= len(value) <= maximum, "invalid_list", "The " + label + " list has an unsupported length.")
    return value


def list_directory(path, limit=5000):
    path = local_path(path, "directory")
    result = []
    with os.scandir(path) as listing:
        for entry in listing:
            require(len(result) < limit, "directory_limit", "A relevant local directory exceeds the bounded inspection limit.")
            result.append(Path(entry.path))
    return result


def check_journals(run_dir):
    journal_dir = local_path(run_dir / "cleanup-journal", "directory", missing=True)
    if not journal_dir.exists():
        return
    for path in list_directory(journal_dir, 1000):
        require(re.fullmatch(r"[a-f0-9]{32}\.jsonl", path.name) is not None, "recovery_review_required", "The cleanup journal folder contains an unrecognized record; inspect it before another cleanup.")
        local_path(path, "file")
        with path.open("rb") as stream:
            raw = stream.read(MAX_JSON + 1)
        require(0 < len(raw) <= MAX_JSON, "recovery_review_required", "A previous cleanup journal needs manual recovery review.")
        lines = raw.splitlines()
        require(len(lines) <= 1000 and all(lines), "recovery_review_required", "A previous cleanup journal is incomplete.")
        events = [parse_json(line) for line in lines]
        require(all(isinstance(event, dict) for event in events) and events[-1].get("event") == "completed",
                "recovery_review_required", "A previous cleanup did not finish. Review its journal and quarantine before starting another operation.")


def check_locks(run_dir, jobs, evidence_dirs, held=()):
    held = {str(path) for path in held}
    fixed = [run_dir / ".cleanup.lock", run_dir / ".creator-setup.lock", *(job / "preparing.lock" for job in jobs)]
    # A different preparation job in the same run may still consume one of
    # these files. Inspect only bounded immediate job children, never homes
    # or media trees, and never use this listing to select deletions.
    for child in list_directory(run_dir):
        if re.fullmatch(r"[a-f0-9]{20}", child.name):
            local_path(child, "directory")
            fixed.append(child / "preparing.lock")
    for path in fixed:
        local_path(path, missing=True)
        require(str(path) in held or not path.exists(), "active_operation", "A preparation, setup or cleanup lock is present. Finish or inspect that operation first.")
    for directory in evidence_dirs:
        for path in list_directory(directory):
            if path.name.endswith(".render.lock") or path.name in ("saving.lock", ".saving.lock", ".aroll-save.lock"):
                require(str(path) in held, "active_operation", "A relevant render or A-roll save lock is present. Finish or inspect that operation first.")


def inspect_plan(plan_path, held=(), recheck=True):
    plan_path = local_path(plan_path, "file")
    plan, plan_hash = read_json(plan_path)
    keys = ("version", "run_state", "preparations", "deliveries", "retained_records", "protected_broll_roots", "completion", "a_roll")
    fields(plan, keys, keys)
    require(integer(plan["version"], 1, 1) == 1, "invalid_version", "Use cleanup plan version 1.")
    fields(plan["completion"], ASSERTIONS, ASSERTIONS)
    require(all(plan["completion"][key] is True for key in ASSERTIONS), "completion_required", "Finish review, revisions, variations and durable records, and stop active dependents before cleanup.")
    records, directories, protected = {}, {}, set()
    def bind(path, expected_hash, expected_bytes=None):
        path = local_path(path, "file")
        label = str(path)
        if label in records:
            result = records[label]
            require(result["sha256"] == hash_value(expected_hash) and (expected_bytes is None or result["bytes"] == integer(expected_bytes)),
                    "conflicting_identity", "One selected file has conflicting recorded identities.")
        else:
            result = record_file(path, expected_hash, expected_bytes)
            records[label] = result
        return result
    def bind_json(path, expected_hash):
        record = bind(path, expected_hash)
        value, digest = read_json(path)
        require(digest == record["sha256"], "input_changed", "A selected JSON file changed while being inspected.")
        return value
    def protect(record):
        protected.add((record["file_id"]["device"], record["file_id"]["inode"]))
    def bind_dir(path):
        record = directory_record(path)
        directories[record["path"]] = record
        return Path(record["path"])
    protect(bind(plan_path, plan_hash))
    fields(plan["run_state"], ("path", "sha256"), ("path", "sha256"))
    state_path = local_path(plan["run_state"]["path"], "file")
    state = bind_json(state_path, plan["run_state"]["sha256"])
    state_keys = ("version", "run_id", "workspace", "output_dir", "run_dir", "source", "created_at")
    fields(state, state_keys, state_keys)
    integer(state["version"], 1, 1)
    run_id = text(state["run_id"], 120)
    require(re.fullmatch(r"[A-Za-z0-9._-]{1,120}", run_id) is not None, "invalid_run_state", "The run identity is invalid.")
    reserved = re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", run_id.split(".")[0], re.I)
    token = "run-" + hashlib.sha256(run_id.encode("ascii")).hexdigest() if reserved or run_id.startswith(".") or run_id.endswith(".") else run_id
    workspace = bind_dir(state["workspace"])
    require(not any(part.casefold() in ("creator-tools", "plugins", ".codex-plugin", ".claude-plugin") for part in workspace.parts),
            "unsafe_run_location", "Run cleanup is not supported inside helper or plugin directories.")
    work_root = bind_dir(workspace / ".undrdog-work")
    run_dir = bind_dir(state["run_dir"])
    output_dir = bind_dir(state["output_dir"])
    require(run_dir == work_root / token and output_dir == workspace / "UndrDog Ads" and state_path == run_dir / "run.json",
            "invalid_run_state", "The state does not identify an exact Creator Lab workspace and run directory.")
    require(isinstance(state["created_at"], str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", state["created_at"]) is not None,
            "invalid_run_state", "The run metadata is invalid.")
    if state["source"] is not None:
        source_record = record_file(state["source"])
        records[source_record["path"]] = source_record
        protect(source_record)
    protect(records[str(state_path)])
    roots = [bind_dir(root) for root in entries(plan["protected_broll_roots"], 0, 20, "protected B-roll roots")]
    require(len(set(roots)) == len(roots), "duplicate_selection", "Protected folder selections are duplicated.")
    jobs, candidates, selected_paths = [], [], set()
    for selection in entries(plan["preparations"], 1, 20, "preparations"):
        fields(selection, ("receipt_path", "receipt_sha256", "artifacts"), ("receipt_path", "receipt_sha256", "artifacts"))
        receipt_path = local_path(selection["receipt_path"], "file")
        require(receipt_path.name == "preparation.json" and receipt_path.parent.parent == run_dir and re.fullmatch(r"[a-f0-9]{20}", receipt_path.parent.name) is not None,
                "unowned_preparation", "Only registered preparation jobs immediately inside this run are eligible.")
        job = bind_dir(receipt_path.parent)
        require(job not in jobs, "duplicate_selection", "Each preparation job may be selected only once.")
        jobs.append(job)
        receipt = bind_json(receipt_path, selection["receipt_sha256"])
        require(isinstance(receipt, dict) and receipt.get("status") == "prepared" and receipt.get("tool_version") == VERSION,
                "legacy_preparation", "Legacy or unregistered preparation files are retained; cleanup requires prospective ownership records.")
        owner = receipt.get("cleanup_ownership")
        owner_keys = ("version", "producer", "producer_version", "run_state_path", "run_state_sha256", "run_id", "job_dir", "source", "artifacts")
        fields(owner, owner_keys, owner_keys)
        require(type(owner["version"]) is int and owner["version"] == 1 and owner["producer"] == "prepare_media" and owner["producer_version"] == VERSION and
                owner["run_id"] == run_id and local_path(owner["run_state_path"], "file") == state_path and owner["run_state_sha256"] == plan["run_state"]["sha256"] and
                local_path(owner["job_dir"], "directory") == job, "unowned_preparation", "Preparation ownership does not match this exact run state.")
        fields(owner["source"], ("path", "sha256", "bytes"), ("path", "sha256", "bytes"))
        original = bind(owner["source"]["path"], owner["source"]["sha256"], owner["source"]["bytes"])
        require(local_path(receipt.get("source"), "file") == Path(original["path"]), "unowned_preparation", "Preparation source identities disagree.")
        protect(original)
        protect(records[str(receipt_path)])
        artifacts = entries(owner["artifacts"], 6, 6, "registered artifacts")
        owned = {}
        for artifact in artifacts:
            fields(artifact, ("name", "role", "sha256", "bytes"), ("name", "role", "sha256", "bytes"))
            name = text(artifact["name"], 64)
            require(name in ROLES and name not in owned and artifact["role"] == ROLES[name], "invalid_artifact", "Preparation ownership contains an unsupported or duplicate artifact.")
            hash_value(artifact["sha256"])
            integer(artifact["bytes"], 1)
            owned[name] = artifact
        for key, name in (("proxy", "proxy.mp4"), ("audio", "speech.wav"), ("benchmark_audio", "speech-sample-60s.wav")):
            require(local_path(receipt.get(key), missing=True) == job / name, "unowned_preparation", "Preparation report paths disagree with the registered artifacts.")
        frame_names = set()
        for frame in entries(receipt.get("sparse_frames"), 3, 3, "preparation frames"):
            require(isinstance(frame, dict), "invalid_artifact", "A preparation frame record is malformed.")
            frame_path = local_path(frame.get("path"), missing=True)
            require(frame_path.parent == job and frame_path.name in ("frame-1.jpg", "frame-2.jpg", "frame-3.jpg"), "invalid_artifact", "Preparation frame paths disagree with ownership.")
            frame_names.add(frame_path.name)
        require(len(frame_names) == 3, "invalid_artifact", "Preparation frame identities are duplicated.")
        names = entries(selection["artifacts"], 1, 6, "selected artifacts")
        require(all(isinstance(name, str) and name in ROLES for name in names) and len(set(names)) == len(names), "invalid_artifact", "Select each allowed artifact by its exact registered name.")
        for name in names:
            item = owned[name]
            record = bind(job / name, item["sha256"], item["bytes"])
            require(record["path"] not in selected_paths, "duplicate_selection", "An artifact is selected more than once.")
            selected_paths.add(record["path"])
            candidates.append({**record, "name": name, "role": item["role"]})
    evidence_dirs = {output_dir}
    for entry in entries(plan["deliveries"], 1, 50, "deliveries"):
        fields(entry, ("receipt_path", "receipt_sha256", "output_sha256"), ("receipt_path", "receipt_sha256", "output_sha256"))
        path = local_path(entry["receipt_path"], "file")
        receipt = bind_json(path, entry["receipt_sha256"])
        require(isinstance(receipt, dict) and receipt.get("ok") is True and receipt.get("status") == "rendered_needs_review" and
                receipt.get("output_sha256") == hash_value(entry["output_sha256"]), "invalid_delivery", "A retained delivery receipt does not match its exact export identity.")
        output = bind(receipt.get("output"), entry["output_sha256"])
        protect(records[str(path)])
        protect(output)
        evidence_dirs.update((bind_dir(path.parent), bind_dir(Path(output["path"]).parent)))
    for entry in entries(plan["retained_records"], 1, 100, "retained records"):
        fields(entry, ("path", "sha256"), ("path", "sha256"))
        protect(bind(entry["path"], entry["sha256"]))
    aroll = plan["a_roll"]
    require(isinstance(aroll, dict) and aroll.get("decision") in ("declined", "saved"), "aroll_decision_required", "Explicitly decline A-roll reuse or identify the saved and reviewed library.")
    if aroll["decision"] == "declined":
        fields(aroll, ("decision",), ("decision",))
    else:
        fields(aroll, ("decision", "reviewed", "indexes"), ("decision", "reviewed", "indexes"))
        require(aroll["reviewed"] is True, "aroll_review_required", "Review the saved A-roll picture and original camera voice before cleanup.")
        for entry in entries(aroll["indexes"], 1, 20, "saved A-roll indexes"):
            fields(entry, ("path", "sha256"), ("path", "sha256"))
            path = local_path(entry["path"], "file")
            index = bind_json(path, entry["sha256"])
            require(isinstance(index, dict) and type(index.get("index_version")) is int and index["index_version"] == 1 and
                    index.get("status") == "aroll_saved_needs_review" and local_path(index.get("destination_dir"), "directory") == path.parent,
                    "invalid_aroll_index", "The retained A-roll index is not a completed saved library.")
            checks = index.get("machine_checks")
            require(isinstance(checks, dict) and all(checks.get(key) is True for key in ("full_decode", "source_geometry_and_frame_timing", "original_audio_rate_channels_and_duration", "inputs_unchanged", "saved_files_unchanged")),
                    "invalid_aroll_index", "The A-roll index lacks its completed verification checks.")
            protect(records[str(path)])
            evidence_dirs.add(bind_dir(path.parent))
            seen_clips = set()
            for clip in entries(index.get("clips"), 1, 400, "saved A-roll clips"):
                require(isinstance(clip, dict), "invalid_aroll_index", "A saved clip entry is malformed.")
                name = text(clip.get("file"), 64)
                require(re.fullmatch(r"clip-[0-9]{3}\.mp4", name) is not None and name not in seen_clips and clip.get("verified") is True,
                        "invalid_aroll_index", "Saved clip names or verification records are invalid.")
                seen_clips.add(name)
                protect(bind(path.parent / name, clip.get("sha256")))
    candidate_ids = set()
    protected_root_ids = {(directories[str(root)]["file_id"]["device"], directories[str(root)]["file_id"]["inode"]) for root in roots}
    for candidate in candidates:
        identity = (candidate["file_id"]["device"], candidate["file_id"]["inode"])
        path = Path(candidate["path"])
        require(identity not in protected and identity not in candidate_ids, "protected_alias", "A selected artifact aliases a retained input or another selected file.")
        require(not any(path == root or root in path.parents for root in roots), "protected_broll", "A selected artifact is inside a protected creator B-roll folder.")
        require(not any((parent.stat().st_dev, parent.stat().st_ino) in protected_root_ids for parent in path.parents),
                "protected_broll", "A selected artifact is inside a protected creator B-roll folder through a directory alias.")
        candidate_ids.add(identity)
    check_journals(run_dir)
    check_locks(run_dir, jobs, evidence_dirs, held)
    if recheck:
        for record in records.values():
            require(same_record(record_file(record["path"]), record), "input_changed", "A selected or retained file changed during cleanup preview.")
        for record in directories.values():
            require(directory_record(record["path"]) == record, "directory_changed", "A selected directory changed during cleanup preview.")
    retained = [record for label, record in sorted(records.items()) if label not in selected_paths]
    summary = {"ok": True, "status": "cleanup_preview", "tool_version": VERSION, "plan_sha256": plan_hash,
               "run_id": run_id, "run_dir": str(run_dir), "candidates": candidates, "retained": retained,
               "retained_broll_roots": [directories[str(root)] for root in roots], "directories": sorted(directories.values(), key=lambda r: r["path"]),
               "bytes_selected": sum(item["bytes"] for item in candidates), "completion": plan["completion"], "a_roll": aroll,
               "warnings": ["Only the named registered preparation files will be removed. Other files, folders and preparation receipts remain.",
                            "Stop local editing, rendering, transcription and A-roll export before approving. Locks do not detect every external process.",
                            "Cleanup is irreversible after a quarantined file is deleted. A journal records partial progress; it does not promise rollback.",
                            "This workflow assumes a quiescent local workspace. It is not a defense against every hostile concurrent filesystem writer."],
               "uploaded": False}
    encoded = json.dumps(summary, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    require(len(encoded) <= MAX_JSON, "preview_too_large", "The exact cleanup preview exceeds its supported size limit.")
    summary["reviewed_sha256"] = hashlib.sha256(DOMAIN + encoded).hexdigest()
    return summary, records, directories, jobs, evidence_dirs


def preview(plan_path):
    return inspect_plan(plan_path)[0]


def private_directory(path):
    local_path(path, missing=True)
    require(not path.exists(), "path_exists", "A reserved cleanup directory already exists.")
    if os.name != "nt":
        path.mkdir(mode=0o700)
        return
    from ctypes import wintypes
    class Attributes(ctypes.Structure):
        _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p), ("bInheritHandle", wintypes.BOOL)]
    advapi, kernel = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    convert = advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    convert.restype = wintypes.BOOL
    kernel.CreateDirectoryW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(Attributes)]
    kernel.CreateDirectoryW.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    descriptor = ctypes.c_void_p()
    require(convert("D:P(A;OICI;FA;;;OW)(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)", 1, ctypes.byref(descriptor), None), "private_directory_failed", "Private cleanup permissions could not be prepared.")
    try:
        attributes = Attributes(ctypes.sizeof(Attributes), descriptor, False)
        require(kernel.CreateDirectoryW(str(path), ctypes.byref(attributes)), "private_directory_failed", "A new private cleanup directory could not be reserved.")
    finally:
        kernel.LocalFree(descriptor)


class DirectoryPin:
    def __init__(self, path):
        self.path = local_path(path, "directory")
        self.record = directory_record(self.path)
        self.fd = self.handle = None
        if os.name == "nt":
            from ctypes import wintypes
            self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            create = self.kernel.CreateFileW
            create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
            create.restype = wintypes.HANDLE
            self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            self.handle = create(str(self.path), 0, 3, None, 3, 0x02000000 | 0x00200000, None)
            require(self.handle != ctypes.c_void_p(-1).value, "directory_pin_failed", "A cleanup directory could not be pinned safely.")
        else:
            self.fd = os.open(str(self.path), os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
        self.check()

    def check(self):
        require(directory_record(self.path) == self.record, "directory_changed", "A pinned cleanup directory changed.")
        if self.fd is not None:
            require(file_id(os.fstat(self.fd)) == self.record["file_id"], "directory_changed", "A cleanup directory handle changed.")

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        if self.handle is not None:
            self.kernel.CloseHandle(self.handle)
            self.handle = None

    def sync(self):
        self.check()
        if self.fd is not None:
            os.fsync(self.fd)


def move_no_replace(source, dest, source_pin=None, target_pin=None):
    source, dest = Path(source), Path(dest)
    local_path(source, "file")
    local_path(dest, missing=True)
    require(not dest.exists(), "quarantine_collision", "The reserved quarantine name is already occupied; no file was replaced.")
    if source_pin:
        source_pin.check()
    if target_pin:
        target_pin.check()
    if os.name == "nt":
        # Windows rename fails if the target exists. Open directory handles
        # deny delete sharing, preventing ordinary directory renames.
        os.rename(source, dest)
    else:
        require(source_pin is not None and target_pin is not None, "directory_pin_required", "Cleanup moves require pinned local directories.")
        libc = ctypes.CDLL(None, use_errno=True)
        if sys.platform == "darwin":
            function, flag = getattr(libc, "renameatx_np", None), 4  # RENAME_EXCL
        elif sys.platform.startswith("linux"):
            function, flag = getattr(libc, "renameat2", None), 1  # RENAME_NOREPLACE
        else:
            function, flag = None, 0
        require(function is not None, "safe_move_unavailable", "This host lacks the required no-replacement rename operation; no fallback overwrite is allowed.")
        function.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        function.restype = ctypes.c_int
        result = function(source_pin.fd, os.fsencode(source.name), target_pin.fd, os.fsencode(dest.name), flag)
        require(result == 0, "safe_move_failed", "An exclusive quarantine move failed; no replacement or cross-volume fallback was attempted.")


def delete_staged(path, pin, expected):
    pin.check()
    local_path(path, "file")
    require(same_record(record_file(path), expected), "staged_identity_changed", "The staged file changed before removal and is preserved for review.")
    if pin.fd is not None:
        os.unlink(Path(path).name, dir_fd=pin.fd)
    else:
        Path(path).unlink()
    pin.sync()


def append_journal(path, event, expected_id=None):
    local_path(path, "file")
    before = path.stat()
    require(before.st_nlink == 1 and (expected_id is None or file_id(before) == expected_id),
            "journal_changed", "The reserved cleanup journal changed; no further files may be removed.")
    encoded = (json.dumps(event, ensure_ascii=True, separators=(",", ":"), allow_nan=False) + "\n").encode("ascii")
    require(len(encoded) <= MAX_JSON and path.stat().st_size + len(encoded) <= MAX_JSON,
            "journal_limit", "The cleanup journal reached its bounded size limit; no further files may be removed.")
    descriptor = os.open(str(path), os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "ab") as stream:
        opened = os.fstat(stream.fileno())
        require(file_id(opened) == file_id(before) and opened.st_nlink == 1, "journal_changed", "The reserved cleanup journal changed while being opened.")
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())


def lock_file(path, operation):
    local_path(path, missing=True)
    descriptor = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write((operation + "\n").encode("ascii"))
        stream.flush()
        os.fsync(stream.fileno())
    return record_file(path)


def clean(plan_path, reviewed_sha256, approve=False):
    require(approve is True, "approval_required", "Explicit approval of this exact cleanup preview is required before any file removal.")
    hash_value(reviewed_sha256)
    summary, records, directories, jobs, evidence_dirs = inspect_plan(plan_path)
    require(summary["reviewed_sha256"] == reviewed_sha256, "preview_changed", "The plan or file identities changed; show and approve a fresh cleanup preview.")
    run_dir = Path(summary["run_dir"])
    operation = uuid.uuid4().hex
    journal_dir, quarantine = run_dir / "cleanup-journal", run_dir / (".cleanup-quarantine-" + operation)
    journal_path = journal_dir / (operation + ".jsonl")
    pins, locks, removed, staged = {}, [], [], []
    result = None
    journal_created = False
    journal_id = None
    def journal(event):
        append_journal(journal_path, event, journal_id)
    try:
        for record in summary["directories"]:
            path = Path(record["path"])
            pins[str(path)] = DirectoryPin(path)
        locks.append(lock_file(run_dir / ".cleanup.lock", operation))
        for job in jobs:
            locks.append(lock_file(job / "preparing.lock", operation))
        held = [record["path"] for record in locks]
        check_locks(run_dir, jobs, evidence_dirs, held)
        # Revalidate every selected and retained identity under our locks,
        # before reserving any disposable-file mutation.
        for record in records.values():
            require(same_record(record_file(record["path"]), record), "input_changed", "A selected or retained input changed after preview approval.")
        for pin in pins.values():
            pin.check()
        check_journals(run_dir)
        if not journal_dir.exists():
            private_directory(journal_dir)
        pins[str(journal_dir)] = DirectoryPin(journal_dir)
        private_directory(quarantine)
        pins[str(quarantine)] = DirectoryPin(quarantine)
        descriptor = os.open(str(journal_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        journal_id = file_id(os.fstat(descriptor))
        os.close(descriptor)
        journal_created = True
        journal({"event": "started", "version": 1, "tool_version": VERSION, "operation_id": operation,
                                     "created_at": datetime.now(timezone.utc).isoformat(), "reviewed_sha256": reviewed_sha256,
                                     "candidates": summary["candidates"], "retained": summary["retained"], "quarantine": str(quarantine)})
        pins[str(journal_dir)].sync()
        pins[str(run_dir)].sync()
        for number, candidate in enumerate(summary["candidates"]):
            for pin in pins.values():
                pin.check()
            check_locks(run_dir, jobs, evidence_dirs, held)
            source = Path(candidate["path"])
            require(same_record(record_file(source), candidate), "candidate_changed", "A selected preparation artifact changed before staging; it will not be deleted.")
            target = quarantine / (str(number).zfill(3) + "-" + candidate["name"])
            journal({"event": "staging", "path": str(source), "quarantine_path": str(target), "sha256": candidate["sha256"], "file_id": candidate["file_id"]})
            staged_entry = {"original_path": str(source), "path": str(target), "reason": "staged_pending_verification"}
            staged.append(staged_entry)
            move_no_replace(source, target, pins[str(source.parent)], pins[str(quarantine)])
            pins[str(source.parent)].sync()
            pins[str(quarantine)].sync()
            actual = record_file(target)
            require(same_record(actual, candidate), "staged_identity_changed", "The staged file differs from the approved artifact. It is preserved in quarantine for review.")
            journal({"event": "delete_pending", "path": str(source), "quarantine_path": str(target), "sha256": actual["sha256"], "file_id": actual["file_id"]})
            # Revalidate after the durable delete intent, immediately before
            # unlinking this one private, exact quarantine entry.
            delete_staged(target, pins[str(quarantine)], candidate)
            removed_entry = {"path": str(source), "sha256": candidate["sha256"], "bytes": candidate["bytes"]}
            removed.append(removed_entry)
            staged.remove(staged_entry)
            journal({"event": "removed", **removed_entry})
        for retained in summary["retained"]:
            require(same_record(record_file(retained["path"]), retained), "retained_input_changed", "A retained original, delivery or durable record changed during cleanup; review the journal.")
        for pin in pins.values():
            pin.check()
        journal({"event": "completed", "removed_count": len(removed), "bytes_removed": sum(item["bytes"] for item in removed)})
        result = {"ok": True, "status": "cleanup_completed"}
    except (CleanupError, OSError, KeyboardInterrupt) as error:
        detail = {"code": error.code, "message": str(error)} if isinstance(error, CleanupError) else {"code": "interrupted" if isinstance(error, KeyboardInterrupt) else "local_io_error", "message": "Cleanup stopped. Inspect the exact journal and any preserved quarantine before another attempt."}
        if journal_created:
            result = {"ok": False, "status": "cleanup_partial", "error": detail}
            try:
                journal({"event": "stopped", "error": detail, "removed": removed, "preserved_quarantine": staged})
            except (CleanupError, OSError):
                result["journal_update_failed"] = True
        else:
            result = {"ok": False, "status": "cleanup_failed", "error": detail}
    finally:
        release_failed = False
        for lock in reversed(locks):
            try:
                require(same_record(record_file(lock["path"]), lock), "lock_changed", "A cleanup lock changed and was preserved for review.")
                Path(lock["path"]).unlink()
            except (CleanupError, OSError):
                release_failed = True
        if release_failed:
            result = {**(result or {}), "ok": False, "status": "cleanup_partial" if journal_created else "cleanup_failed",
                      "error": {"code": "lock_release_failed", "message": "A cleanup lock could not be verified or released. Preserve it and inspect the operation before retrying."}}
            if journal_created:
                try:
                    journal({"event": "lock_release_failed"})
                except (CleanupError, OSError):
                    result["journal_update_failed"] = True
        for pin in reversed(list(pins.values())):
            pin.close()
    removed_paths = {item["path"] for item in removed}
    uncertain = []
    actual_staged = []
    for item in staged:
        if os.path.lexists(item["path"]):
            actual_staged.append(item)
        elif not os.path.lexists(item["original_path"]):
            uncertain.append(item["original_path"])
    result.update({"tool_version": VERSION, "reviewed_sha256": reviewed_sha256,
                   "journal_path": str(journal_path) if journal_created else None, "removed": removed,
                   "remaining": [item["path"] for item in summary["candidates"] if item["path"] not in removed_paths],
                   "preserved_quarantine": actual_staged, "uncertain_paths": uncertain,
                   "bytes_removed": sum(item["bytes"] for item in removed), "uploaded": False})
    return result


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise CleanupError("invalid_arguments", "Use preview --plan, or clean --plan --reviewed-sha256 --approve; paths must be absolute.")


def main():
    parser = Parser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("preview", "clean"):
        command = commands.add_parser(name)
        command.add_argument("--plan", required=True)
        if name == "clean":
            command.add_argument("--reviewed-sha256", required=True)
            command.add_argument("--approve", action="store_true")
    try:
        args = parser.parse_args()
        result = preview(args.plan) if args.command == "preview" else clean(args.plan, args.reviewed_sha256, args.approve)
        print(json.dumps(result, ensure_ascii=True, allow_nan=False))
        return 0 if result["ok"] else 2
    except CleanupError as error:
        detail = {"code": error.code, "message": str(error)}
    except OSError:
        detail = {"code": "local_io_error", "message": "A selected local file or directory could not be accessed safely. No completed cleanup is reported."}
    print(json.dumps({"ok": False, "status": "cleanup_failed", "error": detail}, ensure_ascii=True))
    return 2


if __name__ == "__main__":
    sys.exit(main())
