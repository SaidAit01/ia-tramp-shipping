"""
Local test tournament for Group 12.

Runs our agent against benchmark agents in several fleet scenarios and prints,
for each run: income of every company, our rank, whether we beat the reserve
agent, our penalties, our slowest inform/receive call, and how our estimated
costs compared with what we were paid.

Usage (from the folder that holds group12.py and mable_resources.zip):
    python3 run_local.py                 # 40 trades/month, all scenarios
    python3 run_local.py --trades 60     # stress test
    python3 run_local.py --scenarios OneBigUs OneSmallUs --seeds 1 2 3
    python3 run_local.py --old group12_original.py   # include the old version

Income uses the course formula: sum(payments won) - fuel cost - penalty.
"""
import argparse
import glob
import importlib.util
import json
import os
import random
import statistics as st
import tempfile
import time

import numpy as np
from loguru import logger

logger.remove()  # MABLE logs every event; keep the output readable

from mable.cargo_bidding import TradingCompany
from mable.examples import environment, fleets, companies
from mable.transport_operation import Bid


# ---------------------------------------------------------------- benchmarks
class ReserveCompany(TradingCompany):
    """Do-nothing benchmark, like the course's Company0 (which almost never
    wins with 23 companies bidding). It places no bids, so its income is the
    fuel its idle ships burn. If we lose more than this, our trades cost more
    than they pay."""

    def inform(self, trades, *args, **kwargs):
        return []

    def receive(self, contracts, auction_ledger=None, *args, **kwargs):
        trades = [c.trade for c in contracts]
        if trades:
            self.apply_schedules(self.propose_schedules(trades).schedules)


def load_class(path, class_name):
    spec = importlib.util.spec_from_file_location(os.path.basename(path)[:-3] + "_mod", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return getattr(mod, class_name)


# ------------------------------------------------------------------- timing
class Timer:
    """Wraps inform/receive of one company to record the slowest call."""

    def __init__(self, company):
        self.max = {"inform": 0.0, "receive": 0.0}
        for name in ("inform", "receive"):
            original = getattr(company, name)

            def wrapped(*a, _orig=original, _name=name, **k):
                t0 = time.monotonic()
                try:
                    return _orig(*a, **k)
                finally:
                    self.max[_name] = max(self.max[_name], time.monotonic() - t0)

            setattr(company, name, wrapped)


# ---------------------------------------------------------------- scenarios
SHIPS = 9


def fleet(kind):
    if kind == "small":
        return fleets.mixed_fleet(num_aframax=SHIPS)
    if kind == "medium":
        return fleets.mixed_fleet(num_suezmax=SHIPS)
    if kind == "large":
        return fleets.mixed_fleet(num_vlcc=SHIPS)
    return fleets.mixed_fleet(num_aframax=3, num_suezmax=3, num_vlcc=3)


# For each scenario: fleet for us, fleet for everyone else.
SCENARIOS = {
    "Balanced": ("balanced", "balanced"),
    "Small": ("small", "small"),
    "Large": ("large", "large"),
    "OneBigUs": ("large", "small"),     # we are the only large fleet
    "OneSmallUs": ("small", "large"),   # we are the only small fleet
    "HalfUsBig": ("large", "half"),     # we are large, others half small/half large
    "HalfUsSmall": ("small", "half"),
}


def run_one(scenario, seed, trades, ours_path, old_path, out_dir, pf=None, hard=False):
    random.seed(seed)
    np.random.seed(seed)
    ours_kind, others_kind = SCENARIOS[scenario]

    Ours = load_class(ours_path, "Company12")
    if pf is not None:  # try a different PROFIT_FACTOR without editing the file
        import sys
        sys.modules[Ours.__module__].PROFIT_FACTOR = pf
    entrants = [("Company12", Ours, {})]
    if old_path:
        # MABLE looks agent classes up by class NAME, so two classes both
        # called Company12 would silently become the same agent. Rename.
        Old = type("OldCompany12", (load_class(old_path, "Company12"),), {})
        entrants.append(("Old12", Old, {}))
    entrants += [
        ("Reserve", ReserveCompany, {}),
        ("ArchEnemy165", companies.MyArchEnemy, {"profit_factor": 1.65}),
        ("ArchEnemy120", companies.MyArchEnemy, {"profit_factor": 1.2}),
        ("ArchEnemy110", companies.MyArchEnemy, {"profit_factor": 1.1}),
        ("ArchEnemy140", companies.MyArchEnemy, {"profit_factor": 1.4}),
        ("Scheduler120", companies.TheScheduler, {"profit_factor": 1.2}),
        ("Scheduler150", companies.TheScheduler, {"profit_factor": 1.5}),
    ]
    if hard and old_path:
        # The real class field contained several aggressive under-bidders
        # (e.g. Company1, Company14 and our own old agent). Add two more
        # copies of the old agent so second prices are realistically low.
        entrants += [("Under1", Old, {}), ("Under2", Old, {})]

    builder = environment.get_specification_builder(
        trades_per_occurrence=trades, num_auctions=12)
    for i, (name, cls, extra) in enumerate(entrants):
        if i == 0:
            kind = ours_kind
        elif others_kind == "half":
            kind = "large" if i % 2 else "small"
        else:
            kind = others_kind
        builder.add_company(cls.Data(cls, fleet(kind), name, **extra))

    sim = environment.generate_simulation(
        builder, show_detailed_auction_outcome=False, output_directory=out_dir,
        global_agent_timeout=60, info={"name": scenario, "seed": seed, "trades": trades})
    timers = {c.name: Timer(c) for c in sim.shipping_companies}
    t0 = time.monotonic()
    sim.run()
    wall = time.monotonic() - t0

    path = max(glob.glob(os.path.join(out_dir, "metrics_competition_*.json")), key=os.path.getmtime)
    d = json.load(open(path))
    g = d["global_metrics"]
    incomes = {}
    for key, name in d["company_names"].items():
        pay = sum(x["payment"] for a in g["auction_outcomes"] for x in a.get(key, []))
        incomes[name] = pay - d["company_metrics"].get(key, {}).get("fuel_cost", 0) - g["penalty"][key]
        if name == "Company12":
            our = dict(payments=pay, fuel=d["company_metrics"][key].get("fuel_cost", 0),
                    penalty=g["penalty"][key],
                    won=sum(len(a.get(key, [])) for a in g["auction_outcomes"]))

    me = next(c for c in sim.shipping_companies if c.name == "Company12")
    log = [r for r in getattr(me, "won_log", []) if r.get("estimated_cost")]
    ranked = sorted(incomes, key=incomes.get, reverse=True)
    return dict(
        scenario=scenario, seed=seed, trades=trades, wall=wall,
        incomes=incomes, rank=ranked.index("Company12") + 1, n=len(ranked),
        beats_reserve=incomes["Company12"] > incomes["Reserve"],
        beats_old=(incomes["Company12"] > incomes["Old12"]) if "Old12" in incomes else None,
        our=our, max_inform=timers["Company12"].max["inform"],
        max_receive=timers["Company12"].max["receive"],
        unscheduled=len(getattr(me, "unscheduled_log", [])),
        pay_over_est=(sum(r["payment"] for r in log) / sum(r["estimated_cost"] for r in log)) if log else None,
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent", default="group12.py")
    ap.add_argument("--old", default=None, help="old version to compare against, e.g. group12_original.py")
    ap.add_argument("--trades", type=int, default=40)
    ap.add_argument("--scenarios", nargs="+", default=list(SCENARIOS))
    ap.add_argument("--seeds", nargs="+", type=int, default=[1])
    ap.add_argument("--out", default="local_results.json")
    ap.add_argument("--pf", type=float, default=None, help="override PROFIT_FACTOR")
    ap.add_argument("--hard", action="store_true", help="add 2 extra under-bidding opponents")
    a = ap.parse_args()

    results = []
    for scenario in a.scenarios:
        for seed in a.seeds:
            with tempfile.TemporaryDirectory() as tmp:
                r = run_one(scenario, seed, a.trades, a.agent, a.old, tmp, a.pf, a.hard)
            results.append(r)
            inc = r["incomes"]
            others = "  ".join(f"{k}={v:,.0f}" for k, v in sorted(inc.items(), key=lambda kv: -kv[1]))
            print(f"\n[{scenario} seed={seed} trades={a.trades}] rank {r['rank']}/{r['n']}  "
                f"beats Reserve: {r['beats_reserve']}  beats Old: {r['beats_old']}")
            print(f"   {others}")
            o = r["our"]
            ratio = f"{r['pay_over_est']:.2f}" if r["pay_over_est"] else "-"
            print(f"   us: won {o['won']}  paid {o['payments']:,.0f}  fuel {o['fuel']:,.0f}  "
                f"penalty {o['penalty']:,.0f}  unscheduled {r['unscheduled']}  "
                f"payment/estimated-cost {ratio}  "
                f"slowest inform {r['max_inform']:.1f}s receive {r['max_receive']:.1f}s  (run {r['wall']:.0f}s)")

    print("\n=== SUMMARY ===")
    print(f"avg rank {st.mean(r['rank'] for r in results):.1f}/{results[0]['n']}   "
          f"beats Reserve {sum(r['beats_reserve'] for r in results)}/{len(results)}   "
          + (f"beats Old {sum(bool(r['beats_old']) for r in results)}/{len(results)}   " if a.old else "")
          + f"slowest inform {max(r['max_inform'] for r in results):.1f}s   "
          f"penalties {sum(r['our']['penalty'] for r in results):,.0f}")
    json.dump(results, open(a.out, "w"), indent=1, default=str)
    print(f"Saved {a.out}")


if __name__ == "__main__":
    main()