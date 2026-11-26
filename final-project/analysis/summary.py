"""Summarize committed trial pairs from a saved run directory."""
import argparse
from collections import defaultdict
import csv
from pathlib import Path
from statistics import median

from runner.config import AXES
from runner.results import read_records


def paired_differences(records):
    committed = {}
    trials = defaultdict(dict)
    for row in records:
        if row["event"] == "pair_complete":
            committed[row["pair_id"]] = row["attempt"]
        elif row["event"] == "trial" and row["valid"]:
            key = row["pair_id"], row["attempt"], row["start_state"]
            trials[key][row["strategy"]] = row
    for (pair_id, attempt, state), rows in trials.items():
        if committed.get(pair_id) != attempt or set(rows) != {"full_pull", "lazy_loading"}:
            continue
        full, lazy = rows["full_pull"], rows["lazy_loading"]
        yield {**full["case"], "start_state": state, "pair_id": pair_id,
               "block": full["block"],
               "full_total_ms": full["total_ms"], "lazy_total_ms": lazy["total_ms"],
               "delta_total_ms": full["total_ms"] - lazy["total_ms"],
               "delta_startup_ms": full["startup_ms"] - lazy["startup_ms"],
               "full_payload_bytes": full["traffic"]["payload"]["response_bytes"],
               "lazy_payload_bytes": lazy["traffic"]["payload"]["response_bytes"]}


def summarize(rows):
    groups = defaultdict(list)
    axes = (*AXES, "start_state")
    for row in rows:
        groups[tuple(row[axis] for axis in axes)].append(row["delta_total_ms"])
    for key, values in sorted(groups.items()):
        yield {**dict(zip(axes, key)), "n": len(values),
               "median_delta_total_ms": round(median(values), 3),
               "min_delta_total_ms": round(min(values), 3),
               "max_delta_total_ms": round(max(values), 3)}


def write_csv(path, rows):
    if not rows:
        return
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    records = list(read_records(args.run / "trials.jsonl"))
    pairs = list(paired_differences(records))
    if not pairs:
        parser.exit(1, "No completed trial pairs to summarize.\n")
    write_csv(args.run / "paired-differences.csv", pairs)
    write_csv(args.run / "summary.csv", list(summarize(pairs)))
    print(f"Wrote paired-differences.csv and summary.csv for {len(pairs)} paired observations.")


if __name__ == "__main__":
    main()
