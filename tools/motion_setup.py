#!/usr/bin/env python3
"""Verify and extract the Creator Lab motion toolkit locally, without HQ.

Download this helper, the ZIP and its manifest from the same MCP deployment.
First verify this helper's SHA-256 against the deployment's helper manifest.
Then run:
  python motion_setup.py verify --archive ABS.zip --manifest ABS.json
  python motion_setup.py extract --archive ABS.zip --manifest ABS.json --destination NEW_ABS_DIR

No network calls, package installs, credential reads, existing-file replacement,
media deletion or automatic execution of package code occurs. Hashes, sizes,
mandatory files and all ZIP paths are checked before extraction starts.
"""
import argparse
import hashlib
import io
import json
import os
import posixpath
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import zipfile
from urllib.parse import unquote

ROOT_NAME = "motion-graphics-code"
MAX_ARCHIVE = 64 * 1024 * 1024
MAX_TOTAL = 100 * 1024 * 1024
MAX_FILE = 32 * 1024 * 1024
MAX_FILES = 1000
REQUIRED = ["SKILL.md", "ADAPTATIONS.md", "DEPENDENCIES.md", "MCP-ASSETS.md", "SOURCE-MANIFEST.json",
            "workflow/making-motion-graphics/SKILL.md", "workflow/reviewing-motion-graphics/SKILL.md",
            "workflow/tools/check_page.py", "workflow/tools/lint_timing.py", "workflow/tools/tidy_learnings.py",
            "knowledge/RULES.md", "knowledge/LOOKS.md", "knowledge/TASTE.md", "knowledge/LEARNINGS.md",
            "knowledge/LEARNINGS-INDEX.md", "knowledge/recipes/INDEX.md", "knowledge/CRAFT.md", "knowledge/PLAYBOOK.md",
            "knowledge/reference-code/web/mg.js", "knowledge/reference-code/web/render.mjs",
            "knowledge/reference-code/web/package.json", "knowledge/reference-code/web/assets/Montserrat-ExtraBold.ttf",
            "knowledge/reference-code/web/assets/OFL-Montserrat.txt"]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def safe_path(path):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("An absolute path without parent traversal is required")
    for item in (path, *path.parents):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("Symlink and reparse paths are not allowed")
    return path


def archive_name(name):
    if not isinstance(name, str) or "\\" in name or ":" in name or len(name) > 1024 or any(ord(c) < 32 or c in '<>"|?*' for c in name):
        raise ValueError("Unsafe ZIP entry")
    p = PurePosixPath(name)
    if p.is_absolute() or ".." in p.parts or not p.parts or p.parts[0] != ROOT_NAME:
        raise ValueError("Unsafe ZIP entry")
    if any(part in {"", "."} or part.endswith((".", " ")) or re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", part, re.I) for part in p.parts):
        raise ValueError("ZIP entry is not a portable file path")
    return p


def local_name(name):
    archive_name(ROOT_NAME + "/" + name)
    return PurePosixPath(name).as_posix()


def load_json(data):
    try:
        return json.loads(data)
    except (UnicodeError, ValueError, RecursionError):
        raise ValueError("Invalid package JSON") from None


def read_bounded(path, limit):
    path = safe_path(path)
    if not path.is_file():
        raise ValueError("Selected input must be a regular file")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Package input exceeds its size limit")
    return data


def check_markdown_links(contents):
    """Actual local Markdown links must resolve to bundled files/directories."""
    checked = 0
    for name, data in contents.items():
        if not name.endswith(".md"):
            continue
        text = data.decode("utf-8")
        text = re.sub(r"```.*?```", "", text, flags=re.S)
        for reference in re.findall(r"\]\(([^)\s]+)\)", text):
            target = reference.split("#", 1)[0]
            if not target or target.startswith("<") or re.match(r"(?:[a-z]+:|//)", target, re.I):
                continue
            path = posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(target)))
            if path.startswith("../") or path.startswith("/") or not (path in contents or any(item.startswith(path.rstrip("/") + "/") for item in contents)):
                raise ValueError("Unresolved package Markdown reference: " + name + " -> " + target)
            checked += 1
    return checked


def check_blob(data, external=None):
    if len(data) > MAX_ARCHIVE:
        raise ValueError("Archive exceeds its size limit")
    if external is not None:
        if not isinstance(external, dict) or not isinstance(external.get("sha256"), str) or not re.fullmatch(r"[a-f0-9]{64}", external["sha256"]):
            raise ValueError("Invalid archive manifest")
        if type(external.get("bytes")) is not int or external["bytes"] != len(data) or digest(data) != external["sha256"]:
            raise ValueError("Archive hash/size mismatch")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = archive.namelist()
        if len(names) > MAX_FILES or len(names) != len(set(names)) or len(names) != len({name.casefold() for name in names}):
            raise ValueError("Duplicate or excessive ZIP entries")
        folded = {name.casefold() for name in names}
        if any(str(parent).casefold() in folded for name in names for parent in PurePosixPath(name).parents):
            raise ValueError("ZIP file/directory paths collide")
        if external is not None and external.get("file_count") != len(names):
            raise ValueError("ZIP file count differs from the manifest")
        if sum(info.file_size for info in archive.infolist()) > MAX_TOTAL:
            raise ValueError("Expanded package exceeds its size limit")
        for info in archive.infolist():
            archive_name(info.orig_filename)
            archive_name(info.filename)
            kind = stat.S_IFMT(info.external_attr >> 16)
            if kind not in {0, stat.S_IFREG} or info.is_dir() or info.file_size > MAX_FILE:
                raise ValueError("Unsafe ZIP member type or size")
            if info.flag_bits & 1 or info.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}:
                raise ValueError("Encrypted or unsupported ZIP members are not allowed")
        prefix = ROOT_NAME + "/"
        if prefix + "package-manifest.json" not in names:
            raise ValueError("Package manifest is missing")
        manifest_info = archive.getinfo(prefix + "package-manifest.json")
        if manifest_info.file_size > 2 * 1024 * 1024:
            raise ValueError("Package manifest exceeds its size limit")
        manifest = load_json(archive.read(manifest_info))
        if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), dict):
            raise ValueError("Invalid package file manifest")
        expected = {prefix + local_name(name) for name in manifest["files"]} | {prefix + "package-manifest.json"}
        if expected != set(names):
            raise ValueError("ZIP contents do not match package manifest")
        contents = {}
        for name, item in manifest["files"].items():
            if not isinstance(item, dict):
                raise ValueError("Invalid package file entry")
            content = archive.read(prefix + local_name(name))
            if digest(content) != item.get("sha256") or len(content) != item.get("bytes"):
                raise ValueError("Packaged file hash/size mismatch")
            contents[name] = content
        if any(prefix + name not in names for name in REQUIRED):
            raise ValueError("A mandatory standalone dependency is missing")
        for name in names:
            if name.endswith((".env", ".npmrc", ".jsonl")) or "/node_modules/" in name or "/.git/" in name:
                raise ValueError("Excluded runtime/configuration content was bundled")
        markdown_links = check_markdown_links(contents)
    return {"ok": True, "version": manifest.get("version"), "files": len(names), "bytes": len(data), "sha256": digest(data), "local_markdown_links": markdown_links}


def verify(archive_path, manifest_path):
    external = load_json(read_bounded(manifest_path, 256 * 1024))
    data = read_bounded(archive_path, MAX_ARCHIVE)
    return check_blob(data, external), data


def extract_blob(data, destination):
    """Full verification precedes all writes; extraction never replaces a file."""
    check_blob(data)
    destination = safe_path(destination)
    if destination.exists():
        raise ValueError("Extraction destination must be new")
    destination.mkdir(parents=True, mode=0o700)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for info in archive.infolist():
            target = safe_path(destination / archive_name(info.filename))
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            safe_path(target)
            descriptor = os.open(str(target), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(archive.read(info))
    return destination / ROOT_NAME


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("Check required arguments with --help")


def main():
    try:
        parser = Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
        sub = parser.add_subparsers(dest="command", required=True, parser_class=Parser)
        for command in ("verify", "extract"):
            child = sub.add_parser(command)
            child.add_argument("--archive", type=Path, required=True)
            child.add_argument("--manifest", type=Path, required=True)
            if command == "extract":
                child.add_argument("--destination", type=Path, required=True)
        args = parser.parse_args()
        result, data = verify(args.archive, args.manifest)
        if args.command == "extract":
            root = extract_blob(data, args.destination)
            result.update({"root": str(root), "entry": str(root / "SKILL.md"),
                           "font": str(root / "knowledge/reference-code/web/assets/Montserrat-ExtraBold.ttf"),
                           "dependencies_installed": False})
        print(json.dumps(result))
        return 0
    except (ValueError, OSError, zipfile.BadZipFile, KeyError, TypeError):
        print(json.dumps({"ok": False, "error": "Package verification or safe extraction failed. Check the downloaded files, hashes and selected absolute destination; existing content was not replaced."}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
