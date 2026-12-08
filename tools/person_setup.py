#!/usr/bin/env python3
"""Preview or explicitly install the pinned local person-segmentation runtime.

No media is read. Install without --approve only returns the fixed plan.
Check reuses an explicitly selected isolated environment and model cache;
it never installs packages, downloads a model or edits existing files.
"""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import ssl
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

VERSION = "2026-11-18.7"
RUNTIME_VERSION = "1.2.3"
MODEL_NAME = "selfie_segmenter.tflite"
MODEL_URL = "https://storage.googleapis.com/mediapipe-models/image_segmenter/selfie_segmenter/float16/1/selfie_segmenter.tflite?generation=1683436452886295"
MODEL_SHA256 = "191ac9529ae506ee0beefa6b2c945a172dab9d07d1e802a290a4e4038226658b"
MODEL_BYTES = 249537
MODEL_MAX_BYTES = 1024 * 1024
NOTICE = ("Images and video are processed locally by the segmentation runtime. "
          "The vendor says MediaPipe Tasks may send performance and utilization metrics; "
          "no supported opt-out was verified. This helper does not promise offline operation "
          "or change firewall, operating-system or shell settings.")
PROBE_HEADER = """import json,platform,struct,sys
info={'python_version':platform.python_version(),'version_info':list(sys.version_info[:2]),'platform':sys.platform,'machine':platform.machine(),'pointer_bits':struct.calcsize('P')*8,'macos_version':platform.mac_ver()[0],'libc':list(platform.libc_ver()),'prefix':sys.prefix,'base_prefix':sys.base_prefix}
"""
PYTHON_PROBE = PROBE_HEADER + "print(json.dumps(info))\n"
RUNTIME_PROBE = PROBE_HEADER + """
import importlib.metadata as metadata
import mediapipe as mp
from mediapipe.tasks.python import vision
assert callable(vision.ImageSegmenter.create_from_options)
packages={}
for dist in metadata.distributions():
    name=dist.metadata.get('Name','')
    if name and len(name)<=120 and len(dist.version)<=120: packages[name]=dist.version
info['packages']=packages
info['mediapipe_version']=metadata.version('mediapipe')
info['runtime_import']=True
print(json.dumps(info))
"""


class SetupError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def require(condition, code, message):
    if not condition:
        raise SetupError(code, message)


def local_path(value):
    require(isinstance(value, (str, Path)), "invalid_path", "Select an absolute local path.")
    value = str(value)
    require(0 < len(value) <= 4096 and not any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value),
            "invalid_path", "Select a valid absolute local path.")
    require(not value.replace("\\", "/").startswith(("//", "/??/")), "invalid_path", "Network shares and device namespaces are not supported.")
    tail = value[2:] if re.match(r"^[A-Za-z]:", value) else value
    require(not (":" in tail and (sys.platform == "win32" or re.match(r"^[A-Za-z]:", value))),
            "invalid_path", "Windows alternate streams are not supported.")
    path = Path(value)
    require(path.is_absolute() and ".." not in path.parts, "invalid_path", "Use an absolute local path without parent traversal.")
    return path


def ordinary_path(value, kind=None):
    path = local_path(value)
    for item in (path, *path.parents):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        require(not stat.S_ISLNK(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & 0x400),
                "redirected_path", "Managed directories and model files cannot use symlinks or reparse points.")
    if kind == "directory":
        require(path.is_dir(), "missing_directory", "A selected environment or model directory is missing.")
    if kind == "file":
        require(path.is_file(), "missing_file", "A required selected file is missing or not a regular file.")
    return path


def new_directory(value):
    path = ordinary_path(value)
    require(not path.exists() and path.parent.is_dir(), "destination_exists", "Use a new directory with an existing parent. Existing environments and caches are never replaced.")
    return path


def executable(value):
    # Normal macOS and venv Python executables may themselves be symlinks.
    path = local_path(value)
    require(path.is_file(), "missing_python", "The selected Python executable is missing.")
    resolved = local_path(path.resolve(strict=True))
    require(resolved.is_file() and os.access(path, os.X_OK), "missing_python", "The selected Python path must resolve to a local executable.")
    return path


def make_private_directory(path):
    if sys.platform != "win32":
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
    if not convert("D:P(A;OICI;FA;;;OW)(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)", 1, ctypes.byref(descriptor), None):
        raise OSError("Private directory permissions could not be prepared.")
    try:
        attributes = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
        if not kernel.CreateDirectoryW(str(path), ctypes.byref(attributes)):
            raise OSError("The new private directory could not be created.")
    finally:
        kernel.LocalFree(descriptor)


def child_environment():
    # pip --isolated plus this documented null config disables user/system
    # indexes and credentials. Do not change the caller's environment.
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith(("PYTHON", "PIP_"))}
    env["PIP_CONFIG_FILE"] = os.devnull
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def terminate_command_tree(process):
    """Stop descendants before their parent; never wait on inherited pipe EOF."""
    tree_stopped = False
    if sys.platform == "win32":
        # Resolve the Windows system tool without PATH or an environment override.
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetSystemDirectoryW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint]
        kernel.GetSystemDirectoryW.restype = ctypes.c_uint
        directory = ctypes.create_unicode_buffer(32768)
        length = kernel.GetSystemDirectoryW(directory, len(directory))
        try:
            if 0 < length < len(directory):
                killer = subprocess.Popen([str(Path(directory.value) / "taskkill.exe"), "/PID", str(process.pid), "/T", "/F"],
                                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                          env=child_environment())
                try:
                    tree_stopped = killer.wait(timeout=5) == 0
                except subprocess.TimeoutExpired:
                    killer.kill()
                    killer.wait(timeout=2)
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=2)
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=2)
        tree_stopped = True
    if not tree_stopped:
        raise OSError("The timed-out command tree could not be verified as stopped.")


def run_command(argv, timeout):
    # Pipe-based communicate can wait indefinitely for a Windows grandchild's
    # inherited stdout handle after the timed-out parent has been killed.
    # File-backed diagnostics avoid that wait and are read with a strict bound.
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=output, stderr=errors,
                                   env=child_environment(), start_new_session=sys.platform != "win32")
        try:
            returncode = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                terminate_command_tree(process)
            except (OSError, subprocess.TimeoutExpired):
                raise SetupError("command_timeout", "A setup command timed out and its process-tree cleanup could not be verified. Readiness is unverified; inspect local processes before retrying.") from None
            raise SetupError("command_timeout", "A bounded setup command timed out. Existing content was not replaced; readiness is unverified.") from None
        output.seek(0)
        errors.seek(0)
        stdout, stderr = output.read(1024 * 1024 + 1), errors.read(1024 * 1024 + 1)
    require(len(stdout) <= 1024 * 1024 and len(stderr) <= 1024 * 1024,
            "command_output_limit", "A setup command exceeded its output limit.")
    require(returncode == 0, "command_failed", "The selected setup command failed. The environment remains unverified; retry only in new selected directories.")
    return stdout


def probe_python(python, runtime=False):
    data = run_command([str(executable(python)), "-I", "-B", "-c", RUNTIME_PROBE if runtime else PYTHON_PROBE], 90 if runtime else 30)
    try:
        info = json.loads(data)
    except (ValueError, UnicodeError, RecursionError):
        raise SetupError("invalid_python_probe", "The selected Python did not return a valid version report.") from None
    require(isinstance(info, dict) and info.get("version_info") == [3, 11] and info.get("pointer_bits") == 64,
            "python_version", "Select a supported 64-bit Python 3.11 executable.")
    system, machine = info.get("platform"), str(info.get("machine", "")).lower()
    supported = (system == "win32" and machine in {"amd64", "x86_64"}) or (system == "linux" and machine in {"amd64", "x86_64"})
    if system == "linux":
        libc = info.get("libc", [])
        version = re.fullmatch(r"(\d+)\.(\d+)(?:\.\d+)*", str(libc[1])) if isinstance(libc, list) and len(libc) == 2 else None
        supported = supported and version is not None and libc[0] == "glibc" and tuple(map(int, version.groups())) >= (2, 28)
    if system == "darwin" and machine == "arm64":
        version = str(info.get("macos_version", "")).split(".")[0]
        supported = version.isdigit() and int(version) >= 11
    require(supported, "unsupported_platform", "This setup supports Windows x64, Linux x64 with glibc 2.28+, or Apple-silicon macOS 11+. Intel Mac and other architectures are not supported by this setup.")
    require(isinstance(info.get("prefix"), str) and isinstance(info.get("base_prefix"), str),
            "invalid_python_probe", "The Python environment identity was not reported.")
    return info


def runtime_python(venv):
    return venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def verify_environment(venv):
    venv = ordinary_path(venv, "directory")
    config = ordinary_path(venv / "pyvenv.cfg", "file")
    with config.open("rb") as stream:
        raw = stream.read(8193)
    require(len(raw) <= 8192 and re.search(rb"(?im)^include-system-site-packages\s*=\s*false\s*$", raw),
            "not_isolated", "Select an isolated virtual environment with system packages disabled.")
    info = probe_python(runtime_python(venv), runtime=True)
    require(os.path.normcase(str(Path(info["prefix"]).resolve())) == os.path.normcase(str(venv.resolve()))
            and info["prefix"] != info["base_prefix"], "not_isolated", "The selected Python is not running inside the selected isolated environment.")
    require(info.get("mediapipe_version") == RUNTIME_VERSION and info.get("runtime_import") is True,
            "runtime_version", "The selected environment does not contain the exact pinned MediaPipe runtime and required segmentation API.")
    require(isinstance(info.get("packages"), dict) and len(info["packages"]) <= 100,
            "invalid_runtime_probe", "The selected environment returned an unexpected package inventory.")
    return info


def model_hash(path):
    path = ordinary_path(path, "file")
    digest, size = hashlib.sha256(), 0
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            size += len(chunk)
            require(size <= MODEL_MAX_BYTES, "model_size", "The selected model exceeds the allowed size.")
            digest.update(chunk)
    require(size == MODEL_BYTES and digest.hexdigest() == MODEL_SHA256,
            "model_hash_mismatch", "The model bytes do not match the pinned official model. No readiness claim can be made.")
    return {"sha256": digest.hexdigest(), "bytes": size}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise SetupError("model_redirect", "The fixed model URL redirected unexpectedly; nothing was approved for another location.")


def open_model():
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(),
                                        urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    return opener.open(urllib.request.Request(MODEL_URL, headers={"User-Agent": "UndrDog-Creator-Person-Setup/" + VERSION}), timeout=30)


def download_model(cache):
    cache = ordinary_path(cache, "directory")
    target = ordinary_path(cache / MODEL_NAME)
    require(not target.exists(), "model_exists", "The model destination already exists; it is never overwritten.")
    temporary = cache / (".model-" + uuid.uuid4().hex + ".partial")
    created = False
    started = time.monotonic()
    try:
        descriptor = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        created = True
        with os.fdopen(descriptor, "wb") as stream, open_model() as response:
            require(response.status == 200 and response.geturl() == MODEL_URL, "model_response", "The pinned model did not return a direct successful HTTPS response.")
            length = response.headers.get("Content-Length")
            require(length is None or (length.isdigit() and int(length) == MODEL_BYTES), "model_size", "The pinned model response has an unexpected size.")
            size = 0
            while True:
                require(time.monotonic() - started <= 180, "download_timeout", "The bounded model download timed out.")
                chunk = response.read(65536)
                if not chunk:
                    break
                size += len(chunk)
                require(size <= MODEL_BYTES, "model_size", "The model response exceeded the pinned size.")
                stream.write(chunk)
            stream.flush()
            os.fsync(stream.fileno())
        verified = model_hash(temporary)
        ordinary_path(cache, "directory")
        ordinary_path(target)
        os.link(temporary, target)  # Atomic publication that refuses an existing name.
        return verified
    finally:
        if created:
            temporary.unlink(missing_ok=True)


def check(venv, model_dir):
    venv = ordinary_path(venv, "directory")
    cache = ordinary_path(model_dir, "directory")
    model = model_hash(cache / MODEL_NAME)
    info = verify_environment(venv)
    return {"ok": True, "status": "person_runtime_verified", "tool_version": VERSION,
            "runtime_python": str(runtime_python(venv)), "venv": str(venv), "model_path": str(cache / MODEL_NAME),
            "python_version": info["python_version"], "mediapipe_version": info["mediapipe_version"], "packages": info["packages"],
            "model": {**model, "url": MODEL_URL, "license": "Apache-2.0"},
            "checks": {"isolated_python_311": True, "runtime_import": True, "model_hash": True},
            "media_read": False, "segmentation_quality": "unverified", "notice": NOTICE}


def installation(python, venv, model_dir, approve=False):
    python = executable(python)
    venv, cache = new_directory(venv), new_directory(model_dir)
    require(venv != cache and venv not in cache.parents and cache not in venv.parents,
            "overlapping_destinations", "The new environment and model cache must be separate directories.")
    info = probe_python(python)
    create_argv = [str(python), "-I", "-B", "-m", "venv", str(venv)]
    pip_argv = [str(runtime_python(venv)), "-I", "-B", "-m", "pip", "--isolated", "--disable-pip-version-check", "install",
                "--quiet", "--no-input", "--no-cache-dir", "--only-binary=:all:", "--index-url", "https://pypi.org/simple",
                "--timeout", "30", "--retries", "1", "mediapipe==" + RUNTIME_VERSION]
    plan = {"ok": True, "status": "person_installation_plan", "tool_version": VERSION, "executed": False,
            "approval_required": True, "python_version": info["python_version"], "venv": str(venv), "model_dir": str(cache),
            "commands": [create_argv, pip_argv], "command_timeouts_seconds": [120, 900],
            "model_download": {"url": MODEL_URL, "sha256": MODEL_SHA256, "bytes": MODEL_BYTES, "destination": str(cache / MODEL_NAME), "timeout_seconds": 180},
            "network": "Approved setup contacts PyPI/files.pythonhosted.org for runtime wheels and storage.googleapis.com for the pinned model. No media is sent by this helper.",
            "notice": NOTICE, "segmentation_quality": "unverified", "next_step": "Review this plan. Add --approve only after approving these exact local destinations and downloads."}
    if not approve:
        return plan
    new_directory(venv)
    new_directory(cache)
    make_private_directory(venv)
    run_command(create_argv, 120)
    run_command(pip_argv, 900)
    verify_environment(venv)
    new_directory(cache)
    make_private_directory(cache)
    download_model(cache)
    result = check(venv, cache)
    result.update({"executed": True, "approval_required": False, "status": "person_setup_verified"})
    return result


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise SetupError("invalid_arguments", "Check the supported arguments with --help.")


def main():
    try:
        parser = Parser(description=__doc__)
        commands = parser.add_subparsers(dest="command", required=True, parser_class=Parser)
        install = commands.add_parser("install")
        install.add_argument("--python", required=True)
        install.add_argument("--venv", required=True)
        install.add_argument("--model-dir", required=True)
        install.add_argument("--approve", action="store_true")
        inspect = commands.add_parser("check")
        inspect.add_argument("--venv", required=True)
        inspect.add_argument("--model-dir", required=True)
        args = parser.parse_args()
        result = installation(args.python, args.venv, args.model_dir, args.approve) if args.command == "install" else check(args.venv, args.model_dir)
        print(json.dumps(result, ensure_ascii=True, allow_nan=False))
        return 0
    except (SetupError, OSError, ValueError, UnicodeError, RecursionError) as error:
        message = str(error) if isinstance(error, SetupError) else "The local setup operation failed. Check selected paths, permissions and connectivity; existing content was not replaced."
        print(json.dumps({"ok": False, "status": "person_setup_failed", "tool_version": VERSION,
                          "error": {"code": getattr(error, "code", "local_operation_failed"), "message": message},
                          "segmentation_quality": "unverified"}, ensure_ascii=True))
        return 2


if __name__ == "__main__":
    sys.exit(main())
