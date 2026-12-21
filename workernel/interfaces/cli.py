import argparse
import json

from workernel import __version__
from workernel.probes.runner import run_doctor


def main(argv=None):
    parser = argparse.ArgumentParser(prog="workernel")
    parser.add_argument("--version", action="version", version=__version__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    doctor = subcommands.add_parser("doctor", help="measure M0 macOS platform capabilities")
    doctor.add_argument("--json", action="store_true", help="emit structured JSON")
    doctor.add_argument("--full-probes", action="store_true", help="include launchd and disk-image probes")
    doctor.add_argument("--check-mount", action="append", default=[], metavar="PATH", help="inspect mount metadata read-only")
    args = parser.parse_args(argv)
    report = run_doctor(full_probes=args.full_probes, check_mount=args.check_mount)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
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
