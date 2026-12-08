#!/usr/bin/env python3
"""Privately import a browser setup file into the local Claude Code installation.

Download beside the verified creator_setup.py. Run with --input <absolute-file> --workspace <absolute-footage-folder>.
Add --approve-profile only with the creator's permission to save their answers.
The headers callback runs separately under Claude Code; its stdout is a private pipe.
"""

import ctypes
from contextlib import contextmanager
import hashlib
import hmac
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import subprocess
import sys
import urllib.error
import urllib.request


ORIGIN = "https://undrdog-creator-mcp.vercel.app"
SERVER = "undrdog-creator"
FILE_NAME = r"UndrDog-Creator-Setup-[0-9a-f]{16}\.json"
HEX = r"[0-9a-f]{64}"
KEY = "udc2_" + HEX
CALLBACK = "claude-keychain-headers.py"
LEGACY_CALLBACK = "claude-headers.py"
PILOT_SERVER = "undrdog-creator-pilot"
PILOT_ORIGIN = "https://undrdog-creator-lab-pilot.vercel.app"


def load_sibling(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def digest(value):
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def device_protect(data, decrypt=False):
    """DPAPI ties secrets to the Windows user. POSIX uses owner-only directories and files."""
    if os.name != "nt":
        return data

    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]

    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.c_void_p))
    output = Blob()
    arguments = (ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output))
    crypt = ctypes.windll.crypt32
    success = crypt.CryptUnprotectData(*arguments) if decrypt else crypt.CryptProtectData(*arguments)
    if not success:
        raise OSError("Windows private storage unavailable")
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(output.data))


def credential_path(directory, fingerprint):
    return directory / (fingerprint + ".credential")


def private_payload(path):
    return path.with_name(path.name + ".private")


def write_private_once(path, data):
    # Under the install lock, write directly to the permanent private payload.
    # Publishing a small checksum atomically lets readers see only complete data.
    # A crash before publication leaves a payload that the next attempt can reclaim.
    protected = device_protect(data)
    if path.exists():
        raise FileExistsError("Private record already published")
    payload = private_payload(path)
    setup.check_managed_path(payload, "file")
    payload.unlink(missing_ok=True)
    try:
        with os.fdopen(os.open(str(payload), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
            stream.write(protected)
            stream.flush()
            os.fsync(stream.fileno())
        setup.atomic_bytes(path, b"sha256:" + hashlib.sha256(protected).hexdigest().encode("ascii"))
        if os.name != "nt":
            descriptor = os.open(str(path.parent), os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
    finally:
        if not path.exists():
            payload.unlink(missing_ok=True)


def read_private(path):
    record = path.read_bytes()
    if record.startswith(b"sha256:"):
        protected = private_payload(path).read_bytes()
        if not hmac.compare_digest(record[7:], hashlib.sha256(protected).hexdigest().encode("ascii")):
            raise ValueError("Incomplete private record")
    else:
        protected = record  # Existing single-file private records.
    return device_protect(protected, decrypt=True)


def stored_credential(directory, fingerprint):
    setup.check_managed_path(credential_path(directory, fingerprint), "file")
    setup.check_managed_path(private_payload(credential_path(directory, fingerprint)), "file")
    data = read_private(credential_path(directory, fingerprint))
    stored = json.loads(data.decode("utf-8"))
    if (not re.fullmatch(KEY, stored["key"]) or digest(stored["key"]) != fingerprint
            or stored.get("url") != ORIGIN + "/api/mcp"):
        raise ValueError("Invalid private credential")
    return stored


# Load precisely the verified sibling, including under Python's isolated mode.
setup = load_sibling("creator_setup")


def native_credential(fingerprint, key=None):
    store = load_sibling("connect_creator")
    try:
        return store.credential("pilot-" + fingerprint if SERVER == PILOT_SERVER else fingerprint, key)
    except store.ConnectionError as error:
        setup.fail("private_storage", str(error))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def post(action, ticket, device, key=None):
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    request = urllib.request.Request(ORIGIN + "/api/setup/" + action,
                                     data=json.dumps({"ticket": ticket, "device": device}).encode("ascii"),
                                     headers=headers, method="POST")
    try:
        tls = ssl.create_default_context()
        if sys.platform == "darwin" and not tls.get_ca_certs() and Path("/etc/ssl/cert.pem").is_file():
            tls.load_verify_locations(cafile="/etc/ssl/cert.pem")
        with urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(context=tls)).open(request, timeout=20) as response:
            payload = response.read(8193)
        if len(payload) > 8192:
            raise ValueError()
        result = json.loads(payload)
        if not isinstance(result, dict):
            raise ValueError()
        return result
    except urllib.error.HTTPError as error:
        error.close()
        if error.code in (400, 401, 403, 404, 410):
            setup.fail("setup_unavailable", "This setup file is invalid, expired or unavailable on this computer. Return to the setup page for the available recovery options.")
        setup.fail("service_unavailable", "The setup service could not finish. Retry the same file on this computer.")
    except (OSError, ValueError, RecursionError, http.client.HTTPException):
        setup.fail("service_unavailable", "The setup service could not finish. Retry the same file on this computer.")


def read_handoff(path):
    if not re.fullmatch(FILE_NAME, path.name):
        setup.fail("wrong_file", "Select the exact setup filename from the creator's launch message.")
    setup.check_managed_path(path, "file")
    data = setup.read_json(path)
    if type(data.get("version")) is not int or data["version"] != 1 or set(data) - {"version", "profile", "ticket", "service"}:
        setup.fail("invalid_handoff", "The selected setup file has an unsupported format.")
    if SERVER == PILOT_SERVER:
        if data.get("service") != PILOT_SERVER or "ticket" not in data:
            setup.fail("wrong_service", "Use the setup file downloaded from the private Mac pilot page.")
    elif "service" in data:
        setup.fail("wrong_service", "Open the setup message from the page that supplied this file.")
    if "ticket" in data and (not isinstance(data["ticket"], str) or not re.fullmatch("uds_" + HEX, data["ticket"])):
        setup.fail("invalid_handoff", "The selected setup file contains an invalid setup ticket.")
    profile = data.get("profile")
    if not isinstance(profile, dict) or set(profile) - setup.PROFILE_TEXT_LIMITS.keys():
        setup.fail("invalid_handoff", "The selected setup file contains unsupported profile fields.")
    fields = {k: setup.validate_text(v, k, setup.PROFILE_TEXT_LIMITS[k], allow_empty=True) for k, v in profile.items()}
    return data.get("ticket"), {k: v for k, v in fields.items() if v}


@contextmanager
def connection_lock(directory):
    # OS locks are released even if the process is killed during claim or installation.
    path = directory / "install.lock"
    setup.check_managed_path(path, "file")
    with os.fdopen(os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600), "r+b") as stream:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            setup.fail("setup_busy", "Another private setup is running. Retry when it finishes.")
        yield


def secure_directory(directory):
    setup.private_directory(directory)
    if os.name != "nt":
        info = directory.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            setup.fail("private_storage", "The connection folder must be accessible only to the creator's account.")
        return
    # Give the owner and LocalSystem full control. Children inherit this protected
    # DACL even if the creator selected a directory with broader inherited access.
    security = ctypes.windll.advapi32
    descriptor = ctypes.c_void_p()
    if not security.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            "D:P(A;OICI;FA;;;OW)(A;OICI;FA;;;SY)", 1, ctypes.byref(descriptor), None):
        raise OSError("Private directory unavailable")
    try:
        if not security.SetFileSecurityW(str(directory), ctypes.c_uint32(0x80000004), descriptor):
            raise OSError("Private directory unavailable")
    finally:
        ctypes.windll.kernel32.LocalFree(descriptor)


def registration(workspace, installing=False):
    helper = load_sibling("connect_creator")
    try:
        result = helper.registration(workspace, SERVER, installing=installing)
    except helper.ConnectionError as error:
        setup.fail("connection_shadowed", str(error))
    if result.scope == "local" and result.entry is not None and (
            result.entry.get("type") != "http" or result.entry.get("url") != ORIGIN + "/api/mcp"):
        setup.fail("connection_shadowed", "This folder already has a different Creator Lab connection. Confirm which account to keep before continuing.")
    return result


def locate_claude(selected):
    helper = load_sibling("connect_creator")
    try:
        return helper.locate_claude(selected)
    except helper.ConnectionError as error:
        setup.fail("claude_missing", str(error))


def callback_args(directory, fingerprint, filename=None):
    name = filename or (LEGACY_CALLBACK if SERVER == PILOT_SERVER else CALLBACK)
    switch = "--pilot-headers" if SERVER == PILOT_SERVER else "--claude-headers"
    return directory / name, switch, fingerprint


def server_config(directory, fingerprint, filename=None):
    helper = load_sibling("connect_creator")
    try:
        command = helper.callback_command(sys.executable, *callback_args(directory, fingerprint, filename))
    except helper.ConnectionError as error:
        setup.fail("unsupported_path", str(error))
    return {"type": "http", "url": ORIGIN + "/api/mcp", "headersHelper": command}


def matches_callback(entry, directory, fingerprint, filename=None):
    helper = load_sibling("connect_creator")
    try:
        return helper.matches_callback(entry, ORIGIN + "/api/mcp", *callback_args(directory, fingerprint, filename))
    except helper.ConnectionError as error:
        setup.fail("callback_runtime", str(error))


def matching_entry(entry, directory, key):
    fingerprint = digest(key)
    if matches_callback(entry, directory, fingerprint):
        return True
    if (SERVER != PILOT_SERVER and matches_callback(entry, directory, fingerprint, LEGACY_CALLBACK)
            and credential_path(directory, fingerprint).exists()
            and stored_credential(directory, fingerprint)["key"] == key):
        return True
    if not isinstance(entry, dict) or entry.get("url") != ORIGIN + "/api/mcp" or entry.get("type") != "http" or set(entry) != {"type", "url", "headers"}:
        return False
    headers = entry.get("headers")
    bearer = headers.get("Authorization") if isinstance(headers, dict) and set(headers) == {"Authorization"} else None
    return isinstance(bearer, str) and hmac.compare_digest(bearer.encode(), ("Bearer " + key).encode())


def native_add(exe, config, workspace):
    try:
        load_sibling("connect_creator").add_local(exe, SERVER, config, workspace)
    except (OSError, subprocess.TimeoutExpired):
        setup.fail("install_failed", "Claude could not save the connection for this folder. Retry the same file on this computer.")


def install_callback(directory):
    path = directory / (LEGACY_CALLBACK if SERVER == PILOT_SERVER else CALLBACK)
    setup.check_managed_path(path, "file")
    source = Path(__file__).with_name("connect_creator.py").read_bytes()
    if not path.exists() or path.read_bytes() != source:
        setup.atomic_bytes(path, source)


def setup_device(path):
    setup.check_managed_path(path, "file")
    if not path.exists():
        write_private_once(path, secrets.token_hex(32).encode("ascii"))
    device = read_private(path).decode("ascii")
    if not re.fullmatch(HEX, device):
        setup.fail("invalid_receipt", "Preserve the existing private setup record and contact UndrDog.")
    return device


def receipt_state(path):
    setup.check_managed_path(path, "file")
    if not path.exists():
        return {}
    receipt = setup.read_json(path)
    if not isinstance(receipt.get("key_hash"), str) or not re.fullmatch(HEX, receipt["key_hash"]) or set(receipt) - {"completed", "key_hash"}:
        setup.fail("invalid_receipt", "Preserve the existing private setup record and contact UndrDog.")
    if "completed" in receipt and receipt["completed"] is not True:
        setup.fail("invalid_receipt", "Preserve the existing private setup record and contact UndrDog.")
    return receipt


def connect(ticket, profile_dir, selected_claude, workspace):
    directory = profile_dir / "connection"
    secure_directory(directory)
    with connection_lock(directory):
        path = directory / (digest(ticket) + ".json")
        device_file = path.with_suffix(".device")
        setup.check_managed_path(device_file, "file")
        receipt = receipt_state(path)
        saved_registration = registration(workspace, installing=True)
        entry = saved_registration.entry
        fingerprint = receipt.get("key_hash")
        key = None
        if fingerprint:
            credential = credential_path(directory, fingerprint)
            setup.check_managed_path(credential, "file")
            if SERVER != PILOT_SERVER and credential.exists():
                # Resume a pre-Keychain installation without overwriting its callback.
                key = stored_credential(directory, fingerprint)["key"]
            else:
                key = native_credential(fingerprint)
            if not key or digest(key) != fingerprint:
                setup.fail("credential_missing", "The saved connection could not be verified. Unlock your credential store and retry.")
        completed = receipt.get("completed") is True
        if not completed:
            device = setup_device(device_file)
        if key is None:
            if completed:
                setup.fail("credential_missing", "The saved key is missing. Return to the setup page for recovery options.")
            key = post("claim", ticket, device).get("key")
            if not isinstance(key, str) or not re.fullmatch(KEY, key) or (fingerprint and fingerprint != digest(key)):
                setup.fail("invalid_claim", "The setup service returned an unexpected credential. Contact UndrDog.")
        if entry is not None and not matching_entry(entry, directory, key):
            setup.fail("connection_conflict", "A different Creator Lab connection already uses this name. Keep it and confirm the account with its owner.")
        native_credential(digest(key), key)
        if not fingerprint:
            receipt["key_hash"] = digest(key)
            setup.atomic_json(path, receipt)
        new_registration = entry is None
        if new_registration:
            exe = locate_claude(selected_claude)
            install_callback(directory)
            config = server_config(directory, digest(key))
            native_add(exe, config, workspace)
        elif matches_callback(entry, directory, digest(key)):
            install_callback(directory)
        saved_registration = registration(workspace)
        entry = saved_registration.entry
        if (new_registration and saved_registration.scope != "local") or not matching_entry(entry, directory, key):
            code = "connection_conflict" if entry is not None else "install_failed"
            setup.fail(code, "Claude could not verify the connection for the selected folder. Preserve existing connections and retry the same file.")
        if not completed:
            if post("complete", ticket, device, key).get("ok") is not True:
                setup.fail("ack_failed", "Claude saved the connection. Retry the same file on this computer to finish setup.")
            setup.atomic_json(path, {"completed": True, "key_hash": digest(key)})
        device_file.unlink(missing_ok=True)
        private_payload(device_file).unlink(missing_ok=True)
    return saved_registration.report("already_installed" if completed else "installed")


def main(argv=None):
    try:
        parser = setup.JsonParser(description=__doc__)
        parser.add_argument("--input", required=True)
        parser.add_argument("--approve-profile", action="store_true")
        parser.add_argument("--replace-profile-at-revision", type=int)
        parser.add_argument("--profile-dir")
        parser.add_argument("--workspace", help="Absolute footage folder for a private local Claude registration")
        parser.add_argument("--claude")
        args = parser.parse_args(argv)
        if args.replace_profile_at_revision is not None and (not args.approve_profile or args.replace_profile_at_revision < 1):
            setup.fail("approval_required", "Replacing saved answers needs approval and the reviewed profile revision.")
        default_profile = ".undrdog-creator-pilot" if SERVER == PILOT_SERVER else ".undrdog-creator"
        directory = setup.absolute_path(args.profile_dir, "Private profile directory") if args.profile_dir else Path.home() / default_profile
        ticket, fields = read_handoff(setup.absolute_path(args.input, "Setup file"))
        connection = {"connection": "existing_key_flow"}
        if ticket:
            if not args.workspace:
                setup.fail("workspace_required", "Select the footage folder and pass its full location with --workspace.")
            workspace = setup.absolute_path(args.workspace, "Footage folder")
            if not workspace.is_dir():
                setup.fail("workspace_required", "Select an existing footage folder or create it first.")
            connection = connect(ticket, directory, args.claude, workspace.resolve())
        profile = setup.import_profile(directory / setup.PROFILE_FILENAME, fields, args.approve_profile,
                                       args.replace_profile_at_revision)
        print(json.dumps({"ok": True, **connection, "profile": profile}))
        return 0
    except setup.SetupError as error:
        code, message = error.code, error.message
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        code, message = "private_setup_error", "The private setup data could not be accessed or verified. Keep the file and retry on this computer."
    print(json.dumps({"ok": False, "error": {"code": code, "message": message}}))
    return 2


if __name__ == "__main__":
    if "--pilot" in sys.argv[1:]:
        sys.argv.remove("--pilot")
        SERVER = PILOT_SERVER
        ORIGIN = PILOT_ORIGIN
    sys.exit(main())
