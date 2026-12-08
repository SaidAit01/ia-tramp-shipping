"""
Local diagnostic benchmark for Group 12 (Company12).

Runs Company12 (read-only, without modifying group12.py) on two suites:
  1. "small_hauls"           — small vessels / lighter cargo / moderate volume
  2. "big_hauls_high_volume" — large vessels (VLCC) / big cargoes / high volume & tight competition

Uses a MABLE EventObserver + non-invasive monkey-patching on the instantiated
Company12 object (only for logging bid-time diagnostics; zero behavioral changes)
to record, per won trade:
  - our bid price
  - our estimated cost at bid time (plus standalone cost, draft cost, idle credit, planned vessel)
  - auction payment received
  - actual realized gross & net fuel/operating cost after simulation finishes
  - execution diagnostics (actual vessel vs planned vessel, ballast vs laden cost,
    co-loading, speed anomalies / mid-voyage resets, waiting time, fulfillment/penalty)

Usage:
    python benchmark_hauls.py
    python benchmark_hauls.py --auctions 6 --seed 1
"""
import argparse
import csv
import glob
import json
import math
import os
import random
import statistics as st
import tempfile
import time
from collections import defaultdict

import attrs
from marshmallow import fields
import numpy as np
from loguru import logger

logger.remove()

from mable.cargo_bidding import TradingCompany
from mable.event_management import (
    ArrivalEvent,
    CargoTransferEvent,
    EventObserver,
    IdleEvent,
    TravelEvent,
    VesselEvent,
)
from mable.examples import companies, environment, fleets
from mable.observers import MetricsObserver
from mable.simulation_space.universe import OnJourney
from mable.transport_operation import Bid

from group12 import Company12


# ---------------------------------------------------------------------------
# Benchmark opponents (do NOT modify Company12)
# ---------------------------------------------------------------------------
class ReserveCompany(TradingCompany):
    """Do-nothing baseline: places no bids; income equals negative idle fuel."""

    def inform(self, trades, *args, **kwargs):
        return []

    def receive(self, contracts, auction_ledger=None, *args, **kwargs):
        trades = [c.trade for c in contracts]
        if trades:
            self.apply_schedules(self.propose_schedules(trades).schedules)


class CompetitiveCostBidder(TradingCompany):
    """
    A simple, realistic tournament opponent that prices each trade accurately
    using standalone ballast + laden + loading + unloading fuel minus idle
    credit times a configurable markup, and schedules safely on free vessels.
    This prevents second prices from being artificially inflated by naive
    ArchEnemy/Scheduler bots so we see real tournament pressure.
    """

    def __init__(self, fleet, name, markup=1.08):
        super().__init__(fleet, name)
        self._markup = markup

    @attrs.define
    class Data(TradingCompany.Data):
        markup: float = 1.08

        class Schema(TradingCompany.Data.Schema):
            markup = fields.Float(load_default=1.08)

    def _free(self, v):
        if isinstance(v.location, OnJourney):
            return False
        return len(v.schedule.get_simple_schedule()) == 0

    def _trade_net_cost(self, vessel, trade):
        d1 = self.headquarters.get_network_distance(vessel.location, trade.origin_port)
        d2 = self.headquarters.get_network_distance(trade.origin_port, trade.destination_port)
        t1 = vessel.get_travel_time(d1)
        t2 = vessel.get_travel_time(d2)
        op = vessel.get_loading_time(trade.cargo_type, trade.amount)
        fuel = (
            vessel.get_ballast_consumption(t1, vessel.speed)
            + vessel.get_laden_consumption(t2, vessel.speed)
            + vessel.get_loading_consumption(op)
            + vessel.get_unloading_consumption(op)
        )
        idle = vessel.get_idle_consumption(t1 + t2 + 2.0 * op)
        return vessel.get_cost(fuel - idle)

    def inform(self, trades, *args, **kwargs):
        bids = []
        drafts = {v: v.schedule.copy() for v in self.fleet if self._free(v)}
        for trade in trades:
            best_v, best_cost, best_sched = None, float("inf"), None
            for v, sched in drafts.items():
                if trade.cargo_type not in v.loadable_cargo_types():
                    continue
                if trade.amount > v.capacity(trade.cargo_type):
                    continue
                s = sched.copy()
                try:
                    s.add_transportation(trade)
                    if not s.verify_schedule():
                        continue
                except Exception:
                    continue
                c = self._trade_net_cost(v, trade)
                if math.isfinite(c) and c < best_cost:
                    best_cost, best_v, best_sched = c, v, s
            if best_v is not None and best_cost > 0:
                drafts[best_v] = best_sched
                bids.append(Bid(amount=best_cost * self._markup, trade=trade))
        return bids

    def receive(self, contracts, auction_ledger=None, *args, **kwargs):
        if not contracts:
            return
        schedules = {}
        for c in contracts:
            trade = c.trade
            best_v, best_cost, best_sched = None, float("inf"), None
            for v in self.fleet:
                if not self._free(v) and v not in schedules:
                    continue
                if trade.amount > v.capacity(trade.cargo_type):
                    continue
                cur = schedules.get(v, v.schedule)
                s = cur.copy()
                try:
                    s.add_transportation(trade)
                    if not s.verify_schedule():
                        continue
                except Exception:
                    continue
                cost = self._trade_net_cost(v, trade)
                if cost < best_cost:
                    best_cost, best_v, best_sched = cost, v, s
            if best_v is not None:
                schedules[best_v] = best_sched
        if schedules:
            self.apply_schedules(schedules)


# ---------------------------------------------------------------------------
# Realized cost tracker (EventObserver) for Company12
# ---------------------------------------------------------------------------
class TradeCostTracker(EventObserver):
    """
    Observes every VesselEvent for Company12 vessels and reconciles 100% of
    active operating fuel cost down to individual won trades.
    """

    def __init__(self, company):
        self.company = company
        self.vessel_set = set(company.fleet)
        self.vessel_onboard = {v: [] for v in company.fleet}
        self.pending_ballast = {
            v: {"cost": 0.0, "hours": 0.0, "dist": 0.0, "speed_spikes": 0}
            for v in company.fleet
        }
        self.pending_wait = {v: {"cost": 0.0, "hours": 0.0} for v in company.fleet}
        self.trade_stats = defaultdict(
            lambda: {
                "vessel": None,
                "vessel_cap": 0.0,
                "ballast_cost": 0.0,
                "ballast_hours": 0.0,
                "ballast_dist": 0.0,
                "laden_cost": 0.0,
                "laden_hours": 0.0,
                "laden_dist": 0.0,
                "load_cost": 0.0,
                "unload_cost": 0.0,
                "load_unload_hours": 0.0,
                "wait_cost": 0.0,
                "wait_hours": 0.0,
                "idle_credit_realized": 0.0,
                "co_loaded": False,
                "speed_spikes": 0,
                "max_speed_seen": 0.0,
                "picked_up": False,
                "delivered": False,
            }
        )
        self.event_log = []
        self.total_active_cost = 0.0
        self.total_speed_spike_cost = 0.0

    def notify(self, engine, event, data):
        if not isinstance(event, VesselEvent):
            return
        v = event.vessel
        if v not in self.vessel_set:
            return

        dur = event.performed_time()
        consumption = MetricsObserver.calculate_consumption(engine, event) if dur > 0 else 0.0
        cost = v.get_cost(consumption) if dur > 0 else 0.0

        if isinstance(event, TravelEvent) and dur > 0:
            dist = event.distance(engine)
            spd = dist / dur if dur > 0 else 0.0
            is_spike = spd > v.speed * 1.05 or spd < v.speed * 0.95
            if is_spike:
                self.total_speed_spike_cost += cost
            self.total_active_cost += cost

            onboard = list(self.vessel_onboard[v])
            if not onboard:
                # Empty / ballast leg -> accrues to the next pickup
                self.pending_ballast[v]["cost"] += cost
                self.pending_ballast[v]["hours"] += dur
                self.pending_ballast[v]["dist"] += dist
                if is_spike:
                    self.pending_ballast[v]["speed_spikes"] += 1
            else:
                share = 1.0 / len(onboard)
                for tkey in onboard:
                    st_t = self.trade_stats[tkey]
                    st_t["laden_cost"] += cost * share
                    st_t["laden_hours"] += dur * share
                    st_t["laden_dist"] += dist * share
                    st_t["idle_credit_realized"] += v.get_cost(v.get_idle_consumption(dur * share))
                    if len(onboard) > 1:
                        st_t["co_loaded"] = True
                    if is_spike:
                        st_t["speed_spikes"] += 1
                    st_t["max_speed_seen"] = max(st_t["max_speed_seen"], spd)

            self.event_log.append(
                {
                    "type": "Travel",
                    "vessel": v.name,
                    "t_start": event.time_started,
                    "t_end": event.time,
                    "dur": dur,
                    "dist": dist,
                    "speed": spd,
                    "laden": bool(onboard),
                    "n_onboard": len(onboard),
                    "cost": cost,
                    "spike": is_spike,
                }
            )

        elif isinstance(event, ArrivalEvent) and dur > 0:
            # ArrivalEvent normally has dur == 0, but if dur > 0 MABLE charges fuel!
            dist = event.distance(engine)
            spd = dist / dur
            tkey = Company12.trade_key(event.trade)
            st_t = self.trade_stats[tkey]
            st_t["laden_cost"] += cost
            st_t["speed_spikes"] += 1
            st_t["max_speed_seen"] = max(st_t["max_speed_seen"], spd)
            self.total_active_cost += cost
            self.total_speed_spike_cost += cost
            self.event_log.append(
                {
                    "type": "ArrivalWithDur",
                    "vessel": v.name,
                    "t_start": event.time_started,
                    "t_end": event.time,
                    "dur": dur,
                    "dist": dist,
                    "speed": spd,
                    "cost": cost,
                    "spike": True,
                }
            )

        elif isinstance(event, IdleEvent) and dur > 0:
            # Explicit in-schedule waiting (e.g. waiting for earliest pickup/dropoff)
            # Note: _DummyIdling events happen post-run after notify(); filter them out
            if type(event) is IdleEvent:
                self.pending_wait[v]["cost"] += cost
                self.pending_wait[v]["hours"] += dur

        elif isinstance(event, CargoTransferEvent):
            tkey = Company12.trade_key(event.trade)
            st_t = self.trade_stats[tkey]
            st_t["vessel"] = v.name
            st_t["vessel_cap"] = v.capacity(event.trade.cargo_type)
            self.total_active_cost += cost

            if event.is_pickup:
                st_t["picked_up"] = True
                # Attribute accumulated ballast + wait leading to this pickup
                pb = self.pending_ballast[v]
                st_t["ballast_cost"] += pb["cost"]
                st_t["ballast_hours"] += pb["hours"]
                st_t["ballast_dist"] += pb["dist"]
                st_t["speed_spikes"] += pb["speed_spikes"]
                st_t["idle_credit_realized"] += v.get_cost(v.get_idle_consumption(pb["hours"]))
                self.pending_ballast[v] = {"cost": 0.0, "hours": 0.0, "dist": 0.0, "speed_spikes": 0}

                pw = self.pending_wait[v]
                st_t["wait_cost"] += pw["cost"]
                st_t["wait_hours"] += pw["hours"]
                self.pending_wait[v] = {"cost": 0.0, "hours": 0.0}

                st_t["load_cost"] += cost
                st_t["load_unload_hours"] += dur
                st_t["idle_credit_realized"] += v.get_cost(v.get_idle_consumption(dur))
                if len(self.vessel_onboard[v]) >= 1:
                    st_t["co_loaded"] = True
                    for other in self.vessel_onboard[v]:
                        self.trade_stats[other]["co_loaded"] = True
                self.vessel_onboard[v].append(tkey)
            else:
                st_t["delivered"] = True
                pw = self.pending_wait[v]
                st_t["wait_cost"] += pw["cost"]
                st_t["wait_hours"] += pw["hours"]
                self.pending_wait[v] = {"cost": 0.0, "hours": 0.0}

                st_t["unload_cost"] += cost
                st_t["load_unload_hours"] += dur
                st_t["idle_credit_realized"] += v.get_cost(v.get_idle_consumption(dur))
                if tkey in self.vessel_onboard[v]:
                    self.vessel_onboard[v].remove(tkey)


# ---------------------------------------------------------------------------
# Non-invasive instrumentation wrapper on Company12 instance
# ---------------------------------------------------------------------------
def instrument_company12(me):
    """
    Wraps standalone_cost, select_best_vessel, inform, and receive on this
    instance ONLY to record extra diagnostic fields per trade without altering
    any return values or agent decisions.
    """
    me._diag_bid_details = {}
    me._diag_auction_meta = []
    me._diag_cur_alone = {}
    me._diag_cur_draft = {}
    me._diag_cur_credit = {}
    me._diag_cur_planned_cap = {}
    me._diag_cur_draft_stops = {}
    me._diag_busy_counts = []
    me._diag_receive_info = []

    orig_standalone = me.standalone_cost
    orig_select = me.select_best_vessel
    orig_inform = me.inform
    orig_receive = me.receive

    def wrapped_standalone(trade, deadline=None):
        alone_cost, credit = orig_standalone(trade, deadline=deadline)
        key = me.trade_key(trade)
        me._diag_cur_alone[key] = alone_cost
        me._diag_cur_credit[key] = credit
        return alone_cost, credit

    def wrapped_select(trade, deadline=None):
        vessel, draft_cost = orig_select(trade, deadline=deadline)
        key = me.trade_key(trade)
        me._diag_cur_draft[key] = draft_cost
        if vessel is not None:
            me._diag_cur_planned_cap[key] = vessel.capacity(trade.cargo_type)
            sched = me.tentative_schedules.get(vessel)
            me._diag_cur_draft_stops[key] = len(sched.get_simple_schedule()) if sched else 0
        return vessel, draft_cost

    def wrapped_inform(trades, *args, **kwargs):
        me._diag_cur_alone = {}
        me._diag_cur_draft = {}
        me._diag_cur_credit = {}
        me._diag_cur_planned_cap = {}
        me._diag_cur_draft_stops = {}

        free_v = [v for v in me.fleet if not me._is_vessel_busy(v)]
        busy_v = [v for v in me.fleet if me._is_vessel_busy(v)]
        t0 = time.monotonic()
        bids = orig_inform(trades, *args, **kwargs)
        dt = time.monotonic() - t0

        t_now = me.headquarters.current_time
        me._diag_busy_counts.append(
            {
                "time": t_now,
                "n_trades": len(trades),
                "n_bids": len(bids),
                "free_vessels": len(free_v),
                "busy_vessels": len(busy_v),
                "inform_sec": dt,
            }
        )
        for b in bids:
            key = me.trade_key(b.trade)
            pv = me.planned_vessel.get(key)
            d_laden = me.headquarters.get_network_distance(b.trade.origin_port, b.trade.destination_port)
            d_ballast_alone = None
            if pv is not None and not isinstance(pv.location, OnJourney):
                d_ballast_alone = me.headquarters.get_network_distance(pv.location, b.trade.origin_port)
            me._diag_bid_details[(t_now, key)] = {
                "auction_time": t_now,
                "amount": float(b.trade.amount),
                "origin": b.trade.origin_port.name,
                "destination": b.trade.destination_port.name,
                "laden_dist": float(d_laden) if d_laden is not None else None,
                "planned_ballast_dist_from_cur": float(d_ballast_alone) if d_ballast_alone is not None else None,
                "alone_cost": me._diag_cur_alone.get(key),
                "draft_cost_gross": me._diag_cur_draft.get(key),
                "idle_credit": me._diag_cur_credit.get(key),
                "estimated_cost": me.my_last_costs.get(key),
                "our_bid": float(b.amount),
                "planned_vessel": pv.name if pv else None,
                "planned_vessel_cap": me._diag_cur_planned_cap.get(key),
                "draft_stops_on_vessel": me._diag_cur_draft_stops.get(key),
                "bid_order": me.bid_order.get(key),
                "n_bids_in_auction": len(bids),
            }
        return bids

    def wrapped_receive(contracts, auction_ledger=None, *args, **kwargs):
        t0 = time.monotonic()
        busy_before = {v.name: me._is_vessel_busy(v) for v in me.fleet}
        res = orig_receive(contracts, auction_ledger=auction_ledger, *args, **kwargs)
        dt = time.monotonic() - t0
        me._diag_receive_info.append(
            {
                "time": me.headquarters.current_time,
                "n_won": len(contracts),
                "receive_sec": dt,
                "busy_before": sum(busy_before.values()),
            }
        )
        return res

    me.standalone_cost = wrapped_standalone
    me.select_best_vessel = wrapped_select
    me.inform = wrapped_inform
    me.receive = wrapped_receive


# ---------------------------------------------------------------------------
# Fleet & scenario definitions
# ---------------------------------------------------------------------------
def make_fleet(kind, n_ships=9):
    if kind == "small":
        return fleets.mixed_fleet(num_aframax=n_ships)
    if kind == "medium":
        return fleets.mixed_fleet(num_suezmax=n_ships)
    if kind == "large":
        return fleets.mixed_fleet(num_vlcc=n_ships)
    # balanced
    a = n_ships // 3
    return fleets.mixed_fleet(num_aframax=a, num_suezmax=a, num_vlcc=n_ships - 2 * a)


def build_suites(num_auctions):
    """
    Two suites:
      - small_hauls: Aframax fleets / small-ship advantage / moderate volume
      - big_hauls_high_volume: VLCC fleets, big-ship competition, high volume,
        mixed-fleet heavy competition
    """
    return {
        "small_hauls": [
            {
                "name": "SmallFleet_AllAframax_25t",
                "ours": "small",
                "others": "small",
                "trades": 25,
                "auctions": num_auctions,
                "competitive": True,
            },
            {
                "name": "OneSmallUs_vs_VLCC_30t",
                "ours": "small",
                "others": "large",
                "trades": 30,
                "auctions": num_auctions,
                "competitive": True,
            },
            {
                "name": "HalfUsSmall_35t",
                "ours": "small",
                "others": "half",
                "trades": 35,
                "auctions": num_auctions,
                "competitive": True,
            },
        ],
        "big_hauls_high_volume": [
            {
                "name": "LargeFleet_AllVLCC_40t",
                "ours": "large",
                "others": "large",
                "trades": 40,
                "auctions": num_auctions,
                "competitive": True,
            },
            {
                "name": "OneBigUs_vs_Aframax_40t",
                "ours": "large",
                "others": "small",
                "trades": 40,
                "auctions": num_auctions,
                "competitive": True,
            },
            {
                "name": "HalfUsBig_HighVol_60t",
                "ours": "large",
                "others": "half",
                "trades": 60,
                "auctions": num_auctions,
                "competitive": True,
            },
            {
                "name": "Balanced_HighVol_70t",
                "ours": "balanced",
                "others": "balanced",
                "trades": 70,
                "auctions": num_auctions,
                "competitive": True,
            },
        ],
    }


def run_scenario(cfg, seed):
    random.seed(seed)
    np.random.seed(seed)

    entrants = [
        ("Company12", Company12, {}),
        ("Reserve", ReserveCompany, {}),
        ("ArchEnemy165", companies.MyArchEnemy, {"profit_factor": 1.65}),
        ("ArchEnemy120", companies.MyArchEnemy, {"profit_factor": 1.20}),
        ("Scheduler120", companies.TheScheduler, {"profit_factor": 1.20}),
        ("Scheduler150", companies.TheScheduler, {"profit_factor": 1.50}),
    ]
    if cfg.get("competitive"):
        entrants += [
            ("CompCost105", CompetitiveCostBidder, {"markup": 1.05}),
            ("CompCost112", CompetitiveCostBidder, {"markup": 1.12}),
            ("CompCost120", CompetitiveCostBidder, {"markup": 1.20}),
        ]

    builder = environment.get_specification_builder(
        trades_per_occurrence=cfg["trades"],
        num_auctions=cfg["auctions"],
    )

    ours_kind = cfg["ours"]
    others_kind = cfg["others"]
    for i, (name, cls, extra) in enumerate(entrants):
        if i == 0:
            kind = ours_kind
        elif name == "Reserve":
            # Give Reserve the same fleet type as Company12 so idle fuel matches 1:1
            kind = ours_kind
        elif others_kind == "half":
            kind = "large" if i % 2 else "small"
        else:
            kind = others_kind
        builder.add_company(cls.Data(cls, make_fleet(kind), name, **extra))

    with tempfile.TemporaryDirectory() as tmp:
        sim = environment.generate_simulation(
            builder,
            show_detailed_auction_outcome=False,
            output_directory=tmp,
            global_agent_timeout=60,
            info={"name": cfg["name"], "seed": seed},
        )
        me = next(c for c in sim.shipping_companies if c.name == "Company12")
        instrument_company12(me)
        tracker = TradeCostTracker(me)
        sim.register_event_observer(tracker)

        t0 = time.monotonic()
        sim.run()
        wall = time.monotonic() - t0

        path = max(glob.glob(os.path.join(tmp, "metrics_competition_*.json")), key=os.path.getmtime)
        d = json.load(open(path))

    g = d["global_metrics"]
    incomes = {}
    our_metrics = {}
    reserve_fuel = 0.0
    for key, name in d["company_names"].items():
        pay = sum(x["payment"] for a in g["auction_outcomes"] for x in a.get(key, []))
        fuel = d["company_metrics"].get(key, {}).get("fuel_cost", 0.0)
        pen = g["penalty"][key]
        incomes[name] = pay - fuel - pen
        if name == "Company12":
            our_metrics = {
                "payments": pay,
                "fuel": fuel,
                "penalty": pen,
                "won": sum(len(a.get(key, [])) for a in g["auction_outcomes"]),
                "idle_hours": d["company_metrics"].get(key, {}).get("vessel_status_idle", 0.0),
                "laden_hours": d["company_metrics"].get(key, {}).get("vessel_status_laden", 0.0),
                "ballast_hours": d["company_metrics"].get(key, {}).get("vessel_status_ballast", 0.0),
            }
        if name == "Reserve":
            reserve_fuel = fuel

    ranked = sorted(incomes, key=incomes.get, reverse=True)
    rank = ranked.index("Company12") + 1

    # Assemble per-won-trade log combining bid-time diagnostics + realized costs
    per_trade_rows = []
    # Build fulfillment lookup from market_authority
    fulfilled_map = {}
    if me in sim.market_authority.contracts_per_company:
        for c in sim.market_authority.contracts_per_company[me]:
            fulfilled_map[Company12.trade_key(c.trade)] = bool(c.fulfilled)

    for rec in me.won_log:
        t_auc = rec["time"]
        tkey = rec["trade_key"]
        diag = me._diag_bid_details.get((t_auc, tkey), {})
        ts = tracker.trade_stats.get(tkey, {})

        gross_realized = (
            ts.get("ballast_cost", 0.0)
            + ts.get("laden_cost", 0.0)
            + ts.get("load_cost", 0.0)
            + ts.get("unload_cost", 0.0)
            + ts.get("wait_cost", 0.0)
        )
        # Net realized cost above baseline idle fuel: wait events burn idle_consumption
        # (same as baseline idle), so net marginal cost excludes wait_cost.
        net_realized = gross_realized - ts.get("wait_cost", 0.0) - ts.get("idle_credit_realized", 0.0)
        est_cost = rec.get("estimated_cost")
        our_bid = rec.get("our_bid")
        payment = rec.get("payment")
        planned_v = rec.get("planned_vessel")
        actual_v = ts.get("vessel")

        sole_bidder = (
            our_bid is not None
            and payment is not None
            and abs(payment - our_bid) < 1e-4
        )
        per_trade_rows.append(
            {
                "scenario": cfg["name"],
                "auction_time": t_auc,
                "origin": diag.get("origin", tkey[0]),
                "destination": diag.get("destination", tkey[1]),
                "amount": diag.get("amount", tkey[3]),
                "laden_dist": diag.get("laden_dist"),
                "planned_vessel": planned_v,
                "actual_vessel": actual_v,
                "reassigned": (planned_v is not None and actual_v is not None and planned_v != actual_v),
                "planned_cap": diag.get("planned_vessel_cap"),
                "actual_cap": ts.get("vessel_cap"),
                "draft_stops_at_bid": diag.get("draft_stops_on_vessel"),
                "alone_cost_net": diag.get("alone_cost"),
                "draft_cost_gross": diag.get("draft_cost_gross"),
                "idle_credit_est": diag.get("idle_credit"),
                "estimated_cost": est_cost,
                "our_bid": our_bid,
                "payment": payment,
                "sole_bidder": sole_bidder,
                "realized_gross_cost": gross_realized,
                "realized_net_cost": net_realized,
                "realized_ballast_cost": ts.get("ballast_cost", 0.0),
                "realized_laden_cost": ts.get("laden_cost", 0.0),
                "realized_load_unload_cost": ts.get("load_cost", 0.0) + ts.get("unload_cost", 0.0),
                "realized_wait_cost": ts.get("wait_cost", 0.0),
                "realized_ballast_dist": ts.get("ballast_dist", 0.0),
                "planned_ballast_dist": diag.get("planned_ballast_dist_from_cur"),
                "co_loaded": ts.get("co_loaded", False),
                "speed_spikes": ts.get("speed_spikes", 0),
                "max_speed": ts.get("max_speed_seen", 0.0),
                "delivered": ts.get("delivered", False),
                "fulfilled": fulfilled_map.get(tkey, False),
                "cost_err_net": (net_realized - est_cost) if est_cost is not None else None,
                "cost_err_gross": (gross_realized - est_cost) if est_cost is not None else None,
                "net_profit": (payment - net_realized) if payment is not None else None,
                "gross_profit": (payment - gross_realized) if payment is not None else None,
            }
        )

    return {
        "scenario": cfg["name"],
        "ours": ours_kind,
        "others": others_kind,
        "trades_per_occ": cfg["trades"],
        "auctions": cfg["auctions"],
        "wall_sec": wall,
        "rank": rank,
        "n_companies": len(ranked),
        "incomes": incomes,
        "profit_above_reserve": incomes["Company12"] - incomes["Reserve"],
        "reserve_fuel": reserve_fuel,
        "our": our_metrics,
        "unscheduled_count": len(me.unscheduled_log),
        "total_active_cost_tracked": tracker.total_active_cost,
        "total_speed_spike_cost": tracker.total_speed_spike_cost,
        "auction_busy_stats": me._diag_busy_counts,
        "receive_stats": me._diag_receive_info,
        "per_trade": per_trade_rows,
    }


def summarize_suite(suite_name, results):
    print("\n" + "=" * 95)
    print(f"SUITE: {suite_name.upper()}")
    print("=" * 95)
    all_trades = []
    for r in results:
        o = r["our"]
        tr = r["per_trade"]
        all_trades.extend(tr)
        delivered = [t for t in tr if t["delivered"]]
        unfulfilled = [t for t in tr if not t["fulfilled"]]
        reassigned = [t for t in tr if t["reassigned"]]
        coloaded = [t for t in tr if t["co_loaded"]]
        sole = [t for t in tr if t["sole_bidder"]]
        spikes = [t for t in tr if t["speed_spikes"] > 0]
        underest_net = [t for t in delivered if t["cost_err_net"] is not None and t["cost_err_net"] > 1.0]
        losing_net = [t for t in delivered if t["net_profit"] is not None and t["net_profit"] < 0]

        sum_est = sum(t["estimated_cost"] or 0.0 for t in delivered)
        sum_bid = sum(t["our_bid"] or 0.0 for t in delivered)
        sum_pay = sum(t["payment"] or 0.0 for t in delivered)
        sum_real_net = sum(t["realized_net_cost"] for t in delivered)
        sum_real_gross = sum(t["realized_gross_cost"] for t in delivered)

        avg_busy = st.mean(x["busy_vessels"] for x in r["auction_busy_stats"]) if r["auction_busy_stats"] else 0.0
        tot_offered = sum(x["n_trades"] for x in r["auction_busy_stats"])
        tot_bid = sum(x["n_bids"] for x in r["auction_busy_stats"])

        print(
            f"\n[{r['scenario']}] rank {r['rank']}/{r['n_companies']} | "
            f"income={r['incomes']['Company12']:,.0f} | vs_Reserve={r['profit_above_reserve']:+,.0f} | "
            f"won={o['won']} (deliv={len(delivered)}, unfulf={len(unfulfilled)}, pen={o['penalty']:,.0f}) | "
            f"wall={r['wall_sec']:.1f}s"
        )
        top4 = "  ".join(f"{k}={v:,.0f}" for k, v in sorted(r["incomes"].items(), key=lambda kv: -kv[1])[:5])
        print(f"   Top 5: {top4}")
        print(
            f"   Bid rate: {tot_bid}/{tot_offered} ({100*tot_bid/max(1,tot_offered):.1f}%) | "
            f"avg busy ships at inform: {avg_busy:.1f}/9"
        )
        if delivered:
            print(
                f"   Delivered totals: est={sum_est:,.0f} | bid={sum_bid:,.0f} | pay={sum_pay:,.0f} | "
                f"real_net={sum_real_net:,.0f} (ratio real_net/est={sum_real_net/max(1,sum_est):.3f}) | "
                f"real_gross={sum_real_gross:,.0f} (ratio real_gross/est={sum_real_gross/max(1,sum_est):.3f})"
            )
            print(
                f"   Flags: sole_bidder={len(sole)}/{len(tr)} | reassigned={len(reassigned)}/{len(tr)} | "
                f"co_loaded={len(coloaded)}/{len(tr)} | speed_spikes={len(spikes)} (spike_cost={r['total_speed_spike_cost']:,.0f}) | "
                f"underest_net={len(underest_net)}/{len(delivered)} | losing_net={len(losing_net)}/{len(delivered)}"
            )
            # Show top 5 worst cost underestimation trades in this scenario
            worst = sorted(
                delivered,
                key=lambda t: (t["cost_err_net"] if t["cost_err_net"] is not None else -1e9),
                reverse=True,
            )[:5]
            print("   Worst 5 cost overruns (realized_net - estimated):")
            for w in worst:
                print(
                    f"     amt={w['amount']:7,.0f} | plan={w['planned_vessel']} -> act={w['actual_vessel']} "
                    f"| est={w['estimated_cost']:7,.1f} bid={w['our_bid']:7,.1f} pay={w['payment']:7,.1f} "
                    f"| real_net={w['realized_net_cost']:7,.1f} (gross={w['realized_gross_cost']:7,.1f}: "
                    f"bal={w['realized_ballast_cost']:,.0f} lad={w['realized_laden_cost']:,.0f} "
                    f"lu={w['realized_load_unload_cost']:,.0f} wait={w['realized_wait_cost']:,.0f}) "
                    f"| err={w['cost_err_net']:+7,.1f} prof={w['net_profit']:+7,.1f} "
                    f"| co={w['co_loaded']} spk={w['speed_spikes']} sole={w['sole_bidder']}"
                )

    return all_trades


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--auctions", type=int, default=6, help="Number of monthly auctions per run")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out-json", default="benchmark_hauls_results.json")
    ap.add_argument("--out-csv", default="benchmark_won_trades.csv")
    args = ap.parse_args()

    suites = build_suites(args.auctions)
    full_output = {}
    all_rows = []

    for suite_name, cfgs in suites.items():
        suite_results = []
        for cfg in cfgs:
            print(f"Running [{suite_name}] {cfg['name']} ...", flush=True)
            res = run_scenario(cfg, args.seed)
            suite_results.append(res)
        rows = summarize_suite(suite_name, suite_results)
        for row in rows:
            row["suite"] = suite_name
        all_rows.extend(rows)
        full_output[suite_name] = suite_results

    with open(args.out_json, "w") as f:
        json.dump(full_output, f, indent=2, default=str)

    if all_rows:
        fieldnames = list(all_rows[0].keys())
        with open(args.out_csv, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(all_rows)

    print(f"\nSaved detailed results to {args.out_json} and per-trade log to {args.out_csv}")


if __name__ == "__main__":
    main()
