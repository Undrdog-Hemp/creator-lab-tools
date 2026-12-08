#!/usr/bin/env python3
"""Create a private local Creator Lab workspace and reusable creator profile.

Python 3.9+; standard library only. Nothing is downloaded, installed, uploaded,
executed from a reference document, or deleted from the creator's media. The
dependency report is executable discovery, not an edit-readiness assessment.

Examples (replace every example path with an absolute local path):
  python creator_setup.py init --workspace /Users/me/CreatorLab --run-id first
  python creator_setup.py init --source /Users/me/Shoot/take.mov
  python creator_setup.py profile-save --input /Users/me/profile-input.json --approve
  python creator_setup.py profile-show
  python creator_setup.py resolve --overrides /Users/me/video-answers.json

Every command accepts --profile-dir (default: ~/.undrdog-creator). Profile input
accepts display_name, trybe, voice, tone, avoid (strings), reference_documents
(selected absolute document paths) and editing defaults. A partial update keeps
previously saved fields the creator did not supply. Documents remain
local references; their contents are never read by this helper. Updating a
profile also requires --expected-revision with the revision shown by
profile-show. resolve overlays explicit per-video answers without saving them.

All output is JSON. Failures return a nonzero exit code and safe error text.
Run state and profiles use private permissions on POSIX. Symlinks and Windows
reparse points in managed paths are refused. Atomic writes replace only this
helper's state files; temporary files and locks are cleaned up after use.
"""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import uuid


VERSION = 1
MAX_JSON_BYTES = 65536
MAX_DOCUMENTS = 20
PROFILE_FILENAME = "profile.json"
ALLOWED_DOCUMENT_EXTENSIONS = {".md", ".txt", ".rtf", ".pdf", ".docx"}
ENUMS = {
    "mode": {"step_by_step", "one_shot"},
    "product": {"blank_tee", "clean_slate", "polo", "commando", "other"},
    "layout": {"talking_head", "green_screen", "split_screen"},
    "cut_pace": {"yapper", "quick_cut"},
    "music": {"exciting", "emotional", "epic", "chill", "choose", "track", "own", "none"},
    "captions": {"organic", "karaoke", "off"},
    "headline": {"suggestions", "own", "off"},
    "motion_graphics": {"simple", "light", "more", "choose"},
    "broll_source": {"undrdog_only", "creator_too"},
    "broll_amount": {"light", "standard", "heavy"},
    "length": {"auto", "quick", "full"},
}
DEFAULT_KEYS = {"mode", "layout", "cut_pace", "music", "captions", "headline", "motion_graphics", "broll_amount", "versions", "length"}
STRING_ANSWER_LIMITS = {"product_id": 200, "product_name": 200, "music_track": 500, "headline_text": 1000}
BOOLEAN_ANSWERS = {"music_file_selected", "broll_folder_selected"}
ANSWER_KEYS = set(ENUMS) | set(STRING_ANSWER_LIMITS) | BOOLEAN_ANSWERS | {"versions"}
PROFILE_TEXT_LIMITS = {"display_name": 200, "trybe": 300, "voice": 4000, "tone": 4000, "avoid": 4000}
PROFILE_KEYS = set(PROFILE_TEXT_LIMITS) | {"reference_documents", "defaults"}
PROFILE_REQUIRED = PROFILE_KEYS - {"defaults", "trybe"}
PROFILE_METADATA = {"version", "revision", "created_at", "updated_at"}
ONBOARDING_QUESTIONS = [
    {"id": "display_name", "ask": "What name should we use for your creator profile?"},
    {"id": "voice", "ask": "How would you describe your natural speaking style?"},
    {"id": "reference_documents", "ask": "Do you have any core documents we should refer to? Select them, or choose none.", "allow_empty": True},
    {"id": "defaults", "ask": "Which editing preferences would you like remembered? You can leave these open and choose per video.", "optional": True},
]


class SetupError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class JsonParser(argparse.ArgumentParser):
    def error(self, message):
        raise SetupError("invalid_arguments", "Check the command and its required arguments with --help.")


def fail(code, message):
    raise SetupError(code, message)


def absolute_path(value, label):
    if not isinstance(value, str) or not value or len(value) > 4096 or "\x00" in value or any(0xD800 <= ord(c) <= 0xDFFF for c in value):
        fail("invalid_path", label + " must be a valid absolute path.")
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        fail("invalid_path", label + " must be an absolute path without parent traversal.")
    return path


def is_link(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def check_managed_path(path, expected=None):
    """Refuse link/junction redirection before touching a managed state path."""
    for component in reversed((path,) + tuple(path.parents)):
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        if is_link(info):
            fail("unsafe_managed_path", "Managed paths must not contain symlinks or reparse points.")
        if component != path and not stat.S_ISDIR(info.st_mode):
            fail("invalid_managed_path", "A managed path parent is not a directory.")
        if component == path and expected == "directory" and not stat.S_ISDIR(info.st_mode):
            fail("invalid_managed_path", "The selected managed directory is occupied by a file.")
        if component == path and expected == "file" and not stat.S_ISREG(info.st_mode):
            fail("invalid_managed_path", "The selected managed state file is not a regular file.")


def private_directory(path):
    check_managed_path(path, "directory")
    missing = []
    cursor = path
    while not cursor.exists():
        missing.append(cursor)
        cursor = cursor.parent
    for item in reversed(missing):
        check_managed_path(item, "directory")
        try:
            item.mkdir(mode=0o700)
        except FileExistsError:
            check_managed_path(item, "directory")
    check_managed_path(path, "directory")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def no_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            fail("invalid_json", "JSON objects must not contain duplicate fields.")
        result[key] = value
    return result


def read_json(path):
    if not path.is_file():
        fail("invalid_input", "The selected JSON input must be an existing regular file.")
    with path.open("rb") as stream:
        data = stream.read(MAX_JSON_BYTES + 1)
    if len(data) > MAX_JSON_BYTES:
        fail("input_too_large", "JSON input exceeds the 64 KiB limit.")
    try:
        value = json.loads(data.decode("utf-8-sig"), object_pairs_hook=no_duplicate_keys,
                           parse_constant=lambda _: fail("invalid_json", "JSON must contain finite values."))
    except (UnicodeError, ValueError, RecursionError):
        fail("invalid_json", "The selected input is not a valid UTF-8 JSON document.")
    if not isinstance(value, dict):
        fail("invalid_input", "JSON input must be an object.")
    return value


def validate_text(value, label, limit, allow_empty=False):
    if not isinstance(value, str) or len(value) > limit:
        fail("invalid_profile", label + " must be text within the supported length limit.")
    text = value.strip()
    if (not allow_empty and not text) or any((ord(c) < 32 and c not in "\n\r\t") or 0xD800 <= ord(c) <= 0xDFFF for c in text):
        fail("invalid_profile", label + " contains empty or unsupported text.")
    return text


def document_path(value, require_exists):
    path = absolute_path(value, "Reference document")
    if path.suffix.lower() not in ALLOWED_DOCUMENT_EXTENSIONS:
        fail("invalid_reference", "Reference documents must be MD, TXT, RTF, PDF or DOCX files.")
    sensitive = re.compile(r"(?:^|[-_. ])(?:credentials?|secrets?|tokens?|auth|private[-_ ]?key|id_rsa|id_ed25519)(?:$|[-_. ])", re.I)
    if any(part.startswith(".") or sensitive.search(part) for part in path.parts if part not in {path.anchor, os.sep}):
        fail("invalid_reference", "Hidden files and credential settings cannot be profile reference documents.")
    if require_exists:
        try:
            check_managed_path(path, "file")
        except SetupError:
            fail("invalid_reference", "Reference document paths must not contain links or redirected directories.")
        try:
            info = path.lstat()
        except FileNotFoundError:
            fail("invalid_reference", "Every selected reference document must exist when saving the profile.")
        if is_link(info) or not stat.S_ISREG(info.st_mode):
            fail("invalid_reference", "Reference documents must be regular files, not links or directories.")
    return str(path)


def validate_answers(value, defaults=False):
    if not isinstance(value, dict):
        fail("invalid_answers", "Editing preferences must be a JSON object.")
    if set(value) - (DEFAULT_KEYS if defaults else ANSWER_KEYS):
        fail("invalid_answers", "Editing preferences contain an unsupported field.")
    result = {}
    for key, answer in value.items():
        if key == "versions":
            if type(answer) is not int or not 1 <= answer <= 3:
                fail("invalid_answers", "Versions must be an integer from one to three.")
            result[key] = answer
        elif key in BOOLEAN_ANSWERS:
            if type(answer) is not bool:
                fail("invalid_answers", "Selection flags must be true or false.")
            result[key] = answer
        elif key in STRING_ANSWER_LIMITS:
            if not isinstance(answer, str) or not answer.strip() or len(answer) > STRING_ANSWER_LIMITS[key]:
                fail("invalid_answers", "Answer text must be nonempty and within the supported length limit.")
            answer = answer.strip()
            if any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in answer):
                fail("invalid_answers", "Answer text contains unsupported control characters.")
            if re.match(r"^(?:[A-Za-z]:[\\/]|/|\\\\|file:|~[\\/])", answer):
                fail("local_path_in_answers", "Keep local paths in the private edit plan, outside remote preflight answers.")
            result[key] = answer
        else:
            allowed = ENUMS[key]
            if defaults and key == "music":
                allowed = allowed - {"track", "own"}
            if defaults and key == "headline":
                allowed = allowed - {"own"}
            if not isinstance(answer, str) or answer not in allowed:
                fail("invalid_answers", "An editing preference has an unsupported choice.")
            result[key] = answer
    return result


def validate_profile(value, require_references=True, partial=False):
    if not value or set(value) - PROFILE_KEYS or (not partial and PROFILE_REQUIRED - set(value)):
        fail("invalid_profile", "The profile contains unsupported fields or is missing required information.")
    result = {key: validate_text(value[key], key, limit, allow_empty=key in {"tone", "avoid", "trybe"})
              for key, limit in PROFILE_TEXT_LIMITS.items() if key in value}
    if "reference_documents" in value:
        documents = value["reference_documents"]
        if not isinstance(documents, list) or len(documents) > MAX_DOCUMENTS:
            fail("invalid_reference", "Select at most twenty reference documents.")
        result["reference_documents"] = [document_path(item, require_references) for item in documents]
        if len(set(result["reference_documents"])) != len(result["reference_documents"]):
            fail("invalid_reference", "Reference documents must not contain duplicate paths.")
    if "defaults" in value or not partial:
        result["defaults"] = validate_answers(value.get("defaults", {}), defaults=True)
    return result


def load_profile(profile_path):
    check_managed_path(profile_path, "file")
    if not profile_path.exists():
        return None
    profile = read_json(profile_path)
    if not PROFILE_METADATA <= set(profile) or set(profile) - (PROFILE_KEYS | PROFILE_METADATA):
        fail("invalid_saved_profile", "The saved profile format is unsupported; preserve it and repair it before continuing.")
    if type(profile["version"]) is not int or profile["version"] not in {1, 2} or type(profile["revision"]) is not int or profile["revision"] < 1:
        fail("invalid_saved_profile", "The saved profile version or revision is unsupported.")
    for key in ("created_at", "updated_at"):
        if not isinstance(profile[key], str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", profile[key]):
            fail("invalid_saved_profile", "The saved profile timestamps are invalid.")
    if profile["version"] == 1 and "defaults" not in profile:
        fail("invalid_saved_profile", "The saved profile is missing required information.")
    content = validate_profile({key: profile[key] for key in PROFILE_KEYS if key in profile},
                               require_references=False, partial=profile["version"] == 2)
    return {**{key: profile[key] for key in PROFILE_METADATA}, **content}


def profile_warnings(profile):
    warnings = []
    for item in profile.get("reference_documents", []) if profile else []:
        path = Path(item)
        try:
            check_managed_path(path, "file")
            info = path.lstat()
            usable = stat.S_ISREG(info.st_mode) and not is_link(info)
        except (OSError, SetupError):
            usable = False
        if not usable:
            warnings.append({"code": "missing_reference_document", "path": item,
                             "message": "This local reference is missing or no longer a regular file. Select its new location before using it."})
    return warnings


@contextmanager
def state_lock(directory):
    lock_path = directory / ".creator-setup.lock"
    check_managed_path(lock_path, "file")
    try:
        descriptor = os.open(str(lock_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        fail("state_busy", "Another setup operation holds the local state lock. Retry when it has finished; preserve a stale lock for manual review.")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(json.dumps({"pid": os.getpid(), "created_at": now()}))
            stream.flush()
            os.fsync(stream.fileno())
        yield
    finally:
        check_managed_path(lock_path, "file")
        lock_path.unlink(missing_ok=True)


def atomic_json(path, value):
    serialized = (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    if len(serialized) > MAX_JSON_BYTES:
        fail("input_too_large", "Saved JSON state would exceed the 64 KiB limit.")
    atomic_bytes(path, serialized)


def atomic_bytes(path, serialized):
    check_managed_path(path, "file")
    temporary = path.parent / ("." + path.name + "." + uuid.uuid4().hex + ".tmp")
    descriptor = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(serialized)
            stream.flush()
            os.fsync(stream.fileno())
        check_managed_path(path, "file")
        os.replace(str(temporary), str(path))
    finally:
        if temporary.exists():
            temporary.unlink()


def profile_report(profile_path, profile):
    return {"profile_path": str(profile_path), "profile_status": "saved" if profile else "missing",
            "onboarding_questions": [q for q in ONBOARDING_QUESTIONS if q["id"] not in (profile or {})],
            "warnings": profile_warnings(profile)}


def run_init(args, profile_path):
    source = absolute_path(args.source, "Source") if args.source else None
    if source is not None and not source.is_file():
        fail("invalid_source", "The selected source must be an existing regular media file.")
    if not args.workspace and source is None:
        fail("invalid_arguments", "Init requires an absolute workspace or an existing absolute source file.")
    workspace = absolute_path(args.workspace, "Workspace") if args.workspace else source.parent
    run_id = args.run_id if args.run_id is not None else uuid.uuid4().hex
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,120}", run_id):
        fail("invalid_run_id", "Run id must contain one to one hundred twenty letters, digits, dots, underscores or hyphens.")
    # MCP ids permit values that are not safe cross-platform directory names.
    # Preserve their identity while deriving a stable child directory token.
    reserved = re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", run_id.split(".")[0], re.I)
    folder_token = "run-" + hashlib.sha256(run_id.encode("ascii")).hexdigest() if reserved or run_id.startswith(".") or run_id.endswith(".") else run_id
    output_dir = workspace / "UndrDog Ads"
    work_root = workspace / ".undrdog-work"
    run_dir = work_root / folder_token
    run_state_path = run_dir / "run.json"
    profile = load_profile(profile_path)
    for directory in (workspace, output_dir, work_root, run_dir, profile_path.parent):
        check_managed_path(directory, "directory")
    check_managed_path(run_state_path, "file")
    for directory in (workspace, output_dir, work_root, run_dir, profile_path.parent):
        private_directory(directory)
    with state_lock(run_dir):
        if run_state_path.exists():
            state = read_json(run_state_path)
            expected = {"version": VERSION, "run_id": run_id, "workspace": str(workspace),
                        "output_dir": str(output_dir), "run_dir": str(run_dir)}
            if set(state) != set(expected) | {"source", "created_at"} or any(state.get(key) != value for key, value in expected.items()):
                fail("run_conflict", "The selected run already contains different or unsupported state. Use a new run id.")
            if type(state["version"]) is not int or not isinstance(state["created_at"], str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", state["created_at"]):
                fail("run_conflict", "The selected run contains invalid metadata. Preserve it and use a new run id.")
            if state["source"] is not None:
                absolute_path(state["source"], "Saved source")
            if source is not None and state.get("source") != str(source):
                fail("run_conflict", "This run was initialized with different source media. Use a new run id.")
        else:
            state = {"version": VERSION, "run_id": run_id, "workspace": str(workspace),
                     "output_dir": str(output_dir), "run_dir": str(run_dir),
                     "source": str(source) if source else None, "created_at": now()}
            atomic_json(run_state_path, state)
    dependencies = {"python": {"available": True, "executable": sys.executable,
                               "version": ".".join(str(part) for part in sys.version_info[:3])}}
    selected_dir = os.environ.get("UNDRDOG_FFMPEG_DIR")
    search_path = selected_dir if selected_dir and os.path.isabs(selected_dir) else None
    for executable in ("ffmpeg", "ffprobe"):
        located = shutil.which(executable, path=search_path)
        dependencies[executable] = {"available": located is not None, "executable": located}
    return {"ok": True, "workspace": str(workspace), "output_dir": str(output_dir),
            "work_root": str(work_root), "run_id": run_id, "run_dir": str(run_dir),
            "run_state_path": str(run_state_path), "source": state["source"],
            **profile_report(profile_path, profile), "dependencies": dependencies,
            "dependency_check_only": True,
            "note": "Folders are ready. These executable checks see only the selected directory or this process PATH. Before proposing any download, use media_setup.py locate to find remembered or installed pairs, then run the captioned sample."}


def write_profile(profile_path, existing, content):
    timestamp = now()
    profile = {"version": 2, "revision": 1 + (existing["revision"] if existing else 0),
               "created_at": existing["created_at"] if existing else timestamp,
               "updated_at": timestamp, **content}
    atomic_json(profile_path, profile)
    return profile


def import_profile(profile_path, fields, approve, replace_at_revision=None):
    """Merge approved setup answers. Return field names and revision for any conflicts."""
    if replace_at_revision is not None and (not approve or replace_at_revision < 1):
        fail("approval_required", "Replacing saved answers needs approval and the reviewed profile revision.")
    if not approve or not fields:
        return {"status": "deferred" if fields else "empty"}
    private_directory(profile_path.parent)
    with state_lock(profile_path.parent):
        existing = load_profile(profile_path)
        content = {k: v for k, v in (existing or {}).items() if k in PROFILE_KEYS}
        if replace_at_revision is not None and (not existing or existing["revision"] != replace_at_revision):
            fail("revision_conflict", "The saved profile changed. Retry without replacement to review the current differences.")
        conflicts = sorted(k for k in fields if k in content and content[k] != fields[k])
        additions = {k: v for k, v in fields.items() if k not in content}
        replacements = {k: fields[k] for k in conflicts} if replace_at_revision is not None else {}
        if additions or replacements:
            existing = write_profile(profile_path, existing, {**content, **additions, **replacements})
    return {"status": "saved", "added": sorted(additions), "kept_existing": [] if replacements else conflicts,
            "updated": sorted(replacements), "revision": existing["revision"],
            "onboarding_questions": [q for q in ONBOARDING_QUESTIONS if q["id"] not in existing]}


def run_save(args, profile_path):
    if not args.approve:
        fail("approval_required", "Saving a reusable profile requires --approve after the creator reviews its contents.")
    if args.expected_revision is not None and args.expected_revision < 0:
        fail("invalid_revision", "Expected revision must be a nonnegative integer.")
    supplied = read_json(absolute_path(args.input, "Profile input"))
    partial = not PROFILE_REQUIRED <= supplied.keys()
    content = validate_profile(supplied, partial=partial)
    check_managed_path(profile_path, "file")
    private_directory(profile_path.parent)
    with state_lock(profile_path.parent):
        existing = load_profile(profile_path)
        revision = existing["revision"] if existing else 0
        if (existing and args.expected_revision is None) or (args.expected_revision is not None and args.expected_revision != revision):
            fail("revision_conflict", "Read the current profile and provide its exact expected revision before replacing it.")
        if existing:
            keep = PROFILE_KEYS if partial else {"trybe"}
            content = {**{k: existing[k] for k in keep if k in existing}, **content}
        profile = write_profile(profile_path, existing, content)
    return {"ok": True, "profile_path": str(profile_path), "profile_status": "saved", "revision": profile["revision"]}


def run_show(args, profile_path):
    profile = load_profile(profile_path)
    return {"ok": True, **profile_report(profile_path, profile), "profile": profile}


def run_resolve(args, profile_path):
    overrides = read_json(absolute_path(args.overrides, "Overrides input")) if args.overrides else {}
    profile = load_profile(profile_path)
    effective = {**(profile.get("defaults", {}) if profile else {}), **validate_answers(overrides)}
    mode = effective.pop("mode", None)
    context = {key: profile[key] for key in (*PROFILE_TEXT_LIMITS, "reference_documents") if key in profile} if profile else None
    return {"ok": True, **profile_report(profile_path, profile), "mode": mode,
            "remote_preflight": effective, "local_profile_context": context,
            "note": "Send only remote_preflight as preflight answers and mode as a separate instruction argument. Profile context and references stay local."}


def parser():
    root = JsonParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subcommands = root.add_subparsers(dest="command", required=True, parser_class=JsonParser)
    for name in ("init", "profile-show", "profile-save", "resolve"):
        command = subcommands.add_parser(name)
        command.add_argument("--profile-dir", help="Absolute private state directory; default ~/.undrdog-creator")
        if name == "init":
            command.add_argument("--workspace")
            command.add_argument("--source")
            command.add_argument("--run-id")
        elif name == "profile-save":
            command.add_argument("--input", required=True)
            command.add_argument("--approve", action="store_true")
            command.add_argument("--expected-revision", type=int)
        elif name == "resolve":
            command.add_argument("--overrides")
    return root


def main(argv=None):
    try:
        args = parser().parse_args(argv)
        profile_dir = absolute_path(args.profile_dir, "Profile directory") if args.profile_dir else Path.home() / ".undrdog-creator"
        profile_path = profile_dir / PROFILE_FILENAME
        handlers = {"init": run_init, "profile-show": run_show, "profile-save": run_save, "resolve": run_resolve}
        result = handlers[args.command](args, profile_path)
    except SetupError as error:
        print(json.dumps({"ok": False, "error": {"code": error.code, "message": error.message}}))
        return 2
    except OSError:
        print(json.dumps({"ok": False, "error": {"code": "filesystem_error", "message": "A selected local path could not be accessed safely. Check its permissions and available space; existing content was not intentionally removed."}}))
        return 2
    print(json.dumps(result, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
