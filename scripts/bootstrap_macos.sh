#!/usr/bin/env bash
set -euo pipefail

usage() {
    cat <<'EOF'
Usage: bootstrap_macos.sh [options]
  --coco-home PATH       Control plane (default: $COCO_HOME or ~/.agents/.coco)
  --bin-dir PATH         User entrypoints (default: ~/.local/bin)
  --src-dir PATH         Source checkouts (default: <coco-home>/src)
  --workernel-repo URL_OR_DIR
  --manakit-repo URL_OR_DIR
  --manakit-bin PATH     Use an existing executable ManaKit binary
  --skip-gui             Skip building the native setup application
  --open-gui             Open CoCo Setup after verification
  --update-shell-rc      Append the local bin PATH export to ~/.zshrc
  --json                 Emit a JSON summary
  -h, --help             Show this help
EOF
}

log() { printf '%s\n' "$*" >&2; }

coco_home=${COCO_HOME:-$HOME/.agents/.coco}
bin_dir=$HOME/.local/bin
src_dir=
workernel_repo=https://github.com/AMindFlow/WorKernel.git
manakit_repo=https://github.com/AMindFlow/ManaKit.git
manakit_bin=
skip_gui=false
open_gui=false
update_shell_rc=false
json=false

while [[ $# -gt 0 ]]; do
    case "$1" in
        --coco-home|--bin-dir|--src-dir|--workernel-repo|--manakit-repo|--manakit-bin)
            if [[ $# -lt 2 || -z "$2" || "$2" == --* ]]; then
                log "Missing value for $1"; exit 2
            fi
            case "$1" in
                --coco-home) coco_home=$2 ;;
                --bin-dir) bin_dir=$2 ;;
                --src-dir) src_dir=$2 ;;
                --workernel-repo) workernel_repo=$2 ;;
                --manakit-repo) manakit_repo=$2 ;;
                --manakit-bin) manakit_bin=$2 ;;
            esac
            shift 2 ;;
        --skip-gui) skip_gui=true; shift ;;
        --open-gui) open_gui=true; shift ;;
        --update-shell-rc) update_shell_rc=true; shift ;;
        --json) json=true; shift ;;
        -h|--help) usage; exit 0 ;;
        *) log "Unknown option: $1"; usage >&2; exit 2 ;;
    esac
done

# Reserve stdout for the final summary. Build and verification output is progress.
exec 3>&1
exec 1>&2
emitted_failure=false
fail() {
    emitted_failure=true
    log "$1"
    log "$2"
    if $json; then
        # Both fields are fixed messages defined in this script.
        printf '{"ok":false,"error":"%s","remediation":"%s"}\n' "$1" "$2" >&3
    fi
    exit 1
}
on_err() {
    local code=$?
    if ! $emitted_failure && $json; then
        printf '{"ok":false,"error":"Bootstrap step failed (exit %d).","remediation":"Inspect stderr output and rerun bootstrap_macos.sh."}\n' "$code" >&3
    fi
    exit "$code"
}
trap on_err ERR

[[ $(uname -s) == Darwin ]] || fail 'macOS is required.' 'Run this installer on macOS.'
command -v git >/dev/null || fail 'Git is required.' 'Install Xcode Command Line Tools with xcode-select --install.'

python=
for candidate in python3 /opt/homebrew/bin/python3 /usr/local/bin/python3 "$HOME/.local/bin/python3.12" "$HOME/.local/bin/python"; do
    if command -v "$candidate" >/dev/null && "$candidate" -c 'import sys; raise SystemExit(sys.version_info < (3, 12))' 2>/dev/null; then
        python=$(command -v "$candidate")
        break
    fi
done
if [[ -z "$python" ]] && command -v uv >/dev/null; then
    candidate=$(UV_NO_PYTHON_DOWNLOADS=1 uv python find '>=3.12' --offline 2>/dev/null || true)
    if [[ -x "$candidate" ]] && "$candidate" -c 'import sys; raise SystemExit(sys.version_info < (3, 12))' 2>/dev/null; then
        python=$candidate
    fi
fi
[[ -n "$python" ]] || fail 'Python 3.12 or newer is required.' 'Install with brew install python or uv python install 3.12.'
export PYTHONDONTWRITEBYTECODE=1

absolute_path() {
    "$python" -c 'import os,sys; print(os.path.abspath(os.path.expanduser(sys.argv[1])))' "$1"
}
coco_home=$(absolute_path "$coco_home")
bin_dir=$(absolute_path "$bin_dir")
src_dir=$(absolute_path "${src_dir:-$coco_home/src}")

# The installer creates control-plane files, while workspace paths remain lazy.
umask 077
"$python" - "$coco_home" <<'PY'
import os, sys
from pathlib import Path
home = Path(sys.argv[1])
fd = os.open(home.anchor, os.O_RDONLY | os.O_DIRECTORY)
try:
    for part in home.parts[1:]:
        try:
            os.mkdir(part, 0o700, dir_fd=fd)
        except FileExistsError:
            pass
        child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        os.close(fd)
        fd = child
    os.fchmod(fd, 0o700)
finally:
    os.close(fd)
PY

acquire_source() {
    local repo=$1 destination=$2
    if [[ -d "$repo" ]]; then
        (cd -- "$repo" && pwd -P)
    else
        mkdir -p -- "$(dirname -- "$destination")" || return 1
        if [[ -d "$destination/.git" || -f "$destination/.git" ]]; then
            if [[ $(git -C "$destination" remote get-url origin) != "$repo" ]]; then
                log "Existing checkout at $destination has a different origin. Select another --src-dir."
                return 1
            fi
            git -C "$destination" fetch >&2 || return 1
            git -C "$destination" pull --ff-only >&2 || return 1
        else
            git clone --depth 1 -- "$repo" "$destination" >&2 || return 1
        fi
        printf '%s\n' "$destination"
    fi
}

log 'Acquiring WorKernel sources...'
workernel_source=$(acquire_source "$workernel_repo" "$src_dir/WorKernel")
[[ -f "$workernel_source/workernel/interfaces/install_bins.py" ]] || fail 'WorKernel installation source was not found.' 'Supply a valid WorKernel repository or local directory.'

scratch=$(mktemp -d "${TMPDIR:-/tmp}/workernel-bootstrap.XXXXXXXX")
trap 'rm -rf -- "$scratch"' EXIT

fetch_manakit() {
    local archive="manakit-macos-$(uname -m).tar.gz" base=https://github.com/AMindFlow/ManaKit/releases/latest/download
    local expected actual candidate destination
    command -v curl >/dev/null && command -v shasum >/dev/null || return 1
    curl --fail --location --silent --show-error "$base/$archive" -o "$scratch/$archive" || return 1
    curl --fail --location --silent --show-error "$base/SHA256SUMS.txt" -o "$scratch/SHA256SUMS.txt" || return 1
    expected=$(awk -v file="$archive" '{name=$2; sub(/^\*/, "", name); if (name == file) print $1}' "$scratch/SHA256SUMS.txt")
    [[ "$expected" =~ ^[[:xdigit:]]{64}$ ]] || return 1
    actual=$(shasum -a 256 "$scratch/$archive") || return 1
    [[ "${actual%% *}" == "$expected" ]] || return 1
    mkdir -p "$scratch/extract" || return 1
    tar -xzf "$scratch/$archive" -C "$scratch/extract" || return 1
    candidate=$(find "$scratch/extract" -type f -name manakit) || return 1
    [[ -f "$candidate" && -x "$candidate" ]] || return 1
    destination=$coco_home/manakit-release
    mkdir -p "$destination" || return 1
    install -m 755 "$candidate" "$destination/.manakit-new-$$" || return 1
    mv -f "$destination/.manakit-new-$$" "$destination/manakit" || return 1
    manakit_bin=$destination/manakit
}

log 'Acquiring ManaKit...'
if [[ -n "$manakit_bin" ]]; then
    manakit_bin=$(absolute_path "$manakit_bin")
    [[ -f "$manakit_bin" && -x "$manakit_bin" ]] || fail 'The supplied ManaKit binary is not executable.' 'Pass an executable file via --manakit-bin.'
else
    cargo=$(command -v cargo || true)
    if [[ -z "$cargo" && -x "$HOME/.cargo/bin/cargo" ]]; then
        cargo=$HOME/.cargo/bin/cargo
    fi
    if [[ -n "$cargo" ]]; then
        manakit_source=$(acquire_source "$manakit_repo" "$src_dir/ManaKit")
        target_dir=$coco_home/build/manakit
        "$cargo" build --release --locked --manifest-path "$manakit_source/Cargo.toml" --target-dir "$target_dir"
        manakit_bin=$target_dir/release/manakit
    elif ! fetch_manakit; then
        fail 'ManaKit could not be built or downloaded with a verified checksum.' 'Install Rust with brew install rust or rustup, or supply --manakit-bin.'
    fi
fi
[[ -f "$manakit_bin" && -x "$manakit_bin" ]] || fail 'ManaKit binary was not found.' 'Check the ManaKit build or provide --manakit-bin.'

log 'Installing isolated WorKernel entrypoints...'
installer=(--coco-home "$coco_home" --venv-dir "$coco_home/venv" --bin-dir "$bin_dir"
           --manakit-bin "$manakit_bin" --source-dir "$workernel_source")
if $skip_gui; then
    installer+=(--skip-gui)
else
    installer+=(--build-gui)
fi
PYTHONPATH="$workernel_source" "$python" -m workernel.interfaces.install_bins "${installer[@]}" > "$scratch/install.json"

log 'Verifying the installed entrypoints...'
"$bin_dir/manakit" --version > "$scratch/manakit-version"
"$bin_dir/workernel" --version > "$scratch/workernel-version"
"$bin_dir/workernel" doctor --coco-home "$coco_home" --json > "$scratch/doctor.json"
"$bin_dir/workernel" cleanroom status --coco-home "$coco_home" --json > "$scratch/cleanroom.json"

path_export=$("$python" - "$bin_dir" <<'PY'
import shlex, sys
from pathlib import Path
target = Path(sys.argv[1])
if target == Path.home() / ".local/bin":
    print('export PATH="$HOME/.local/bin:$PATH"')
else:
    print(f'export PATH={shlex.quote(str(target))}:"$PATH"')
PY
)
if $update_shell_rc; then
    if ! grep -Fqx -- "$path_export" "$HOME/.zshrc" 2>/dev/null; then
        printf '\n%s\n' "$path_export" >> "$HOME/.zshrc"
    fi
fi
if $open_gui && ! $skip_gui; then
    "$bin_dir/workernel-setup" --coco-home "$coco_home"
fi

"$python" - "$scratch" "$json" "$path_export" <<'PY' >&3
import json, os, shlex, sys
from pathlib import Path
scratch = Path(sys.argv[1])
installed = json.loads((scratch / "install.json").read_text())
# Verify the command output is structured before reporting installation success.
json.loads((scratch / "doctor.json").read_text())
json.loads((scratch / "cleanroom.json").read_text())
local_bin = Path(installed["bin_dir"])
local_bin_in_path = any(Path(entry or ".").expanduser().absolute() == local_bin
                        for entry in os.environ.get("PATH", "").split(os.pathsep))
gui_path = Path(installed["gui_app"]["bundle_path"])
next_steps = []
if not local_bin_in_path:
    next_steps.append(sys.argv[3] if local_bin == Path.home() / ".local/bin"
                      else f'export PATH={shlex.quote(str(local_bin))}:"$PATH"')
if (gui_path / "Contents/MacOS/CoCoSetup").is_file():
    next_steps.append("Open CoCo Setup with workernel-setup to configure the workspace and approval key.")
else:
    next_steps.append("Run workernel setup status and configure the workspace with workernel setup apply.")
summary = {"ok": True, **installed, "local_bin_in_path": local_bin_in_path,
           "installed_binaries": {name: str(Path(installed["bin_dir"]) / name) for name in installed["executables"]},
           "gui_app_path": str(gui_path), "workernel_version": (scratch / "workernel-version").read_text().strip(),
           "manakit_version": (scratch / "manakit-version").read_text().strip(),
           "next_steps": next_steps}
if sys.argv[2] == "true":
    print(json.dumps(summary, indent=2))
else:
    print("WorKernel setup complete")
    print(f"Control plane: {summary['coco_home']}")
    print(f"Local bin in PATH: {local_bin_in_path}")
    for name, path in summary["installed_binaries"].items():
        print(f"{name:25} {path}")
    print(f"CoCo Setup: {gui_path}")
    for step in next_steps:
        print(f"Next: {step}")
PY
