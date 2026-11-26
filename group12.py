# ==================================================
# COMP6203 INTELLIGENT AGENTS — GROUP 12
# MABLE MARITIME SHIPPING AGENT
# ==================================================

import logging
import math
from collections import Counter
from time import monotonic

from mable.cargo_bidding import TradingCompany
from mable.simulation_space.universe import OnJourney
from mable.transport_operation import Bid

_LOG = logging.getLogger(__name__)
trace = logging.getLogger("group12.auction")

# MABLE gives inform() and receive() 60 seconds each and throws the
# result away if they run over. Stop well before that.
INFORM_TIME_BUDGET = 45.0
RECEIVE_TIME_BUDGET = 40.0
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

    # ==============================================
    # DEVELOPER 1 — VESSEL SCHEDULING
    # ==============================================

    def find_feasible_schedules(self, trades, reset_tentative=True):
        """ this function recieve all the availbale tradeds and then: 
        1. loop over our fleet of vessels.
        2. check the current vessel schedule and take a copy of it.
        3. add the new trade to the copied schedule and try to verify the coming trade with current vessel schedule.
        4. if works? add the vessel to the list of available vessels for that trade.
        5. return a dictionary of all trades and their available vessels.
        """

        # initialize a tempral schedule to store the vessels schedules to prevent the current vessel from reserving conflicts trades
        # this if checks if we are in the begining? we create a copy of the vessel's schedules and store them in the dictionary
        if reset_tentative or not hasattr(self,"tentative_schedules"):
            self.tentative_schedules = {}
            for vessel in self.fleet:
                self.tentative_schedules[vessel] = vessel.schedule.copy()     

        feasible_trades = {}

        for current_trade in trades:
            available_vessels = []

            # loop over our fleet to identify which vessel can take the current trade.
            for current_vessel in self.fleet:
                #retrive the current vessel's schedule from the temporal table
                original_schedule = self.tentative_schedules.get(current_vessel, current_vessel.schedule.copy())

                # try to fit the schedule in the vessel using find_best_trade_insertion
                candidate_schedule = self.find_best_trade_insertion(original_schedule,current_trade)

                # if successeded, we append this vessel to the available vessels for this trade
                if candidate_schedule is not None:
                    available_vessels.append(current_vessel)

                # current_vessel_schedule = current_vessel.schedule.copy()
                # current_vessel_schedule.add_transportation(current_trade)

                # if current_vessel_schedule.verify_schedule():
                #     available_vessels.append(current_vessel)

            # here we link the current trade with list of vessels that can take it
            feasible_trades[current_trade] = available_vessels
            """
            Find vessels capable of transporting cargoes.
    
            Responsibilities:
            - Check ship capacity.
            - Check pickup and delivery deadlines.
            - Consider existing commitments.
            - Find valid pickup/drop-off orders.
            """
        # return the dictionary of all trades and their available vessels.
        return feasible_trades

    def select_best_vessel(self, trade, deadline=None):
        """
        Compare available free vessels for a cargo in a single pass using
        fuel-optimal insertion search.

        Returns (best_vessel, cost), or (None, None) if no vessel can
        take the trade.

        - Skips vessels currently executing an active schedule/voyage to avoid
          mid-journey schedule interruptions.
        - Runs ONE fuel-optimal insertion search per eligible vessel.
        - Reserves the chosen schedule in self.tentative_schedules so vessel
          selection and auction bidding stay consistent.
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

            try:
                if trade.cargo_type not in vessel.loadable_cargo_types():
                    continue
            except Exception:
                pass

            try:
                current_schedule = self.tentative_schedules.get(vessel, vessel.schedule)
                candidate_schedule, added_cost = self.find_cheapest_trade_insertion(
                    vessel, current_schedule, trade, distance_cache, deadline=deadline
                )
                if candidate_schedule is None:
                    continue

                op_time = vessel.get_loading_time(trade.cargo_type, trade.amount)
                load_floor = vessel.get_cost(
                    vessel.get_loading_consumption(op_time)
                    + vessel.get_unloading_consumption(op_time)
                )
                cost = max(load_floor, float(added_cost))
                if not math.isfinite(cost):
                    continue
            except Exception:
                _LOG.exception("select_best_vessel: vessel %s failed for trade %s", vessel, trade)
                continue

            if cost < minimum_cost:
                minimum_cost = cost
                best_vessel = vessel
                best_schedule = candidate_schedule

        if best_vessel is None:
            return None, None

        self.tentative_schedules[best_vessel] = best_schedule
        return best_vessel, minimum_cost

    # ==============================================
    # DEVELOPER 2 — COST ESTIMATION & BIDDING
    # ==============================================

    # Sprint 2 & 3 (full ballast accounting, OnJourney guard, fuel-to-currency conversion)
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

    # Sprint 1, 2 & 3
    def estimate_transport_cost(
        self, trade, vessel, new_schedule=None, old_schedule=None
    ):
        """
        Estimate marginal cargo transportation cost in currency using full
        ballast, laden, loading, and unloading fuel consumption.
        """
        loading_time = vessel.get_loading_time(trade.cargo_type, trade.amount)
        load_consumption = vessel.get_loading_consumption(
            loading_time
        ) + vessel.get_unloading_consumption(loading_time)
        load_cost = vessel.get_cost(load_consumption)

        if old_schedule is None:
            old_schedule = vessel.schedule

        if new_schedule is None:
            new_schedule, _ = self.find_cheapest_trade_insertion(
                vessel, old_schedule, trade, getattr(self, "auction_distance_cache", None)
            )

        if new_schedule is not None:
            old_cost = self.calculate_schedule_cost(vessel, old_schedule)
            new_cost = self.calculate_schedule_cost(vessel, new_schedule)
            marginal_cost = new_cost - old_cost
            return max(load_cost, marginal_cost)

        # Fallback only: standalone estimate when no schedule could be built
        sailDist = self.headquarters.get_network_distance(
            trade.origin_port, trade.destination_port
        )
        sailTime = vessel.get_travel_time(sailDist)
        laden_consumption = vessel.get_laden_consumption(sailTime, vessel.speed)

        stops = vessel.schedule.get_simple_schedule()
        if len(stops) > 0:
            start_port = stops[-1][1].destination_port
        else:
            start_port = vessel.location
            if isinstance(start_port, OnJourney):
                start_port = start_port.destination

        relDist = self.headquarters.get_network_distance(
            start_port, trade.origin_port
        )
        relTime = vessel.get_travel_time(relDist)
        ball_consumption = vessel.get_ballast_consumption(relTime, vessel.speed)

        return load_cost + vessel.get_cost(laden_consumption + ball_consumption)

    # Sprint 3 — Vickrey-Optimal Bidding with Future Port Positioning Discount
    def calculate_bid(self, trade, estimated_cost):
        """
        Determine an appropriate bid for MABLE's reverse second-price (Vickrey) auction:
        1. Bid close to true gross marginal fuel cost (1.05x safety margin), since
           winning payouts are set by the second-lowest bidder and inflating bids
           only loses profitable contracts.
        2. Apply a modest discount (down to 1.01x) for trades ending at busy
           next-month departure ports (self.future_opportunity_scores).
        """
        if estimated_cost is None or not math.isfinite(estimated_cost) or estimated_cost <= 0:
            return None

        profit_factor = 1.05

        if self.future_opportunity_scores:
            max_volume = max(self.future_opportunity_scores.values(), default=0.0)
            dest_volume = self.future_opportunity_scores.get(
                trade.destination_port, 0.0
            )
            if max_volume > 0 and dest_volume > 0:
                port_ratio = dest_volume / max_volume  # 0.0 to 1.0
                future_discount = 0.04 * port_ratio  # Up to 4% discount for top future port
                profit_factor = max(1.01, profit_factor - future_discount)

        return estimated_cost * profit_factor

    # ========================================================
    # DEVELOPER 3 — SPRINT 1
    # EXHAUSTIVE CARGO INSERTION SEARCH
    # ========================================================
    #
    # Objective:
    # find the shortest feasible vessel schedule by
    # checking every valid pickup and delivery insertion
    # combination.
    #
    # The original schedule is never modified.
    #
    # MABLE methods:
    # - get_insertion_points()
    # - add_transportation()
    # - verify_schedule()
    # - completion_time()
    # - copy()
    #
    # ========================================================

    def _collect_slots(self, original_route):
        """
        read the insertion positions made available by mable.

        this returns:
            list: Available insertion points.
            None: Unable to obtain insertion points.

        no arbitrary limit is imposed on the search.
        """
        import logging

        log = logging.getLogger(__name__)

        try:
            slot_sequence = original_route.get_insertion_points()

            if slot_sequence is None:
                return None

            return list(slot_sequence)

        except (AttributeError, TypeError, ValueError, RuntimeError) as fault:
            log.warning("Dev3: insertion points unavailable: %s", fault)
            return None

    def _ordered_slot_pairs(self, slot_sequence):
        """
        generate every pickup/drop-off insertion pair.

        Pickup must appear before or at the drop-off
        insertion position.

        Example:
            Slots = [0, 1, 2]

            Generated pairs:
            (0,0), (0,1), (0,2),
            (1,1), (1,2), (2,2)

        Uses a generator so combinations are produced
        one at a time rather than stored in memory.
        """

        for pickup_order, loading_slot in enumerate(slot_sequence):
            for unloading_slot in slot_sequence[pickup_order:]:
                yield loading_slot, unloading_slot

    def _attempt_placement(
        self, original_route, shipment, loading_slot, unloading_slot
    ):
        """
        this attempts a single pickup/drop-off insertion.

        A fresh copy of the original schedule is used.

        this Returns:
            Candidate schedule if verified by MABLE.
            None if insertion fails or is infeasible.
        """
        import logging

        log = logging.getLogger(__name__)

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
        ) as fault:
            log.debug("Dev3: insertion rejected: %s", fault)

            return None

    def _finish_time(self, route_variant):
        """
        obtain the estimated schedule completion time.

        mable uses this to estimate the duration of
        the vessel's planned operations.

        Returns:
            Non-negative finite numeric completion time,
            or None if the estimate fails.
        """
        import math

        try:
            completion_value = float(route_variant.completion_time())

            if math.isfinite(completion_value) and completion_value >= 0:
                return completion_value

        except (AttributeError, TypeError, ValueError, RuntimeError, OverflowError):
            pass

        return None

    def _append_as_fallback(self, original_route, shipment):
        """
        try the original simple scheduling strategy.

        this fallback adds the entire cargo job
        after the existing vessel commitments.

        Returns:
            Verified appended schedule or None.

        t never changes the original vessel schedule.
        """
        import logging

        log = logging.getLogger(__name__)

        try:
            backup_route = original_route.copy()

            # Supplying only the shipment appends it.
            backup_route.add_transportation(shipment)

            if backup_route.verify_schedule():
                return backup_route

        except (AttributeError, TypeError, ValueError, RuntimeError) as fault:
            log.debug("Dev3: append fallback failed: %s", fault)

        return None

    def find_best_trade_insertion(self, vessel_schedule, cargo):
        """
        main sprint 1 optimisation function.

         Inputs:
             vessel_schedule:
                 Current or proposed MABLE Schedule.

             cargo:
                 The new TimeWindowTrade to insert.

         Algorithm:
             1. Obtain all insertion points.
             2. Generate all ordered pickup/drop pairs.
             3. Make a fresh schedule copy for each pair.
             4. Attempt insertion and verify feasibility.
             5. Compare completion times.
             6. Keep the shortest feasible schedule.
             7. If no insertion works, try appending.

         this returns:
             Best feasible schedule or None.

         important:
             this method does not update MABLE's real
             vessel schedules or call apply_schedules().
        """
        import logging

        log = logging.getLogger(__name__)

        preferred_route = None
        lowest_duration = float("inf")

        combinations_checked = 0
        feasible_routes_found = 0

        # ----------------------------------------------
        # Stage 1: Get insertion locations.
        # ----------------------------------------------

        available_slots = self._collect_slots(vessel_schedule)

        # Missing insertion information should not
        # prevent the normal append fallback.
        if available_slots is None:
            available_slots = []

        # ----------------------------------------------
        # Stage 2: Exhaustive insertion search.
        # ----------------------------------------------

        for loading_slot, unloading_slot in self._ordered_slot_pairs(available_slots):
            combinations_checked += 1

            proposed_variant = self._attempt_placement(
                vessel_schedule, cargo, loading_slot, unloading_slot
            )

            if proposed_variant is None:
                continue

            feasible_routes_found += 1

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

        # ----------------------------------------------
        # Stage 3: Safe append fallback.
        # ----------------------------------------------

        if preferred_route is None:
            preferred_route = self._append_as_fallback(vessel_schedule, cargo)

            if preferred_route is not None:
                log.debug("Dev3: used append fallback")

        # ----------------------------------------------
        # Stage 4: Debug information.
        # ----------------------------------------------

        log.debug(
            "Dev3: checked=%d, feasible=%d, schedule_found=%s",
            combinations_checked,
            feasible_routes_found,
            preferred_route is not None,
        )

        return preferred_route

    def find_cheapest_trade_insertion(
        self, vessel, vessel_schedule, cargo, distance_cache=None, deadline=None
    ):
        """
        Find the feasible pickup/drop-off insertion with the lowest marginal
        fuel cost (using completion_time as tie-breaker), capped to the most
        recent MAX_INSERTION_SLOTS insertion points for predictable speed.
        """
        available_slots = self._collect_slots(vessel_schedule)
        if available_slots is None:
            available_slots = []
        if len(available_slots) > MAX_INSERTION_SLOTS:
            available_slots = available_slots[-MAX_INSERTION_SLOTS:]

        base_cost = self.calculate_schedule_cost(vessel, vessel_schedule, distance_cache)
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
            added_cost = (
                self.calculate_schedule_cost(vessel, variant, distance_cache) - base_cost
            )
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
            if fallback is not None:
                best_route = fallback
                best_added_cost = (
                    self.calculate_schedule_cost(vessel, fallback, distance_cache) - base_cost
                )

        return best_route, best_added_cost

    # ========================================================
    # COMPATIBILITY WITH DEVELOPER 4
    # ========================================================

    def estimate_remaining_route_fuel_cost(self, vessel, candidateSchedule, routeDistanceCache):
        """Estimate sailing and handling costs for a verified schedule."""
        return self.calculate_schedule_cost(vessel, candidateSchedule, routeDistanceCache)

    def build_profit_insertion_plan(
        self, won_trades, existing_schedules, payments_by_trade, score_schedule,
        search_deadline, opening_rank,
    ):
        """Build one trial, choosing the most profitable feasible insertion at each step."""
        drafts = {}
        unplaced = list(won_trades)
        while unplaced:
            moves = []
            for trade in unplaced:
                for vessel, existing_schedule in existing_schedules.items():
                    if monotonic() >= search_deadline:
                        return None
                    if trade.cargo_type not in vessel.loadable_cargo_types():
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
                        profit = payments_by_trade.get(trade, 0.0) - lowest_added_cost
                        moves.append((profit, trade, vessel, best_schedule))

            if len(moves) <= opening_rank:
                return None
            moves.sort(key=lambda move: move[0], reverse=True)
            profit, trade, vessel, schedule = moves[opening_rank]
            trace.debug("DEV3 profit insertion rank=%d vessel=%s added_profit=%.2f trade=%s",
                        opening_rank, vessel.name, profit, trade)
            drafts[vessel] = schedule
            unplaced.remove(trade)
            opening_rank = 0

        return drafts

    def optimise_routes(self, proposed_schedules, won_trades=None, *, payments_by_trade=None):
        """Compare first-fit with bounded profit-ranked insertion trials."""
        won_trades = list(won_trades or ())
        if not won_trades:
            return proposed_schedules

        search_deadline = monotonic() + 2.0
        # Only optimise over free vessels (or vessels already modified in proposed_schedules)
        # so untouched en-route vessels never have their active TravelEvent disrupted.
        eligible_fleet = [
            vessel for vessel in self.fleet
            if (not self._is_vessel_busy(vessel)) or (vessel in proposed_schedules)
        ]
        existing_schedules = {vessel: vessel.schedule for vessel in eligible_fleet}
        distance_cache = {}
        payments_by_trade = payments_by_trade or {}

        def score_schedule(vessel, schedule):
            return self.estimate_remaining_route_fuel_cost(vessel, schedule, distance_cache)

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
        baseline_cost = best_cost
        selected_plan = "first_fit"
        for opening_rank in range(3):
            if monotonic() >= search_deadline:
                break
            candidate = self.build_profit_insertion_plan(
                won_trades, existing_schedules, payments_by_trade, score_schedule,
                search_deadline, opening_rank,
            )
            if candidate is None or scheduled_deliveries(candidate) != required:
                trace.debug("DEV3 profit trial opening_rank=%d incomplete", opening_rank)
                continue

            candidate_cost = fleet_cost(candidate)
            trace.debug("DEV3 profit trial opening_rank=%d estimated_cost=%.2f",
                        opening_rank, candidate_cost)
            if candidate_cost < best_cost:
                best_plan = candidate
                best_cost = candidate_cost
                selected_plan = "profit_insertion"

        trace.info("OPTIMISE complete_baseline=%s first_fit_cost=%.2f estimated_cost=%.2f selected_plan=%s",
                   baseline_complete, baseline_cost, best_cost, selected_plan)
        return best_plan

    def _order_trades_for_bidding(self, trades):
        """
        Prioritise trades with the lowest empty-ballast-to-laden ratio on our
        best available free vessel so well-positioned trades reserve slots first.
        """
        cache = getattr(self, "auction_distance_cache", {})
        scored = []
        for idx, trade in enumerate(trades):
            best_ratio = float("inf")
            for vessel in self.fleet:
                if self._is_vessel_busy(vessel):
                    continue
                try:
                    if trade.cargo_type not in vessel.loadable_cargo_types():
                        continue
                except Exception:
                    pass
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
        Connect Dev 1's reserved schedule to Dev 2's bid calculation.

        Crash-proof and time-budgeted: orders trades by positioning fit, isolates
        each trade in its own try block, and stops early once `deadline` is reached.
        """
        if deadline is None:
            deadline = monotonic() + INFORM_TIME_BUDGET

        bids = []
        self.auction_bid_trace = {}
        self.my_last_bids = {}
        self.planned_vessel = {}
        self.bid_order = {}
        self.auction_distance_cache = {}

        try:
            self.tentative_schedules = {
                vessel: vessel.schedule.copy() for vessel in self.fleet
            }
        except Exception:
            _LOG.exception("inform: could not reset tentative schedules")
            self.tentative_schedules = {}

        try:
            ordered_trades = self._order_trades_for_bidding(trades)
        except Exception:
            _LOG.exception("inform: trade ordering failed, using original order")
            ordered_trades = list(trades)

        for trade in ordered_trades:
            if monotonic() >= deadline:
                _LOG.warning(
                    "inform: time budget used, returning %d bids early",
                    len(bids),
                )
                break

            started_at = monotonic()
            try:
                previous_drafts = self.tentative_schedules.copy()
                vessel, estimated_cost = self._unpack_vessel_choice(
                    self.select_best_vessel(trade, deadline=deadline)
                )
                if vessel is None:
                    trace.debug("DEV1 SKIP no feasible vessel in auction draft elapsed=%.3fs trade=%s",
                                monotonic() - started_at, trade)
                    continue

                if estimated_cost is None:
                    estimated_cost = self.estimate_transport_cost(
                        trade,
                        vessel,
                        self.tentative_schedules.get(vessel),
                        previous_drafts.get(vessel),
                    )

                trace.debug("DEV1 selected vessel=%s draft_stops_before=%s draft_stops_after=%s elapsed=%.3fs trade=%s",
                            vessel.name,
                            previous_drafts[vessel].get_simple_schedule() if vessel in previous_drafts else [],
                            self.tentative_schedules[vessel].get_simple_schedule(),
                            monotonic() - started_at, trade)

                bid_amount = self.calculate_bid(trade, estimated_cost)
                if bid_amount is None:
                    trace.debug("SKIP invalid bid=%s trade=%s", bid_amount, trade)
                    continue

                bid_amount = float(bid_amount)
                if not math.isfinite(bid_amount) or bid_amount < 0:
                    trace.debug("SKIP non-finite/negative bid=%s trade=%s", bid_amount, trade)
                    continue

                bids.append(Bid(amount=bid_amount, trade=trade))
                key = self.trade_key(trade)
                self.my_last_bids[key] = bid_amount
                self.planned_vessel[key] = vessel
                self.bid_order[key] = len(self.bid_order)
                self.auction_bid_trace[trade] = (vessel, estimated_cost, bid_amount)
                trace.debug("DEV2 BID reserved vessel=%s estimate=%.2f bid=%.2f markup=%s trade=%s",
                            vessel.name, estimated_cost, bid_amount,
                            bid_amount / estimated_cost if estimated_cost else None, trade)
            except Exception:
                _LOG.exception("inform: skipped trade %s", trade)
                continue

        trace.info("BIDDING offered=%d submitted=%d", len(trades), len(bids))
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
        )  # Put the busiest ports first; Dev 2 can look up a destination's score.

    # ==============================================
    # DEVELOPER 4 — MABLE INTEGRATION
    # ==============================================

    def __init__(self, fleet, name):
        super().__init__(fleet, name)
        self.future_trades = []
        self.next_auction_time = None
        self.future_opportunity_scores = {}
        self.auction_history = []
        self.auction_bid_trace = {}
        self.my_last_bids = {}
        self.market_records = []
        self.tentative_schedules = {}
        self.planned_vessel = {}
        self.bid_order = {}
        self.auction_distance_cache = {}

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
                    _LOG.exception("record_auction_outcome: skipped contract %s", contract)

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

    @staticmethod
    def _unpack_vessel_choice(choice):
        """Accept either a plain vessel or a (vessel, cost) tuple."""
        if isinstance(choice, tuple):
            if len(choice) == 2:
                return choice[0], choice[1]
            if len(choice) == 1:
                return choice[0], None
            return None, None
        return choice, None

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
            _LOG.exception("pre_inform: evaluate_future_trades failed")
            self.future_opportunity_scores = {}

        trace.info("LOOKAHEAD next_auction=%s offered=%d scores=%d",
                   time, len(trades), len(self.future_opportunity_scores))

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
            _LOG.exception("receive: could not store auction ledger")

        try:
            won_trades = [contract.trade for contract in contracts]
        except Exception:
            _LOG.exception("receive: could not read contracts")
            return

        trace.info("AWARDS won=%d", len(won_trades))
        won_trade_set = set(won_trades)
        for trade, (priced_vessel, estimated_cost, bid_amount) in self.auction_bid_trace.items():
            if trade not in won_trade_set:
                trace.debug("DEV4 LOST BID vessel=%s estimate=%.2f bid=%.2f trade=%s",
                            priced_vessel.name, estimated_cost, bid_amount, trade)
        for contract in contracts:
            trace.debug("AWARD payment=%.2f trade=%s", contract.payment, contract.trade)
        if not won_trades:
            return

        # Step 1: build a safe plan (trying planned vessels first) and apply immediately.
        try:
            proposed_schedules = self._assign_won_trades(won_trades, deadline)
        except Exception:
            _LOG.exception("receive: assignment failed, using MABLE first-fit")
            proposed_schedules = self._mable_first_fit(won_trades)

        if not proposed_schedules:
            proposed_schedules = self._mable_first_fit(won_trades)

        if not proposed_schedules:
            _LOG.warning("receive: no schedule found for any won trade")
            return

        self._safe_apply_schedules(proposed_schedules)
        committed_schedules = proposed_schedules

        # Step 2: improve the plan with profit-ranked route optimisation if time remains.
        if monotonic() < deadline:
            try:
                final_schedules = self.optimise_routes(
                    proposed_schedules,
                    won_trades,
                    payments_by_trade={contract.trade: contract.payment for contract in contracts},
                )
            except Exception:
                _LOG.exception("receive: optimise_routes failed, keeping safe plan")
                final_schedules = proposed_schedules

            if final_schedules and final_schedules is not proposed_schedules:
                if self._safe_apply_schedules(final_schedules):
                    committed_schedules = final_schedules

        finalVesselByTrade = {
            trade: vessel for vessel, schedule in committed_schedules.items()
            for trade in schedule.get_scheduled_trades()
        }
        for contract in contracts:
            vessel = finalVesselByTrade.get(contract.trade)
            if vessel is None:
                trace.warning("FINAL PLAN unassigned payment=%.2f trade=%s", contract.payment, contract.trade)
            else:
                trace.debug("FINAL PLAN vessel=%s payment=%.2f trade=%s",
                            vessel.name, contract.payment, contract.trade)
                bid_trace = self.auction_bid_trace.get(contract.trade)
                if bid_trace is not None:
                    priced_vessel, estimated_cost, bid_amount = bid_trace
                    trace.debug("DEV4 AWARD CHECK priced_vessel=%s final_vessel=%s bid=%.2f "
                                "payment_minus_bid_estimate=%.2f trade=%s",
                                priced_vessel.name, vessel.name, bid_amount,
                                contract.payment - estimated_cost, contract.trade)

        trace.info("APPLY submitted=%d vessel schedules", len(committed_schedules))

    # ----------------------------------------------
    # receive() helpers
    # ----------------------------------------------

    def _assign_won_trades(self, won_trades, deadline):
        """
        Assign each won trade to a vessel in the same reservation order used in
        inform(), trying the bid-time planned vessel first, then other free
        vessels, and en-route vessels only as a last resort. Falls back to
        uncapped insertion search if the 8-slot fast search cannot fit a trade.
        """
        proposed_schedules = {}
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

        for trade in ordered_won_trades:
            is_assigned = False

            try:
                planned = planned_vessels.get(self.trade_key(trade))
            except Exception:
                planned = None
            free_vessels = [v for v in self.fleet if not self._is_vessel_busy(v)]
            busy_vessels = [v for v in self.fleet if self._is_vessel_busy(v)]
            vessel_order = free_vessels + busy_vessels
            if planned in vessel_order:
                vessel_order.remove(planned)
                vessel_order.insert(0, planned)

            for vessel in vessel_order:
                try:
                    current_schedule = proposed_schedules.get(vessel, vessel.schedule)

                    if monotonic() < deadline:
                        new_schedule, _ = self.find_cheapest_trade_insertion(
                            vessel, current_schedule, trade, distance_cache, deadline=deadline
                        )
                        if new_schedule is None and monotonic() < deadline:
                            new_schedule = self.find_best_trade_insertion(current_schedule, trade)
                    else:
                        new_schedule = self._append_as_fallback(current_schedule, trade)
                except Exception:
                    _LOG.exception(
                        "receive: insertion failed for trade %s on vessel %s",
                        trade, vessel,
                    )
                    continue

                if new_schedule is not None:
                    proposed_schedules[vessel] = new_schedule
                    trace.debug("FIRST FIT vessel=%s trade=%s", vessel.name, trade)
                    is_assigned = True
                    break

            if not is_assigned:
                _LOG.warning("receive: could not assign trade %s", trade)
                trace.debug("FIRST FIT unassigned trade=%s", trade)

        return proposed_schedules

    def _mable_first_fit(self, won_trades):
        """Last-resort plan from MABLE's built-in propose_schedules."""
        try:
            return self.propose_schedules(won_trades).schedules
        except Exception:
            _LOG.exception("receive: MABLE propose_schedules failed")
            return {}

    def _safe_apply_schedules(self, schedules):
        """Call apply_schedules without ever raising."""
        try:
            self.apply_schedules(schedules)
            return True
        except Exception:
            _LOG.exception("receive: apply_schedules failed")
            return False
