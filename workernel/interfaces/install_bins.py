"""Install isolated, source-backed local entrypoints without network dependencies."""

import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import venv

from workernel.errors import WorKernelError
from workernel.fence.projection import _ensure_directory
from workernel.interfaces.setup_ops import build_macos_gui_app, gui_app_bundle_path, gui_swift_source_path

_ENTRYPOINTS = {
    "workernel": "workernel.interfaces.cli",
    "workerneld": "workernel.kernel.daemon",
    "workernel-mcp": "workernel.interfaces.mcp_server",
    "workernel-box-run": "workernel.fence.box_run",
    "workernel-host-fence": "workernel.fence.host_fence",
    "workernel-setup": "workernel.interfaces.cli:setup_gui_main",
}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--coco-home", type=Path,
                        default=Path(os.environ.get("COCO_HOME", "~/.agents/.coco")))
    parser.add_argument("--venv-dir", type=Path)
    parser.add_argument("--bin-dir", type=Path, default=Path("~/.local/bin"))
    parser.add_argument("--manakit-bin", type=Path)
    parser.add_argument("--source-dir", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--skip-venv-install", action="store_true",
                        help="use offline source wiring without invoking pip")
    gui = parser.add_mutually_exclusive_group()
    gui.add_argument("--build-gui", action="store_true")
    gui.add_argument("--skip-gui", action="store_true")
    args = parser.parse_args(argv)
    home = args.coco_home.expanduser().absolute()
    environment = (args.venv_dir or home / "venv").expanduser().absolute()
    source = args.source_dir.expanduser().resolve()
    if not (source / "workernel/interfaces/cli.py").is_file():
        parser.error("--source-dir must contain WorKernel sources")
    manakit = args.manakit_bin.expanduser().resolve() if args.manakit_bin else None
    if manakit is not None and (not manakit.is_file() or not os.access(manakit, os.X_OK)):
        parser.error("--manakit-bin must be an executable file")
    os.close(_ensure_directory(home, private=True))
    python = environment / "bin/python"
    if not (environment / "pyvenv.cfg").is_file():
        venv.EnvBuilder(with_pip=False, symlinks=True).create(environment)
    if not python.is_file() or not (environment / "pyvenv.cfg").is_file():
        parser.error("the isolated venv must contain a working Python interpreter")
    site = Path(subprocess.check_output(
        [str(python), "-I", "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"], text=True).strip())
    site.mkdir(parents=True, exist_ok=True)
    # Executable .pth syntax safely handles spaces, quotes and newlines in paths.
    (site / "workernel_editable.pth").write_text(
        f"import sys; sys.path.insert(0, {str(source)!r})\n", encoding="utf-8")
    local_bin = home / "bin"
    user_bin = args.bin_dir.expanduser().absolute()
    local_bin.mkdir(parents=True, exist_ok=True)
    user_bin.mkdir(parents=True, exist_ok=True)
    for name, entrypoint in _ENTRYPOINTS.items():
        module, _, function = entrypoint.partition(":")
        function = function or "main"
        target = environment / "bin" / name
        # A shell/Python polyglot supports interpreter paths containing spaces.
        target.write_text(
            "#!/bin/sh\n"
            f"'''exec' {shlex.quote(str(python))} \"$0\" \"$@\"\n"
            "' '''\n"
            "import sys\n"
            "if sys.argv[1:] == ['--version']:\n"
            "    from workernel import __version__\n"
            "    print(__version__)\n"
            "    raise SystemExit(0)\n"
            f"from {module} import {function}\n"
            f"raise SystemExit({function}())\n", encoding="utf-8")
        target.chmod(0o755)
        for directory in {local_bin, user_bin}:
            link = directory / name
            if link == target:
                continue
            if link.is_symlink():
                link.unlink()
            elif link.exists():
                parser.error(f"refusing to replace existing file: {link}")
            link.symlink_to(target)
    if manakit is not None:
        for directory in {local_bin, user_bin}:
            link = directory / "manakit"
            if link == manakit:
                continue
            if link.is_symlink():
                link.unlink()
            elif link.exists():
                parser.error(f"refusing to replace existing file: {link}")
            link.symlink_to(manakit)
    gui_app = {"built": False, "reused": False, "bundle_path": str(gui_app_bundle_path(home))}
    gui_source = source / "workernel/macos_gui/CoCoSetupApp.swift"
    if not args.skip_gui and gui_source.is_file() and (
            args.build_gui or (sys.platform == "darwin" and os.access("/usr/bin/swiftc", os.X_OK))):
        try:
            gui_app = build_macos_gui_app(coco_home=home, source_path=gui_source)
        except (WorKernelError, OSError) as exc:
            if args.build_gui:
                parser.error(str(exc))
            gui_app["error"] = str(exc)
    print(json.dumps({"coco_home": str(home), "venv_dir": str(environment),
                      "bin_dir": str(user_bin), "executables": list(_ENTRYPOINTS) +
                      (["manakit"] if manakit else []), "gui_app": gui_app}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
