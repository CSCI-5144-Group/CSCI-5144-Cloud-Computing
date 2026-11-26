"""Plan, run and resume the local container loading experiment."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import subprocess

from .config import identifier, load_profile
from .results import Results
from .run import preflight, run_campaign
from .schedule import build_schedule


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "run"))
    parser.add_argument("--config", type=Path, default=Path("config/experiment.json"))
    parser.add_argument("--profile", default="pilot")
    parser.add_argument("--images", type=Path, default=Path(".build/images"))
    parser.add_argument("--results", type=Path, default=Path("results"))
    parser.add_argument("--host-label", default="local-linux-vm",
                        help="Record host model, hypervisor and SSD backing in the manifest")
    parser.add_argument("--resume", type=Path)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--one-pair", action="store_true")
    selection.add_argument("--pair-id")
    args = parser.parse_args()
    try:
        config = load_profile(args.config, args.profile)
        schedule = build_schedule(config)
        if args.one_pair:
            schedule = [min(schedule, key=lambda pair: (
                pair.case["payload_size_mib"], -pair.case["bandwidth_mbps"], pair.case["rtt_ms"]))]
        elif args.pair_id:
            schedule = [pair for pair in schedule if pair.id == args.pair_id]
            if not schedule:
                raise ValueError(f"Unknown pair ID: {args.pair_id}")
        if args.action == "plan":
            print(json.dumps({"profile": args.profile, "config_id": identifier(config),
                              "pairs": len(schedule), "timed_starts": 4 * len(schedule),
                              "schedule": [asdict(pair) for pair in schedule]}, indent=2))
            return
        bundle = args.images.resolve()
        catalog = preflight(bundle, config)
        results = Results(args.results, config, args.resume)
        print(f"Results: {results.path}", flush=True)
        with results.lock():
            failures = run_campaign(config, schedule, bundle, catalog, results, args.host_label)
        if failures:
            parser.exit(1, f"{failures} pair(s) failed. See {results.trial_file}\n")
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, subprocess.SubprocessError) as error:
        parser.exit(1, f"{error}\n")
    except KeyboardInterrupt:
        parser.exit(130, "Interrupted. The run can be resumed with --resume.\n")


if __name__ == "__main__":
    main()
