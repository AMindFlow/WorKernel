#!/usr/bin/env bash
set -euo pipefail
REPO_ROOT="$(cd -- "$(dirname -- "$0")/.." && pwd)"
PYTHONPATH="$REPO_ROOT" python3 -m workernel.interfaces.install_bins --source-dir "$REPO_ROOT" "$@"
