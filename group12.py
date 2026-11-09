# ==================================================
# COMP6203 INTELLIGENT AGENTS — GROUP N
# MABLE MARITIME SHIPPING AGENT
# ==================================================

from collections import Counter
from time import monotonic

from mable.simulation_space.universe import OnJourney
from mable.cargo_bidding import TradingCompany
from mable.examples import environment, fleets, shipping  # noqa: F401
from mable.transport_operation import Bid, ScheduleProposal  # noqa: F401


class Company12(TradingCompany):
#     def __init__(self, name, vessels, cargoes):
#         # intialising the parent TradingCompany class
#         super().__init__(fleet, name)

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

    # Sprint 2
    def calculate_schedule_cost(self, vessel, schedule):
        stops = schedule.get_simple_schedule()

        if len(stops) == 0:
            return 0.0

        current_port = vessel.location  # Check ship start
        current_load = 0  # Check oil in ship
        total_fuel = 0.0
        active_time = 0.0

        for action, trade_item in stops:
            if action == "PICK_UP":
                target_port = trade_item.origin_port
            else:
                target_port = trade_item.destination_port

            sailDist = self.headquarters.get_network_distance(current_port, target_port)
            sailTime = vessel.get_travel_time(sailDist)
            active_time += sailTime

            if current_load == 0:
                total_fuel += vessel.get_ballast_consumption(sailTime, vessel.speed)
            else:
                total_fuel += vessel.get_laden_consumption(sailTime, vessel.speed)

            op_time = vessel.get_loading_time(trade_item.cargo_type, trade_item.amount)
            active_time += op_time

            if action == "PICK_UP":
                total_fuel += vessel.get_loading_consumption(op_time)
                current_load += trade_item.amount
            else:
                total_fuel += vessel.get_unloading_consumption(op_time)
                current_load -= trade_item.amount

            current_port = target_port

        wait_time = max(0.0, schedule.completion_time() - active_time)
        total_fuel += vessel.get_idle_consumption(wait_time)
        return total_fuel

    # Sprint 1
    def estimate_transport_cost(
        self, trade, vessel, new_schedule=None, old_schedule=None
    ):
        """
        Estimate cargo transportation costs.

        Consider:
        - Loading and unloading
        - Loaded sailing
        - Empty repositioning
        - Additional scheduling costs
        """
        # Loading Fuel Cost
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

        # Ballast time (Schedule for changing vessel location start if it is from previous trade)
        stops = vessel.schedule.get_simple_schedule()
        if len(stops) > 0:
            relDist = self.headquarters.get_network_distance(
                stops[-1][1].destination_port, trade.origin_port
            )
        else:
            relDist = self.headquarters.get_network_distance(
                vessel.location, trade.origin_port
            )
        relTime = vessel.get_travel_time(relDist)
        ballFuel = vessel.get_ballast_consumption(relTime, vessel.speed)

        # Additional Scheduling costs
        # MABLE's .completion_time() already calculates port waiting times automatically

        # Calculate Working time
        workTime = loading_time + loading_time + sailTime + relTime
        copySchedule = vessel.schedule.copy()
        copySchedule.add_transportation(trade)
        totalAddedTime = (
            copySchedule.completion_time() - vessel.schedule.completion_time()
        )
        waitTime = max(0, totalAddedTime - workTime)
        idleFuel = vessel.get_idle_consumption(waitTime)

        shipCost = loadFuel + ladenFuel + ballFuel + idleFuel  # Sum of costs

        if old_schedule == None:
            old_schedule = vessel.schedule

        if new_schedule == None:
            new_schedule = self.find_best_trade_insertion(
                old_schedule, trade
            )  # uses Julious's Function

        if new_schedule != None:
            old_cost = self.calculate_schedule_cost(vessel, old_schedule)
            new_cost = self.calculate_schedule_cost(vessel, new_schedule)
            marginal_cost = new_cost - old_cost
            return max(loadFuel, marginal_cost)

        return shipCost

    def calculate_bid(self, trade, estimated_cost):
        """
        Determine an appropriate auction bid.

        Consider:
        - Reverse second-price auction rules
        - Incremental costs
        - Risks from simultaneously winning cargoes
        """
        base_factor = 1.15  # This can be tuned or changed as needed
        risk_buffer = 0.10  # Extra buffer in case multiple simultaneous wins alter the ship's route
        profit_factor = base_factor + risk_buffer
        bid_amount = estimated_cost * profit_factor
        return bid_amount  # Changed to Work with Saiid's inform(method)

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
    # DEVELOPER 3 - SPRINT 2
    # CHEAPEST FEASIBLE FLEET PLAN AFTER THE AUCTION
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

    def build_cheapest_insertion_plan(self, orderedWonTrades, existingSchedules, scoreSchedule, searchDeadline):
        """Build a fleet plan from scratch for one order of newly won cargoes."""
        candidateFleetSchedules = {}  # Dict maps each ship to its latest draft for this trial.
        for newlyWonTrade in orderedWonTrades:
            cheapestVesselAndSchedule = None  # Keep one (ship, schedule) tuple instead of sorting every option.
            lowestAdditionalFuelCost = float("inf")

            for eligibleVessel, existingSchedule in existingSchedules.items():
                if newlyWonTrade.cargo_type not in eligibleVessel.loadable_cargo_types():
                    continue
                currentCandidateSchedule = candidateFleetSchedules.get(eligibleVessel, existingSchedule)
                currentRouteCost = scoreSchedule(eligibleVessel, currentCandidateSchedule)  # What this ship already costs to run.
                availableInsertionSlots = self._collect_slots(currentCandidateSchedule) or []

                for pickupSlot, dropoffSlot in self._ordered_slot_pairs(availableInsertionSlots):
                    if monotonic() >= searchDeadline:
                        return None  # Keep the best finished plan if the search runs out of time.
                    verifiedSchedule = self._attempt_placement(
                        currentCandidateSchedule, newlyWonTrade, pickupSlot, dropoffSlot
                    )
                    if verifiedSchedule is None:  # MABLE rejected the pickup and delivery plan.
                        continue
                    additionalFuelCost = scoreSchedule(eligibleVessel, verifiedSchedule) - currentRouteCost
                    if additionalFuelCost < lowestAdditionalFuelCost:
                        lowestAdditionalFuelCost = additionalFuelCost
                        cheapestVesselAndSchedule = eligibleVessel, verifiedSchedule

            if cheapestVesselAndSchedule is None:
                return None  # An incomplete trial must never replace the original plan.
            selectedVessel, selectedSchedule = cheapestVesselAndSchedule
            candidateFleetSchedules[selectedVessel] = selectedSchedule

        return candidateFleetSchedules

    def optimise_routes(self, proposed_schedules, won_trades=None):
        """Compare the first-fit plan with bounded, cost-ranked insertion trials."""
        newlyWonTrades = list(won_trades or ())
        if not newlyWonTrades:
            return proposed_schedules

        searchDeadline = monotonic() + 2.0  # Limit extra search time after first-fit.
        existingSchedules = {vessel: vessel.schedule for vessel in self.fleet}
        routeDistanceCache = {}  # Dict keys are ordered port pairs, so repeat legs reuse one distance lookup.

        def scoreSchedule(vessel, candidateSchedule):
            return self.estimate_remaining_route_fuel_cost(vessel, candidateSchedule, routeDistanceCache)

        def fleetFuelCost(changedSchedules):
            # Score every ship so moving work between vessels is a fair comparison.
            return sum(
                scoreSchedule(vessel, changedSchedules.get(vessel, existingSchedule))
                for vessel, existingSchedule in existingSchedules.items()
            )

        requiredDeliveries = Counter(newlyWonTrades)  # A Counter checks both which jobs exist and how many times.
        for existingSchedule in existingSchedules.values():
            requiredDeliveries.update(existingSchedule.get_scheduled_trades())

        scheduledDeliveries = Counter(
            scheduledTrade
            for vessel, existingSchedule in existingSchedules.items()
            for scheduledTrade in proposed_schedules.get(vessel, existingSchedule).get_scheduled_trades()
        )
        cheapestCompletePlan = proposed_schedules
        lowestFleetFuelCost = (
            fleetFuelCost(proposed_schedules)
            if scheduledDeliveries == requiredDeliveries else float("inf")
        )

        # Changing the order can stop a flexible job from taking the slot a tight job needs.
        # Greedy insertion picks the cheapest next move. Trying several orders helps when early choices block later jobs.
        largestCargoFirst = sorted(newlyWonTrades, key=lambda trade: trade.amount, reverse=True)
        triedCargoOrders = set()  # Store each ordered tuple once so duplicate trials cost no search time.
        for proposedCargoOrder in (newlyWonTrades, largestCargoFirst, newlyWonTrades[::-1]):
            cargoOrderKey = tuple(proposedCargoOrder)
            if cargoOrderKey in triedCargoOrders:
                continue
            triedCargoOrders.add(cargoOrderKey)
            if monotonic() >= searchDeadline:
                break

            alternativeFleetPlan = self.build_cheapest_insertion_plan(
                proposedCargoOrder, existingSchedules, scoreSchedule, searchDeadline
            )
            if alternativeFleetPlan is None:
                continue

            alternativeFuelCost = fleetFuelCost(alternativeFleetPlan)
            if alternativeFuelCost < lowestFleetFuelCost:
                cheapestCompletePlan = alternativeFleetPlan
                lowestFleetFuelCost = alternativeFuelCost  # Future trials must beat this plan.

        return cheapestCompletePlan



    def evaluate_future_trades(self, future_trades):
        """
        Sprint 1 compatibility method.

        Future-aware optimisation is outside the
        current sprint's requirements.

        Returning an empty dictionary keeps
        Developer 4's pre_inform() interface working.
        """

        return {}

    # ==============================================
    # DEVELOPER 4 — MABLE INTEGRATION
    # ==============================================

    def __init__(self, fleet, name):
        super().__init__(fleet, name)
        self.future_trades = []
        self.next_auction_time = None
        self.future_opportunity_scores = {}
        self.auction_history = []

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
        bids = []

        # Get all feasible vessel schedules for the auction trades.
        try:
            feasible_schedules = self.find_feasible_schedules(trades)
        except NotImplementedError:
            feasible_schedules = {}

        # Looping through each trade up for auction
        for trade in trades:
            try:
                # pick the best vessel for this trade from select_best_vessel
                best_vessel = self.select_best_vessel(trade)
                if best_vessel is None:
                    continue

                # Estimating the fuel and operating cost for that vessel
                estimated_cost = self.estimate_transport_cost(trade, best_vessel)

                # calculate the final auction bid price
                bid_amount = self.calculate_bid(trade, estimated_cost)

                # Create MABLE's to the Bid Object
                if bid_amount is not None and bid_amount >= 0:
                    bids.append(Bid(amount=bid_amount, trade=trade))
            except NotImplementedError:
                continue

        return bids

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
                    is_assigned = True
                    break

            if not is_assigned:
                print(f"WARNING: Could not assign trade {trade}")

        # Passing the proposed schedule to the route optimiser
        try:
            final_schedules = self.optimise_routes(proposed_schedules, won_trades)
        except NotImplementedError:
            final_schedules = proposed_schedules

        # Commit the verified schedules into MABLE
        if final_schedules:
            rejected_trades = self.apply_schedules(final_schedules)
