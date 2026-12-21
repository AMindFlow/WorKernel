import argparse
import json
from pathlib import Path

from workernel import __version__
from workernel.errors import WorKernelError
from workernel.interfaces.service import CANONICAL_OPERATIONS, WorKernelService, error_envelope


def _reject_constant(value):
    raise ValueError("Non-finite JSON number")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="workernel")
    parser.add_argument("--version", action="version", version=__version__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    doctor = subcommands.add_parser("doctor", help="measure M0 macOS platform capabilities")
    doctor.add_argument("--coco-home", metavar="PATH")
    doctor.add_argument("--json", action="store_true", help="emit structured JSON")
    doctor.add_argument("--full-probes", action="store_true", help="include launchd and disk-image probes")
    doctor.add_argument("--check-mount", action="append", default=[], metavar="PATH", help="inspect mount metadata read-only")
    for operation in CANONICAL_OPERATIONS[1:]:
        command = subcommands.add_parser(operation)
        command.add_argument("--coco-home", metavar="PATH")
        payload = command.add_mutually_exclusive_group()
        payload.add_argument("--payload", metavar="JSON")
        payload.add_argument("--payload-file", metavar="PATH")
        command.add_argument("--json", action="store_true", help="emit structured JSON")
    args = parser.parse_args(argv)
    service = WorKernelService(getattr(args, "coco_home", None))
    if args.command != "doctor":
        try:
            raw = (Path(args.payload_file).read_text(encoding="utf-8")
                   if args.payload_file else args.payload or "{}")
            payload = json.loads(raw, parse_constant=_reject_constant)
        except (ValueError, OSError, RecursionError):
            envelope = error_envelope(args.command, WorKernelError(
                "INVALID_PAYLOAD", "Payload must be readable UTF-8 JSON"))
        else:
            envelope = service.call(args.command, payload)
        print(json.dumps(envelope, ensure_ascii=False, allow_nan=False, indent=2))
        return 0 if envelope["ok"] else 1
    envelope = service.call("doctor", {"full_probes": args.full_probes, "check_mount": args.check_mount})
    if not envelope["ok"]:
        print(json.dumps(envelope, ensure_ascii=False, allow_nan=False, indent=2))
        return 1
    report = envelope["result"]
    if args.json:
        print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    else:
        info = report["platform"]
        print(f"WorKernel {__version__} doctor | macOS {info['macos_version']} | Python {info['python_version']}")
        print(f"Boot session: {info['kern.bootsessionuuid']}")
        print(f"Continuous clock: {info['continuous_clock']['status']}")
        print(f"Lazy private vault: {info['lazy_local_private_vault']['status']}")
        for name, probe in report["probes"].items():
            if "status" in probe:
                print(f"{name}: {probe['status']}")
            else:
                for section, value in probe.items():
                    if isinstance(value, dict):
                        print(f"{name}.{section}: {value['status']}")
                    else:
                        for mount in value:
                            print(f"{mount['path']}: {mount.get('fstype', mount['status'])}")
        for host, entry in report["probes"]["host_hooks"].get("admission_matrix", {}).items():
            print(f"{host} ({entry['version']}): A={entry['track_a']}, B={entry['track_b']}, C={entry['track_c']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
