"""
run_game.py — run ONE 12-month MABLE game with our agent and print/save the results.
(Group 12 test harness; NOT submitted. Based on the lab's main_competition_playgroud.py.)

Run it from the folder that contains mable_resources.zip and group12.py:

    python run_game.py                                  # default small game, seed 0
    python run_game.py --seed 7 --fleet large
    python run_game.py --seed 7 --json-out result.json  # used by stress_test.py
"""

import argparse
import csv
import glob
import json
import logging
import os
import random
import time

import numpy as np
from mable.examples import environment, fleets, companies

import group12

# Fleet sizes to test with: (suezmax, aframax, vlcc) vessels per company.
FLEET_SIZES = {
    "small": (1, 1, 1),
    "medium": (2, 2, 2),
    "large": (4, 3, 3),
}

# Benchmark opponents that ship with MABLE (allowed by the spec as benchmarks).
# Each entry: (class, display name, profit_factor).
OPPONENT_SETS = {
    "lab": [
        (companies.MyArchEnemy, "Arch Enemy Ltd.", 1.5),
        (companies.TheScheduler, "The Scheduler LP", 1.4),
    ],
    "aggressive": [
        (companies.MyArchEnemy, "Arch Enemy Cheap", 1.1),
        (companies.TheScheduler, "Scheduler Cheap", 1.05),
    ],
    "mixed": [
        (companies.MyArchEnemy, "Arch Enemy Ltd.", 1.5),
        (companies.TheScheduler, "Scheduler Cheap", 1.1),
        (companies.MyArchEnemy, "Arch Enemy Mid", 1.25),
    ],
}

OUR_NAME = "Group12"


class TimedCompany12(group12.Company12):
    """
    Our real agent, plus a stopwatch around inform/receive so we can prove we
    stay well under MABLE's 60-second limit. Used only for testing.
    """
    max_inform_seconds = 0.0
    max_receive_seconds = 0.0
    last_instance = None  # our agent object, so we can read market_records after the game

    def __init__(self, fleet, name):
        super().__init__(fleet, name)
        TimedCompany12.last_instance = self

    def inform(self, trades, *args, **kwargs):
        start = time.monotonic()
        try:
            return super().inform(trades, *args, **kwargs)
        finally:
            TimedCompany12.max_inform_seconds = max(TimedCompany12.max_inform_seconds,
                                                    time.monotonic() - start)

    def receive(self, contracts, auction_ledger=None, *args, **kwargs):
        start = time.monotonic()
        try:
            return super().receive(contracts, auction_ledger, *args, **kwargs)
        finally:
            TimedCompany12.max_receive_seconds = max(TimedCompany12.max_receive_seconds,
                                                     time.monotonic() - start)


def summarise_metrics(metrics_file):
    """
    Turn MABLE's metrics JSON into income per company.
    Same formula as MABLE's own `mable overview` command:
        income = revenue (sum of contract payments) - fuel cost - penalty
    """
    with open(metrics_file) as f:
        metrics = json.load(f)

    results = {}
    for company_id, company_metrics in metrics["company_metrics"].items():
        name = metrics["company_names"][company_id]
        cost = company_metrics.get("fuel_cost", 0.0)
        penalty = metrics["global_metrics"]["penalty"].get(company_id, 0.0)
        won_contracts = [
            contract
            for auction_round in metrics["global_metrics"]["auction_outcomes"]
            for contract in auction_round.get(company_id, [])
        ]
        revenue = sum(c["payment"] for c in won_contracts)
        results[name] = {
            "revenue": revenue,
            "fuel_cost": cost,
            "penalty": penalty,
            "income": revenue - cost - penalty,
            "trades_won": len(won_contracts),
        }
    return results


def save_market_records(path):
    """Write our agent's auction records (one row per contract) to CSV for Mirza."""
    agent = TimedCompany12.last_instance
    records = getattr(agent, "market_records", None) or []
    if not records:
        return 0
    columns = list(records[0].keys())
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(records)
    return len(records)


def run_game(seed=0, fleet="small", opponents="lab", trades_per_auction=5, output_dir="runs",
             ledger_csv=None):
    os.makedirs(output_dir, exist_ok=True)

    # Seed BOTH random sources. Without this MABLE uses seed 0 every time,
    # so every game would have identical cargoes.
    random.seed(seed)
    np.random.seed(seed)  # fleets.mixed_fleet uses numpy's global random for capacities

    builder = environment.get_specification_builder(
        trades_per_occurrence=trades_per_auction,
        num_auctions=12,
    )
    builder.add_random_specifications(seed=seed)  # controls cargo generation

    n_suez, n_afra, n_vlcc = FLEET_SIZES[fleet]

    builder.add_company(TimedCompany12.Data(
        TimedCompany12,
        fleets.mixed_fleet(num_suezmax=n_suez, num_aframax=n_afra, num_vlcc=n_vlcc),
        OUR_NAME,
    ))
    for opponent_class, opponent_name, profit_factor in OPPONENT_SETS[opponents]:
        builder.add_company(opponent_class.Data(
            opponent_class,
            fleets.mixed_fleet(num_suezmax=n_suez, num_aframax=n_afra, num_vlcc=n_vlcc),
            opponent_name,
            profit_factor=profit_factor,
        ))

    sim = environment.generate_simulation(
        builder,
        show_detailed_auction_outcome=False,
        output_directory=output_dir,
        global_agent_timeout=60,  # same as the tournament
    )
    sim.run()

    ledger_rows = save_market_records(ledger_csv) if ledger_csv else 0

    newest_metrics = max(glob.glob(os.path.join(output_dir, "metrics_competition_*.json")),
                         key=os.path.getmtime)
    per_company = summarise_metrics(newest_metrics)

    # Rank by income (1 = best), like the tournament does.
    ranking = sorted(per_company, key=lambda n: per_company[n]["income"], reverse=True)
    best_income = per_company[ranking[0]]["income"]
    ours = per_company.get(OUR_NAME, {})

    return {
        "seed": seed,
        "fleet": fleet,
        "opponents": opponents,
        "trades_per_auction": trades_per_auction,
        **{f"our_{k}": v for k, v in ours.items()},
        "our_rank": ranking.index(OUR_NAME) + 1 if OUR_NAME in ranking else None,
        "n_companies": len(ranking),
        "best_income": best_income,
        "max_inform_s": round(TimedCompany12.max_inform_seconds, 2),
        "max_receive_s": round(TimedCompany12.max_receive_seconds, 2),
        "metrics_file": newest_metrics,
        "ledger_rows": ledger_rows,
        "all_companies": per_company,
    }


def main():
    parser = argparse.ArgumentParser(description="Run one Group 12 MABLE game.")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--fleet", choices=FLEET_SIZES, default="small")
    parser.add_argument("--opponents", choices=OPPONENT_SETS, default="lab")
    parser.add_argument("--trades", type=int, default=5, help="trades per monthly auction")
    parser.add_argument("--output-dir", default="runs")
    parser.add_argument("--json-out", help="also write the result to this JSON file")
    parser.add_argument("--ledger-csv", help="save our auction records (bid vs price paid) to this CSV")
    parser.add_argument("--log-level", default="WARNING", choices=["DEBUG", "INFO", "WARNING"],
                        help="INFO shows the agent's MARKUP/BIDDING/AWARDS lines; DEBUG also every bid")
    args = parser.parse_args()

    # The agent's report logs (group12.auction) only appear if logging is switched on.
    logging.basicConfig(level=getattr(logging, args.log_level), format="%(name)s %(levelname)s %(message)s")

    result = run_game(args.seed, args.fleet, args.opponents, args.trades, args.output_dir,
                      ledger_csv=args.ledger_csv)

    print("\n===== GAME RESULT =====")
    for name, r in sorted(result["all_companies"].items(), key=lambda kv: -kv[1]["income"]):
        print(f"{name:20s} income={r['income']:>14,.0f}  revenue={r['revenue']:>14,.0f}  "
              f"fuel={r['fuel_cost']:>12,.0f}  penalty={r['penalty']:>10,.0f}  won={r['trades_won']}")
    print(f"max inform {result['max_inform_s']} s, max receive {result['max_receive_s']} s")
    if args.ledger_csv:
        print(f"saved {result['ledger_rows']} auction records to {args.ledger_csv}")

    if args.json_out:
        with open(args.json_out, "w") as f:
            json.dump(result, f, indent=2, default=str)


if __name__ == "__main__":
    main()