#!/usr/bin/env python3
"""Prepare, preview and locally approve one exact Creator Lab feedback report.

Python standard library only. No network, credential lookup or submission.
Only explicitly selected draft/bundle files are read. New files are private;
existing files and source drafts are never replaced.
"""
import argparse
import ctypes
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import unicodedata
import uuid

VERSION = "2026-11-18.5"
MAX_INPUT_BYTES = 65536
MAX_REPORT_BYTES = 32768
VISIBILITY = "Visible to authorized UndrDog reviewers, retained until authorized removal."
DOMAIN = "undrdog-feedback-v1\n"
ENVIRONMENT_FIELDS = {"os", "architecture", "assistant_model", "transcription_model", "mcp_version", "media_tool_version"}
SECONDS_FIELDS = {"duration_s", "elapsed_s", "first_preview_s", "preparation_s", "transcription_s", "render_s", "qa_s", "audio_mix_s", "setup_s", "selection_s", "retrieval_s"}
COUNT_FIELDS = {"cuts", "input_tokens", "output_tokens", "cache_read_tokens", "revision_count", "error_count"}
REVIEW_FIELDS = {"joins_listened", "cuts_passed", "broll_passed", "correct_full_endcard", "copy_and_offer_verified", "creator_approved"}
REQUIRED_FIELDS = {"schema_version", "report_id", "run_id", "outcome", "environment", "metrics", "issues", "revisions"}
BUNDLE_FIELDS = {"bundle_version", "tool_version", "creator_id", "creator_name", "report_json", "report_sha256", "bundle_sha256"}


class FeedbackError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def require(condition, code, message):
    if not condition:
        raise FeedbackError(code, message)


def fields(value, allowed, required=()):
    require(isinstance(value, dict) and not (set(value) - set(allowed)) and not (set(required) - set(value)),
            "invalid_fields", "A report or bundle object has missing or unsupported fields. Keep private context outside the report.")


def safe_string(value, maximum, label, empty=False, comments=False):
    require(isinstance(value, str) and (empty or bool(value.strip())) and len(value) <= maximum,
            "invalid_text", label + " has an invalid type or length.")
    require(not any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} and not (comments and c in "\n\t") for c in value),
            "invalid_text", label + " contains unsupported control or surrogate characters.")
    privacy_check(value)
    return value


def privacy_check(value):
    # This is a guard for recognizable private strings, not a privacy guarantee.
    # The creator must still read the exact report before authorizing submission.
    patterns = [
        r"(?:udi|uds|udc2?)_[0-9a-f]{64}",
        r"\b[a-z][a-z0-9+.-]*://|\bwww\.|\b(?:mailto|file|data):",
        r'''[a-z]:[\\/]|\\\\|(?:^|[\s\"'`(<=>:\[\]{},;*])(?:~[\\/]|\.{1,2}[\\/]|/[^\s/]|\\[^\s\\])''',
        r'''\b[\w.-]+[\\/][^\s\"'<>]+\.(?:mp4|mov|mkv|wav|mp3|json|log|txt|md|py|yaml|yml|env|pem|key)\b''',
        r"\b(?:sk[-_][a-z0-9_-]{8,}|gh[pousr]_[a-z0-9_]{8,}|github_pat_[a-z0-9_]{8,}|xox[baprs]-[a-z0-9-]{8,}|(?:AKIA|ASIA)[A-Z0-9]{16})\b",
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\bBearer\s+\S+|\bBasic\s+[a-z0-9+/]{8,}={0,2}|\b(?:api[ _-]?key|api[ _-]?token|access[ _-]?token|refresh[ _-]?token|token|authorization|password|passwd|client[ _-]?secret|private[ _-]?key|secret|credential)s?\s*[:=]\s*\S+|\beyJ[a-z0-9_-]{8,}\.[a-z0-9_-]+\.[a-z0-9_-]+",
    ]
    require(not any(re.search(pattern, value, re.I) for pattern in patterns), "private_content", "Remove local paths, credentials or other private content before preparing the report.")


def identifier(value, maximum, label, lower=False):
    value = safe_string(value, maximum, label)
    pattern = r"[a-z][a-z0-9_]*" if lower else r"[A-Za-z0-9._-]+"
    require(re.fullmatch(pattern, value) is not None, "invalid_identifier", label + " uses unsupported identifier characters.")
    return value


def numeric(value, maximum, integer=False, minimum=0):
    require(type(value) in (int, float) and minimum <= value <= maximum and math.isfinite(value)
            and (not integer or value == int(value)), "invalid_metric", "A metric or version number has an invalid type or bounded value; omit unknown metrics.")


def validate_report(report):
    fields(report, REQUIRED_FIELDS | {"creator_comments", "review"}, REQUIRED_FIELDS)
    require(type(report["schema_version"]) in (int, float) and report["schema_version"] == 1, "schema_version", "Only feedback schema_version 1 is supported.")
    value = safe_string(report["report_id"], 36, "Report ID")
    require(re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", value) is not None,
            "invalid_report_id", "Report ID must be a UUID.")
    identifier(report["run_id"], 120, "Run ID")
    require(report["outcome"] in ("completed", "blocked", "stopped"), "invalid_outcome", "Outcome must be completed, blocked or stopped.")
    fields(report["environment"], ENVIRONMENT_FIELDS)
    for value in report["environment"].values():
        safe_string(value, 120, "Environment label")
    fields(report["metrics"], SECONDS_FIELDS | COUNT_FIELDS)
    for name, value in report["metrics"].items():
        numeric(value, 10 ** 9 if name in COUNT_FIELDS else 604800, integer=name in COUNT_FIELDS)
    for name, limit in (("issues", 10), ("revisions", 12)):
        entries = report[name]
        require(isinstance(entries, list) and len(entries) <= limit, "invalid_entries", "Issue or revision entries exceed their allowed list bounds.")
        keys = {"stage", "category", "summary", "status"} if name == "issues" else {"version_number", "category", "summary", "status"}
        for entry in entries:
            fields(entry, keys, keys)
            identifier(entry["category"], 40, "Category", lower=True)
            if name == "issues":
                identifier(entry["stage"], 40, "Stage", lower=True)
            else:
                numeric(entry["version_number"], 1000, integer=True, minimum=1)
            safe_string(entry["summary"], 400, "Summary")
            require(entry["status"] in ("resolved", "unresolved"), "invalid_status", "Issue and revision status must be resolved or unresolved.")
    if "creator_comments" in report:
        safe_string(report["creator_comments"], 2000, "Creator comments", empty=True, comments=True)
    if "review" in report:
        fields(report["review"], REVIEW_FIELDS, REVIEW_FIELDS)
        require(all(type(value) is bool for value in report["review"].values()), "invalid_review", "Review answers must be explicit booleans.")
    return report


def path_value(value, existing=False):
    require(isinstance(value, (str, Path)), "invalid_path", "Select an absolute local file path.")
    value = str(value)
    require(0 < len(value) <= 4096 and not any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value), "invalid_path", "Select a valid absolute local file path.")
    require(not value.replace("\\", "/").startswith(("//", "/??/")), "invalid_path", "Network shares and Windows device namespaces are not supported.")
    # A colon after the drive can select an NTFS alternate data stream rather
    # than a new ordinary file. Refuse it before any filesystem lookup.
    windows_tail = value[2:] if re.match(r"^[A-Za-z]:", value) else value
    require(not (":" in windows_tail and (sys.platform == "win32" or re.match(r"^[A-Za-z]:", value))),
            "invalid_path", "Windows alternate data streams are not supported; select an ordinary local file.")
    path = Path(value)
    require(path.is_absolute() and ".." not in path.parts, "invalid_path", "Use an absolute local file path without parent traversal.")
    for component in (path, *path.parents):
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        require(not stat.S_ISLNK(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & 0x400), "redirected_path", "Selected paths cannot contain symlinks or reparse points.")
    if existing:
        require(path.is_file(), "missing_input", "The selected input is missing or is not a regular file.")
    else:
        require(path.parent.is_dir() and not path.exists(), "output_exists", "Select a new output file in an existing directory; existing content is never replaced.")
    return path


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate_json_key", "JSON contains duplicate fields.")
        result[key] = value
    return result


def parse_json(raw):
    try:
        value = json.loads(raw, object_pairs_hook=unique_object,
                           parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite")))
        pending = [(value, 0)]
        while pending:
            item, depth = pending.pop()
            require(depth <= 12, "invalid_json", "JSON nesting exceeds the report contract.")
            if isinstance(item, dict):
                pending.extend((child, depth + 1) for child in item.values())
            elif isinstance(item, list):
                pending.extend((child, depth + 1) for child in item)
        return value
    except (ValueError, UnicodeError, RecursionError):
        raise FeedbackError("invalid_json", "The selected input must be bounded UTF-8 JSON with finite numbers.") from None


def read_input(path):
    path = path_value(path, existing=True)
    with path.open("rb") as stream:
        raw = stream.read(MAX_INPUT_BYTES + 1)
    require(len(raw) <= MAX_INPUT_BYTES, "input_too_large", "Feedback input exceeds the 64 KiB limit.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeError:
        raise FeedbackError("invalid_json", "Feedback input must be UTF-8 JSON.") from None
    return parse_json(text), raw, path


def digest(data):
    return hashlib.sha256(data).hexdigest()


def report_hash(creator_id, report_json):
    return digest((DOMAIN + creator_id + "\n" + report_json).encode("utf-8"))


def bundle_hash(bundle):
    content = {key: value for key, value in bundle.items() if key != "bundle_sha256"}
    return digest(json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8"))


def validate_bundle(bundle):
    fields(bundle, BUNDLE_FIELDS, BUNDLE_FIELDS)
    require(type(bundle["bundle_version"]) is int and bundle["bundle_version"] == 1 and bundle["tool_version"] == VERSION,
            "invalid_bundle_version", "Prepare a new bundle with the current feedback helper.")
    identifier(bundle["creator_id"], 120, "Creator ID")
    safe_string(bundle["creator_name"], 200, "Creator name")
    require(isinstance(bundle["report_json"], str) and len(bundle["report_json"].encode("utf-8")) <= MAX_REPORT_BYTES,
            "invalid_report_json", "The bundle's exact report_json is invalid or too large.")
    report = validate_report(parse_json(bundle["report_json"]))
    for field in ("report_sha256", "bundle_sha256"):
        require(isinstance(bundle[field], str) and re.fullmatch(r"[a-f0-9]{64}", bundle[field]) is not None, "invalid_hash", "A bundle fingerprint is invalid.")
    require(report_hash(bundle["creator_id"], bundle["report_json"]) == bundle["report_sha256"] and bundle_hash(bundle) == bundle["bundle_sha256"],
            "bundle_changed", "The bundle has changed. Edit the draft, prepare a new bundle and review it again.")
    return report


def private_file(path):
    if sys.platform != "win32":
        return os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    from ctypes import wintypes
    import msvcrt
    class SecurityAttributes(ctypes.Structure):
        _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p), ("bInheritHandle", wintypes.BOOL)]
    advapi, kernel = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    convert = advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    convert.restype = wintypes.BOOL
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(SecurityAttributes), wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    descriptor = ctypes.c_void_p()
    if not convert("D:P(A;;FA;;;OW)(A;;FA;;;SY)(A;;FA;;;BA)", 1, ctypes.byref(descriptor), None):
        raise OSError(ctypes.get_last_error(), "Cannot prepare private output-file permissions.")
    try:
        attributes = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
        handle = kernel.CreateFileW(str(path), 0x40000000, 0, ctypes.byref(attributes), 1, 0x80, None)
        if handle == ctypes.c_void_p(-1).value:
            raise OSError(ctypes.get_last_error(), "Cannot create the new private output file.")
        try:
            return msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
        except Exception:
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel.CloseHandle(handle)
            raise
    finally:
        kernel.LocalFree(descriptor)


def write_new(output, value, input_path, input_bytes):
    output = path_value(output)
    data = (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    require(len(data) <= MAX_INPUT_BYTES, "output_too_large", "The prepared report bundle exceeds the local size limit.")
    temporary = output.parent / ("." + output.name + "." + uuid.uuid4().hex + ".tmp")
    created = False
    try:
        descriptor = private_file(temporary)
        created = True
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        _, current, _ = read_input(input_path)
        require(current == input_bytes, "input_changed", "The selected input changed while preparing the result. Review a newly prepared bundle before approving.")
        path_value(output)
        os.link(temporary, output)
    finally:
        if created:
            temporary.unlink(missing_ok=True)
    return output


def prepare(args):
    report, raw, input_path = read_input(args.input)
    validate_report(report)
    identifier(args.creator_id, 120, "Creator ID")
    safe_string(args.creator_name, 200, "Creator name")
    report_json = json.dumps(report, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    require(len(report_json.encode("utf-8")) <= MAX_REPORT_BYTES, "report_too_large", "The report exceeds the 32 KiB submission limit.")
    bundle = {"bundle_version": 1, "tool_version": VERSION, "creator_id": args.creator_id, "creator_name": args.creator_name,
              "report_json": report_json, "report_sha256": report_hash(args.creator_id, report_json)}
    bundle["bundle_sha256"] = bundle_hash(bundle)
    output = write_new(args.output, bundle, input_path, raw)
    return {"ok": True, "status": "prepared_for_review", "bundle": str(output), "report_sha256": bundle["report_sha256"],
            "notice": VISIBILITY, "approved": False, "uploaded": False}


def preview(args):
    bundle, raw, path = read_input(args.input)
    report = validate_bundle(bundle)
    _, current, _ = read_input(path)
    require(current == raw, "input_changed", "The selected bundle changed while creating the preview. Review it again.")
    return "\n".join([
        "CREATOR LAB FEEDBACK — LOCAL REVIEW", "Creator: " + bundle["creator_name"], "Creator ID: " + bundle["creator_id"],
        "Run: " + report["run_id"], "Report ID: " + report["report_id"], "Outcome: " + report["outcome"], VISIBILITY,
        "Nothing has been uploaded. Approval must refer to this exact report and creator ID.",
        "", "ALL REPORT FIELDS (readable JSON):", json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False),
        "", "EXACT report_json (the submitted string, unchanged):", bundle["report_json"],
        "", "Reviewed SHA-256: " + bundle["report_sha256"], "Local bundle SHA-256: " + bundle["bundle_sha256"],
        "To change anything, edit the source draft and prepare a new bundle. Approval never carries to a changed report."])


def approve(args):
    require(args.approve is True, "approval_required", "Explicit approval is required after the creator reviews the exact report and sharing notice.")
    require(isinstance(args.reviewed_sha256, str) and re.fullmatch(r"[a-f0-9]{64}", args.reviewed_sha256) is not None,
            "invalid_reviewed_hash", "Supply the exact SHA-256 displayed in the creator-reviewed preview.")
    bundle, raw, input_path = read_input(args.input)
    validate_bundle(bundle)
    require(args.reviewed_sha256 == bundle["report_sha256"], "reviewed_hash_mismatch", "This is not the exact report/creator identity that was reviewed. Prepare and review the current report again.")
    submission = {"report_json": bundle["report_json"], "approved_sha256": bundle["report_sha256"], "opt_in": True, "report_reviewed": True}
    output = write_new(args.output, submission, input_path, raw)
    return {"ok": True, "status": "approved_locally", "submission": str(output), "approved_sha256": bundle["report_sha256"], "uploaded": False}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise FeedbackError("invalid_arguments", "Check the supported arguments with --help.")


def main():
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        parser = Parser(description=__doc__)
        sub = parser.add_subparsers(dest="command", required=True, parser_class=Parser)
        prepare_parser = sub.add_parser("prepare")
        for name in ("input", "creator-id", "creator-name", "output"):
            prepare_parser.add_argument("--" + name, required=True)
        preview_parser = sub.add_parser("preview")
        preview_parser.add_argument("--input", required=True)
        approve_parser = sub.add_parser("approve")
        for name in ("input", "reviewed-sha256", "output"):
            approve_parser.add_argument("--" + name, required=True)
        approve_parser.add_argument("--approve", action="store_true")
        args = parser.parse_args()
        result = {"prepare": prepare, "preview": preview, "approve": approve}[args.command](args)
        print(result if isinstance(result, str) else json.dumps(result, ensure_ascii=True, allow_nan=False))
        return 0
    except (FeedbackError, OSError, UnicodeError, ValueError, RecursionError) as error:
        message = str(error) if isinstance(error, FeedbackError) else "A local file operation or input encoding failed. Check the selected files and permissions, then retry with a new output filename."
        print(json.dumps({"ok": False, "status": "feedback_failed", "error": {"code": getattr(error, "code", "local_operation_failed"), "message": message}, "uploaded": False}, ensure_ascii=True))
        return 2


if __name__ == "__main__":
    sys.exit(main())
