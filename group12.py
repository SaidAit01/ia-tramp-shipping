# ==================================================
# COMP6203 INTELLIGENT AGENTS — GROUP N
# MABLE MARITIME SHIPPING AGENT
# ==================================================

import logging
from collections import Counter
from time import monotonic

from mable.simulation_space.universe import OnJourney

from mable.cargo_bidding import TradingCompany
from mable.examples import environment, fleets, shipping  # noqa: F401
from mable.transport_operation import Bid, ScheduleProposal  # noqa: F401


trace = logging.getLogger("group12.auction")


class Company12(TradingCompany):
    def __init__(self, name, vessels, cargoes):
        # intialising the parent TradingCompany class
        super().__init__(fleet, name)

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

    def select_best_vessel(self, trade):
        # this function will recieve the output of the find_feasible_schedules function and identify the best vessel
        # for this trade.

        """
        Compare available vessels for a cargo.
        """
        #1. get all vessels that can take this trade.
        feasible_vessels = self.find_feasible_schedules([trade], reset_tentative=False)

        # 2. check if there are vessels that can take this trade, if not return None.
        available_vessels = feasible_vessels.get(trade, [])

        if not available_vessels:
            return None
     
        best_vessel = None
        best_schedule = None
        miminum_cost=float('inf')

        for vessel in available_vessels:
            current_schedule = self.tentative_schedules.get(vessel,vessel.schedule.copy())
            candidate_schedule = self.find_best_trade_insertion(current_schedule,trade)
            if candidate_schedule is not None:
                cost= self.estimate_transport_cost(trade,vessel,candidate_schedule,current_schedule)
                if cost<miminum_cost:
                    miminum_cost=cost
                    best_vessel=vessel
                    best_schedule=candidate_schedule

        if best_vessel is not None and best_schedule is not None:
            self.tentative_schedules[best_vessel] = best_schedule

        return best_vessel    

# ==============================================
    # DEVELOPER 2 — COST ESTIMATION & BIDDING
    # ==============================================

    # Sprint 2 (with OnJourney safety guard)
    def calculate_schedule_cost(self, vessel, schedule):
        stops = schedule.get_simple_schedule()

        if len(stops) == 0:
            return 0.0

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

            sailDist = self.headquarters.get_network_distance(current_port, target_port)
            sailTime = vessel.get_travel_time(sailDist)

            if current_load <= 1e-9:
                # Discount ballast share so repositioning doesn't price us out of auctions
                total_fuel += 0.3 * vessel.get_ballast_consumption(
                    sailTime, vessel.speed
                )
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

        return total_fuel

    # Sprint 1 & 2
    def estimate_transport_cost(
        self, trade, vessel, new_schedule=None, old_schedule=None
    ):
        """
        Estimate cargo transportation costs (marginal cost with standalone fallback).
        """
        # Loading & Unloading Fuel Cost
        loading_time = vessel.get_loading_time(trade.cargo_type, trade.amount)
        loadFuel = vessel.get_loading_consumption(
            loading_time
        ) + vessel.get_unloading_consumption(loading_time)

        # Loaded Sailing
        sailDist = self.headquarters.get_network_distance(
            trade.origin_port, trade.destination_port
        )
        sailTime = vessel.get_travel_time(sailDist)
        ladenFuel = vessel.get_laden_consumption(sailTime, vessel.speed)

        # Ballast time from last scheduled port (or current location)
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
        ballFuel = vessel.get_ballast_consumption(relTime, vessel.speed)

        shipCost = loadFuel + ladenFuel + (0.3 * ballFuel)

        if old_schedule is None:
            old_schedule = vessel.schedule

        if new_schedule is None:
            new_schedule = self.find_best_trade_insertion(old_schedule, trade)

        if new_schedule is not None:
            old_cost = self.calculate_schedule_cost(vessel, old_schedule)
            new_cost = self.calculate_schedule_cost(vessel, new_schedule)
            marginal_cost = new_cost - old_cost
            return max(loadFuel + ladenFuel, marginal_cost)

        return shipCost

    # Sprint 3 — Dynamic Bidding with Auction History & Future Port Discounts
    def calculate_bid(self, trade, estimated_cost):
        """
        Determine an appropriate auction bid using:
        1. Base margin + multi-cargo risk buffer
        2. Dynamic adjustment from competitor winning prices (self.auction_history)
        3. Discount for trades ending at high-value future ports (self.future_opportunity_scores)
        """
        if estimated_cost is None or estimated_cost <= 0:
            return None

        base_factor = 1.15
        risk_buffer = 0.05
        profit_factor = base_factor + risk_buffer  # Default: 1.20

        # 1. Dynamic adjustment using recent auction_ledger history
        if self.auction_history and self.fleet:
            ref_vessel = self.fleet[0]
            comp_factors = []

            # Inspect up to the last 3 auction rounds
            for ledger in self.auction_history[-3:]:
                if not isinstance(ledger, dict):
                    continue
                for comp_name, won_contracts in ledger.items():
                    if comp_name == self.name:
                        continue
                    for contract in won_contracts:
                        c_trade = contract.trade
                        load_t = ref_vessel.get_loading_time(
                            c_trade.cargo_type, c_trade.amount
                        )
                        load_c = ref_vessel.get_loading_consumption(
                            load_t
                        ) + ref_vessel.get_unloading_consumption(load_t)
                        dist = self.headquarters.get_network_distance(
                            c_trade.origin_port, c_trade.destination_port
                        )
                        sail_t = ref_vessel.get_travel_time(dist)
                        laden_c = ref_vessel.get_laden_consumption(
                            sail_t, ref_vessel.speed
                        )
                        ref_cost = load_c + laden_c

                        if ref_cost > 0:
                            observed_factor = contract.payment / ref_cost
                            if 1.0 <= observed_factor <= 3.0:
                                comp_factors.append(observed_factor)

            if comp_factors:
                min_comp_factor = min(comp_factors)
                # Undercut the lowest winning competitor slightly, clamped safely
                profit_factor = max(1.10, min(1.45, min_comp_factor - 0.05))

        # 2. Discount bids going to high-value future ports (from Dev 3's evaluate_future_trades)
        if self.future_opportunity_scores:
            max_volume = max(self.future_opportunity_scores.values(), default=0.0)
            dest_volume = self.future_opportunity_scores.get(
                trade.destination_port, 0.0
            )
            if max_volume > 0 and dest_volume > 0:
                port_ratio = dest_volume / max_volume  # 0.0 to 1.0
                future_discount = 0.10 * port_ratio  # Up to 10% discount for top port
                profit_factor = max(1.05, profit_factor - future_discount)

        bid_amount = estimated_cost * profit_factor
        return bid_amount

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

    # ========================================================
    # COMPATIBILITY WITH DEVELOPER 4
    # ========================================================

    def estimate_remaining_route_fuel_cost(self, vessel, candidateSchedule, routeDistanceCache):
        """Estimate sailing and handling costs for a verified schedule."""
        previousPort = vessel.location
        if isinstance(previousPort, OnJourney):
            previousPort = previousPort.destination  # Approximate the remaining route from the current leg's endpoint.

        cargoAmountOnBoard = sum(
            vessel.current_load(cargoType) for cargoType in vessel.loadable_cargo_types()
        )
        totalFuelConsumption = 0.0
        for stopType, scheduledTrade in candidateSchedule.get_simple_schedule():
            isPickupStop = stopType == "PICK_UP"
            stopPort = scheduledTrade.origin_port if isPickupStop else scheduledTrade.destination_port
            legKey = (previousPort, stopPort)
            if legKey not in routeDistanceCache:
                routeDistanceCache[legKey] = self.headquarters.get_network_distance(previousPort, stopPort)

            sailingHours = vessel.get_travel_time(routeDistanceCache[legKey])
            if cargoAmountOnBoard > 1e-9:
                totalFuelConsumption += vessel.get_laden_consumption(sailingHours, vessel.speed)
            else:
                totalFuelConsumption += vessel.get_ballast_consumption(sailingHours, vessel.speed)

            handlingHours = vessel.get_loading_time(scheduledTrade.cargo_type, scheduledTrade.amount)
            if isPickupStop:
                totalFuelConsumption += vessel.get_loading_consumption(handlingHours)
                cargoAmountOnBoard += scheduledTrade.amount  # The next leg now carries this cargo.
            else:
                totalFuelConsumption += vessel.get_unloading_consumption(handlingHours)
                cargoAmountOnBoard -= scheduledTrade.amount  # The cargo is ashore before the ship sails again.
            previousPort = stopPort

        return vessel.get_cost(totalFuelConsumption)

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
        existing_schedules = {vessel: vessel.schedule for vessel in self.fleet}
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


    # DEVELOPER 3 — BIDDING AND SCHEDULING INTEGRATION
    def build_bids_with_tentative_schedules(self, trades):
        """Connect Dev 1's reserved schedule to Dev 2's bid calculation."""
        self.find_feasible_schedules(())  # Dev 1 resets the drafts at the start of each auction.
        bids = []
        self.auction_bid_trace = {}
        for trade in trades:
            started_at = monotonic()
            # A shallow copy keeps the old schedule references when Dev 1 replaces a draft.
            previous_drafts = self.tentative_schedules.copy()
            vessel = self.select_best_vessel(trade)  # Dev 1 selects and reserves the schedule here.
            if vessel is None:
                trace.debug("DEV1 SKIP no feasible vessel in auction draft elapsed=%.3fs trade=%s",
                            monotonic() - started_at, trade)
                continue

            trace.debug("DEV1 selected vessel=%s draft_stops_before=%s draft_stops_after=%s elapsed=%.3fs trade=%s",
                        vessel.name, previous_drafts[vessel].get_simple_schedule(),
                        self.tentative_schedules[vessel].get_simple_schedule(),
                        monotonic() - started_at, trade)
            estimated_cost = self.estimate_transport_cost(
                trade, vessel, self.tentative_schedules[vessel], previous_drafts[vessel]
            )
            bid_amount = self.calculate_bid(trade, estimated_cost)
            if bid_amount is not None and bid_amount >= 0:
                bids.append(Bid(amount=bid_amount, trade=trade))
                self.auction_bid_trace[trade] = (vessel, estimated_cost, bid_amount)
                trace.debug("DEV2 BID reserved vessel=%s estimate=%.2f bid=%.2f markup=%s trade=%s",
                            vessel.name, estimated_cost, bid_amount,
                            bid_amount / estimated_cost if estimated_cost else None, trade)
            else:
                trace.debug("SKIP invalid bid=%s trade=%s", bid_amount, trade)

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

    def pre_inform(self, trades, time):
        """
        Receive advance notice of future auctions.

        Integrate future-planning functionality.
        """
        # Store the next month's trades and auction time in agent memory
        self.future_trades = trades
        self.next_auction_time = time

        # Import from evaluate_future_trades the scores of future ports.
        try:
            self.future_opportunity_scores = self.evaluate_future_trades(trades)
        except NotImplementedError:
            # safe fallback if the code in methods optimise_routes and evaluate_future_trades is not complete.
            self.future_opportunity_scores = {}

        trace.info("LOOKAHEAD next_auction=%s offered=%d scores=%d",
                   time, len(trades), len(self.future_opportunity_scores))

    def inform(self, trades, *args, **kwargs):
        """
        Receive the current auction's cargoes.

        Coordinate:
        1. Scheduling
        2. Cost estimation
        3. Optimisation
        4. Bidding

        Return the bids expected by MABLE.
        """
        return self.build_bids_with_tentative_schedules(trades)

    def receive(self, contracts, auction_ledger=None, *args, **kwargs):
        """
        Process won contracts.

        Coordinate verified vessel schedules
        and update the agent's commitments.
        """
        # saving auction outcomes so openent bids can be analysed later.
        if auction_ledger is not None:
            self.auction_history.append(auction_ledger)

        # extracting the trade objects from the won contracts.
        won_trades = [contract.trade for contract in contracts]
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

        # assinging the each won trade to a valid vessel schedule

        # Assign each won trade to a valid vessel schedule
        proposed_schedules = {}

        for trade in won_trades:
            is_assigned = False

            for vessel in self.fleet:
                # Check whether this vessel already has an
                # updated schedule from the current auction.
                current_schedule = proposed_schedules.get(vessel, vessel.schedule)

                # Developer 3: Check all valid insertion
                # positions instead of simply appending.
                new_schedule = self.find_best_trade_insertion(current_schedule, trade)

                # Store the new schedule if MABLE verified it.
                if new_schedule is not None:
                    proposed_schedules[vessel] = new_schedule
                    trace.debug("FIRST FIT vessel=%s trade=%s", vessel.name, trade)
                    is_assigned = True
                    break

            if not is_assigned:
                trace.debug("FIRST FIT unassigned trade=%s", trade)

        # Passing the proposed schedule to the route optimiser
        try:
            final_schedules = self.optimise_routes(
                proposed_schedules,
                won_trades,
                payments_by_trade={contract.trade: contract.payment for contract in contracts},
            )
        except NotImplementedError:
            final_schedules = proposed_schedules

        finalVesselByTrade = {
            trade: vessel for vessel, schedule in final_schedules.items()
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

        # Commit the verified schedules into MABLE
        if final_schedules:
            self.apply_schedules(final_schedules)
            trace.info("APPLY submitted=%d vessel schedules", len(final_schedules))
