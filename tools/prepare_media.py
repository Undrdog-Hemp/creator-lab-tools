#!/usr/bin/env python3
"""Local, dependency-free media preparation. Never uploads or changes source media."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import sys
import time

VERSION = "2026-11-19.3"

ARTIFACT_ROLES = {
    "proxy.mp4": "prepared_proxy", "speech.wav": "transcription_audio",
    "speech-sample-60s.wav": "benchmark_audio", "frame-1.jpg": "review_frame",
    "frame-2.jpg": "review_frame", "frame-3.jpg": "review_frame",
}


def safe_path(path, *, missing=False, file=False):
    """Reject redirects before resolving paths; never adopt linked local media."""
    path = Path(path)
    raw = str(path)
    if (not path.is_absolute() or ".." in path.parts or raw.startswith(("\\\\", "//"))
            or any(":" in part for part in path.parts[1:])
            or any(part.endswith((" ", ".")) for part in path.parts[1:])):
        raise ValueError("Use an absolute local path without traversal, streams or device paths.")
    for item in reversed((path, *path.parents)):
        try:
            value = item.lstat()
        except FileNotFoundError:
            if missing:
                continue
            raise ValueError(f"Required local path is missing: {item}")
        if stat.S_ISLNK(value.st_mode) or getattr(value, "st_file_attributes", 0) & 0x400:
            raise ValueError(f"Linked or redirected paths are not supported: {item}")
        if item != path and not stat.S_ISDIR(value.st_mode):
            raise ValueError("A local path ancestor is not a directory.")
        if stat.S_ISREG(value.st_mode) and value.st_nlink != 1:
            raise ValueError(f"Hardlinked files are not supported: {item}")
    if file and not path.is_file():
        raise ValueError(f"Required regular file is missing: {path}")
    return path


def file_record(path):
    safe_path(path, file=True)
    before = path.stat()
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    safe_path(path, file=True)
    after = path.stat()
    signature = lambda value: (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_nlink)
    if signature(before) != signature(after):
        raise ValueError(f"File changed while verifying it: {path}")
    return {"path": str(path), "sha256": digest.hexdigest(), "bytes": after.st_size}


def read_object(path):
    safe_path(path, file=True)
    if path.stat().st_size > 1024 * 1024:
        raise ValueError("Local preparation record is too large.")
    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                raise ValueError("Duplicate keys in local preparation record.")
            value[key] = item
        return value
    def invalid_constant(value):
        raise ValueError(f"Invalid JSON number: {value}")
    try:
        value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=pairs, parse_constant=invalid_constant)
    except (json.JSONDecodeError, RecursionError) as error:
        raise ValueError("Invalid local preparation record.") from error
    if not isinstance(value, dict):
        raise ValueError("Local preparation record must be an object.")
    return value


def run_ownership(work_dir, source):
    """Only creator_setup's exact run directory can own disposable artifacts."""
    if not any(part.casefold() == ".undrdog-work" for part in work_dir.parts):
        return None
    if work_dir.parent.name != ".undrdog-work":
        raise ValueError("Use the exact initialized run folder, not a nested working directory.")
    workspace = work_dir.parent.parent
    state_path = work_dir / "run.json"
    state_record = file_record(state_path)
    state = read_object(state_path)
    expected_fields = {"version", "run_id", "workspace", "output_dir", "run_dir", "source", "created_at"}
    run_id = state.get("run_id")
    if (set(state) != expected_fields or type(state.get("version")) is not int or state["version"] != 1
            or not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,120}", run_id)):
        raise ValueError("Invalid initialized run state; start a new run through creator setup.")
    reserved = re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", run_id.split(".")[0], re.I)
    token = "run-" + hashlib.sha256(run_id.encode("ascii")).hexdigest() if reserved or run_id.startswith(".") or run_id.endswith(".") else run_id
    if (work_dir.name != token or state["workspace"] != str(workspace)
            or state["output_dir"] != str(workspace / "UndrDog Ads") or state["run_dir"] != str(work_dir)
            or not isinstance(state["created_at"], str)
            or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", state["created_at"])):
        raise ValueError("Initialized run paths or identity do not match this workspace.")
    if state["source"] is not None:
        if not isinstance(state["source"], str):
            raise ValueError("Invalid original source in run state.")
        safe_path(Path(state["source"]), file=True)
    if any(part.casefold() == ".undrdog-work" for part in source.parts):
        raise ValueError("Original footage must remain outside temporary working folders.")
    if file_record(state_path) != state_record:
        raise ValueError("Run state changed while reading it.")
    return {"run_state_path": str(state_path), "run_state_sha256": state_record["sha256"], "run_id": run_id}


def ownership_record(owner, source_record, job):
    if file_record(Path(owner["run_state_path"]))["sha256"] != owner["run_state_sha256"]:
        raise ValueError("Run state changed during preparation; start a new run.")
    if file_record(Path(source_record["path"])) != source_record:
        raise ValueError("Original source changed during preparation; start a new run.")
    artifacts = []
    for name, role in ARTIFACT_ROLES.items():
        record = file_record(job / name)
        if not record["bytes"]:
            raise ValueError("Prepared artifact is empty.")
        artifacts.append({"name": name, "role": role, "sha256": record["sha256"], "bytes": record["bytes"]})
    return {"version": 1, "producer": "prepare_media", "producer_version": VERSION,
            **owner, "job_dir": str(job), "source": source_record, "artifacts": artifacts}


def publish_new(source, destination):
    """Publish a completed file without replacing anything that appeared meanwhile."""
    safe_path(source, file=True)
    safe_path(destination.parent)
    os.link(source, destination)
    source.unlink()


def executable(name):
    selected = os.environ.get("UNDRDOG_FFMPEG_DIR")
    if selected and name in ("ffmpeg", "ffprobe"):
        directory = Path(selected)
        if not directory.is_absolute() or ".." in directory.parts or not directory.is_dir():
            raise ValueError("UNDRDOG_FFMPEG_DIR must name the absolute media-tool directory verified by setup.")
        suffix = ".exe" if os.name == "nt" else ""
        for required in ("ffmpeg", "ffprobe"):
            candidate = directory / (required + suffix)
            if not candidate.is_file() or not os.access(candidate, os.X_OK):
                raise ValueError("The selected media-tool directory must contain executable ffmpeg and ffprobe; rerun media setup.")
        return str((directory / (name + suffix)).resolve())
    found = shutil.which(name)
    if found:
        return str(Path(found).resolve())
    for root in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin"):
        candidate = Path(root) / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    raise ValueError(f"{name} is missing. Install ffmpeg/ffprobe before starting an edit.")


def run(args, timeout=1800):
    # No shell interpolation; paths containing spaces remain single arguments.
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"{Path(args[0]).name} failed: {result.stderr[-2500:]}")
    return result.stdout


def probe(path, ffprobe):
    return json.loads(run([ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)], 60))


def duration(info):
    return float(info.get("format", {}).get("duration", 0))


def source_key(source):
    stat = source.stat()
    identity = {"path": str(source), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "tool_version": VERSION}
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:20], identity


def video_filter(video, filters):
    rotation = float(next((x.get("rotation", 0) for x in video.get("side_data_list", []) if "rotation" in x), video.get("tags", {}).get("rotate", 0)))
    width, height = video["width"], video["height"]
    sar = video.get("sample_aspect_ratio", "1:1")
    if sar not in (None, "N/A", "0:1"):
        numerator, denominator = (float(value) for value in sar.split(":"))
        if numerator <= 0 or denominator <= 0:
            raise ValueError("Invalid pixel aspect ratio; inspect source metadata before preparing.")
        width *= numerator / denominator
    if abs(rotation) % 180 == 90:
        width, height = height, width
    # Keep the orientation and aspect ratio; never crop or upscale small inputs.
    box = (1080, 1920) if height > width else (1920, 1080)
    scale = min(1, box[0] / width, box[1] / height)
    w, h = max(2, int(width * scale) // 2 * 2), max(2, int(height * scale) // 2 * 2)
    hdr = video.get("color_transfer") in ("smpte2084", "arib-std-b67")
    prefix = ""
    if hdr:
        if "zscale" not in filters or "tonemap" not in filters:
            raise ValueError("HDR source needs zscale and tonemap support. Stop rather than producing washed-out SDR colors.")
        prefix = "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,"
    return f"{prefix}scale={w}:{h},setsar=1,format=yuv420p", hdr


def validate_outputs(proxy, audio, source_duration, ffprobe):
    for path in (proxy, audio):
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f"Missing prepared media: {path.name}")
        if abs(duration(probe(path, ffprobe)) - source_duration) > 0.25:
            raise ValueError(f"Duration mismatch in {path.name}; retain source and inspect sync before editing.")


def cached_report(manifest, identity, owner, source_record, info, ffprobe):
    cached = read_object(manifest)
    job = manifest.parent
    proxy, audio = job / "proxy.mp4", job / "speech.wav"
    if cached.get("identity") != identity or cached.get("status") != "prepared":
        raise ValueError("Existing preparation does not match this source. Preserve it and start a new run.")
    if owner:
        expected = ownership_record(owner, source_record, job)
        frames = cached.get("sparse_frames")
        if (cached.get("tool_version") != VERSION or cached.get("source") != source_record["path"]
                or cached.get("cleanup_ownership") != expected or cached.get("proxy") != str(proxy)
                or cached.get("audio") != str(audio) or cached.get("benchmark_audio") != str(job / "speech-sample-60s.wav")
                or not isinstance(frames, list) or len(frames) != 3
                or [frame.get("path") if isinstance(frame, dict) else None for frame in frames]
                   != [str(job / f"frame-{index}.jpg") for index in (1, 2, 3)]):
            raise ValueError("Preparation ownership changed or is missing. Preserve existing files and start a new run.")
    validate_outputs(proxy, audio, duration(info), ffprobe)
    sample = Path(cached.get("benchmark_audio", ""))
    expected_sample_duration = min(60, duration(info))
    if not sample.is_file() or abs(duration(probe(sample, ffprobe)) - expected_sample_duration) > 0.25:
        raise ValueError("Cached benchmark audio is missing or invalid. Repair the prepared working set before editing.")
    cached_frames = cached.get("sparse_frames", [])
    if len(cached_frames) != 3:
        raise ValueError("Cached sample frame list is incomplete. Repair the prepared working set before editing.")
    for frame in cached_frames:
        path = Path(frame["path"])
        if not path.is_file() or not path.stat().st_size:
            raise ValueError("A cached sample frame is missing. Repair the prepared working set before editing.")
    if owner and ownership_record(owner, source_record, job) != expected:
        raise ValueError("Preparation files changed during cache verification.")
    cached["cache_hit"] = True
    return cached


def prepare(source, work_dir, check_only=False, require_text=True):
    if not source.is_absolute() or not work_dir.is_absolute():
        raise ValueError("Use absolute input and work-directory paths.")
    safe_path(source, file=True)
    safe_path(work_dir, missing=True)
    source, work_dir = source.resolve(strict=True), work_dir.resolve()
    if not source.is_file():
        raise ValueError("Input must be one media file.")
    owner = run_ownership(work_dir, source)
    source_record = file_record(source) if owner else None
    cleanup_lock = work_dir / ".cleanup.lock"
    if owner and os.path.lexists(cleanup_lock):
        raise ValueError("Run cleanup is active or interrupted. Finish recovery review before preparing media.")
    ffmpeg, ffprobe = executable("ffmpeg"), executable("ffprobe")
    info = probe(source, ffprobe)
    videos = [s for s in info["streams"] if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")]
    audios = [s for s in info["streams"] if s["codec_type"] == "audio"]
    if not videos or not audios or duration(info) <= 0:
        raise ValueError("Talking-head preparation requires a video stream and recorded audio with a known duration.")
    filters = run([ffmpeg, "-hide_banner", "-filters"], 60)
    if "loudnorm" not in filters or (require_text and not re.search(r"\bass\s+V->V", filters)):
        raise ValueError("ffmpeg must include loudnorm and, when text is requested, ass (libass). Run the media setup sample with the selected build before editing.")
    vf, hdr = video_filter(videos[0], filters)
    report = {
        "tool_version": VERSION, "source": str(source), "duration_s": duration(info),
        "source_start_time_s": float(info.get("format", {}).get("start_time", 0)),
        "timeline": "Prepared time zero maps to source playback time zero; retain this mapping and original file for every cut.",
        "ffmpeg": ffmpeg, "ffprobe": ffprobe, "ffmpeg_directory": str(Path(ffmpeg).parent),
        "system": {"os": platform.system(), "machine": platform.machine(), "cpu_count": os.cpu_count()},
        "hdr_to_sdr": hdr, "filter": vf, "timings_s": {},
        "audio_review_required": True, "sync_review_required": True,
    }
    if check_only:
        report["status"] = "preflight_passed"
        return report
    key, identity = source_key(source)
    job = work_dir / key
    safe_path(job, missing=True)
    job.mkdir(parents=True, exist_ok=True)
    proxy, audio = job / "proxy.mp4", job / "speech.wav"
    manifest = job / "preparation.json"
    if owner and not os.path.lexists(manifest) and any(job.iterdir()):
        raise ValueError("Unowned or interrupted preparation files exist. Preserve them and start a new run.")
    lock = job / "preparing.lock"
    try:
        fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise ValueError(f"Preparation is already running or was interrupted. Inspect {lock} before retrying.")
    os.close(fd)
    try:
        if owner and os.path.lexists(cleanup_lock):
            raise ValueError("Run cleanup is active; preserve working media until it finishes.")
        if os.path.lexists(manifest):
            return cached_report(manifest, identity, owner, source_record, info, ffprobe)
        start = time.perf_counter()
        proxy_tmp, audio_tmp = job / "proxy.partial.mp4", job / "speech.partial.wav"
        overwrite = "-n" if owner else "-y"
        run([ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", overwrite, "-i", str(source),
             "-map", f"0:{videos[0]['index']}", "-map", f"0:{audios[0]['index']}", "-vf", vf,
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-fps_mode", "passthrough",
             "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(proxy_tmp),
             "-map", f"0:{audios[0]['index']}", "-vn", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(audio_tmp)])
        validate_outputs(proxy_tmp, audio_tmp, duration(info), ffprobe)
        if owner:
            safe_path(proxy_tmp, file=True)
            safe_path(audio_tmp, file=True)
            if os.path.lexists(proxy) or os.path.lexists(audio):
                raise ValueError("Output appeared during preparation. Preserve all files and start a new run.")
        if owner:
            publish_new(proxy_tmp, proxy)
            publish_new(audio_tmp, audio)
        else:
            proxy_tmp.replace(proxy)
            audio_tmp.replace(audio)
        report["timings_s"]["proxy_and_audio"] = round(time.perf_counter() - start, 3)
        # A fixed sample separates cold model download/load from the warm ASR benchmark.
        sample = job / "speech-sample-60s.wav"
        run([ffmpeg, "-nostdin", "-v", "error", overwrite, "-i", str(audio), "-t", "60", "-c:a", "copy", str(sample)], 60)
        frames = []
        frame_start = time.perf_counter()
        for index, fraction in enumerate((0.1, 0.5, 0.9)):
            at = duration(info) * fraction
            frame = job / f"frame-{index + 1}.jpg"
            run([ffmpeg, "-nostdin", "-v", "error", overwrite, "-ss", str(at), "-i", str(proxy), "-frames:v", "1", "-q:v", "3", str(frame)], 60)
            frames.append({"at_s": round(at, 3), "path": str(frame)})
        report["timings_s"]["sparse_frames"] = round(time.perf_counter() - frame_start, 3)
        report.update({"status": "prepared", "identity": identity, "proxy": str(proxy), "audio": str(audio), "benchmark_audio": str(sample), "sparse_frames": frames, "cache_hit": False})
        if owner:
            report["cleanup_ownership"] = ownership_record(owner, source_record, job)
        temp_manifest = job / "preparation.partial.json"
        with temp_manifest.open("x" if owner else "w", encoding="utf-8") as handle:
            handle.write(json.dumps(report, indent=2))
        if owner and os.path.lexists(manifest):
            raise ValueError("Preparation record appeared during work. Preserve it and start a new run.")
        if owner:
            publish_new(temp_manifest, manifest)
        else:
            temp_manifest.replace(manifest)
        return report
    finally:
        lock.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--no-text", action="store_true", help="Only when both captions and headline are off; do not require libass.")
    args = parser.parse_args()
    try:
        print(json.dumps(prepare(args.input, args.work_dir, args.check_only, not args.no_text), indent=2))
    except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(json.dumps({"status": "blocked", "error": str(error)}), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
