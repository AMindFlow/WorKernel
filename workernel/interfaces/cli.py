import argparse
import json
import subprocess
from pathlib import Path

from workernel import __version__
from workernel.errors import WorKernelError
from workernel.cleanroom._runtime import inspect_cleanroom, prune_cleanroom
from workernel.fence.enclave import sign_and_publish_human_approval
from workernel.interfaces import setup_ops
from workernel.interfaces.service import CANONICAL_OPERATIONS, WorKernelService, error_envelope


def _reject_constant(value):
    raise ValueError("Non-finite JSON number")


def _setup_result(operation, action):
    try:
        result = action()
    except WorKernelError as exc:
        result = error_envelope(operation, exc)
    except (ValueError, TypeError, RecursionError):
        result = error_envelope(operation, WorKernelError("INVALID_PAYLOAD", "Invalid setup arguments"))
    except (OSError, subprocess.SubprocessError) as exc:
        result = error_envelope(operation, WorKernelError("OPERATION_FAILED", str(exc)))
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    return 1 if result.get("ok") is False else 0


def _run_setup(args):
    home = args.coco_home
    if args.action == "status":
        return setup_ops.setup_status(coco_home=home, workspace_home=args.workspace_home,
                                      with_doctor=args.with_doctor)
    if args.action in ("validate", "apply"):
        raw = Path(args.payload_file).read_text(encoding="utf-8") if args.payload_file else args.payload or "{}"
        payload = json.loads(raw, parse_constant=_reject_constant)
        if args.workspace_home is not None and isinstance(payload, dict):
            payload["workspace_home"] = args.workspace_home
        operation = setup_ops.setup_validate if args.action == "validate" else setup_ops.setup_apply
        return operation(payload, coco_home=home)
    if args.action == "provision-approver-key":
        return setup_ops.provision_approver_key(coco_home=home, rotate=args.rotate,
                                               allow_non_tty_test_signer=args.allow_non_tty_test_signer)
    if args.action == "register-mcp":
        return setup_ops.register_host_mcp(host=args.host, coco_home=home, mcp_bin=args.mcp_bin,
                                           dry_run=args.dry_run)
    if args.action == "build-gui":
        return setup_ops.build_macos_gui_app(coco_home=home, force=args.force)
    return setup_ops.launch_macos_gui_app(coco_home=home, workspace_home=args.workspace_home,
                                          rebuild=args.force, check_only=args.check_only)


def setup_gui_main(argv=None):
    parser = argparse.ArgumentParser(prog="workernel-setup", description="Launch CoCo Setup")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--coco-home", metavar="PATH")
    parser.add_argument("--workspace-home", metavar="PATH")
    parser.add_argument("--rebuild", action="store_true")
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    return _setup_result("setup.gui", lambda: setup_ops.launch_macos_gui_app(
        coco_home=args.coco_home, workspace_home=args.workspace_home,
        rebuild=args.rebuild, check_only=args.check_only))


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
    setup = subcommands.add_parser("setup", help="inspect and configure the local WorKernel installation")
    setup.add_argument("action", choices=("status", "validate", "apply", "provision-approver-key",
                                          "build-gui", "gui", "register-mcp"), nargs="?", default="status")
    setup.add_argument("--coco-home", metavar="PATH")
    setup.add_argument("--workspace-home", metavar="PATH")
    setup.add_argument("--host", choices=("all", "codex", "agy"), default="all")
    setup.add_argument("--mcp-bin", metavar="PATH")
    setup.add_argument("--dry-run", action="store_true")
    payload = setup.add_mutually_exclusive_group()
    payload.add_argument("--payload", metavar="JSON")
    payload.add_argument("--payload-file", metavar="PATH")
    for flag in ("with-doctor", "force", "rotate", "check-only", "allow-non-tty-test-signer", "json"):
        setup.add_argument("--" + flag, action="store_true")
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
    if args.command == "setup":
        return _setup_result("setup." + args.action, lambda: _run_setup(args))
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
