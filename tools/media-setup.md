# Local media setup sample

`media_setup.py` version **2026-12-03.1** checks a local media-tool build by
running the downloaded Creator Lab compositor on a small synthetic sample.
Success is `media_sample_passed`. Transcription and real-edit readiness remain
`unverified`; a real speech sample, selected model, and timed accuracy review
are still required. This helper never searches for or downloads speech models.

Download the helper, `render_ad.py`, and `manifest.json` from the same trusted
MCP deployment. Verify this helper against that manifest before executing it.
The check then verifies the renderer's SHA-256 and executes a private copy of
those exact verified bytes. A supplied manifest binds the download versions;
it is not an independent signature or proof of the download source.

```text
python media_setup.py locate
python media_setup.py check --work-dir ABS_NEW_DIR --renderer ABS_RENDER_AD --manifest ABS_HELPER_MANIFEST --font ABS_MONTSERRAT_EXTRA_BOLD_TTF --remember
```

All input, bin and work paths must be ordinary absolute local paths; UNC
shares and Windows device namespaces are rejected before lookup. The work
directory must be new and its parent must exist. Symlink/reparse
paths are refused for the work directory. Scratch permissions restrict access
to its owner on Unix, and owner/system/administrators on Windows. Inputs and
existing outputs are preserved. The sample, local plan, verified renderer copy,
font copy, compositor receipt, and `media-setup-report.json` stay in that new
directory for inspection. A failed sample may leave its own scratch files;
select another new directory after correcting the cause.

Available options

| Option | Behavior |
|---|---|
| `--layout talking_head` | Default; sample includes a B-roll cutaway. |
| `--layout split_screen` | Creator fixture above B-roll, then a full-frame card. |
| `--layout green_screen` | Physical-color synthetic key fixture; this does not validate a real person's matte. |
| `--font ABS_TTF` | Use the standalone `Montserrat-ExtraBold.ttf` and `OFL-Montserrat.txt` from the helper directory. Verify both against the deployment manifest, or reuse the same font in an already installed motion package. |
| `--remember` | After the rendered sample passes its independent decode, save the selected bin directory under the creator’s private home. Later sessions check the actual tools again. |
| `--preview-file ABS_MP4` | Give the creator a playable copy of the verified sample in their footage folder. The helper preserves existing files and reuses an identical copy. |
| `--require-hdr` | For footage identified as PQ or HLG, require both HDR conversion filters during discovery and repair. The synthetic clip is SDR. |
| `--no-text` | Explicitly skips text and reports `text_tested: false`. Omit `--font` when using this option. It cannot establish caption/headline readiness. |
| `--ffmpeg-dir ABS_BIN` | Requires both executable `ffmpeg` and `ffprobe` from this directory. A bad explicit selection fails without falling back. |

Start each new editing session with `locate`. It reads only the small local
tool preference, known local installation directories and absolute local PATH
entries. On macOS it checks the Apple silicon and Intel Homebrew keg-only
locations. On Windows it also checks WinGet's user and machine Links folders,
even if Claude was open when WinGet installed the tools. It checks both
executables, their versions, the requested filters and audio/video encoders.
`media_tools_found` is a discovery result. Run the compositor check to test
rendering. Both commands work offline.

Only `check --remember` writes `~/.undrdog-creator/media-tools.json` after
verification. It stores the bin directory. Failed checks preserve the previous
selection. When a binary moves or the requested layout needs other features,
the helper tries the other installed pairs. Use `--ffmpeg-dir` for an exact
selection. If the tool preference could not be saved, the report gives the
selected path for the next session.

Both media executables must report the same build. Required filters and
encoders cover the selected layout, text when requested, media preparation
and music mixing. The report includes `hdr_filters_available`. Existing
SDR-capable tools can handle SDR edits. For PQ/HLG inputs, rerun discovery
with `--require-hdr`; actual source preparation and the compositor also
check the input's color transfer before conversion. Listing a capability is only a
precheck. The helper also generates local fixtures, runs a 3-second body and
0.5-second full-card compositor sample, then independently decodes its H.264
video and AAC audio and checks dimensions, cadence and frame count. The
sample uses the renderer's normal composition followed by its standard
360x640 preview downscale. No creator footage or registered product card is
represented by these fixtures.

The report returns `selected_bin_dir`, exact executable paths and versions,
`layout_tested`, `text_tested`, `sample`, `receipt`, hashes, and checks. Use its
`environment.UNDRDOG_FFMPEG_DIR` for each later preparation/render child
process and prepend `environment.prepend_PATH` to that process's existing
PATH. Preserve the rest of PATH. The setup helper changes neither the parent
environment nor shell profiles. A package-manager install can finish before
the current shell discovers its new executable; use the explicit bin option
or a refreshed terminal and rerun the check.

## Reviewed installation commands

Preview the platform’s plan locally. Installation requires a separate approval.

```text
python media_setup.py install --platform macos
python media_setup.py install --platform windows
```

On macOS download `mac_first_install.sh` and the matching `manifest.json`
beside `media_setup.py` from the same deployment. The approved media repair
rechecks installed pairs, verifies the bootstrap's bytes and runs its
`--media-only --install --repair-media` mode when the requested capabilities
are missing. This uses the native prebuilt-package path. Include `--layout`,
`--no-text` or `--require-hdr` on both preview and approval when appropriate.
On Apple silicon with macOS 15 or later, the helper downloads a fixed standalone
FFmpeg and ffprobe pair with ASS captions and HDR conversion filters. It checks
the archive size, SHA-256 and code signature before selecting the private install.

The Windows plan is
`winget install --id Gyan.FFmpeg.Essentials --exact --source winget`.
The Gyan Essentials build includes the required libass/x264/zimg libraries.
[Publisher build information](https://www.gyan.dev/ffmpeg/builds/) and
[Microsoft's exact package selection options](https://learn.microsoft.com/en-us/windows/package-manager/winget/install).

After approval of the displayed plan, repeat the helper invocation with
`--approve`. Execution is limited to the matching operating system. If a
working installed pair supports the requested capabilities, the result is
`installed_tools_found`. The helper then skips the package installation.

On Mac, use the returned `selected_bin_dir` with `check --ffmpeg-dir` and
`--remember`. If the installer reports insufficient space, it shows how much
space the download needs. The media-only path installs just the video tools.
Windows uses the existing WinGet installation.

An installer exit of zero yields `installation_command_completed`. Run
`check` in a new work directory for render verification. Errors return
`media_setup_failed`, an error code, and a nonzero exit code.
