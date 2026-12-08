#!/usr/bin/env python3
"""Connect an already-issued Creator Lab key through a private desktop prompt."""

import argparse
import contextlib
import ctypes
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
from typing import NamedTuple


SERVER = "undrdog-creator"
HOST = "undrdog-creator-mcp.vercel.app"
URL = "https://" + HOST + "/api/mcp"
SERVICE = b"UndrDog Creator Lab"
PILOT_SERVER = "undrdog-creator-pilot"
PILOT_URL = "https://undrdog-creator-lab-pilot.vercel.app/api/mcp"
MAC_PYTHON_SHIM = Path("/usr/bin/python3")
MAC_DEVELOPER_PYTHONS = (
    Path("/Library/Developer/CommandLineTools/usr/bin/python3"),
    Path("/Applications/Xcode.app/Contents/Developer/usr/bin/python3"),
)
# Keep the published executable fingerprints so older Keychain callbacks can
# be recognized after the creator chooses a newer private Python installation.
MAC_PYTHON_RELEASES = {
    "cpython-3.13.18-20261201": ("python3.13", 17678096, "d0a1d09729f94e133f3432e3b4d64ab562e149735c7c07a95ba5b0aa4ca9fb76"),
    "cpython-3.15.2-20261201": ("python3.15", 19953536, "2f9c4b2d97d192023827385f5dc13695956e6049d357f4c7a98c8442f50c94d8"),
}


class ConnectionError(Exception):
    pass


def fingerprint(key):
    return hashlib.sha256(key.encode("ascii")).hexdigest()


def valid_key(key):
    return isinstance(key, str) and bool(re.fullmatch(r"[!-~]{1,2048}", key))


def mac_credential(account, key, keychain=None):
    security = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
    label = account.encode("ascii")
    args = (keychain, len(SERVICE), SERVICE, len(label), label)
    if key is not None:
        raw = key.encode("ascii")
        status = security.SecKeychainAddGenericPassword(*args, len(raw), raw, None)
        if status == -25299:  # An earlier installation already saved this key.
            if mac_credential(account, None, keychain) == key:
                return
    else:
        length, data = ctypes.c_uint32(), ctypes.c_void_p()
        status = security.SecKeychainFindGenericPassword(*args, ctypes.byref(length), ctypes.byref(data), None)
        if status == 0:
            try:
                return ctypes.string_at(data, length.value).decode("ascii")
            finally:
                security.SecKeychainItemFreeContent(None, data)
    if status:
        raise ConnectionError("The macOS login keychain is unavailable. Unlock it and retry the connection.")


def windows_credential(account, key):
    # The credential stays in the signed-in user's Windows Credential Manager.
    from ctypes import wintypes as win

    class Credential(ctypes.Structure):
        _fields_ = [("Flags", win.DWORD), ("Type", win.DWORD), ("TargetName", win.LPWSTR),
                    ("Comment", win.LPWSTR), ("LastWritten", win.FILETIME), ("BlobSize", win.DWORD),
                    ("Blob", ctypes.c_void_p), ("Persist", win.DWORD), ("AttributeCount", win.DWORD),
                    ("Attributes", ctypes.c_void_p), ("TargetAlias", win.LPWSTR), ("UserName", win.LPWSTR)]

    api = ctypes.windll.advapi32
    name = "UndrDog Creator Lab/" + account
    if key is None:
        pointer = ctypes.POINTER(Credential)()
        if api.CredReadW(name, 1, 0, ctypes.byref(pointer)):
            try:
                return ctypes.string_at(pointer.contents.Blob, pointer.contents.BlobSize).decode("ascii")
            finally:
                api.CredFree(pointer)
    else:
        raw = key.encode("ascii")
        buf = ctypes.create_string_buffer(raw)
        item = Credential(Type=1, TargetName=name, UserName=SERVER, Persist=2,
                          BlobSize=len(raw), Blob=ctypes.cast(buf, ctypes.c_void_p))
        if api.CredWriteW(ctypes.byref(item), 0):
            return
    raise ConnectionError("Windows Credential Manager is unavailable. Retry in your signed-in desktop session.")


def credential(account, key=None):
    if sys.platform == "darwin":
        return mac_credential(account, key)
    if os.name == "nt":
        return windows_credential(account, key)
    raise ConnectionError("Open Creator Lab setup on your Mac or Windows computer.")


def headers(account, server=SERVER, url=URL):
    if (os.environ.get("CLAUDE_CODE_MCP_SERVER_NAME") != server
            or os.environ.get("CLAUDE_CODE_MCP_SERVER_URL") != url
            or sys.stdout.isatty() or not re.fullmatch("[a-f0-9]{64}", account)):
        return 1
    try:
        key = credential("pilot-" + account if server == PILOT_SERVER else account)
        if valid_key(key) and fingerprint(key) == account:
            print(json.dumps({"Authorization": "Bearer " + key}))
            return 0
    except (ConnectionError, OSError, ValueError):
        pass
    return 1


def prompt():
    title = "UndrDog Creator Lab"
    message = "Paste your existing UndrDog creator key here. It will be saved on this computer."
    if sys.platform == "darwin":
        # Capture only this private child pipe. Do not print its output or exceptions.
        result = subprocess.run(["/usr/bin/osascript", "-e",
            'text returned of (display dialog "' + message + '" with title "' + title +
            '" default answer "" with hidden answer buttons {"Cancel", "Connect"} default button "Connect")'],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        key = result.stdout.decode("utf-8").strip() if result.returncode == 0 else None
    elif os.name == "nt":
        try:
            import tkinter as tk
            from tkinter import simpledialog
        except ImportError:
            raise ConnectionError("The private key window needs Python’s Tcl/Tk component. Enable it in the Python installer and retry.") from None
        try:
            window = tk.Tk()
            try:
                window.withdraw()
                window.attributes("-topmost", True)
                key = simpledialog.askstring(title, message, show="*", parent=window)
            finally:
                window.destroy()
        except (tk.TclError, RuntimeError) as exc:
            raise ConnectionError("The private key window could not open. Retry on the desktop with Python's Tcl/Tk installed.") from exc
    else:
        raise ConnectionError("Open Creator Lab setup on your Mac or Windows computer.")
    if key is None:
        raise ConnectionError("Key entry was cancelled. Run the connection step again when your invitation is ready.")
    key = key.strip()
    if not valid_key(key):
        raise ConnectionError("Enter the complete creator key in the private window and retry.")
    return key


def accepted(key):
    """Check MCP itself; no edit, report or footage is submitted by initialization."""
    query = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                        "clientInfo": {"name": "creator-lab-setup", "version": "1"}}}
    tls = ssl.create_default_context()
    if sys.platform == "darwin" and not tls.get_ca_certs() and Path("/etc/ssl/cert.pem").is_file():
        # A fresh python.org installation can have an empty private CA bundle.
        tls.load_verify_locations(cafile="/etc/ssl/cert.pem")
    connection = http.client.HTTPSConnection(HOST, timeout=20, context=tls)
    with contextlib.closing(connection):
        connection.request("POST", "/api/mcp", json.dumps(query), {
            "Authorization": "Bearer " + key, "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream"})
        response = connection.getresponse()
        if response.status in (401, 403):
            return False
        if response.status == 200:
            body = response.read(65536).decode("utf-8")
            messages = [body]
            if "text/event-stream" in (response.getheader("Content-Type") or ""):
                messages = [line[5:].strip() for line in body.splitlines() if line.startswith("data:")]
            for message in messages:
                reply = json.loads(message)
                result = reply.get("result") if isinstance(reply, dict) and reply.get("id") == 1 else None
                if isinstance(result, dict) and isinstance(result.get("serverInfo"), dict):
                    return True
    raise ConnectionError("The Creator Lab service did not complete the connection check. Retry when it is reachable.")


def config_object(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(value, dict):
            return value
        raise ValueError()
    except FileNotFoundError:
        return {}
    except (ValueError, RecursionError):
        raise ConnectionError("Claude's settings could not be verified. Leave them intact and check the Claude installation.") from None


class Registration(NamedTuple):
    entry: object
    scope: str
    trusted: bool
    user_registered: bool

    def report(self, state):
        return {"connection": state, "connection_scope": self.scope,
                "user_wide_registration": self.user_registered,
                "claude_session": "folder_trust_required" if self.scope == "local" and not self.trusted
                                 else "confirmation_required"}


def same_folder(saved, selected):
    path = Path(saved)
    if not path.is_absolute():
        return False
    try:
        return selected.samefile(path)
    except (FileNotFoundError, NotADirectoryError):
        # Stale Claude entries are common. Missing paths have no filesystem
        # identity, so use exact spelling rather than guess the volume's case rules.
        return selected.as_posix() == path.as_posix()


def registration(workspace, server=SERVER, installing=False):
    """Inspect settings without running a project-supplied command or sending a key."""
    if not workspace.is_absolute() or not workspace.is_dir():
        raise ConnectionError("Choose an existing footage folder using its full location.")
    workspace = workspace.resolve()
    directory = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home())
    cfg = config_object(directory / ".claude.json")
    folders = (workspace, *workspace.parents)
    # Claude keys local scope to the Git project, including its linked worktrees.
    # In a subfolder or worktree, local registration would grant wider access.
    repo = next((p for p in folders if (p / ".git").exists()), None)
    broader_roots = set()
    if repo is not None and (repo != workspace or (repo / ".git").is_file()):
        broader_roots.update((workspace, repo))
        git_file = repo / ".git"
        if git_file.is_file():
            pointer = git_file.read_text(encoding="utf-8").strip()
            if pointer.startswith("gitdir: "):
                directory = (repo / pointer[8:]).resolve()
                if directory.parent.name == "worktrees" and directory.parent.parent.name == ".git":
                    broader_roots.add(directory.parent.parent.parent)
    try:
        if any(server in config_object(folder / ".mcp.json").get("mcpServers", {}) for folder in folders):
            raise ConnectionError("This folder has a shared project connection named " + server + ". Confirm which connection to keep before continuing.")
        user = cfg.get("mcpServers", {})
        entries_by_folder = cfg.get("projects", {})
        if broader_roots:
            overrides = any(server in project.get("mcpServers", {}) for folder, project in entries_by_folder.items()
                            if any(same_folder(folder, root) for root in broader_roots))
            if server not in user or overrides:
                raise ConnectionError("Claude groups this folder with a larger Git project. Choose a standalone footage folder to keep Creator Lab scoped to it.")
        projects = [project for folder, project in entries_by_folder.items() if same_folder(folder, workspace)]
        if len(projects) > 1:
            raise ConnectionError("Claude has duplicate settings for this folder. Check its existing connections before continuing.")
        project = projects[0] if projects else {}
        local = project.get("mcpServers", {})
        scope = "local" if server in local or server not in user else "user"
        entries = local if scope == "local" else user
        entry = entries.get(server)
        if server in entries and not isinstance(entry, dict):
            raise ConnectionError("The existing Creator Lab connection could not be verified. Preserve it and check which account it belongs to.")
        if installing and scope != "user" and (workspace == workspace.parent or same_folder(Path.home(), workspace)):
            raise ConnectionError("Choose or create a dedicated footage folder inside your home folder before connecting Creator Lab.")
        return Registration(entry, scope, project.get("hasTrustDialogAccepted") is True, server in user)
    except (AttributeError, TypeError):
        raise ConnectionError("Claude's existing connection settings could not be verified. Keep them and check the Claude installation.") from None


def add_local(exe, server, config, workspace):
    subprocess.run([exe, "mcp", "add-json", server, json.dumps(config), "--scope", "local"], cwd=workspace,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=35)


def locate_claude(selected):
    if selected:
        exe = Path(selected)
    else:
        found = shutil.which("claude.exe" if os.name == "nt" else "claude")
        if found and Path(found).is_absolute():
            return found
        name = "claude.exe" if os.name == "nt" else "claude"
        if os.name == "nt":
            roots = [Path(os.environ[k]) / "Claude" / "claude-code" for k in ("APPDATA", "LOCALAPPDATA") if os.environ.get(k)]
        else:
            roots = [Path.home() / "Library/Application Support/Claude/claude-code"]
        bundled = [p for root in roots for p in root.glob("*/" + name) if p.is_file()]
        exe = max(bundled, key=lambda p: p.stat().st_mtime) if bundled else Path.home() / ".local/bin" / name
    if not exe.is_absolute() or not exe.is_file():
        raise ConnectionError("Locate the Claude Code executable bundled with Claude Desktop and retry using --claude.")
    return str(exe)


def callback_command(interpreter, path, switch, account):
    if os.name == "nt":
        parts = [str(Path(interpreter)).replace("\\", "/"), str(path).replace("\\", "/")]
        if any(c in p for p in parts for c in '"%!$\x60\x00\r\n'):
            raise ConnectionError("The connection helper requires a path without shell expansion characters.")
        return '"{}" -I "{}" {} {}'.format(*parts, switch, account)
    return shlex.join([str(interpreter), "-I", str(path), switch, account])


def server_config(path, account):
    return {"type": "http", "url": URL, "headersHelper": callback_command(sys.executable, path, "--claude-headers", account)}


def verified_private_python(path, root):
    release = path.parent.parent
    pin = MAC_PYTHON_RELEASES.get(release.name)
    if pin is None or path != root / release.name / "bin" / pin[0]:
        return False
    marker = release / ".creator-lab-release"
    try:
        if path.resolve(strict=True) != path or marker.is_symlink():
            return False
        uid = os.getuid()
        home = Path.home()
        for directory in path.parents:
            info = directory.stat()
            if info.st_uid != uid or info.st_mode & 0o022:
                return False
            if directory == home:
                break
        if root.stat().st_mode & 0o077:
            return False
        info = marker.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_mode & 0o022 or info.st_size != len(release.name) + 1:
            return False
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_mode & 0o022 or info.st_size != pin[1]:
            return False
        if marker.read_bytes() != (release.name + "\n").encode("ascii"):
            return False
        return hashlib.sha256(path.read_bytes()).hexdigest() == pin[2]
    except (OSError, RuntimeError):
        return False


def installed_python(path):
    """Only recognize independently discoverable installed Python. Never execute a saved command."""
    if not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
        return False
    if sys.platform == "darwin":
        if path == MAC_PYTHON_SHIM or (MAC_PYTHON_SHIM.is_file() and path.samefile(MAC_PYTHON_SHIM)):
            return False
        root = Path.home() / "Library/Application Support/UndrDog Creator Lab/runtime"
        if root in path.parents:
            return verified_private_python(path, root)
        for developer_python in MAC_DEVELOPER_PYTHONS:
            toolchain = developer_python.parents[2]
            if toolchain in path.parents and developer_python.is_file() and path.samefile(developer_python):
                return toolchain in developer_python.resolve().parents and toolchain in path.resolve().parents
    if path.samefile(sys.executable):
        return True
    if not re.fullmatch(r"python(?:3(?:\.[0-9]+t?)?)?(?:\.exe)?", path.name, re.I):
        return False
    candidates = [Path(folder) / path.name for folder in os.get_exec_path() if Path(folder).is_absolute()]
    if sys.platform == "darwin":
        for prefix in (Path("/opt/homebrew"), Path("/usr/local")):
            candidates.extend(prefix.glob("opt/python@3.*/bin/" + path.name))
        candidates.extend(Path("/Library/Frameworks/Python.framework/Versions").glob("3.*/bin/" + path.name))
    if os.name == "nt":
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Python\PythonCore") as python:
                    for i in range(winreg.QueryInfoKey(python)[0]):
                        version = winreg.EnumKey(python, i)
                        if re.fullmatch(r"3\.\d+(?:t|-32|-arm64)?", version):
                            try:
                                with winreg.OpenKey(python, version + r"\InstallPath") as location:
                                    candidates.append(Path(winreg.QueryValue(location, "")) / "python.exe")
                            except OSError:
                                continue
            except OSError:
                continue
    return any(candidate.is_file() and path.samefile(candidate) for candidate in candidates)


def matches_callback(entry, url, path, switch, account):
    if not isinstance(entry, dict) or set(entry) != {"type", "url", "headersHelper"} or entry["type"] != "http" or entry["url"] != url:
        return False
    command = entry["headersHelper"]
    if not isinstance(command, str):
        return False
    try:
        parts = shlex.split(command)
    except ValueError:
        return False
    if len(parts) != 5 or parts[1:] != ["-I", path.as_posix() if os.name == "nt" else str(path), switch, account]:
        return False
    if command != callback_command(parts[0], path, switch, account):
        return False
    if not installed_python(Path(parts[0])):
        raise ConnectionError("The Python saved for this connection is missing or could not be verified. Run setup with that installed Python, or review and replace this folder's saved connection. Your key and existing settings were preserved.")
    return True


def install_callback(path):
    for item in (path.parent.parent, path.parent, path):
        if item != path:
            item.mkdir(mode=0o700, exist_ok=True)
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
                or (item == path and not stat.S_ISREG(info.st_mode))):
            raise ConnectionError("The private connection folder and callback must be regular local paths.")
        if os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o022):
            raise ConnectionError("Only your account may modify the private connection directory and callback.")
    if os.name == "nt":
        # Protect the callback against replacement if the parent inherits a shared ACL.
        security = ctypes.windll.advapi32
        descriptor = ctypes.c_void_p()
        if not security.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                "D:P(A;OICI;FA;;;OW)(A;OICI;FA;;;SY)", 1, ctypes.byref(descriptor), None):
            raise ConnectionError("Windows could not secure the personal connection folder.")
        try:
            if not security.SetFileSecurityW(str(path.parent), ctypes.c_uint32(0x80000004), descriptor):
                raise ConnectionError("Windows could not secure the personal connection folder.")
        finally:
            ctypes.windll.kernel32.LocalFree(descriptor)
    src = Path(__file__).read_bytes()
    if path.is_file() and path.read_bytes() == src:
        return
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as temp:
            temp.write(src)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def saved_key(entry):
    if isinstance(entry, dict) and entry.get("type") == "http" and entry.get("url") == URL:
        headers = entry.get("headers")
        if set(entry) == {"url", "type", "headers"} and isinstance(headers, dict) and set(headers) == {"Authorization"}:
            bearer = headers["Authorization"]
            if isinstance(bearer, str) and bearer.startswith("Bearer ") and valid_key(bearer[7:]):
                return bearer[7:], None
        command = entry.get("headersHelper")
        account = command.rsplit(" ", 1)[-1] if isinstance(command, str) else ""
        if re.fullmatch("[0-9a-f]{64}", account):
            root = Path.home() / ".undrdog-creator"
            for callback in (root / "existing-key/claude-headers.py", root / "connection/claude-keychain-headers.py"):
                if matches_callback(entry, URL, callback, "--claude-headers", account):
                    key = credential(account)
                    if valid_key(key) and fingerprint(key) == account:
                        return key, callback
    raise ConnectionError("The saved connection could not be verified. Keep it intact and confirm which Creator Lab account to use.")


def connect(workspace, selected, reuse_from=None):
    saved_registration = registration(workspace, installing=True)
    workspace = workspace.resolve()
    existing = saved_registration.entry
    key = None
    if reuse_from is not None:
        source = registration(reuse_from)
        if source.entry is None:
            raise ConnectionError("The selected previous footage folder has no Creator Lab connection to reuse.")
        key, _ = saved_key(source.entry)
    if existing is not None:
        current_key, current_callback = saved_key(existing)
        if key is not None and key != current_key:
            raise ConnectionError("The two folders use different Creator Lab accounts. Both connections were preserved.")
        if not accepted(current_key):
            raise ConnectionError("The service did not accept the key saved for this folder. Confirm which account to use.")
        if current_callback:
            install_callback(current_callback)
        return saved_registration.report("already_connected")
    exe = locate_claude(selected)
    if key is None:
        key = prompt()
    if not accepted(key):
        raise ConnectionError("UndrDog did not accept that key. Retry the private connection step with your current invitation key.")
    callback = Path.home() / ".undrdog-creator" / "existing-key" / "claude-headers.py"
    account = fingerprint(key)
    cfg = server_config(callback, account)
    install_callback(callback)
    credential(account, key)
    add_local(exe, SERVER, cfg, workspace)
    saved_registration = registration(workspace)
    if saved_registration.scope != "local" or saved_registration.entry != cfg:
        raise ConnectionError("Claude could not verify the connection for this footage folder. Preserve existing connections and retry.")
    return saved_registration.report("connected")


def main():
    class PrivateParser(argparse.ArgumentParser):
        def error(self, message):
            self.exit(2, "Use --workspace with an absolute folder and optionally --claude with its executable.\n")

    parser = PrivateParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--claude")
    parser.add_argument("--reuse-from-workspace", type=Path, help="Use the verified account from a previous footage folder.")
    args = parser.parse_args()
    try:
        result = connect(args.workspace, args.claude, args.reuse_from_workspace)
    except ConnectionError as error:
        print(json.dumps({"ok": False, "message": str(error)}))
        return 1
    except (OSError, UnicodeError, ValueError, http.client.HTTPException, subprocess.TimeoutExpired):
        print(json.dumps({"ok": False, "message": "The private connection could not finish. Check desktop, network and keychain access, then retry."}))
        return 1
    print(json.dumps({"ok": True, **result}))
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--pilot-headers":
        sys.exit(headers(sys.argv[2], PILOT_SERVER, PILOT_URL))
    if len(sys.argv) == 3 and sys.argv[1] == "--claude-headers":
        sys.exit(headers(sys.argv[2]))
    sys.exit(main())
