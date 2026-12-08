#
# COMP6203 INTELLIGENT AGENTS — GROUP 12
# MABLE MARITIME SHIPPING AGENT
#

import math
from collections import Counter
from time import monotonic

from mable.cargo_bidding import TradingCompany
from mable.simulation_space.universe import OnJourney
from mable.transport_operation import Bid


# MABLE gives inform() and receive() 60 seconds each and throws the
# result away if they run over. Stop well before that.
INFORM_TIME_BUDGET = 40.0
RECEIVE_TIME_BUDGET = 40.0
# Bid = estimated cost x PROFIT_FACTOR. MABLE runs a reverse second-price
# auction (shipping_market.AuctionMarket: the winner is paid the 2nd-lowest
# bid), so the factor only decides WHICH trades we win, never what we are
# paid. It is a safety margin against cost-estimation error.
# Chosen by local testing (10 games, 13 agents, 40 trades/month): with the
# idle-fuel credit below, 1.10 ranked best of 1.00 / 1.10 / 1.25.
PROFIT_FACTOR = 1.10
# Ships burn idle fuel all year anyway. While a ship sails or loads for a
# trade it does NOT burn that idle fuel, so the true extra cost of the trade
# is (trip fuel - idle fuel it replaces). See standalone_cost().
USE_IDLE_CREDIT = True
# Cap insertion search to the most recent slots to avoid O(n^2) slowdowns
# on busy multi-trade schedules while preserving route quality.
MAX_INSERTION_SLOTS = 8


class Company12(TradingCompany):

    @staticmethod
    def _is_vessel_busy(vessel):
        """
        True if the vessel is currently mid-voyage or has active stops in its
        schedule. Modifying a vessel's schedule while a TravelEvent is in flight
        resets the leg start time in MABLE and causes extreme fuel spikes.
        """
        if isinstance(vessel.location, OnJourney):
            return True
        try:
            return len(vessel.schedule.get_simple_schedule()) > 0
        except Exception:
            return False

    @staticmethod
    def _can_carry(vessel, trade):
        """Fast cargo-type and hold-capacity check before copying schedules."""
        try:
            if trade.cargo_type not in vessel.loadable_cargo_types():
                return False
            if trade.amount > vessel.capacity(trade.cargo_type) + 1e-9:
                return False
            return True
        except Exception:
            return False

    @staticmethod
    def _max_concurrent_trades(schedule):
        """Maximum number of trades simultaneously onboard in `schedule`."""
        cur = 0
        peak = 0
        for action, _ in schedule.get_simple_schedule():
            if action == "PICK_UP":
                cur += 1
                if cur > peak:
                    peak = cur
            else:
                cur = max(0, cur - 1)
        return peak

    @staticmethod
    def _cargo_tier(amount):
        """Partition cargo weights by MABLE vessel class thresholds."""
        if amount <= 100_000.0:
            return "small"
        if amount <= 145_000.0:
            return "medium"
        return "large"

    # DEVELOPER 1 — VESSEL SCHEDULING
    def select_best_vessel(self, trade, deadline=None):
        """
        Compare available free vessels for a cargo in a single pass using
        fuel-optimal net-cost insertion search.

        Returns (best_vessel, estimated_net_cost), or (None, None) if no free
        vessel can take the trade.

        Key invariant (fixes big-haul / mixed-fleet underestimation):
        - Every candidate vessel `v` is scored by
            max(own_standalone_net(v, trade), marginal_net(v, cur -> cand), load_net_floor(v, trade))
          so the standalone floor and idle-fuel credit ALWAYS match the SAME
          vessel `v` that gets booked on `tentative_schedules` — never pricing
          a VLCC haul using an Aframax/Suezmax or nearby rival vessel's cost.
        """
        if not hasattr(self, "tentative_schedules"):
            self.tentative_schedules = {}
        distance_cache = getattr(self, "auction_distance_cache", None)
        if distance_cache is None:
            distance_cache = {}

        best_vessel = None
        best_schedule = None
        minimum_cost = float("inf")

        for vessel in self.fleet:
            if deadline is not None and monotonic() >= deadline:
                break

            if self._is_vessel_busy(vessel):
                continue

            if not self._can_carry(vessel, trade):
                continue

            try:
                current_schedule = self.tentative_schedules.get(vessel, vessel.schedule)
                cur_stops = current_schedule.get_simple_schedule()

                candidate_schedule, marginal_net = self.find_cheapest_trade_insertion(
                    vessel, current_schedule, trade, distance_cache,
                    deadline=deadline, use_net=True, max_concurrent=2,
                )
                if candidate_schedule is None or not math.isfinite(marginal_net):
                    continue

                # Match standalone floor to THIS exact vessel.
                # When current_schedule is empty, candidate_schedule IS the standalone schedule.
                if len(cur_stops) == 0:
                    own_alone_net = marginal_net
                else:
                    own_alone_net = self._vessel_standalone_net_cost(
                        vessel, trade, distance_cache
                    )
                    if own_alone_net is None or not math.isfinite(own_alone_net):
                        continue

                op_time = vessel.get_loading_time(trade.cargo_type, trade.amount)
                load_gross = vessel.get_cost(
                    vessel.get_loading_consumption(op_time)
                    + vessel.get_unloading_consumption(op_time)
                )
                idle_op = (
                    vessel.get_cost(vessel.get_idle_consumption(2.0 * op_time))
                    if getattr(self, "use_idle_credit", USE_IDLE_CREDIT)
                    else 0.0
                )
                load_net_floor = max(1e-6, load_gross - idle_op)

                cost = max(load_net_floor, own_alone_net, float(marginal_net))
                if not math.isfinite(cost):
                    continue
            except Exception:
                continue

            if cost < minimum_cost:
                minimum_cost = cost
                best_vessel = vessel
                best_schedule = candidate_schedule

        if best_vessel is None:
            return None, None

        self.tentative_schedules[best_vessel] = best_schedule
        return best_vessel, minimum_cost

    # Sprint 2 & 3 (full ballast accounting, OnJourney guard, fuel-to-currency conversion)
    # DEVELOPER 2 — COST ESTIMATION & BIDDING
    def calculate_schedule_cost(self, vessel, schedule, distance_cache=None):
        stops = schedule.get_simple_schedule()

        if len(stops) == 0:
            return 0.0

        if distance_cache is None:
            distance_cache = getattr(self, "auction_distance_cache", None)

        current_port = vessel.location
        if isinstance(current_port, OnJourney):
            current_port = current_port.destination

        current_load = sum(
            vessel.current_load(c_type) for c_type in vessel.loadable_cargo_types()
        )
        total_fuel = 0.0

        for action, trade_item in stops:
            if action == "PICK_UP":
                target_port = trade_item.origin_port
            else:
                target_port = trade_item.destination_port

            if distance_cache is not None:
                leg_key = (current_port, target_port)
                sailDist = distance_cache.get(leg_key)
                if sailDist is None:
                    sailDist = self.headquarters.get_network_distance(current_port, target_port)
                    distance_cache[leg_key] = sailDist
            else:
                sailDist = self.headquarters.get_network_distance(current_port, target_port)

            sailTime = vessel.get_travel_time(sailDist)

            if current_load <= 1e-9:
                # Account for 100% ballast fuel to prevent winner's curse on distant pickups
                total_fuel += vessel.get_ballast_consumption(sailTime, vessel.speed)
            else:
                total_fuel += vessel.get_laden_consumption(sailTime, vessel.speed)

            op_time = vessel.get_loading_time(trade_item.cargo_type, trade_item.amount)

            if action == "PICK_UP":
                total_fuel += vessel.get_loading_consumption(op_time)
                current_load += trade_item.amount
            else:
                total_fuel += vessel.get_unloading_consumption(op_time)
                current_load -= trade_item.amount

            current_port = target_port

        # Convert tonnes of fuel to currency so bids remain accurate at any fuel price
        return vessel.get_cost(total_fuel)

    def _work_hours(self, vessel, schedule, distance_cache=None):
        """Hours the vessel spends sailing, loading and unloading in `schedule`."""
        cache = distance_cache if distance_cache is not None else {}
        port = vessel.location
        if isinstance(port, OnJourney):
            port = port.destination
        hours = 0.0
        for action, item in schedule.get_simple_schedule():
            target = item.origin_port if action == "PICK_UP" else item.destination_port
            key = (port, target)
            if key not in cache:
                cache[key] = self.headquarters.get_network_distance(port, target)
            hours += vessel.get_travel_time(cache[key])
            hours += vessel.get_loading_time(item.cargo_type, item.amount)
            port = target
        return hours

    def idle_credit(self, vessel, schedule, distance_cache=None):
        """Cost of the idle fuel the vessel would otherwise burn during this work."""
        if not getattr(self, "use_idle_credit", USE_IDLE_CREDIT):
            return 0.0
        try:
            hours = self._work_hours(vessel, schedule, distance_cache)
            return vessel.get_cost(vessel.get_idle_consumption(hours))
        except Exception:
            return 0.0

    def calculate_net_schedule_cost(self, vessel, schedule, distance_cache=None):
        """
        Net operating cost of `schedule` above baseline idle fuel:
            gross_schedule_fuel_cost - idle_fuel_replaced_by_work_hours.
        """
        gross = self.calculate_schedule_cost(vessel, schedule, distance_cache)
        credit = self.idle_credit(vessel, schedule, distance_cache)
        return gross - credit

    def _vessel_standalone_net_cost(self, vessel, trade, distance_cache=None):
        """
        Net cost of carrying `trade` alone on THIS specific `vessel`, starting
        from its real position and committed schedule. Returns None if infeasible.
        """
        if not self._can_carry(vessel, trade):
            return None
        try:
            schedule = vessel.schedule.copy()
            schedule.add_transportation(trade)
            if not schedule.verify_schedule():
                return None
            cost = self.calculate_net_schedule_cost(vessel, schedule, distance_cache)
            return cost if math.isfinite(cost) else None
        except Exception:
            return None

    def standalone_cost(self, trade, deadline=None):
        """
        Cost of carrying `trade` on its own: the cheapest FREE vessel, starting
        from its real position with its real (committed) schedule.
        Returns (net_cost, idle_credit) for the best vessel, or (None, 0.0).
        """
        cache = getattr(self, "auction_distance_cache", None)
        if cache is None:
            cache = {}
        best = None
        best_credit = 0.0
        for vessel in self.fleet:
            if deadline is not None and monotonic() >= deadline:
                break
            if self._is_vessel_busy(vessel):
                continue
            if not self._can_carry(vessel, trade):
                continue
            try:
                schedule = vessel.schedule.copy()
                schedule.add_transportation(trade)
                if not schedule.verify_schedule():
                    continue
                credit = self.idle_credit(vessel, schedule, cache)
                cost = self.calculate_schedule_cost(vessel, schedule, cache) - credit
            except Exception:
                continue
            if math.isfinite(cost) and (best is None or cost < best):
                best, best_credit = cost, credit
        return best, best_credit

    def _adaptive_profit_factor(self, trade):
        """
        Use Vickrey-safe base PROFIT_FACTOR (1.10) in all competitive markets.
        Only when live auction history proves an uncontested monopoly in this
        cargo-size tier (0 rival wins, 0 lost bids, >=85% sole-bidder wins),
        gently step up the markup since MABLE pays a sole bidder its own bid.
        Immediately reverts to base factor if any rival ever wins in the tier.
        """
        base = getattr(self, "profit_factor", PROFIT_FACTOR)
        records = getattr(self, "market_records", None)
        if not records:
            return base

        tier = self._cargo_tier(float(trade.amount))
        our_name = getattr(self, "name", None)
        rival_wins = 0
        our_wins = 0
        our_sole_wins = 0
        our_losses = 0

        for rec in records:
            try:
                if self._cargo_tier(float(rec["amount"])) != tier:
                    continue
            except Exception:
                continue
            winner = rec.get("winner")
            if rec.get("we_won"):
                our_wins += 1
                ob = rec.get("our_bid")
                pay = rec.get("payment")
                if ob is not None and pay is not None and abs(pay - ob) <= max(1e-3, 1e-4 * ob):
                    our_sole_wins += 1
            else:
                if winner is not None and winner != our_name:
                    rival_wins += 1
                if rec.get("our_bid") is not None:
                    our_losses += 1

        if rival_wins > 0 or our_losses > 0 or our_wins < 2:
            return base

        sole_rate = our_sole_wins / our_wins
        if sole_rate < 0.85:
            return base

        # Empirically verified monopoly tier: ramp cautiously up to 1.85x
        if our_sole_wins >= 6:
            return max(base, 1.85)
        if our_sole_wins >= 4:
            return max(base, 1.55)
        return max(base, 1.35)

    # Sprint 3 — Second-price (Vickrey) bidding
    def calculate_bid(self, trade, estimated_cost):
        """
        Bid = estimated cost x adaptive factor (base PROFIT_FACTOR = 1.10 in
        competitive tiers; gently stepped up only in empirically verified
        monopoly tiers where MABLE pays a sole bidder its own bid).
        """
        if estimated_cost is None or not math.isfinite(estimated_cost) or estimated_cost <= 0:
            return None
        return estimated_cost * self._adaptive_profit_factor(trade)

    # DEVELOPER 3 — CARGO INSERTION SEARCH
    def _collect_slots(self, original_route):
        """
        Ask MABLE where new stops can go in the current schedule. Return None if it
        cannot provide those positions.
        """

        try:
            slot_sequence = original_route.get_insertion_points()

            if slot_sequence is None:
                return None

            return list(slot_sequence)

        except (AttributeError, TypeError, ValueError, RuntimeError):
            return None

    def _ordered_slot_pairs(self, slot_sequence):
        """
        Try each possible pickup position with the same or a later drop-off position.
        Produce one pair at a time so the whole list does not have to be stored.
        """

        for pickup_order, loading_slot in enumerate(slot_sequence):
            for unloading_slot in slot_sequence[pickup_order:]:
                yield loading_slot, unloading_slot

    def _attempt_placement(
        self, original_route, shipment, loading_slot, unloading_slot
    ):
        """
        Try the pickup and drop-off on a copy of the schedule. Keep the copy only if
        MABLE confirms that it meets the timing and cargo constraints.
        """

        try:
            route_variant = original_route.copy()

            # MABLE Lab 2 uses positional arguments.
            route_variant.add_transportation(shipment, loading_slot, unloading_slot)

            # Check both timing and cargo constraints.
            if not route_variant.verify_schedule():
                return None

            return route_variant

        except (
            AttributeError,
            TypeError,
            ValueError,
            RuntimeError,
            IndexError,
        ):

            return None

    def _finish_time(self, route_variant):
        """
        Ask MABLE when the proposed schedule will finish. Treat missing or invalid
        estimates as unavailable.
        """
        try:
            completion_value = float(route_variant.completion_time())

            if math.isfinite(completion_value) and completion_value >= 0:
                return completion_value

        except (AttributeError, TypeError, ValueError, RuntimeError, OverflowError):
            pass

        return None

    def _append_as_fallback(self, original_route, shipment):
        """
        Try putting the new pickup and delivery after the vessel's existing jobs. Use a
        copy of the schedule and keep it only if MABLE accepts it.
        """

        try:
            backup_route = original_route.copy()

            # Supplying only the shipment appends it.
            backup_route.add_transportation(shipment)

            if backup_route.verify_schedule():
                return backup_route

        except (AttributeError, TypeError, ValueError, RuntimeError):
            pass

        return None

    def find_best_trade_insertion(self, vessel_schedule, cargo, deadline=None):
        """
        Try fitting the new pickup and delivery between the vessel's existing stops,
        using a fresh copy of the schedule each time. Prefer the valid schedule that
        finishes earliest. If the search produces no usable choice, try adding the job
        at the end. The vessel's actual schedule stays untouched during the search.
        """

        preferred_route = None
        lowest_duration = float("inf")

        available_slots = self._collect_slots(vessel_schedule)

        # Missing insertion information should not
        # prevent the normal append fallback.
        if available_slots is None:
            available_slots = []

        for loading_slot, unloading_slot in self._ordered_slot_pairs(available_slots):
            if deadline is not None and monotonic() >= deadline:
                break

            proposed_variant = self._attempt_placement(
                vessel_schedule, cargo, loading_slot, unloading_slot
            )

            if proposed_variant is None:
                continue

            # preserve the first valid schedule in case
            # completion_time() is unavailable.
            if preferred_route is None:
                preferred_route = proposed_variant

            estimated_duration = self._finish_time(proposed_variant)

            if estimated_duration is None:
                continue

            # the shortest valid schedule becomes
            # the current best option.
            if estimated_duration < lowest_duration:
                lowest_duration = estimated_duration
                preferred_route = proposed_variant

        if preferred_route is None:
            preferred_route = self._append_as_fallback(vessel_schedule, cargo)

        return preferred_route

    def find_cheapest_trade_insertion(
        self, vessel, vessel_schedule, cargo, distance_cache=None, deadline=None,
        use_net=False, max_slots=MAX_INSERTION_SLOTS, max_concurrent=None,
    ):
        """
        Find the feasible pickup/drop-off insertion with the lowest marginal
        fuel cost (gross or net above idle, using completion_time as tie-breaker),
        capped to the most recent `max_slots` insertion points (or uncapped if None).
        If `max_concurrent` is set, rejects insertions with more than that many
        simultaneously onboard trades (prevents fragile 3+ way co-loading stacks
        that trigger MABLE's zero-tolerance float rounding in CargoContainer).
        """
        available_slots = self._collect_slots(vessel_schedule)
        if available_slots is None:
            available_slots = []
        if max_slots is not None and len(available_slots) > max_slots:
            available_slots = available_slots[-max_slots:]

        cost_fn = (
            self.calculate_net_schedule_cost if use_net else self.calculate_schedule_cost
        )
        base_cost = cost_fn(vessel, vessel_schedule, distance_cache)
        best_route = None
        best_added_cost = float("inf")
        best_finish = float("inf")

        for loading_slot, unloading_slot in self._ordered_slot_pairs(available_slots):
            if deadline is not None and monotonic() >= deadline:
                break
            variant = self._attempt_placement(
                vessel_schedule, cargo, loading_slot, unloading_slot
            )
            if variant is None:
                continue
            if max_concurrent is not None and self._max_concurrent_trades(variant) > max_concurrent:
                continue
            added_cost = cost_fn(vessel, variant, distance_cache) - base_cost
            finish = self._finish_time(variant)
            finish_val = finish if finish is not None else float("inf")
            if (added_cost < best_added_cost - 1e-6) or (
                abs(added_cost - best_added_cost) <= 1e-6 and finish_val < best_finish
            ):
                best_added_cost = added_cost
                best_finish = finish_val
                best_route = variant

        if best_route is None:
            fallback = self._append_as_fallback(vessel_schedule, cargo)
            if fallback is not None and (
                max_concurrent is None or self._max_concurrent_trades(fallback) <= max_concurrent
            ):
                best_route = fallback
                best_added_cost = cost_fn(vessel, fallback, distance_cache) - base_cost

        return best_route, best_added_cost

    def build_profit_insertion_plan(
        self, won_trades, existing_schedules, payments_by_trade, score_schedule,
        search_deadline, opening_rank, rank_by_cost=False,
    ):
        """Build one trial, choosing the best feasible insertion at each step."""
        drafts = {}
        unplaced = list(won_trades)
        while unplaced:
            moves = []
            for trade in unplaced:
                for vessel, existing_schedule in existing_schedules.items():
                    if monotonic() >= search_deadline:
                        return None
                    if not self._can_carry(vessel, trade):
                        continue
                    current = drafts.get(vessel, existing_schedule)
                    current_cost = score_schedule(vessel, current)
                    best_schedule = None
                    lowest_added_cost = float("inf")
                    slots = self._collect_slots(current) or []
                    if len(slots) > MAX_INSERTION_SLOTS:
                        slots = slots[-MAX_INSERTION_SLOTS:]
                    for pickup, dropoff in self._ordered_slot_pairs(slots):
                        if monotonic() >= search_deadline:
                            return None
                        candidate = self._attempt_placement(current, trade, pickup, dropoff)
                        if candidate is None:
                            continue
                        added_cost = score_schedule(vessel, candidate) - current_cost
                        if added_cost < lowest_added_cost:
                            lowest_added_cost = added_cost
                            best_schedule = candidate
                    if best_schedule is not None:
                        if rank_by_cost:
                            score = -lowest_added_cost
                        else:
                            score = payments_by_trade.get(trade, 0.0) - lowest_added_cost
                        moves.append((score, trade, vessel, best_schedule))

            if len(moves) <= opening_rank:
                return None
            moves.sort(key=lambda move: move[0], reverse=True)
            _, trade, vessel, schedule = moves[opening_rank]
            drafts[vessel] = schedule
            unplaced.remove(trade)
            opening_rank = 0

        return drafts

    def _relocate_local_search(
        self, plan, won_trades, existing_schedules, score_schedule, distance_cache, search_deadline
    ):
        """
        Bounded 1-opt relocation pass across initially-free vessels: tries moving
        each won trade to any other free vessel when it strictly lowers total
        fleet net fuel cost.
        """
        free_vessels = [
            v for v, sched in existing_schedules.items()
            if len(sched.get_simple_schedule()) == 0
        ]
        if len(free_vessels) < 2:
            return plan

        won_set = set(won_trades)
        current_plan = dict(plan)
        vessel_trades = {
            v: [t for t in current_plan.get(v, existing_schedules[v]).get_scheduled_trades() if t in won_set]
            for v in free_vessels
        }

        improved = True
        while improved and monotonic() < search_deadline:
            improved = False
            for v_from in free_vessels:
                if monotonic() >= search_deadline:
                    break
                trades_from = list(vessel_trades[v_from])
                for trade in trades_from:
                    if monotonic() >= search_deadline:
                        break
                    # Rebuild v_from schedule without `trade`
                    remaining_from = [t for t in trades_from if t is not trade]
                    rebuilt_from = existing_schedules[v_from].copy()
                    ok_from = True
                    for t_keep in remaining_from:
                        rebuilt_from, _ = self.find_cheapest_trade_insertion(
                            v_from, rebuilt_from, t_keep, distance_cache,
                            deadline=search_deadline, use_net=True,
                        )
                        if rebuilt_from is None:
                            ok_from = False
                            break
                    if not ok_from:
                        continue

                    old_from_sched = current_plan.get(v_from, existing_schedules[v_from])
                    old_from_cost = score_schedule(v_from, old_from_sched)
                    new_from_cost = score_schedule(v_from, rebuilt_from)
                    savings_from = old_from_cost - new_from_cost

                    best_v_to = None
                    best_to_sched = None
                    best_delta = -1e-4

                    for v_to in free_vessels:
                        if v_to is v_from or monotonic() >= search_deadline:
                            continue
                        if not self._can_carry(v_to, trade):
                            continue
                        old_to_sched = current_plan.get(v_to, existing_schedules[v_to])
                        cand_to, added_to = self.find_cheapest_trade_insertion(
                            v_to, old_to_sched, trade, distance_cache,
                            deadline=search_deadline, use_net=True,
                        )
                        if cand_to is None:
                            continue
                        net_delta = added_to - savings_from
                        if net_delta < best_delta:
                            best_delta = net_delta
                            best_v_to = v_to
                            best_to_sched = cand_to

                    if best_v_to is not None:
                        current_plan[v_from] = rebuilt_from
                        current_plan[best_v_to] = best_to_sched
                        vessel_trades[v_from] = remaining_from
                        vessel_trades[best_v_to].append(trade)
                        trades_from = list(remaining_from)
                        improved = True
                        break

        return current_plan

    def optimise_routes(
        self, proposed_schedules, won_trades=None, *, payments_by_trade=None, deadline=None
    ):
        """
        Compare initial assignment with bounded net-cost & profit-ranked
        insertion trials plus 1-opt cross-vessel relocation local search.
        """
        won_trades = list(won_trades or ())
        if not won_trades:
            return proposed_schedules

        now = monotonic()
        if deadline is not None:
            budget = min(8.0, max(0.0, deadline - now - 5.0))
            if budget <= 0.2:
                return proposed_schedules
        else:
            budget = 6.0
        search_deadline = now + budget

        # Only optimise over free vessels (or vessels already modified in proposed_schedules)
        # so untouched en-route vessels never have their active TravelEvent disrupted.
        eligible_fleet = [
            vessel for vessel in self.fleet
            if (not self._is_vessel_busy(vessel)) or (vessel in proposed_schedules)
        ]
        existing_schedules = {vessel: vessel.schedule for vessel in eligible_fleet}
        distance_cache = getattr(self, "auction_distance_cache", None)
        if distance_cache is None:
            distance_cache = {}
        payments_by_trade = payments_by_trade or {}

        def score_schedule(vessel, schedule):
            return self.calculate_net_schedule_cost(vessel, schedule, distance_cache)

        def fleet_cost(plan):
            return sum(
                score_schedule(vessel, plan.get(vessel, existing_schedule))
                for vessel, existing_schedule in existing_schedules.items()
            )

        def scheduled_deliveries(plan):
            return Counter(
                trade
                for vessel, existing_schedule in existing_schedules.items()
                for trade in plan.get(vessel, existing_schedule).get_scheduled_trades()
            )

        required = scheduled_deliveries({})
        required.update(won_trades)
        baseline_complete = scheduled_deliveries(proposed_schedules) == required
        best_plan = proposed_schedules
        best_cost = fleet_cost(proposed_schedules) if baseline_complete else float("inf")

        trials = [
            (0, True),   # Lowest marginal net cost first (pure fuel minimisation)
            (0, False),  # Profit-ranked opening 0
            (1, False),  # Profit-ranked opening 1
            (2, False),  # Profit-ranked opening 2
        ]
        for opening_rank, rank_by_cost in trials:
            if monotonic() >= search_deadline:
                break
            candidate = self.build_profit_insertion_plan(
                won_trades, existing_schedules, payments_by_trade, score_schedule,
                search_deadline, opening_rank, rank_by_cost=rank_by_cost,
            )
            if candidate is None or scheduled_deliveries(candidate) != required:
                continue

            candidate_cost = fleet_cost(candidate)
            if candidate_cost < best_cost - 1e-6:
                best_plan = candidate
                best_cost = candidate_cost

        # 1-opt relocation polish on the best complete plan
        if monotonic() < search_deadline and scheduled_deliveries(best_plan) == required:
            relocated = self._relocate_local_search(
                best_plan, won_trades, existing_schedules, score_schedule,
                distance_cache, search_deadline,
            )
            if relocated is not None and scheduled_deliveries(relocated) == required:
                reloc_cost = fleet_cost(relocated)
                if reloc_cost < best_cost - 1e-6:
                    best_plan = relocated
                    best_cost = reloc_cost

        return best_plan

    def _order_trades_for_bidding(self, trades):
        """
        Prioritise trades with the lowest empty-ballast-to-laden ratio on our
        best capacity-compatible free vessel so well-positioned trades reserve
        slots first.
        """
        cache = getattr(self, "auction_distance_cache", {})
        scored = []
        for idx, trade in enumerate(trades):
            best_ratio = float("inf")
            for vessel in self.fleet:
                if self._is_vessel_busy(vessel):
                    continue
                if not self._can_carry(vessel, trade):
                    continue
                start_port = vessel.location
                k1 = (start_port, trade.origin_port)
                if k1 not in cache:
                    cache[k1] = self.headquarters.get_network_distance(start_port, trade.origin_port)
                k2 = (trade.origin_port, trade.destination_port)
                if k2 not in cache:
                    cache[k2] = self.headquarters.get_network_distance(trade.origin_port, trade.destination_port)
                bal_t = vessel.get_travel_time(cache[k1])
                lad_t = vessel.get_travel_time(cache[k2])
                bal_cost = vessel.get_cost(vessel.get_ballast_consumption(bal_t, vessel.speed))
                lad_cost = vessel.get_cost(vessel.get_laden_consumption(lad_t, vessel.speed))
                ratio = bal_cost / max(1.0, lad_cost)
                if ratio < best_ratio:
                    best_ratio = ratio
            scored.append((best_ratio, idx, trade))
        scored.sort(key=lambda item: (item[0], item[1]))
        return [trade for _, _, trade in scored]

    # DEVELOPER 3 — BIDDING AND SCHEDULING INTEGRATION
    def build_bids_with_tentative_schedules(self, trades, deadline=None):
        """
        Look at trades in order of how well they fit the fleet's planned positions. For
        each trade, find the cheapest risk-safe free vessel (matched standalone floor
        and net marginal cost on the SAME vessel), reserve it on a draft schedule,
        and price the bid. Skip infeasible trades and stop when the time budget runs out.
        """
        if deadline is None:
            deadline = monotonic() + INFORM_TIME_BUDGET

        bids = []
        self.my_last_bids = {}
        self.my_last_costs = {}
        self.planned_vessel = {}
        self.bid_order = {}
        self.auction_distance_cache = {}

        try:
            self.tentative_schedules = {
                vessel: vessel.schedule.copy() for vessel in self.fleet
            }
        except Exception:
            self.tentative_schedules = {}

        try:
            ordered_trades = self._order_trades_for_bidding(trades)
        except Exception:
            ordered_trades = list(trades)

        for trade in ordered_trades:
            if monotonic() >= deadline:
                break

            try:
                vessel, estimated_cost = self.select_best_vessel(trade, deadline=deadline)
                if vessel is None or estimated_cost is None:
                    continue

                bid_amount = self.calculate_bid(trade, estimated_cost)
                if bid_amount is None:
                    continue

                bid_amount = float(bid_amount)
                if not math.isfinite(bid_amount) or bid_amount < 0:
                    continue

                bids.append(Bid(amount=bid_amount, trade=trade))
                key = self.trade_key(trade)
                self.my_last_bids[key] = bid_amount
                self.planned_vessel[key] = vessel
                self.bid_order[key] = len(self.bid_order)
                self.my_last_costs[key] = estimated_cost
            except Exception:
                continue

        return bids

    def evaluate_future_trades(self, future_trades):
        """Sprint 3: rank ports by the amount of cargo leaving next month."""
        outbound_volume = {}  # Keep one cargo total for each departure port.
        for trade in future_trades:  # Read the upcoming cargoes supplied by pre_inform().
            port = trade.origin_port  # Cargo leaves from its origin port.
            outbound_volume[port] = (
                outbound_volume.get(port, 0.0) + trade.amount
            )  # Add this cargo's amount to the port's running total.

        return dict(
            sorted(outbound_volume.items(), key=lambda item: item[1], reverse=True)
        )  # Put the busiest ports first so bidding can look up a destination's score.

    # DEVELOPER 4 — MABLE INTEGRATION

    def __init__(self, fleet, name):
        super().__init__(fleet, name)
        self.future_trades = []
        self.next_auction_time = None
        self.future_opportunity_scores = {}
        self.auction_history = []
        self.my_last_bids = {}
        self.market_records = []
        self.tentative_schedules = {}
        self.planned_vessel = {}
        self.bid_order = {}
        self.auction_distance_cache = {}
        self.my_last_costs = {}
        # For evaluation/report: one record per won trade
        # (estimated cost, our bid, payment) and any won trade we failed to schedule.
        self.won_log = []
        self.unscheduled_log = []

    def record_auction_outcome(self, auction_ledger):
        """
        Turn one auction ledger into flat records for bidding analysis.
        """
        if not hasattr(self, "market_records"):
            self.market_records = []
        our_bids = dict(getattr(self, "my_last_bids", {}) or {})
        our_name = getattr(self, "name", None)

        def port_name(port):
            return getattr(port, "name", str(port))

        new_records = []
        seen_keys = set()

        for company_name, contracts in dict(auction_ledger).items():
            for contract in contracts or ():
                try:
                    trade = contract.trade
                    key = self.trade_key(trade)
                    payment = float(contract.payment)
                    our_bid = our_bids.get(key)

                    bid_gap = bid_ratio = None
                    if our_bid is not None:
                        bid_gap = our_bid - payment
                        if payment > 0:
                            bid_ratio = our_bid / payment

                    new_records.append({
                        "trade_key": key,
                        "trade_time": getattr(trade, "time", None),
                        "origin": port_name(trade.origin_port),
                        "destination": port_name(trade.destination_port),
                        "cargo_type": trade.cargo_type,
                        "amount": float(trade.amount),
                        "winner": company_name,
                        "payment": payment,
                        "our_bid": our_bid,
                        "we_won": company_name == our_name,
                        "bid_gap": bid_gap,
                        "bid_ratio": bid_ratio,
                    })
                    seen_keys.add(key)
                except Exception:
                    pass

        for key, our_bid in our_bids.items():
            if key in seen_keys:
                continue
            origin, destination, cargo_type, amount, _ = key
            new_records.append({
                "trade_key": key,
                "trade_time": None,
                "origin": origin,
                "destination": destination,
                "cargo_type": cargo_type,
                "amount": amount,
                "winner": None,
                "payment": None,
                "our_bid": our_bid,
                "we_won": False,
                "bid_gap": None,
                "bid_ratio": None,
            })

        self.market_records.extend(new_records)
        return new_records

    @staticmethod
    def trade_key(trade):
        """
        Stable, hashable key for matching a trade between inform() and receive().
        """
        def port_name(port):
            return getattr(port, "name", str(port))

        time_window = getattr(trade, "time_window", None)
        return (
            port_name(trade.origin_port),
            port_name(trade.destination_port),
            trade.cargo_type,
            round(float(trade.amount), 6),
            tuple(time_window) if time_window is not None else None,
        )

    def pre_inform(self, trades, time):
        """
        Receive advance notice of future auctions.

        Integrate future-planning functionality.
        Never raises: a failure here only loses the future scores.
        """
        self.future_trades = trades
        self.next_auction_time = time

        try:
            self.future_opportunity_scores = self.evaluate_future_trades(trades)
        except Exception:
            self.future_opportunity_scores = {}

    def inform(self, trades, *args, **kwargs):
        """
        Receive the current auction's cargoes and return bids within the time budget.
        """
        deadline = monotonic() + INFORM_TIME_BUDGET
        return self.build_bids_with_tentative_schedules(trades, deadline=deadline)

    def receive(self, contracts, auction_ledger=None, *args, **kwargs):
        """
        Process won contracts.

        Crash-proof two-stage commit:
        1. Build a safe schedule trying bid-time planned vessels first (with
           MABLE first-fit fallback) and apply it immediately to avoid penalties.
        2. If time remains within RECEIVE_TIME_BUDGET, run Sprint 3 profit-based
           route optimisation and overwrite the plan if improved.
        """
        deadline = monotonic() + RECEIVE_TIME_BUDGET

        try:
            if auction_ledger is not None:
                self.auction_history.append(auction_ledger)
                self.record_auction_outcome(auction_ledger)
        except Exception:
            pass

        try:
            won_trades = [contract.trade for contract in contracts]
        except Exception:
            return

        if not won_trades:
            return

        for contract in contracts:
            try:
                key = self.trade_key(contract.trade)
                self.won_log.append({
                    "time": self.headquarters.current_time,
                    "trade_key": key,
                    "estimated_cost": self.my_last_costs.get(key),
                    "our_bid": self.my_last_bids.get(key),
                    "payment": float(contract.payment),
                    "planned_vessel": getattr(self.planned_vessel.get(key), "name", None),
                })
            except Exception:
                pass

        # Step 1: build a safe plan (trying planned vessels first) and apply immediately.
        try:
            proposed_schedules = self._assign_won_trades(won_trades, deadline)
        except Exception:
            proposed_schedules = self._mable_first_fit(won_trades)

        if not proposed_schedules:
            proposed_schedules = self._mable_first_fit(won_trades)

        if not proposed_schedules:
            return

        self._safe_apply_schedules(proposed_schedules)

        # Step 2: improve the plan with net-cost & profit-ranked route optimisation if time remains.
        if monotonic() < deadline:
            try:
                final_schedules = self.optimise_routes(
                    proposed_schedules,
                    won_trades,
                    payments_by_trade={contract.trade: contract.payment for contract in contracts},
                    deadline=deadline,
                )
            except Exception:
                final_schedules = proposed_schedules

            if final_schedules and final_schedules is not proposed_schedules:
                self._safe_apply_schedules(final_schedules)
                proposed_schedules = final_schedules

        # Record any won trade that is in no schedule (it will be a penalty).
        try:
            scheduled = set()
            for vessel in self.fleet:
                schedule = proposed_schedules.get(vessel, vessel.schedule)
                scheduled.update(schedule.get_scheduled_trades())
            for trade in won_trades:
                if trade not in scheduled:
                    self.unscheduled_log.append(self.trade_key(trade))
        except Exception:
            pass

    # ----------------------------------------------
    # receive() helpers
    # ----------------------------------------------

    def _assign_won_trades(self, won_trades, deadline):
        """
        Assign won trades cleanly with a completeness-first guarantee:
        1. Try minimum-marginal-net-cost assignment across all free vessels.
        2. If any won trade was stranded by greedy reassignment, also build a
           bid-time planned-vessel-first replay (which mirrors the feasible
           tentative_schedules packing from inform()) and keep whichever plan
           schedules strictly more trades (breaking ties by lower fleet net cost).
        3. Touch busy en-route vessels only as a last resort to avoid penalties.
        """
        planned_vessels = getattr(self, "planned_vessel", {}) or {}
        bid_order = getattr(self, "bid_order", {}) or {}
        distance_cache = getattr(self, "auction_distance_cache", None)
        if distance_cache is None:
            distance_cache = {}

        def _order_key(item):
            idx, tr = item
            try:
                return (bid_order.get(self.trade_key(tr), float("inf")), idx)
            except Exception:
                return (float("inf"), idx)

        ordered_won_trades = [tr for _, tr in sorted(enumerate(won_trades), key=_order_key)]
        free_vessels = [v for v in self.fleet if not self._is_vessel_busy(v)]
        busy_vessels = [v for v in self.fleet if self._is_vessel_busy(v)]

        def _count_placed(plan):
            placed = set()
            for v in self.fleet:
                sched = plan.get(v, v.schedule)
                placed.update(sched.get_scheduled_trades())
            return sum(1 for tr in won_trades if tr in placed)

        def _plan_net_cost(plan):
            return sum(
                self.calculate_net_schedule_cost(v, plan.get(v, v.schedule), distance_cache)
                for v in self.fleet
                if (not self._is_vessel_busy(v)) or (v in plan)
            )

        def _best_on_pool(proposed, trade, pool, planned, max_slots):
            best_v = None
            best_sched = None
            best_cost = float("inf")
            for vessel in pool:
                if not self._can_carry(vessel, trade):
                    continue
                try:
                    current_schedule = proposed.get(vessel, vessel.schedule)
                    if monotonic() < deadline:
                        cand, added = self.find_cheapest_trade_insertion(
                            vessel, current_schedule, trade, distance_cache,
                            deadline=deadline, use_net=True, max_slots=max_slots,
                        )
                    else:
                        cand = self._append_as_fallback(current_schedule, trade)
                        added = (
                            self.calculate_net_schedule_cost(vessel, cand, distance_cache)
                            - self.calculate_net_schedule_cost(vessel, current_schedule, distance_cache)
                            if cand is not None
                            else float("inf")
                        )
                    if cand is None or not math.isfinite(added):
                        continue
                    is_better = (added < best_cost - 1e-6) or (
                        abs(added - best_cost) <= 1e-6 and vessel is planned
                    )
                    if is_better:
                        best_cost = added
                        best_v = vessel
                        best_sched = cand
                except Exception:
                    continue
            return best_v, best_sched

        def _build_min_cost_plan():
            proposed = {}
            for trade in ordered_won_trades:
                try:
                    planned = planned_vessels.get(self.trade_key(trade))
                except Exception:
                    planned = None
                best_v, best_sched = _best_on_pool(
                    proposed, trade, free_vessels, planned, MAX_INSERTION_SLOTS
                )
                if best_v is None and monotonic() < deadline:
                    best_v, best_sched = _best_on_pool(
                        proposed, trade, free_vessels, planned, None
                    )
                if best_v is None and busy_vessels:
                    best_v, best_sched = _best_on_pool(
                        proposed, trade, busy_vessels, planned, MAX_INSERTION_SLOTS
                    )
                    if best_v is None and monotonic() < deadline:
                        best_v, best_sched = _best_on_pool(
                            proposed, trade, busy_vessels, planned, None
                        )
                if best_v is not None and best_sched is not None:
                    proposed[best_v] = best_sched
            return proposed

        def _build_planned_replay_plan():
            proposed = {}
            for trade in ordered_won_trades:
                try:
                    planned = planned_vessels.get(self.trade_key(trade))
                except Exception:
                    planned = None
                placed_here = False
                # Try bid-time planned vessel first (fast, then uncapped)
                if planned is not None and self._can_carry(planned, trade):
                    try:
                        cur = proposed.get(planned, planned.schedule)
                        cand, _ = self.find_cheapest_trade_insertion(
                            planned, cur, trade, distance_cache,
                            deadline=deadline, use_net=True, max_slots=MAX_INSERTION_SLOTS,
                        )
                        if cand is None and monotonic() < deadline:
                            cand, _ = self.find_cheapest_trade_insertion(
                                planned, cur, trade, distance_cache,
                                deadline=deadline, use_net=True, max_slots=None,
                            )
                        if cand is not None:
                            proposed[planned] = cand
                            placed_here = True
                    except Exception:
                        pass
                if placed_here:
                    continue
                other_free = [v for v in free_vessels if v is not planned]
                best_v, best_sched = _best_on_pool(
                    proposed, trade, other_free, planned, MAX_INSERTION_SLOTS
                )
                if best_v is None and monotonic() < deadline:
                    best_v, best_sched = _best_on_pool(
                        proposed, trade, other_free, planned, None
                    )
                if best_v is None and busy_vessels:
                    best_v, best_sched = _best_on_pool(
                        proposed, trade, busy_vessels, planned, MAX_INSERTION_SLOTS
                    )
                    if best_v is None and monotonic() < deadline:
                        best_v, best_sched = _best_on_pool(
                            proposed, trade, busy_vessels, planned, None
                        )
                if best_v is not None and best_sched is not None:
                    proposed[best_v] = best_sched
            return proposed

        def _build_ordered_plan(trade_sequence, use_earliest_finish=False):
            proposed = {}
            for trade in trade_sequence:
                try:
                    planned = planned_vessels.get(self.trade_key(trade))
                except Exception:
                    planned = None
                best_v = None
                best_sched = None
                best_metric = float("inf")
                for pool in (free_vessels, busy_vessels):
                    for vessel in pool:
                        if not self._can_carry(vessel, trade):
                            continue
                        try:
                            cur = proposed.get(vessel, vessel.schedule)
                            if use_earliest_finish:
                                cand = self.find_best_trade_insertion(
                                    cur, trade, deadline=deadline
                                )
                                if cand is None:
                                    continue
                                metric = self._finish_time(cand)
                                if metric is None:
                                    metric = self.calculate_net_schedule_cost(vessel, cand, distance_cache)
                            else:
                                cand, metric = self.find_cheapest_trade_insertion(
                                    vessel, cur, trade, distance_cache,
                                    deadline=deadline, use_net=True, max_slots=None,
                                )
                            if cand is None or not math.isfinite(metric):
                                continue
                            if metric < best_metric - 1e-6 or (
                                abs(metric - best_metric) <= 1e-6 and vessel is planned
                            ):
                                best_metric = metric
                                best_v = vessel
                                best_sched = cand
                        except Exception:
                            continue
                    if best_v is not None:
                        break
                if best_v is not None and best_sched is not None:
                    proposed[best_v] = best_sched
            return proposed

        def _build_filtered_tentative_plan():
            """
            Reconstruct each vessel's bid-time tentative schedule keeping ONLY
            the won trades in their exact original stop interleaving order.
            By triangle inequality and cargo monotonicity, deleting lost trades
            from a verified tentative schedule preserves feasibility.
            """
            tent_map = getattr(self, "tentative_schedules", None) or {}
            if not tent_map:
                return {}
            # Map trade_key -> list of won trade instances (handles duplicates cleanly)
            won_by_key = {}
            for tr in won_trades:
                won_by_key.setdefault(self.trade_key(tr), []).append(tr)
            used_won = set()
            proposed = {}
            for vessel in self.fleet:
                tent_sched = tent_map.get(vessel)
                if tent_sched is None:
                    continue
                try:
                    stops = tent_sched.get_simple_schedule()
                except Exception:
                    continue
                if not stops:
                    continue
                # Match tentative trade objects (by id) to fresh receive() trade objects
                tent_id_to_won = {}
                filtered = []
                for orig_idx, (act, tent_tr) in enumerate(stops):
                    tid = id(tent_tr)
                    if tid not in tent_id_to_won:
                        k = self.trade_key(tent_tr)
                        candidates = won_by_key.get(k)
                        matched = None
                        if candidates:
                            for c_tr in candidates:
                                if id(c_tr) not in used_won:
                                    matched = c_tr
                                    used_won.add(id(c_tr))
                                    break
                        tent_id_to_won[tid] = matched
                    w_tr = tent_id_to_won[tid]
                    if w_tr is not None:
                        filtered.append((orig_idx, act, w_tr))
                if not filtered:
                    continue
                # Pair pickup & dropoff original indices for each won trade
                pick_idx = {}
                drop_idx = {}
                order_trades = []
                for orig_idx, act, w_tr in filtered:
                    wid = id(w_tr)
                    if act == "PICK_UP":
                        pick_idx[wid] = orig_idx
                        order_trades.append(w_tr)
                    else:
                        drop_idx[wid] = orig_idx
                rebuilt = vessel.schedule.copy()
                placed_indices = []
                ok = True
                for w_tr in order_trades:
                    wid = id(w_tr)
                    if wid not in pick_idx or wid not in drop_idx:
                        ok = False
                        break
                    p_o = pick_idx[wid]
                    d_o = drop_idx[wid]
                    p_slot = 1 + sum(1 for idx in placed_indices if idx < p_o)
                    d_slot = 1 + sum(1 for idx in placed_indices if idx < d_o)
                    placed_trade = False
                    # Try exact tentative (p_slot, d_slot) first, then adjacent
                    # dropoff/pickup offsets to sidestep MABLE's floating-point
                    # LIFO rounding bug in CargoContainer.amount.setter (< 0).
                    candidate_pairs = [
                        (p_slot, d_slot),
                        (p_slot, d_slot + 1),
                        (p_slot, max(p_slot, d_slot - 1)),
                        (max(1, p_slot - 1), d_slot),
                    ]
                    for ps, ds in candidate_pairs:
                        try:
                            cand = rebuilt.copy()
                            cand.add_transportation(w_tr, ps, ds)
                            if cand.verify_schedule():
                                rebuilt = cand
                                placed_indices.append(p_o)
                                placed_indices.append(d_o)
                                placed_trade = True
                                break
                        except Exception:
                            continue
                    if not placed_trade:
                        # Last resort for this vessel: uncapped insertion search
                        cand, _ = self.find_cheapest_trade_insertion(
                            vessel, rebuilt, w_tr, distance_cache,
                            deadline=deadline, use_net=True, max_slots=None,
                        )
                        if cand is not None:
                            rebuilt = cand
                            placed_indices.append(p_o)
                            placed_indices.append(d_o)
                            placed_trade = True
                    if not placed_trade:
                        ok = False
                        break
                if ok and len(rebuilt.get_scheduled_trades()) > 0:
                    proposed[vessel] = rebuilt
            return proposed

        best_plan = _build_min_cost_plan()
        best_n = _count_placed(best_plan)
        if best_n >= len(won_trades):
            return best_plan

        # Completeness rescue: try exact filtered tentative schedule first
        # (guaranteed feasible by triangle inequality & hold monotonicity!),
        # then planned replay, most-constrained / EDF, augmenting path, MABLE first-fit.
        def _plan_total_cost(plan):
            # Include estimated penalty for any unplaced trades so tie-breaking
            # never prefers dropping an expensive long-haul contract to save fuel.
            placed = set()
            for v in self.fleet:
                placed.update(plan.get(v, v.schedule).get_scheduled_trades())
            unplaced_pen = 0.0
            last_costs = getattr(self, "my_last_costs", {}) or {}
            for tr in won_trades:
                if tr not in placed:
                    est = last_costs.get(self.trade_key(tr), 1000.0) or 1000.0
                    unplaced_pen += 3.0 * float(est)
            return _plan_net_cost(plan) + unplaced_pen

        best_cost = _plan_total_cost(best_plan)

        def _consider(cand_plan):
            nonlocal best_plan, best_n, best_cost
            if not cand_plan:
                return
            n_c = _count_placed(cand_plan)
            if n_c > best_n:
                best_plan, best_n, best_cost = cand_plan, n_c, _plan_total_cost(cand_plan)
            elif n_c == best_n:
                c_cost = _plan_total_cost(cand_plan)
                if c_cost < best_cost - 1e-6:
                    best_plan, best_cost = cand_plan, c_cost

        _consider(_build_filtered_tentative_plan())
        if best_n >= len(won_trades):
            return best_plan

        _consider(_build_planned_replay_plan())
        if best_n >= len(won_trades):
            return best_plan

        # Order by (number of feasible free vessels alone, latest_pickup, latest_dropoff)
        def _constrained_key(tr):
            feas = 0
            for v in free_vessels:
                if self._vessel_standalone_net_cost(v, tr, distance_cache) is not None:
                    feas += 1
            tw = getattr(tr, "time_window", None) or [None, None, None, None]
            lp = tw[1] if len(tw) > 1 and tw[1] is not None else float("inf")
            ld = tw[3] if len(tw) > 3 and tw[3] is not None else float("inf")
            return (feas, lp, ld)

        if monotonic() < deadline:
            constrained_order = sorted(won_trades, key=_constrained_key)
            _consider(_build_ordered_plan(constrained_order, use_earliest_finish=False))
        if best_n < len(won_trades) and monotonic() < deadline:
            _consider(_build_ordered_plan(constrained_order, use_earliest_finish=True))
        if best_n < len(won_trades) and monotonic() < deadline:
            # Put currently unplaced trades first
            placed_now = set()
            for v in self.fleet:
                placed_now.update(best_plan.get(v, v.schedule).get_scheduled_trades())
            unplaced_first = [t for t in won_trades if t not in placed_now] + [
                t for t in ordered_won_trades if t in placed_now
            ]
            _consider(_build_ordered_plan(unplaced_first, use_earliest_finish=True))
        if best_n < len(won_trades) and monotonic() < deadline:
            # 1-step augmenting path (evict-and-swap): for each unplaced trade,
            # find a free vessel that can carry it alone, evict one of its
            # currently assigned won trades to another free vessel, and insert
            # the unplaced trade onto the freed vessel.
            aug_plan = dict(best_plan)
            won_set = set(won_trades)
            placed_now = set()
            for v in self.fleet:
                placed_now.update(aug_plan.get(v, v.schedule).get_scheduled_trades())
            missing_trades = [t for t in won_trades if t not in placed_now]

            for t_miss in missing_trades:
                if monotonic() >= deadline:
                    break
                # First check if any free vessel can take t_miss directly now
                direct_v, direct_sched = _best_on_pool(
                    aug_plan, t_miss, free_vessels, None, None
                )
                if direct_v is not None and direct_sched is not None:
                    aug_plan[direct_v] = direct_sched
                    continue

                fixed = False
                for v_host in free_vessels:
                    if fixed or monotonic() >= deadline:
                        break
                    if self._vessel_standalone_net_cost(v_host, t_miss, distance_cache) is None:
                        continue
                    host_trades = [
                        t for t in aug_plan.get(v_host, v_host.schedule).get_scheduled_trades()
                        if t in won_set
                    ]
                    if not host_trades:
                        continue
                    for t_evict in host_trades:
                        if fixed or monotonic() >= deadline:
                            break
                        # Rebuild v_host without t_evict, then insert t_miss
                        cand_host = v_host.schedule.copy()
                        ok_host = True
                        for t_keep in [t_miss] + [t for t in host_trades if t is not t_evict]:
                            cand_host, _ = self.find_cheapest_trade_insertion(
                                v_host, cand_host, t_keep, distance_cache,
                                deadline=deadline, use_net=True, max_slots=None,
                            )
                            if cand_host is None:
                                ok_host = False
                                break
                        if not ok_host:
                            continue
                        # Place t_evict onto any OTHER free (or busy) vessel
                        other_free = [v for v in free_vessels if v is not v_host]
                        v_dest, sched_dest = _best_on_pool(
                            aug_plan, t_evict, other_free, None, None
                        )
                        if v_dest is None and busy_vessels:
                            v_dest, sched_dest = _best_on_pool(
                                aug_plan, t_evict, busy_vessels, None, None
                            )
                        if v_dest is not None and sched_dest is not None:
                            aug_plan[v_host] = cand_host
                            aug_plan[v_dest] = sched_dest
                            fixed = True
            _consider(aug_plan)

        if best_n < len(won_trades):
            _consider(self._mable_first_fit(won_trades))

        return best_plan

    def _mable_first_fit(self, won_trades):
        """Last-resort plan from MABLE's built-in propose_schedules."""
        try:
            return self.propose_schedules(won_trades).schedules
        except Exception:
            return {}

    def _safe_apply_schedules(self, schedules):
        """Call apply_schedules without ever raising."""
        try:
            self.apply_schedules(schedules)
            return True
        except Exception:
            return False
            