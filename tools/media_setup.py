#!/usr/bin/env python3
"""Check a verified local compositor with synthetic media; preview fixed installs.

No network is used by check. Installation is a separate explicit --approve
action. A passed sample does not establish transcription or real-edit readiness.
"""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

VERSION = "2026-12-03.1"
INSTALL_COMMANDS = {
    "macos": ["/bin/bash", "mac_first_install.sh", "--media-only", "--install", "--repair-media"],
    "windows": ["winget", "install", "--id", "Gyan.FFmpeg.Essentials", "--exact", "--source", "winget"],
}
COMMON_FILTERS = {"color", "sine", "colorspace", "scale", "setsar", "fps", "format", "setparams", "trim", "setpts",
                  "concat", "atrim", "asetpts", "aresample", "aformat", "anull", "anullsrc", "apad", "loudnorm",
                  "volume", "volumedetect", "afade", "amix"}
HDR_FILTERS = {"zscale", "tonemap"}
LAYOUT_FILTERS = {"talking_head": {"overlay"}, "split_screen": {"vstack"}, "green_screen": {"chromakey", "overlay", "drawbox"}}
REQUIRED_ENCODERS = {"libx264", "aac", "pcm_s16le", "mjpeg"}


class SetupError(Exception):
    def __init__(self, code, message, details=None):
        super().__init__(message)
        self.code, self.details = code, details or {}


def require(condition, code, message):
    if not condition:
        raise SetupError(code, message)


def local_path(value, kind=None):
    require(isinstance(value, (str, Path)), "invalid_path", "Use an absolute local path.")
    value = str(value)
    require(value and len(value) <= 4096 and not any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value), "invalid_path", "Use a valid absolute local path.")
    normalized = value.replace("\\", "/")
    require(not normalized.startswith(("//", "/??/")), "invalid_path", "Network shares and Windows device namespace paths are not supported; select an ordinary local path.")
    path = Path(value)
    require(path.is_absolute() and ".." not in path.parts, "invalid_path", "Use an absolute path without parent traversal.")
    if kind == "file":
        require(path.is_file(), "missing_input", "A selected input is missing or is not a regular file.")
    elif kind == "directory":
        require(path.is_dir(), "missing_directory", "The selected directory does not exist.")
    return path


def check_unredirected(path):
    for item in (path, *path.parents):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        require(not stat.S_ISLNK(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & 0x400),
                "redirected_work_directory", "Creator Lab managed paths cannot use symlinks or reparse points.")
    return path


def new_destination(value):
    path = check_unredirected(local_path(value))
    require(not path.exists() and path.parent.is_dir(), "work_directory_exists", "Use a new sample directory whose parent already exists. Existing content is never replaced.")
    return path


def make_private_directory(path):
    # Do not depend on Windows Python versions whose mkdir(mode) ignored ACLs.
    if sys.platform == "win32":
        from ctypes import wintypes
        class SecurityAttributes(ctypes.Structure):
            _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p), ("bInheritHandle", wintypes.BOOL)]
        advapi, kernel = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
        convert = advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW
        convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
        convert.restype = wintypes.BOOL
        create = kernel.CreateDirectoryW
        create.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(SecurityAttributes)]
        create.restype = wintypes.BOOL
        kernel.LocalFree.argtypes = [ctypes.c_void_p]
        descriptor = ctypes.c_void_p()
        # Owner, system and administrators only; files inherit these rights.
        sddl = "D:P(A;OICI;FA;;;OW)(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)"
        if not convert(sddl, 1, ctypes.byref(descriptor), None):
            raise OSError(ctypes.get_last_error(), "Cannot prepare private sample-directory permissions.")
        try:
            attributes = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
            if not create(str(path), ctypes.byref(attributes)):
                raise OSError(ctypes.get_last_error(), "Cannot create the new private sample directory.")
        finally:
            kernel.LocalFree(descriptor)
    else:
        path.mkdir(mode=0o700)


def read_bounded(path, maximum):
    path = local_path(path, "file")
    with path.open("rb") as stream:
        data = stream.read(maximum + 1)
    require(len(data) <= maximum, "input_too_large", "A selected setup input exceeds its size limit.")
    return data


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "invalid_json", "JSON contains a duplicate field.")
        result[key] = value
    return result


def parse_json(data):
    try:
        return json.loads(data, object_pairs_hook=unique_object,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite")))
    except (UnicodeError, ValueError, RecursionError):
        raise SetupError("invalid_json", "A setup input did not contain bounded valid JSON.") from None


def sha(data):
    return hashlib.sha256(data).hexdigest()


def verified_asset(asset_path, manifest_path, name, mismatch):
    raw = read_bounded(asset_path, 256 * 1024)
    manifest_bytes = read_bounded(manifest_path, 1024 * 1024)
    manifest = parse_json(manifest_bytes)
    require(isinstance(manifest, dict) and isinstance(manifest.get("files"), list), "invalid_manifest", "The downloaded helper manifest is invalid.")
    entries = [entry for entry in manifest["files"] if isinstance(entry, dict) and entry.get("name") == name]
    require(len(entries) == 1 and isinstance(entries[0].get("sha256"), str) and re.fullmatch(r"[a-f0-9]{64}", entries[0]["sha256"]),
            "invalid_manifest", f"The helper manifest must contain one {name} SHA-256 entry.")
    require(sha(raw) == entries[0]["sha256"], mismatch, f"{name} differs from the verified deployment manifest. Download matching files before running it.")
    return raw, sha(manifest_bytes)


def run(args, *, env=None, cwd=None, timeout=60):
    try:
        result = subprocess.run(args, env=env, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise SetupError("command_timeout", "A bounded setup command timed out; the sample is unverified.") from None
    require(len(result.stdout) <= 2 * 1024 * 1024 and len(result.stderr) <= 2 * 1024 * 1024, "command_output_limit", "A setup command produced excessive output.")
    return result.returncode, result.stdout.decode("utf-8", "replace"), result.stderr.decode("utf-8", "replace")


def required_filters(layout, text_on, require_hdr=False):
    return COMMON_FILTERS | LAYOUT_FILTERS[layout] | ({"ass"} if text_on else set()) | (HDR_FILTERS if require_hdr else set())


def probe_pair(directory, layout, text_on, require_hdr=False):
    suffix = ".exe" if sys.platform == "win32" else ""
    ffmpeg, ffprobe = directory / ("ffmpeg" + suffix), directory / ("ffprobe" + suffix)
    require(all(p.is_file() and os.access(p, os.X_OK) for p in (ffmpeg, ffprobe)), "missing_tool_pair", "The same bin directory must contain executable ffmpeg and ffprobe.")
    versions = {}
    for name, path in (("ffmpeg", ffmpeg), ("ffprobe", ffprobe)):
        code, stdout, _ = run([str(path), "-version"], timeout=15)
        match = re.search(r"^" + name + r" version (\S+)", stdout)
        require(code == 0 and match, "invalid_media_tool", "A selected media executable did not identify itself successfully.")
        versions[name] = match[1]
    require(versions["ffmpeg"] == versions["ffprobe"], "mismatched_tool_pair", "ffmpeg and ffprobe must come from the same build.")
    code, output, _ = run([str(ffmpeg), "-hide_banner", "-filters"], timeout=30)
    require(code == 0, "filter_probe_failed", "FFmpeg could not list its filters.")
    filters = set(re.findall(r"^\s+[TSC.]{2,3}\s+(\S+)\s+", output, re.M))
    missing = sorted(required_filters(layout, text_on, require_hdr) - filters)
    require(not missing, "missing_filters", "The selected build is missing required filters: " + ", ".join(missing))
    code, output, _ = run([str(ffmpeg), "-hide_banner", "-encoders"], timeout=30)
    require(code == 0, "encoder_probe_failed", "FFmpeg could not list its encoders.")
    encoders = set(re.findall(r"^\s+[VAS][A-Z.]{5}\s+(\S+)\s+", output, re.M))
    require(REQUIRED_ENCODERS <= encoders, "missing_encoders", "The selected build is missing required encoders: " + ", ".join(sorted(REQUIRED_ENCODERS - encoders)))
    return {"selected_bin_dir": str(directory), "ffmpeg": str(ffmpeg), "ffprobe": str(ffprobe), "versions": versions,
            "hdr_filters_available": HDR_FILTERS <= filters, "required_filters": sorted(required_filters(layout, text_on, require_hdr)), "required_encoders": sorted(REQUIRED_ENCODERS)}


def preference_path():
    file = check_unredirected(local_path(Path.home() / ".undrdog-creator" / "media-tools.json"))
    for path in (file.parent, file):
        if not path.exists():
            continue
        info = path.stat()
        expected = stat.S_ISDIR if path == file.parent else stat.S_ISREG
        require(expected(info.st_mode), "invalid_preference", "The saved media selection is not a regular local preference.")
        if os.name == "posix":
            require(info.st_uid == os.getuid() and not (info.st_mode & 0o022), "unsafe_preference",
                    "Only the current user may edit the saved media selection.")
    return file


def remembered_directory():
    try:
        path = preference_path()
        if not path.exists():
            return None
        record = parse_json(read_bounded(path, 16 * 1024))
        if isinstance(record, dict) and set(record) == {"version", "bin_dir"} and record["version"] == 1:
            return local_path(record["bin_dir"])
    except (SetupError, OSError):
        # Moved, stale or invalid selections cannot prevent discovery of a working local pair.
        pass
    return None


def remember_directory(directory):
    path = preference_path()
    if not path.parent.exists():
        try:
            make_private_directory(path.parent)
        except FileExistsError:
            preference_path()
    descriptor, temporary = tempfile.mkstemp(prefix=".media-tools-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump({"version": 1, "bin_dir": directory}, output)
        os.replace(temporary, preference_path())
    finally:
        Path(temporary).unlink(missing_ok=True)


def windows_installed_path():
    """Refresh PATH additions from completed installers without changing this session."""
    if os.name != "nt":
        return []
    import winreg
    entries = []
    for hive, key in ((winreg.HKEY_CURRENT_USER, "Environment"),
                      (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
        try:
            with winreg.OpenKey(hive, key) as environment:
                value, kind = winreg.QueryValueEx(environment, "Path")
            if kind in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
                entries.extend(os.path.expandvars(value).split(";"))
        except OSError:
            continue
    return entries


def candidate_directories(explicit=None, text_on=True):
    if explicit is not None:
        return [local_path(explicit, "directory")]
    paths = []
    selected = os.environ.get("UNDRDOG_FFMPEG_DIR")
    if selected:
        try:
            paths.append(local_path(selected))
        except SetupError:
            pass
    saved = remembered_directory()
    if saved:
        paths.append(saved)
    mac = [Path("/opt/homebrew/opt/ffmpeg-full/bin"), Path("/usr/local/opt/ffmpeg-full/bin")] if sys.platform == "darwin" else []
    if text_on:
        paths.extend(mac)
    # Use all absolute local PATH entries: a partial or incompatible pair early
    # on PATH must not hide a compatible pair later. Do not execute PATH shims.
    entries = os.environ.get("PATH", "").split(os.pathsep)
    if sys.platform == "win32":
        entries.extend(windows_installed_path())
    for entry in entries[:1024]:
        try:
            paths.append(local_path(entry.strip('"')))
        except SetupError:
            continue
    if not text_on:
        paths.extend(mac)
    if sys.platform == "darwin":
        for prefix in (Path("/opt/homebrew"), Path("/usr/local")):
            paths.extend((prefix / "bin", prefix / "opt/ffmpeg/bin"))
    if sys.platform == "win32":
        for root, relative in (("LOCALAPPDATA", "Microsoft/WinGet/Links"), ("ProgramFiles", "WinGet/Links")):
            try:
                paths.append(local_path(os.environ.get(root, "")) / relative)
            except SetupError:
                continue
    return list(dict.fromkeys(paths))


def find_pair(explicit, layout, text_on, require_hdr=False):
    attempts = []
    suffix = ".exe" if sys.platform == "win32" else ""
    for directory in candidate_directories(explicit, text_on):
        if explicit is None and not any((directory / (name + suffix)).is_file() for name in ("ffmpeg", "ffprobe")):
            continue
        try:
            return probe_pair(directory, layout, text_on, require_hdr)
        except (SetupError, OSError) as error:
            attempts.append({"bin_dir": str(directory), "code": getattr(error, "code", "executable_failed"), "reason": str(error)})
    raise SetupError("media_dependencies_unavailable", "No suitable ffmpeg/ffprobe pair passed the requested capability checks. Review the fixed installation plan or select a supported bin directory.", {"attempts": attempts})


def write_new(path, data):
    descriptor = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(data)


def publish_sample(data, destination):
    path = check_unredirected(local_path(destination))
    require(path.suffix.lower() == ".mp4" and path.parent.is_dir(),
            "invalid_preview_file", "Choose an MP4 filename in an existing local folder.")
    try:
        with path.open("xb") as output:
            try:
                output.write(data)
                output.flush()
            except OSError:
                output.close()
                path.unlink()
                raise
    except FileExistsError:
        check_unredirected(path)
        require(path.is_file() and path.stat().st_size == len(data) and read_bounded(path, len(data)) == data,
                "preview_file_in_use", "That filename is in use. Choose another filename for the setup sample.")
    return str(path)


def check(args):
    started = time.perf_counter()
    work = new_destination(args.work_dir)
    renderer_bytes, manifest_hash = verified_asset(args.renderer, args.manifest, "render_ad.py", "renderer_hash_mismatch")
    text_on = not args.no_text
    require(not text_on or args.font is not None, "font_required", "Text is checked by default. Select the bundled Montserrat ExtraBold font, or explicitly use --no-text for a limited check.")
    require(text_on or args.font is None, "conflicting_text_options", "Use either a font for the text check or --no-text.")
    font_bytes = read_bounded(args.font, 10 * 1024 * 1024) if text_on else None
    pair = find_pair(args.ffmpeg_dir, args.layout, text_on, args.require_hdr)
    new_destination(work)
    make_private_directory(work)
    renderer = work / "render_ad.py"
    write_new(renderer, renderer_bytes)
    env = os.environ.copy()
    env["UNDRDOG_FFMPEG_DIR"] = pair["selected_bin_dir"]
    env["PATH"] = pair["selected_bin_dir"] + os.pathsep + env.get("PATH", "")
    ffmpeg = pair["ffmpeg"]
    for name, color, duration, tone in (("creator", "0x00FF00" if args.layout == "green_screen" else "red", 3, 440),
                                        ("broll", "blue", 3, 660), ("card", "yellow", .5, 880)):
        extra = ",drawbox=x=iw/3:y=ih/4:w=iw/3:h=ih*3/4:color=red:t=fill" if name == "creator" and args.layout == "green_screen" else ""
        code, _, stderr = run([ffmpeg, "-v", "error", "-nostdin", "-f", "lavfi", "-i", f"color=c={color}:s=288x512:r=30{extra}",
                               "-f", "lavfi", "-i", f"sine=frequency={tone}:sample_rate=48000", "-t", str(duration),
                               "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-n", str(work / (name + ".mp4"))], env=env, timeout=60)
        require(code == 0, "fixture_failed", "The selected tools could not create the synthetic sample: " + stderr[-1000:])
    plan = {"version": 1, "layout": args.layout,
            "a_roll": [{"path": str(work / "creator.mp4"), "source_in": 0, "source_out": 3, "output_in": 0}],
            "broll": [{"path": str(work / "broll.mp4"), "source_in": 0, "source_out": 1 if args.layout == "talking_head" else 3, "output_in": 1 if args.layout == "talking_head" else 0}],
            "captions": {"style": "off"}, "headline": {"mode": "off"}, "end_card": {"path": str(work / "card.mp4")}}
    if args.layout == "green_screen":
        plan["green_screen"] = {"color": "0x00FF00", "similarity": .3, "blend": .1, "physical_backdrop_confirmed": True}
    if text_on:
        font = work / "Montserrat-ExtraBold.ttf"
        write_new(font, font_bytes)
        plan.update({"font_file": str(font), "headline": {"mode": "on", "text": "TOOLS READY\nFOR REVIEW", "start": 0, "end": 1.8},
                     "captions": {"style": "organic", "timings_measured": True, "cards": [{"start": 2, "end": 2.8,
                         "words": [{"text": "SAMPLE", "start": 2, "end": 2.4}, {"text": "ONLY", "start": 2.4, "end": 2.8}]}]}})
    plan_path, sample = work / "sample-plan.json", work / "sample.mp4"
    write_new(plan_path, json.dumps(plan, indent=2).encode("utf-8"))
    code, stdout, stderr = run([sys.executable, str(renderer), "--plan", str(plan_path), "--output", str(sample), "--preview"], env=env, cwd=work, timeout=240)
    require(code == 0, "compositor_sample_failed", "The verified compositor sample failed: " + (stdout or stderr)[-1600:])
    receipt = parse_json(stdout)
    require(isinstance(receipt, dict) and receipt.get("status") == "rendered_needs_review" and receipt.get("ok") is True,
            "invalid_compositor_receipt", "The compositor did not return a successful sample receipt.")
    sample_bytes = read_bounded(sample, 16 * 1024 * 1024)
    require(receipt.get("output_sha256") == sha(sample_bytes), "sample_hash_mismatch", "The sample differs from its compositor receipt.")
    code, stdout, stderr = run([pair["ffprobe"], "-v", "error", "-count_frames", "-show_streams", "-of", "json", str(sample)], env=env, timeout=60)
    require(code == 0 and not stderr.strip(), "sample_decode_failed", "The encoded sample failed its independent decode check.")
    probe = parse_json(stdout)
    streams = probe.get("streams", []) if isinstance(probe, dict) else []
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
    require(len(streams) == 2 and video.get("codec_name") == "h264" and audio.get("codec_name") == "aac"
            and video.get("width") == 360 and video.get("height") == 640 and video.get("r_frame_rate") == "30/1"
            and video.get("nb_read_frames") == "105" and int(audio.get("nb_read_frames", 0)) > 0,
            "sample_contract_failed", "The decoded sample has unexpected video/audio geometry, cadence or frame counts.")
    result = {"ok": True, "status": "media_sample_passed", "tool_version": VERSION, **pair,
              "work_dir": str(work), "renderer_sha256": sha(renderer_bytes), "manifest_sha256": manifest_hash,
              "sample": str(sample), "receipt": str(sample) + ".json", "sample_sha256": sha(sample_bytes),
              "layout_tested": args.layout, "text_tested": text_on, "synthetic_media_only": True,
              "checks": {"renderer_hash": "passed", "tool_pair": "passed", "required_capabilities": "passed", "actual_compositor": "passed", "independent_decode": "passed"},
              "environment": {"UNDRDOG_FFMPEG_DIR": pair["selected_bin_dir"], "prepend_PATH": pair["selected_bin_dir"], "scope": "each subsequent child process; parent environment and profiles are unchanged"},
              "transcription": {"status": "unverified", "reason": "A selected local speech model and a real-speech timing/accuracy benchmark are still required. No model was searched for or downloaded."},
              "real_edit_readiness": "unverified", "review_required": ["real creator footage and complete audio/video review", "real-speech/model benchmark", "layouts and caption modes not selected in this sample"],
              "elapsed_seconds": round(time.perf_counter() - started, 3)}
    if args.preview_file:
        result["preview_file"] = publish_sample(sample_bytes, args.preview_file)
    if args.remember:
        try:
            remember_directory(pair["selected_bin_dir"])
            result["selection_saved"] = True
        except (SetupError, OSError):
            result.update(selection_saved=False, selection_warning="This sample passed. The tool location could not be saved; pass --ffmpeg-dir next session or use locate.")
    write_new(work / "media-setup-report.json", (json.dumps(result, indent=2) + "\n").encode("utf-8"))
    return result


def installation(platform, approve=False, layout="talking_head", text_on=True, require_hdr=False):
    argv = INSTALL_COMMANDS[platform][:]
    if platform == "macos" and require_hdr:
        argv.append("--require-hdr")
    result = {"ok": True, "status": "installation_plan", "tool_version": VERSION, "platform": platform, "command": argv,
              "approval_required": True, "executed": False, "readiness": "unverified",
              "next_step": "Review this fixed command. Use the same install command with --approve to execute it; then re-run check with a new work directory."}
    if not approve:
        return result
    current = "windows" if sys.platform == "win32" else "macos" if sys.platform == "darwin" else "unsupported"
    require(current == platform, "platform_mismatch", "Approved installation can run only for this computer's operating system.")
    try:
        pair = find_pair(None, layout, text_on, require_hdr)
    except SetupError as error:
        if error.code != "media_dependencies_unavailable":
            raise
    else:
        result.update(status="installed_tools_found", selected_bin_dir=pair["selected_bin_dir"], approval_required=False,
                      next_step="Use this installed directory for the compositor sample in a new work directory.")
        return result
    if platform == "macos":
        package = Path(__file__).resolve().parent
        require(all((package / name).is_file() for name in ("mac_first_install.sh", "manifest.json")),
                "verified_installer_required", "Download mac_first_install.sh and its same-deployment manifest.json beside this media helper.")
        raw, _ = verified_asset(package / "mac_first_install.sh", package / "manifest.json",
                                "mac_first_install.sh", "installer_hash_mismatch")
        # Execute the exact verified bytes. The native bootstrap makes the
        # package and disk-space decisions for both first install and repair.
        with tempfile.TemporaryDirectory(prefix="undrdog-media-installer-") as temp:
            script = Path(temp) / "mac_first_install.sh"
            write_new(script, raw)
            env = os.environ.copy()
            env.pop("UNDRDOG_FFMPEG_DIR", None)  # Its current pair already failed the full capability check.
            code, stdout, stderr = run([argv[0], str(script), *argv[2:]], env=env, timeout=1200)
        if code == 0:
            directories = [line.removeprefix("ffmpeg_dir=") for line in stdout.splitlines() if line.startswith("ffmpeg_dir=")]
            require("status=tools_available" in stdout.splitlines() and bool(directories) and bool(directories[-1]),
                    "invalid_installer_receipt", "The Mac installer did not identify its verified video tools.")
            # A new local runtime can be absent from PATH until the first sample records its location.
            pair = find_pair(directories[-1], layout, text_on, require_hdr)
            result.update(status="installation_command_completed", executed=True, approval_required=False,
                          selected_bin_dir=pair["selected_bin_dir"],
                          next_step="Run check with --ffmpeg-dir set to selected_bin_dir, --remember and a new work directory.")
            return result
    else:
        manager = shutil.which(argv[0])
        require(manager is not None, "package_manager_missing", "WinGet is unavailable. Install it through Microsoft's official process.")
        code, stdout, stderr = run([manager, *argv[1:]], timeout=1200)
    if code != 0:
        for status, message in (("needs_disk_space", "The installer needs more free space before downloading the video tools."),
                                ("prebuilt_unavailable", "A compatible prebuilt package is unavailable for this Mac. Select an installed compatible pair or a supported prebuilt package.")):
            if platform == "macos" and "status=" + status in stdout.splitlines():
                raise SetupError(status, message, {"command": argv, "output_tail": stdout[-2000:], "readiness": "unverified"})
        raise SetupError("installation_command_failed", "The reviewed installation command did not complete successfully. Normal package-manager prompts may require running the same reviewed command interactively.",
                         {"command": argv, "exit_code": code, "output_tail": (stdout + "\n" + stderr)[-2000:], "executed": True, "readiness": "unverified"})
    result.update({"status": "installation_command_completed", "executed": True, "approval_required": False,
                   "next_step": "Re-run check with a new work directory. Installation alone does not establish media or transcription readiness."})
    return result


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise SetupError("invalid_arguments", "Check the supported arguments with --help.")


def main():
    try:
        parser = Parser(description=__doc__)
        sub = parser.add_subparsers(dest="command", required=True, parser_class=Parser)
        check_parser = sub.add_parser("check")
        for argument in ("work-dir", "renderer", "manifest"):
            check_parser.add_argument("--" + argument, required=True)
        check_parser.add_argument("--font")
        check_parser.add_argument("--no-text", action="store_true")
        check_parser.add_argument("--layout", choices=tuple(LAYOUT_FILTERS), default="talking_head")
        check_parser.add_argument("--ffmpeg-dir")
        check_parser.add_argument("--preview-file", help="Save the verified setup sample under a visible local MP4 name.")
        check_parser.add_argument("--remember", action="store_true", help="Save this tool directory locally only after a successful render and decode.")
        locate_parser = sub.add_parser("locate")
        locate_parser.add_argument("--ffmpeg-dir")
        locate_parser.add_argument("--layout", choices=tuple(LAYOUT_FILTERS), default="talking_head")
        locate_parser.add_argument("--no-text", action="store_true")
        install_parser = sub.add_parser("install")
        install_parser.add_argument("--platform", choices=tuple(INSTALL_COMMANDS), required=True)
        install_parser.add_argument("--approve", action="store_true")
        install_parser.add_argument("--layout", choices=tuple(LAYOUT_FILTERS), default="talking_head")
        install_parser.add_argument("--no-text", action="store_true")
        for command in (check_parser, locate_parser, install_parser):
            command.add_argument("--require-hdr", action="store_true", help="Require conversion support for PQ or HLG media.")
        args = parser.parse_args()
        if args.command == "check":
            result = check(args)
        elif args.command == "locate":
            pair = find_pair(args.ffmpeg_dir, args.layout, not args.no_text, args.require_hdr)
            result = {"ok": True, "status": "media_tools_found", **pair, "real_edit_readiness": "unverified"}
        else:
            result = installation(args.platform, args.approve, args.layout, not args.no_text, args.require_hdr)
        print(json.dumps(result, ensure_ascii=True, allow_nan=False))
        return 0
    except (SetupError, OSError, ValueError) as error:
        print(json.dumps({"ok": False, "status": "media_setup_failed", "tool_version": VERSION,
                          "error": {"code": getattr(error, "code", "local_operation_failed"), "message": str(error)},
                          **getattr(error, "details", {}), "real_edit_readiness": "unverified"}, ensure_ascii=True))
        return 2


if __name__ == "__main__":
    sys.exit(main())
