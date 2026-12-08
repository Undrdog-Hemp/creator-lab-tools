#!/bin/bash
# Runs with the Bash shipped on macOS. No Python or developer tools required.
# Only --install creates the default workspace or downloads a private runtime.

fail() { printf '%s\n' "$*" >&2; exit 1; }

check_path() {
  local path=$1 ancestor=$1
  case "$path/" in //*|*/../*|*/./*|*//*|*$'\n'*|*$'\r'*) fail "Use an absolute local folder without links or relative components." ;; esac
  [[ "$path" == /* ]] || fail "Use an absolute local folder."
  while [[ -n "$ancestor" ]]; do
    [[ ! -L "$ancestor" ]] || fail "The selected folder includes a symbolic link."
    ancestor=${ancestor%/*}
  done
}

prepare_workspace() {
  check_path "$workspace"
  if [[ ! -d "$workspace" ]]; then
    [[ $use_default == yes && ! -e "$workspace" ]] || fail "The selected footage folder does not exist."
    if [[ $install == yes ]]; then
      (umask 077; mkdir -p "$workspace") || fail "Could not create the footage folder."
    fi
  fi
  if [[ -d "$workspace" ]]; then
    [[ -w "$workspace" && -x "$workspace" ]] || fail "Allow Creator Lab to use this folder or choose a writable folder."
  fi
  printf 'workspace=%s\n' "$workspace"
}


# Fixed, upstream release archives. See docs/mac-runtime-sources.md.
python_release=cpython-3.15.2-20261201
python_url=https://github.com/astral-sh/python-build-standalone/releases/download/20261201/cpython-3.15.2%2B20261201-aarch64-apple-darwin-install_only_stripped.tar.gz
python_archive_sha=ac90c9e182067ede2a0d1d7009002a10863d3c3ae2ed1a6bf89335c5b055455c
python_bytes=27887307
media_release=ffmpeg-9.1-1795207104
media_origin=https://ffmpeg.martin-riedl.de/download/macos/arm64/1795207104_9.1
ffmpeg_archive_sha=1f66e9a690a7f1c9e60b012379f8869c11818d1797f45b21dbb2f2564ba61ae1
ffprobe_archive_sha=6ef2df5f575042923a28537ab37adf936f28bf3e7b85de23a1447ed447ec1dbd
ffmpeg_binary_sha=bc18dd239c4e699e080f0d92d3707004a160da54e12f8d4946e4145080143d40
ffprobe_binary_sha=9f0f5582b5d59c26279309b71fa8d7e2cec23910a2dfb0212e6724f2e18a521d
ffmpeg_bytes=28623086
ffprobe_bytes=28541295

python_version=${python_release#cpython-}; python_version=${python_version%-*}
media_version=${media_release#ffmpeg-}; media_version=${media_version%-*}
python_executable=python${python_version%.*}

runtime_root() { printf '%s\n' "$HOME/Library/Application Support/UndrDog Creator Lab/runtime"; }
apple_silicon() { [[ $(/usr/sbin/sysctl -n hw.optional.arm64 2>/dev/null) == 1 ]]; }
supported_standalone_host() {
  local version
  version=$(/usr/bin/sw_vers -productVersion) || return 1
  [[ ${version%%.*} =~ ^[0-9]+$ && ${version%%.*} -ge 15 ]] && apple_silicon
}

managed_probe_allowed() {
  local directory=$1 root ancestor tool
  shift
  root=$(runtime_root)
  [[ "$directory" == "$root/"* ]] || return 0
  ancestor=$directory
  while :; do
    [[ -d "$ancestor" && -O "$ancestor" && ! -L "$ancestor" ]] || return 1
    [[ "$ancestor" != "$root" ]] || break
    ancestor=${ancestor%/*}
  done
  for tool in "$@"; do
    [[ -f "$directory/$tool" && -O "$directory/$tool" && ! -L "$directory/$tool" && -x "$directory/$tool" ]] || return 1
  done
}

python_works() {
  [[ -x "$1" ]] && managed_probe_allowed "${1%/*}" "${1##*/}" &&
    "$1" -I -c 'import json, ssl, subprocess, sys; sys.exit(sys.version_info < (3, 9))' >/dev/null 2>&1
}
developer_python() {
  # Never launch Apple's selector or its python3 shim on a clean machine.
  local candidate
  for candidate in /Library/Developer/CommandLineTools/usr/bin/python3 /Applications/Xcode.app/Contents/Developer/usr/bin/python3; do
    if [[ -x "$candidate" ]]; then printf '%s\n' "$candidate"; return 0; fi
  done
  return 1
}

find_python() {
  local candidate directory fallback shim=${1:-/usr/bin/python3}
  local -a path_dirs path_pythons
  if [[ ${standalone:-no} == yes ]]; then find_managed python; return; fi
  fallback=$(find_managed python)
  if [[ -n "$fallback" ]] && prefer_managed "$fallback" "$python_release" "$python_version"; then
    printf '%s\n' "$fallback"; return 0
  fi
  IFS=: read -r -a path_dirs <<< "$PATH"
  for directory in "${path_dirs[@]}"; do
    [[ "$directory" == /* ]] && path_pythons+=("$directory/python3" "$directory"/python3.[0-9]*)
  done
  for candidate in "$(type -P python3)" "$brew_prefix/bin/python3" \
    "$(type -P python3.13)" "$brew_prefix/opt/python@3.13/bin/python3.13" \
    /Library/Frameworks/Python.framework/Versions/Current/bin/python3 \
    /opt/homebrew/bin/python3 /usr/local/bin/python3 \
    "$brew_prefix"/opt/python@3.*/bin/python3.[0-9]* \
    /Library/Frameworks/Python.framework/Versions/3.*/bin/python3 \
    "$(type -P python3.11)" "${path_pythons[@]}"; do
    [[ "$candidate" == /* && -f "$candidate" && -x "$candidate" ]] || continue
    # Versioned keg directories also contain python3.13-config and friends.
    [[ ${candidate##*/} =~ ^python3(\.[0-9]+)?$ ]] || continue
    # The Apple shim can open a developer-tools dialog just for a version probe.
    if [[ "$candidate" -ef "$shim" ]]; then
      candidate=$(developer_python) || continue
      [[ -x "$candidate" && ! "$candidate" -ef "$shim" ]] || continue
    fi
    [[ -z "$fallback" || ! "$candidate" -ef "$fallback" ]] || continue
    python_works "$candidate" || continue
    if prefer_existing python "$candidate" "$python_version" "$fallback"; then
      printf '%s\n' "$candidate"; return 0
    fi
    [[ -n "$fallback" ]] || fallback=$candidate
  done
  [[ -n "$fallback" ]] && printf '%s\n' "$fallback"
}

remembered_media() {
  local dir="$HOME/.undrdog-creator" file="$HOME/.undrdog-creator/media-tools.json" mode bytes path
  [[ -d "$dir" && -f "$file" && ! -L "$dir" && ! -L "$file" && -O "$dir" && -O "$file" ]] || return 1
  for path in "$dir" "$file"; do
    mode=$(/usr/bin/stat -f %Lp "$path") || return 1
    [[ "$mode" =~ ^[0-7]+$ ]] && (( (8#$mode & 022) == 0 )) || return 1
  done
  bytes=$(/usr/bin/stat -f %z "$file") || return 1
  (( bytes <= 16384 )) && [[ $(/usr/bin/plutil -extract version raw -o - "$file" 2>/dev/null) == 1 ]] || return 1
  /usr/bin/plutil -extract bin_dir raw -o - "$file" 2>/dev/null
}


media_works() {
  local directory=$1 filters encoders ffmpeg_version ffprobe_version tool capability
  local -a filters_needed=(ass)
  [[ ${require_hdr:-no} == yes ]] && filters_needed+=(zscale tonemap)
  [[ "$directory" == /* && "$directory" != //* && "$directory" != *[[:cntrl:]]* ]] || return 1
  [[ -x "$directory/ffmpeg" && -x "$directory/ffprobe" ]] || return 1
  managed_probe_allowed "$directory" ffmpeg ffprobe || return 1
  ffmpeg_version=$("$directory/ffmpeg" -version 2>/dev/null) || return 1
  ffprobe_version=$("$directory/ffprobe" -version 2>/dev/null) || return 1
  read -r tool _ ffmpeg_version _ <<< "$ffmpeg_version"
  [[ "$tool" == ffmpeg && -n "$ffmpeg_version" ]] || return 1
  read -r tool _ ffprobe_version _ <<< "$ffprobe_version"
  [[ "$tool" == ffprobe && "$ffmpeg_version" == "$ffprobe_version" ]] || return 1
  filters=$("$directory/ffmpeg" -hide_banner -filters 2>/dev/null) || return 1
  encoders=$("$directory/ffmpeg" -hide_banner -encoders 2>/dev/null) || return 1
  for capability in "${filters_needed[@]}"; do
    [[ "$filters" =~ [[:space:]]$capability[[:space:]] ]] || return 1
  done
  for capability in libx264 aac pcm_s16le mjpeg; do
    [[ "$encoders" =~ [[:space:]]$capability[[:space:]] ]] || return 1
  done
  return 0
}

find_media() {
  local directory fallback="" private_bin="$(runtime_root)/$media_release/bin"
  local -a candidates path_dirs
  if [[ -n "$UNDRDOG_FFMPEG_DIR" && ${standalone:-no} != yes ]]; then
    candidates=("$UNDRDOG_FFMPEG_DIR")
  else
    if [[ ${standalone:-no} == yes ]]; then find_managed media; return; fi
    fallback=$(find_managed media)
    if [[ -n "$fallback" ]] && prefer_managed "$fallback" "$media_release" "$media_version"; then
      printf '%s\n' "$fallback"; return 0
    fi
    IFS=: read -r -a path_dirs <<< "$PATH"
    candidates=("$(remembered_media)" "${path_dirs[@]}" "$brew_prefix/opt/ffmpeg-full/bin"
      /opt/homebrew/bin /usr/local/bin /opt/homebrew/opt/ffmpeg-full/bin /usr/local/opt/ffmpeg-full/bin
      "$brew_prefix/opt/ffmpeg/bin" "$brew_prefix"/opt/ffmpeg@*/bin)
  fi
  for directory in "${candidates[@]}"; do
    if [[ "$directory" == "$private_bin" ]] && ! trusted_component "$media_release"; then continue; fi
    [[ -z "$fallback" || ! "$directory" -ef "$fallback" ]] || continue
    media_works "$directory" || continue
    if [[ -n "$UNDRDOG_FFMPEG_DIR" ]] || prefer_existing media "$directory" "$media_version" "$fallback"; then
      printf '%s\n' "$directory"; return 0
    fi
    [[ -n "$fallback" ]] || fallback=$directory
  done
  [[ -n "$fallback" ]] && printf '%s\n' "$fallback"
}

# Keep the first working choice unless another local tool can avoid a download.
# Leave a working custom build in place when its release order is unknown.
prefer_managed() {
  local target=${1%/bin*} pin=$2 recommended=$3 release version
  [[ ${can_update:-no} == yes ]] || return 0
  release=${target##*/}
  [[ "$release" == "$pin" ]] && return 0
  version=${release#*-}; version=${version%-*}
  ! release_older "$version" "${release##*-}" "$recommended" "${pin##*-}"
}

prefer_existing() {
  local component=$1 path=$2 recommended=$3 fallback=$4 version
  [[ ${can_update:-no} == yes ]] || return 0
  version=$(installed_version "$component" "$path")
  if ! stable_version "$version"; then [[ -z "$fallback" ]]; return; fi
  ! version_older "$version" "$recommended"
}

# Compare numeric stable releases only. Custom builds and development snapshots
# can still pass the feature probes; their ordering is unknown.
stable_version() { [[ "$1" =~ ^[0-9]{1,4}(\.[0-9]{1,4}){0,2}$ ]]; }

version_older() {
  stable_version "$1" && stable_version "$2" || return 1
  local -a lhs rhs
  local i a b
  IFS=. read -ra lhs <<< "$1"
  IFS=. read -ra rhs <<< "$2"
  for i in 0 1 2; do
    a=${lhs[i]:-0}; b=${rhs[i]:-0}
    (( 10#$a == 10#$b )) && continue
    (( 10#$a < 10#$b )); return
  done
  return 1
}

release_older() {
  local current=$1 build=$2 recommended=$3 new_build=$4
  version_older "$current" "$recommended" && return 0
  # A distributor can rebuild the same stable version. Build IDs are comparable
  # for its own private installations only; third-party builds have no such ID.
  [[ "$build" =~ ^[0-9]{8,10}$ && "$new_build" =~ ^[0-9]{8,10}$ ]] &&
    stable_version "$current" && stable_version "$recommended" &&
    ! version_older "$recommended" "$current" && (( 10#$build < 10#$new_build ))
}

find_managed() {
  local component=$1 root pin prefix target name version build bin selected="" selected_version="" selected_build=""
  local -a options
  root=$(runtime_root)
  if [[ "$component" == python ]]; then pin=$python_release; prefix=cpython; else pin=$media_release; prefix=ffmpeg; fi
  options=("$root/$pin")
  # Later guides must be able to reuse a previously approved private download.
  # Explicit --standalone continues to exercise just the exact pinned packages.
  if [[ ${standalone:-no} != yes ]]; then options+=("$root"/"$prefix"-[0-9]*-[0-9]*); fi
  for target in "${options[@]}"; do
    name=${target##*/}; version=${name#"$prefix"-}; version=${version%-*}
    build=${name##*-}
    [[ -d "$target" && "$build" =~ ^[0-9]{8,10}$ ]] && stable_version "$version" || continue
    [[ -z "$selected" ]] || release_older "$selected_version" "$selected_build" "$version" "$build" || continue
    trusted_component "$name" || continue
    bin="$target/bin"
    if [[ "$component" == python ]]; then
      bin="$bin/python${version%.*}"; python_works "$bin" || continue
    else
      media_works "$bin" || continue
    fi
    selected=$bin; selected_version=$version; selected_build=$build
  done
  [[ -n "$selected" ]] && printf '%s\n' "$selected"
}

installed_version() {
  local component=$1 path=$2 value="" output tool tag
  if [[ -z "$path" ]]; then printf 'missing\n'; return; fi
  if [[ "$component" == python ]]; then
    value=$("$path" -I -c 'import sys; v = sys.version_info; print("%d.%d.%d" % v[:3] if v.releaselevel == "final" else "unknown")' 2>/dev/null)
  else
    output=$("$path/ffmpeg" -version 2>/dev/null)
    read -r tool tag value _ <<< "$output"
    [[ "$tool" == ffmpeg && "$tag" == version ]] || value=""
    value=${value#n}
  fi
  if stable_version "$value"; then printf '%s\n' "$value"; else printf 'unknown\n'; fi
}

report_component() {
  local component=$1 path=$2 pin=$3 current recommended target name build="" recommended_build=""
  local download_bytes required_kib
  current=$(installed_version "$component" "$path")
  if [[ "$component" == python ]]; then
    target=${path%/bin/*}
  else
    target=${path%/bin}
  fi
  name=${target##*/}
  if [[ "$target" == "$(runtime_root)/$name" && "$name" == "${pin%%-*}-$current-"* && "${name##*-}" =~ ^[0-9]{8,10}$ ]] &&
     trusted_component "$name"; then build=${name##*-}; fi
  recommended=""
  if [[ "$can_update" == yes ]]; then
    if [[ "$component" == python ]]; then recommended=$python_version; else recommended=$media_version; fi
    recommended_build=${pin##*-}
    if release_older "$current" "$build" "$recommended" "$recommended_build"; then
      # Reserve room for missing essentials before offering an optional download.
      plan_download_sizes "$essential_packages,$component"
      if [[ "$available" =~ ^[0-9]+$ ]] && (( available >= required_kib )); then
        updates=${updates:+$updates,}$component
        if [[ "$component" == media && -n "${UNDRDOG_FFMPEG_DIR:-}" && "$standalone" == no ]]; then
          printf '%s\n' 'The selected FFmpeg pair still works. After an approved --update-media install, use the returned ffmpeg_dir for this edit to switch from your explicit selection.'
        fi
      else
        deferred_disk=${deferred_disk:+$deferred_disk,}$component
        recommended=""; recommended_build=""
      fi
    fi
  fi
  printf '%s_installed_version=%s\n%s_recommended_version=%s\n' "$component" "$current" "$component" "$recommended"
  printf '%s_installed_build=%s\n%s_recommended_build=%s\n' "$component" "$build" "$component" "$recommended_build"
}

report_recommendations() {
  local available="" essential_packages="" deferred_disk=""
  updates=""
  if [[ "$can_update" == yes ]]; then available=$(free_kib "$(runtime_root)"); fi
  if [[ "$media_only" == no && -z "$python" ]]; then essential_packages=python; fi
  if [[ -z "$media" ]]; then essential_packages=${essential_packages:+$essential_packages,}media; fi
  [[ "$media_only" == yes ]] || report_component python "$python" "$python_release"
  report_component media "$media" "$media_release"
  printf 'update_available=%s\nupdate_deferred_disk=%s\n' "$updates" "$deferred_disk"
  if [[ -n "$deferred_disk" ]]; then
    if [[ "$available" =~ ^[0-9]+$ ]]; then
      printf '%s\n' 'The optional update needs more free space. You can continue with your current working tools.'
    else
      printf '%s\n' 'Free space for the optional update could not be checked. You can continue with your current working tools.'
    fi
  fi
}

plan_download_sizes() {
  local packages=$1 expanded_bytes=0
  download_bytes=0
  if [[ "$packages" == *python* ]]; then
    download_bytes=$python_bytes; expanded_bytes=73400320
  fi
  if [[ "$packages" == *media* ]]; then
    (( download_bytes += ffmpeg_bytes + ffprobe_bytes ))
    (( expanded_bytes += 133505216 ))
  fi
  # Include archive and extracted files, with 16 MiB headroom for filesystem overhead.
  required_kib=$(( (download_bytes + expanded_bytes + 16777216 + 1023) / 1024 ))
}

free_kib() {
  local directory=$1
  [[ "$directory" == /* ]] || return 1
  while [[ ! -d "$directory" && "$directory" != / ]]; do
    directory=${directory%/*}; directory=${directory:-/}
  done
  /bin/df -Pk "$directory" | /usr/bin/awk 'END { print $4 }'
}

has_digest() {
  local sum
  sum=$(/usr/bin/shasum -a 256 "$1") && [[ ${sum%% *} == "$2" ]]
}

trusted_component() {
  local root target marker
  root=$(runtime_root); target=${2:-"$root/$1"}; marker="$target/.creator-lab-release"
  [[ -d "$target" && -O "$target" && ! -L "$target" && -f "$marker" && -O "$marker" && ! -L "$marker" ]] &&
    [[ $(/bin/cat "$marker") == "$1" ]] && check_path "$target"
}

download() {
  local url=$1 file=$2 bytes=$3 digest=$4
  /usr/bin/curl -q --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
    --retry 2 --connect-timeout 30 --max-time 600 --max-filesize "$bytes" --output "$file" "$url" ||
    fail "Could not download the standalone tools. Check the internet connection and try setup again."
  [[ $(/usr/bin/stat -f %z "$file") == "$bytes" ]] && has_digest "$file" "$digest" ||
    fail "The downloaded tools failed verification. Retry setup."
}

stage_python() {
  local stage=$1
  download "$python_url" "$stage/python.tar.gz" "$python_bytes" "$python_archive_sha"
  # This exact trusted archive contains one python/ tree and relative internal links.
  /usr/bin/tar -xzf "$stage/python.tar.gz" -C "$stage" || fail "Could not unpack the private Python runtime."
  /bin/mv "$stage/python" "$stage/ready" || fail "Could not stage Python."
  python_works "$stage/ready/bin/$python_executable" || fail "The standalone Python could not run on this Mac."
}

stage_media() {
  local stage=$1 tool bytes archive_sha binary_sha
  /bin/mkdir -p "$stage/ready/bin" || fail "Could not stage video tools."
  for tool in ffmpeg ffprobe; do
    if [[ "$tool" == ffmpeg ]]; then
      bytes=$ffmpeg_bytes; archive_sha=$ffmpeg_archive_sha; binary_sha=$ffmpeg_binary_sha
    else
      bytes=$ffprobe_bytes; archive_sha=$ffprobe_archive_sha; binary_sha=$ffprobe_binary_sha
    fi
    download "$media_origin/$tool.zip" "$stage/$tool.zip" "$bytes" "$archive_sha"
    /usr/bin/unzip -p "$stage/$tool.zip" "$tool" > "$stage/ready/bin/$tool" &&
      has_digest "$stage/ready/bin/$tool" "$binary_sha" &&
      /bin/chmod 700 "$stage/ready/bin/$tool" &&
      /usr/bin/codesign --verify --strict -R='anchor apple generic and certificate leaf[subject.OU] = "KU3N25YGLU"' "$stage/ready/bin/$tool" ||
      fail "macOS could not verify the standalone $tool executable."
    /bin/rm -f "$stage/$tool.zip"
  done
  media_works "$stage/ready/bin" || fail "The standalone FFmpeg and ffprobe pair failed its capability check."
}

cleanup_staging() {
  local stage=$1 target=$2 backup=$3
  if [[ ! -e "$target" && ! -L "$target" && -d "$backup" ]]; then
    /bin/mv "$backup" "$target" || printf '%s\n' 'Run setup again to restore the previous tools.' >&2
  fi
  /bin/rm -rf "$stage"
}

install_private_component() (
  local component=$1 root release target stage lock backup cleanup_command
  root=$(runtime_root)
  if [[ "$component" == python ]]; then release=$python_release; else release=$media_release; fi
  target="$root/$release"; lock="$root/.$release.lock"; backup="$root/.$release.previous"
  umask 077
  check_path "$root"
  /bin/mkdir -p "$root" || fail "Could not create Creator Lab's private tools folder."
  [[ -d "$root" && -O "$root" && ! -L "$root" ]] && /bin/chmod 700 "$root" || fail "The private tools folder is unavailable."
  [[ ! -e "$lock" || ( -f "$lock" && -O "$lock" ) ]] && [[ ! -L "$lock" ]] || fail "The runtime lock path is occupied."
  exec 9>>"$lock" || fail "Could not lock the private runtime."
  # BSD flock is held by the shared open descriptor until this subshell exits,
  # including on interruption. macOS provides Perl and its core Fcntl module.
  /usr/bin/perl -MFcntl=:flock -e 'alarm 900; flock(STDIN, LOCK_EX) or die "runtime lock: $!";' <&9 ||
    fail "Another installation is still running. Retry setup after it finishes."
  # Recover a replacement interrupted by power loss while the lock was held.
  if [[ -e "$backup" || -L "$backup" ]]; then
    trusted_component "$release" "$backup" || fail "The runtime recovery folder is occupied."
    if [[ ! -e "$target" && ! -L "$target" ]]; then
      /bin/mv "$backup" "$target" || fail "Could not restore the previous runtime."
    elif trusted_component "$release"; then
      /bin/rm -rf "$backup" || fail "Could not clean up the completed runtime replacement."
    else
      fail "The runtime destination is occupied; the previous copy has been preserved."
    fi
  fi
  if trusted_component "$release"; then
    if [[ "$component" == python ]]; then python_works "$target/bin/$python_executable" && return 0
    elif [[ ${repair_media:-no} != yes ]]; then media_works "$target/bin" && return 0; fi
  elif [[ -e "$target" || -L "$target" ]]; then
    fail "An unexpected file or folder occupies $target. Rename it in Finder, then run setup again."
  fi
  stage=$(/usr/bin/mktemp -d "$root/.install.XXXXXXXX") || fail "Could not create download space."
  # stage is an installer-created, private directory under the checked root.
  # Bash 3.2 unwinds local variables before an EXIT trap on this subshell.
  printf -v cleanup_command 'cleanup_staging %q %q %q' "$stage" "$target" "$backup"
  trap "$cleanup_command" EXIT
  trap 'exit 130' HUP INT TERM
  if [[ "$component" == python ]]; then stage_python "$stage"; else stage_media "$stage"; fi
  printf '%s\n' "$release" > "$stage/ready/.creator-lab-release" || fail "Could not record the verified version."
  if [[ -e "$target" ]]; then
    /bin/mv "$target" "$backup" || fail "Could not replace the incomplete runtime."
  fi
  /bin/mv "$stage/ready" "$target" || fail "Could not activate the verified runtime."
  if [[ -d "$backup" ]]; then /bin/rm -rf "$backup" || fail "Could not clean up the completed runtime replacement."; fi
)

main() {
  [[ $(uname -s) == Darwin ]] || fail "This helper runs on macOS only."
  local workspace="$HOME/Movies/UndrDog Creator Lab/Footage" use_default=yes install=no media_only=no require_hdr=no repair_media=no standalone=no
  local update_python=no update_media=no can_update=no updates=""
  while (( $# )); do
    case $1 in
      --install) install=yes ;;
      --standalone) standalone=yes ;;
      --update-python) update_python=yes ;;
      --update-media) update_media=yes ;;
      --media-only) media_only=yes ;;
      --require-hdr) require_hdr=yes ;;
      --repair-media) repair_media=yes ;;
      --workspace) [[ $# -ge 2 && -n "$2" ]] || fail "The workspace option needs an absolute folder."
                   workspace=${2%/}; use_default=no; shift ;;
      *) fail "Usage: mac_first_install.sh [--media-only | --workspace /absolute/existing/folder] [--install] [--update-python] [--update-media] [--standalone] [--require-hdr] [--repair-media]" ;;
    esac
    shift
  done
  [[ $repair_media == no || $media_only == yes ]] || fail "--repair-media requires --media-only."
  [[ $media_only == no || $use_default == yes ]] || fail "--media-only does not use a footage folder."
  [[ $media_only == no || $update_python == no ]] || fail "--media-only does not update Python."
  [[ $media_only == yes ]] || prepare_workspace
  local brew_prefix=/usr/local existing_brew python="" media="" missing="" download_bytes required_kib available
  apple_silicon && brew_prefix=/opt/homebrew
  if [[ $standalone != yes ]]; then
    existing_brew=$(type -P brew)
    [[ "$existing_brew" != /*/bin/brew ]] || brew_prefix=${existing_brew%/bin/brew}
  fi
  if supported_standalone_host; then can_update=yes; fi
  [[ $media_only == yes ]] || python=$(find_python)
  [[ $repair_media == yes ]] || media=$(find_media)
  report_recommendations
  if [[ $media_only == no && ( -z "$python" || ( $update_python == yes && $updates == *python* ) ) ]]; then
    missing=python
  fi
  if [[ -z "$media" || ( $update_media == yes && $updates == *media* ) ]]; then
    if [[ -z "$media" && -n "$UNDRDOG_FFMPEG_DIR" && $standalone == no && $repair_media == no ]]; then
      fail "The selected UNDRDOG_FFMPEG_DIR did not pass. Choose a verified ffmpeg and ffprobe directory, then retry."
    fi
    missing=${missing:+$missing,}media
  fi
  if [[ -n "$missing" ]]; then
    printf 'python=%s\nffmpeg_dir=%s\n' "$python" "$media"
    if [[ $can_update == no ]]; then
      printf '%s\n' 'status=prebuilt_unavailable' 'The standalone package supports Apple silicon with macOS 15 or later. You can also use compatible tools already on your Mac.'
      return 2
    fi
    plan_download_sizes "$missing"
    available=$(free_kib "$(runtime_root)")
    printf 'required_packages=%s\ndownload_bytes=%s\nrequired_free_kib=%s\navailable_kib=%s\n' "$missing" "$download_bytes" "$required_kib" "$available"
    [[ "$available" =~ ^[0-9]+$ ]] || fail "Could not check free space in the private tools folder."
    if (( available < required_kib )); then
      printf '%s\n' 'status=needs_disk_space' 'Make room for the listed download and tools, then retry setup.'; return 2
    fi
    [[ $install == yes ]] || { printf '%s\n' 'status=needs_install'; return 2; }
    if [[ $missing == *python* ]]; then
      install_private_component python || return $?
      python=$(find_python) || fail "The installed Python could not be reopened."
    fi
    if [[ $missing == *media* ]]; then
      install_private_component media || return $?
      media="$(runtime_root)/$media_release/bin"
      media_works "$media" || fail "The installed video tools could not be reopened."
    fi
    report_recommendations
  fi
  if [[ $media_only == no && ! -d "$workspace" ]]; then printf 'status=needs_workspace\n'; return 2; fi
  printf 'status=tools_available\npython=%s\nffmpeg_dir=%s\n' "$python" "$media"
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then main "$@"; fi
