"""
stress_test.py — run many games and collect one CSV row per game.
(Group 12 test harness; NOT submitted.)

Run from the folder with mable_resources.zip, group12.py and run_game.py:

    python stress_test.py --version v1-markup1.25 --games 50
    python stress_test.py --version v2-markup1.05 --games 50 --fleets small large

Every row is tagged with --version, so after testing several agent versions
the same results.csv holds the comparison for the report.
"""

import argparse
import csv
import json
import os
import re
import subprocess
import sys
import time

CSV_COLUMNS = [
    "version", "seed", "fleet", "opponents", "trades_per_auction",
    "our_income", "our_revenue", "our_fuel_cost", "our_penalty", "our_trades_won",
    "our_rank", "n_companies", "best_income",
    "max_inform_s", "max_receive_s",
    "timeouts", "agent_errors", "wall_seconds", "status",
]

# Log lines MABLE prints when it drops our bids or skips our receive().
TIMEOUT_PATTERN = re.compile(r"was stopped from operating")
ERROR_PATTERN = re.compile(r"ran into an exception while operating")


def run_one(seed, fleet, opponents, trades, workdir):
    result_file = os.path.join(workdir, f"result_{fleet}_{opponents}_{seed}.json")
    start = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "run_game.py",
         "--seed", str(seed), "--fleet", fleet, "--opponents", opponents,
         "--trades", str(trades),
         "--output-dir", os.path.join(workdir, f"{fleet}_{opponents}_{seed}"),
         "--json-out", result_file],
        capture_output=True, text=True, timeout=60 * 60,
    )
    wall = round(time.monotonic() - start, 1)
    log_text = proc.stdout + proc.stderr

    # Only count problems that mention OUR company.
    our_lines = [line for line in log_text.splitlines() if "Group12" in line]
    row = {
        "seed": seed, "fleet": fleet, "opponents": opponents, "trades_per_auction": trades,
        "timeouts": sum(bool(TIMEOUT_PATTERN.search(l)) for l in our_lines),
        "agent_errors": sum(bool(ERROR_PATTERN.search(l)) for l in our_lines),
        "wall_seconds": wall,
    }

    if proc.returncode != 0 or not os.path.exists(result_file):
        row["status"] = "CRASHED"
        with open(os.path.join(workdir, f"crash_{fleet}_{opponents}_{seed}.log"), "w") as f:
            f.write(log_text)
        return row

    with open(result_file) as f:
        result = json.load(f)
    for column in CSV_COLUMNS:
        if column in result:
            row[column] = result[column]

    problems = []
    if row.get("our_penalty", 0) > 0:
        problems.append("PENALTY")
    if row["timeouts"]:
        problems.append("TIMEOUT")
    if row["agent_errors"]:
        problems.append("AGENT_ERROR")
    row["status"] = "+".join(problems) or "OK"
    return row


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", required=True, help="label for this agent version, e.g. v2-markup1.05")
    parser.add_argument("--games", type=int, default=50, help="total games, split across the configs")
    parser.add_argument("--fleets", nargs="+", default=["small", "large"])
    parser.add_argument("--opponents", nargs="+", default=["lab", "aggressive"])
    parser.add_argument("--trades", type=int, default=5)
    parser.add_argument("--csv", default="results.csv")
    parser.add_argument("--workdir", default="stress_runs")
    args = parser.parse_args()

    os.makedirs(args.workdir, exist_ok=True)
    configs = [(f, o) for f in args.fleets for o in args.opponents]
    games_per_config = max(1, args.games // len(configs))

    write_header = not os.path.exists(args.csv)
    with open(args.csv, "a", newline="") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        if write_header:
            writer.writeheader()

        for fleet, opponents in configs:
            for seed in range(games_per_config):  # same seeds for every version => fair comparison
                row = run_one(seed, fleet, opponents, args.trades, args.workdir)
                row["version"] = args.version
                writer.writerow(row)
                csv_file.flush()  # keep results even if you stop the run halfway
                print(f"[{row['status']:>11}] {fleet:6s} {opponents:10s} seed={seed:<3} "
                      f"income={row.get('our_income', 'n/a')} rank={row.get('our_rank', 'n/a')} "
                      f"inform={row.get('max_inform_s', 'n/a')}s")

    summarise(args.csv, args.version)


def summarise(csv_path, version):
    with open(csv_path) as f:
        rows = [r for r in csv.DictReader(f) if r["version"] == version]
    finished = [r for r in rows if r["status"] != "CRASHED"]
    print(f"\n===== SUMMARY for {version}: {len(rows)} games =====")
    print(f"crashed games:        {len(rows) - len(finished)}")
    print(f"games with penalty:   {sum('PENALTY' in r['status'] for r in rows)}")
    print(f"games with timeout:   {sum('TIMEOUT' in r['status'] for r in rows)}")
    print(f"games with errors:    {sum('AGENT_ERROR' in r['status'] for r in rows)}")
    if finished:
        incomes = [float(r["our_income"]) for r in finished]
        ranks = [int(r["our_rank"]) for r in finished]
        print(f"mean income:          {sum(incomes) / len(incomes):,.0f}")
        print(f"mean rank:            {sum(ranks) / len(ranks):.2f}")
        print(f"slowest inform:       {max(float(r['max_inform_s']) for r in finished):.1f} s (limit 60)")


if __name__ == "__main__":
    main()
