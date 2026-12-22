import argparse
import json
import subprocess
from pathlib import Path

from workernel import __version__
from workernel.errors import WorKernelError
from workernel.cleanroom._runtime import inspect_cleanroom, prune_cleanroom
from workernel.fence.enclave import sign_and_publish_human_approval
from workernel.interfaces.service import CANONICAL_OPERATIONS, WorKernelService, error_envelope


def _reject_constant(value):
    raise ValueError("Non-finite JSON number")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="workernel")
    parser.add_argument("--version", action="version", version=__version__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    doctor = subcommands.add_parser("doctor", help="measure M0 macOS platform capabilities")
    doctor.add_argument("--coco-home", metavar="PATH")
    doctor.add_argument("--workspace-home", metavar="PATH")
    doctor.add_argument("--json", action="store_true", help="emit structured JSON")
    doctor.add_argument("--full-probes", action="store_true", help="include launchd and disk-image probes")
    doctor.add_argument("--check-mount", action="append", default=[], metavar="PATH", help="inspect mount metadata read-only")
    cleanroom = subcommands.add_parser("cleanroom", help="inspect or prune disposable cleanroom runs")
    cleanroom.add_argument("action", choices=("status", "list", "prune", "clean"), nargs="?", default="status")
    for flag in ("coco-home", "workspace-home", "cleanroom-dir"):
        cleanroom.add_argument("--" + flag, metavar="PATH")
    cleanroom.add_argument("--older-than-seconds", type=float)
    cleanroom.add_argument("--dry-run", action="store_true")
    cleanroom.add_argument("--json", action="store_true")
    for operation in (*CANONICAL_OPERATIONS[1:], "approval.sign"):
        command = subcommands.add_parser(operation)
        command.add_argument("--coco-home", metavar="PATH")
        payload = command.add_mutually_exclusive_group()
        payload.add_argument("--payload", metavar="JSON")
        payload.add_argument("--payload-file", metavar="PATH")
        command.add_argument("--json", action="store_true", help="emit structured JSON")
        if operation == "approval.sign":
            for flag in ("vault-root", "project-slug", "candidate-oid", "public-evidence-sha256",
                         "action", "privacy-tier", "cloud-vault-path", "reason"):
                command.add_argument("--" + flag)
            command.add_argument("--export-pubkey", dest="export_pubkey_path")
            command.add_argument("--allow-non-tty-test-signer", action="store_true", default=None)
    args = parser.parse_args(argv)
    if args.command == "cleanroom":
        kwargs = dict(coco_home=args.coco_home, workspace_home=args.workspace_home,
                      cleanroom_dir=args.cleanroom_dir)
        try:
            if args.action in ("status", "list"):
                report = inspect_cleanroom(**kwargs)
            else:
                report = prune_cleanroom(**kwargs, older_than_seconds=args.older_than_seconds,
                                         dry_run=args.dry_run)
        except WorKernelError as exc:
            print(json.dumps(error_envelope("cleanroom", exc), ensure_ascii=False, allow_nan=False))
            return 1
        except ValueError as exc:
            print(json.dumps(error_envelope("cleanroom", WorKernelError("INVALID_PAYLOAD", str(exc))),
                             ensure_ascii=False, allow_nan=False))
            return 1
        except OSError as exc:
            print(json.dumps(error_envelope("cleanroom", WorKernelError("OPERATION_FAILED", str(exc))),
                             ensure_ascii=False, allow_nan=False))
            return 1
        print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
        return 0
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
            if args.command == "approval.sign":
                try:
                    if not isinstance(payload, dict):
                        raise WorKernelError("INVALID_PAYLOAD", "Operation payload must be a JSON object")
                    for key in ("vault_root", "project_slug", "candidate_oid", "public_evidence_sha256",
                                "action", "privacy_tier", "cloud_vault_path", "reason",
                                "export_pubkey_path", "allow_non_tty_test_signer"):
                        value = getattr(args, key)
                        if value is not None:
                            payload[key] = value
                    if args.coco_home is not None or "coco_home" not in payload:
                        payload["coco_home"] = str(service.coco_home)
                    result = sign_and_publish_human_approval(**payload)
                    envelope = {"ok": True, "operation": args.command, "result": result}
                except WorKernelError as exc:
                    envelope = error_envelope(args.command, exc)
                except (TypeError, ValueError, KeyError, AttributeError) as exc:
                    envelope = error_envelope(args.command, WorKernelError(
                        "INVALID_PAYLOAD", "Invalid signing arguments"))
                except (OSError, subprocess.SubprocessError) as exc:
                    envelope = error_envelope(args.command, WorKernelError(
                        "OPERATION_FAILED", "Approval signing could not complete",
                        {"error_type": type(exc).__name__}))
            else:
                envelope = service.call(args.command, payload)
        print(json.dumps(envelope, ensure_ascii=False, allow_nan=False, indent=2))
        return 0 if envelope["ok"] else 1
    envelope = service.call("doctor", {"full_probes": args.full_probes, "check_mount": args.check_mount, "workspace_home": args.workspace_home})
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
