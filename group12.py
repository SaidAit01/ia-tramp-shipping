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

    def select_best_vessel(self, trade, deadline=None):
        """
        1- Compare available free vessels for a cargo in a single pass using fuel-optimal insertion search
            
        2- Returns (best_vessel, cost), or (None, None) if no vessel can take the trade

        3- excelude vessels which currently executing an active schedule or with active commitmentsto avoid
                mid-journey schedule adjustments which spikes fuel consumption (the guard)
    
        4- Reserves the chosen schedule (draft) in self.tentative_schedules so later bids considere it. 
        """
        # create tentative_schedules if not exists already 
        if not hasattr(self, "tentative_schedules"):
            self.tentative_schedules = {}
        #create distances dictionary to cache distances between ports for easy access
        distance_cache = getattr(self, "auction_distance_cache", None)
        if distance_cache is None:
            distance_cache = {}

        best_vessel = None
        best_schedule = None
        minimum_cost = float("inf") # initialize with infinity number at the begining
          # loop over the vessels in our fleet 
        for vessel in self.fleet:
            #check to avoid exceeding the time limit
            if deadline is not None and monotonic() >= deadline:
                break
            # use the busy vessels guard to avoid allocate trade to vessel already running
            if self._is_vessel_busy(vessel):
                continue
            # additional check for the cargo type if fit for the current vessel (skip if not and avoid crash)
            try:
                if trade.cargo_type not in vessel.loadable_cargo_types():
                    continue
            except Exception:
                pass
            # fit the trade in the current vessel, caculate the cost and store it for checking
            try:
                current_schedule = self.tentative_schedules.get(vessel, vessel.schedule)
                proposed_schedule, added_cost = self.find_cheapest_trade_insertion(vessel, current_schedule, trade, distance_cache, deadline=deadline)
                
                if proposed_schedule is None:
                    continue

                operation_time = vessel.get_loading_time(trade.cargo_type, trade.amount)
                minimum_handling_cost = vessel.get_cost(vessel.get_loading_consumption(operation_time)+ vessel.get_unloading_consumption(operation_time))
                final_cost = max(minimum_handling_cost, float(added_cost))
                if not math.isfinite(final_cost):
                    continue
            except Exception:
                continue

            if final_cost < minimum_cost:
                minimum_cost = final_cost
                best_vessel = vessel
                best_schedule = proposed_schedule

        if best_vessel is None:
            return None, None

        self.tentative_schedules[best_vessel] = best_schedule
        return best_vessel, minimum_cost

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

    def standalone_cost(self, trade, deadline=None):
        """
        Cost of carrying `trade` on its own: the cheapest FREE vessel, starting
        from its real position with its real (committed) schedule.

        Why this exists: build_bids_with_tentative_schedules() reserves each
        trade on a draft schedule, so later trades get priced as add-ons to
        earlier ones ("the ship will already be next door"). If we lose the
        earlier trade but win the later one, the real cost is the standalone
        cost, which can be far higher (preliminary tournament: we lost about
        400 per trade with large ships). We never bid below this value.
        Returns (net_cost, idle_credit) for the best vessel, where
        net_cost = trip fuel cost - idle fuel the trip replaces,
        or (None, 0.0) if no free vessel can carry the trade on its own.
        """
        cache = self.auction_distance_cache
        best = None
        best_credit = 0.0
        for vessel in self.fleet:
            if deadline is not None and monotonic() >= deadline:
                break
            if self._is_vessel_busy(vessel):
                continue
            try:
                if trade.cargo_type not in vessel.loadable_cargo_types():
                    continue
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

    # Sprint 3 — Second-price (Vickrey) bidding
    def calculate_bid(self, trade, estimated_cost):
        """
        Bid = estimated cost x PROFIT_FACTOR.

        In a reverse second-price auction bidding your true cost is the
        dominant strategy (Vickrey, 1961); the margin above 1.0 protects us
        against errors in our cost estimate. The earlier "future port"
        discount was removed: it lowered bids further while our estimates
        were already too low.
        """
        if estimated_cost is None or not math.isfinite(estimated_cost) or estimated_cost <= 0:
            return None
        return estimated_cost * getattr(self, "profit_factor", PROFIT_FACTOR)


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
            schedule_with_inserted_trade = original_route.copy()

            # pass pickup and drop-off slots as positional arguments
            schedule_with_inserted_trade.add_transportation(shipment, loading_slot, unloading_slot)

            if not schedule_with_inserted_trade.verify_schedule():
                return None

            return schedule_with_inserted_trade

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
        Try putting the new pickup and delivery after the vessel's existing jobs. Use a
        copy of the schedule and keep it only if MABLE accepts it.
        """

        try:
            backup_route = original_route.copy()

            # omitting the slots appends the trade
            backup_route.add_transportation(shipment)

            if backup_route.verify_schedule():
                return backup_route

        except (AttributeError, TypeError, ValueError, RuntimeError):
            pass

        return None

    def find_best_trade_insertion(self, vessel_schedule, cargo):
        """
        Try fitting the new pickup and delivery between the vessel's existing stops,
        using a fresh copy of the schedule each time. Prefer the valid schedule that
        finishes earliest. If the search produces no usable choice, try adding the job
        at the end. The vessel's actual schedule stays untouched during the search.
        """

        preferred_schedule = None
        earliest_completion_time = float("inf")

        available_slots = self._collect_slots(vessel_schedule)

        # try the append fallback even when insertion points are unavailable
        if available_slots is None:
            available_slots = []

        for loading_slot, unloading_slot in self._ordered_slot_pairs(available_slots):

            proposed_schedule = self._attempt_placement(vessel_schedule, cargo, loading_slot, unloading_slot)

            if proposed_schedule is None:
                continue

            # keep the first feasible schedule if completion times are unavailable
            if preferred_schedule is None:
                preferred_schedule = proposed_schedule

            candidate_completion_time = self._finish_time(proposed_schedule)

            if candidate_completion_time is None:
                continue

            if candidate_completion_time < earliest_completion_time:
                earliest_completion_time = candidate_completion_time
                preferred_schedule = proposed_schedule

        if preferred_schedule is None:
            preferred_schedule = self._append_as_fallback(vessel_schedule, cargo)

        return preferred_schedule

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
            available_slots = available_slots[-MAX_INSERTION_SLOTS:]  # cap the number of slot pairs

        base_cost = self.calculate_schedule_cost(vessel, vessel_schedule, distance_cache)
        best_route = None
        best_added_cost = float("inf")
        best_finish = float("inf")

        for loading_slot, unloading_slot in self._ordered_slot_pairs(available_slots):
            if deadline is not None and monotonic() >= deadline:
                break
            feasible_insertion_schedule = self._attempt_placement(vessel_schedule, cargo, loading_slot, unloading_slot)
            if feasible_insertion_schedule is None:
                continue
            added_cost = (
                self.calculate_schedule_cost(vessel, feasible_insertion_schedule, distance_cache)
                - base_cost
            )
            finish = self._finish_time(feasible_insertion_schedule)
            completion_time_for_comparison = finish if finish is not None else float("inf")
            if (added_cost < best_added_cost - 1e-6) or (
                abs(added_cost - best_added_cost) <= 1e-6 and completion_time_for_comparison < best_finish
            ):
                best_added_cost = added_cost
                best_finish = completion_time_for_comparison
                best_route = feasible_insertion_schedule

        if best_route is None:
            fallback = self._append_as_fallback(vessel_schedule, cargo)
            if fallback is not None:
                best_route = fallback
                best_added_cost = self.calculate_schedule_cost(vessel, fallback, distance_cache) - base_cost

        return best_route, best_added_cost

    def build_profit_insertion_plan(
        self, won_trades, existing_schedules, payments_by_trade, score_schedule,
        search_deadline, opening_rank,
    ):
        """Build one trial, choosing the most profitable feasible insertion at each step."""
        trial_schedules = {}
        unassigned_won_trades = list(won_trades)
        while unassigned_won_trades:
            feasible_moves = []
            for trade in unassigned_won_trades:
                for vessel, existing_schedule in existing_schedules.items():
                    if monotonic() >= search_deadline:
                        return None
                    if trade.cargo_type not in vessel.loadable_cargo_types():
                        continue
                    current = trial_schedules.get(vessel, existing_schedule)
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
                        feasible_moves.append((profit, trade, vessel, best_schedule))

            if len(feasible_moves) <= opening_rank:
                return None
            feasible_moves.sort(key=lambda move: move[0], reverse=True)
            _, trade, vessel, schedule = feasible_moves[opening_rank]
            trial_schedules[vessel] = schedule
            unassigned_won_trades.remove(trade)
            opening_rank = 0  # take the highest-ranked move after the opener

        return trial_schedules

    def optimise_routes(self, proposed_schedules, won_trades=None, *, payments_by_trade=None):
        """Compare first-fit with bounded profit-ranked insertion trials."""
        won_trades = list(won_trades or ())
        if not won_trades:
            return proposed_schedules

        search_deadline = monotonic() + 2.0
        # leave busy vessels untouched unless stage one already selected them
        eligible_fleet = [
            vessel for vessel in self.fleet
            if (not self._is_vessel_busy(vessel)) or (vessel in proposed_schedules)
        ]
        existing_schedules = {vessel: vessel.schedule for vessel in eligible_fleet}
        distance_cache = {}
        payments_by_trade = payments_by_trade or {}

        def score_schedule(vessel, schedule):
            return self.calculate_schedule_cost(vessel, schedule, distance_cache)

        def fleet_cost(plan):
            return sum(score_schedule(vessel, plan.get(vessel, existing_schedule)) for vessel, existing_schedule in existing_schedules.items())

        def scheduled_deliveries(plan):
            return Counter(trade for vessel, existing_schedule in existing_schedules.items() for trade in plan.get(vessel, existing_schedule).get_scheduled_trades())

        required_trade_counts = scheduled_deliveries({})
        required_trade_counts.update(won_trades)  # include every new award
        stage_one_plan_is_complete = scheduled_deliveries(proposed_schedules) == required_trade_counts
        best_plan = proposed_schedules
        best_fleet_fuel_cost = fleet_cost(proposed_schedules) if stage_one_plan_is_complete else float("inf")
        for opening_rank in range(3):
            if monotonic() >= search_deadline:
                break
            candidate = self.build_profit_insertion_plan(won_trades, existing_schedules, payments_by_trade, score_schedule, search_deadline, opening_rank,)
            if candidate is None or scheduled_deliveries(candidate) != required_trade_counts:
                continue

            trial_fleet_fuel_cost = fleet_cost(candidate)
            if trial_fleet_fuel_cost < best_fleet_fuel_cost:
                best_plan = candidate
                best_fleet_fuel_cost = trial_fleet_fuel_cost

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


    def build_bids_with_tentative_schedules(self, trades, deadline=None):
        """
        Look at trades in order of how well they fit the fleet's planned positions. For
        each trade, find room on a draft vessel schedule and use that plan to price the
        bid. Skip trades that fail and stop when the time budget runs out.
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
                # skip trades that no free vessel can carry alone
                alone_cost, standalone_vessel_idle_credit = self.standalone_cost(trade, deadline=deadline)
                if alone_cost is None:
                    continue

                # reserve capacity on the draft schedule before pricing the bid
                vessel, draft_cost_before_idle_credit = self.select_best_vessel(trade, deadline=deadline)
                if vessel is None:
                    continue

                # reuse the standalone vessel's idle credit and enforce the standalone cost floor
                estimated_cost = max(alone_cost, draft_cost_before_idle_credit - standalone_vessel_idle_credit,)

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
        # aggregate preview cargo by departure port; bidding does not use these scores
        outbound_volume = {}
        for trade in future_trades:
            port = trade.origin_port
            outbound_volume[port] = (
                outbound_volume.get(port, 0.0) + trade.amount
            )

        return dict(sorted(outbound_volume.items(), key=lambda item: item[1], reverse=True))


    def __init__(self, fleet, name):
        super().__init__(fleet, name)

        # Next auction (set in pre_inform).
        self.future_trades = []              # trades announced for the next auction
        self.next_auction_time = None        # when that auction happens
        self.future_opportunity_scores = {}  # how useful each future trade is to us

        # Market history (set in receive).
        self.auction_history = []            # raw auction ledgers
        self.market_records = []             # one flat record per trade, for bid analysis

        # Current auction, keyed by trade (reset every round).
        self.my_last_bids = {}               # our bid
        self.my_last_costs = {}              # our estimated cost
        self.planned_vessel = {}             # vessel we planned to use
        self.bid_order = {}                  # order in which we bid
        self.tentative_schedules = {}        # draft schedules reserved while bidding
        self.auction_distance_cache = {}     # distances already computed

        self.won_log = []
        self.unscheduled_log = []

    def record_auction_outcome(self, auction_ledger):
        """
        Turn one auction ledger into flat records for bidding analysis.
        """
        if not hasattr(self, "market_records"):
            self.market_records = []
        # Copy our bids from this round so later changes don't affect it.
        our_bids = dict(getattr(self, "my_last_bids", {}) or {})
        our_name = getattr(self, "name", None)

        def port_name(port):
            return getattr(port, "name", str(port))

        new_records = []
        seen_keys = set()  # trades that appear in the ledger

        # Ledger: company name -> contracts that company won.
        for company_name, contracts in dict(auction_ledger).items():
            for contract in contracts or ():
                try:
                    trade = contract.trade
                    key = self.trade_key(trade)
                    payment = float(contract.payment)
                    our_bid = our_bids.get(key)  # None if we didn't bid

                    # How far our bid was from the winning payment
                    # (gap > 0 or ratio > 1: we bid higher than the winner).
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
                    pass  # skip a bad contract, keep the rest

        # Trades we bid on that nobody won: record them with no winner.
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

        # Add this round to the full market history.
        self.market_records.extend(new_records)
        return new_records

    @staticmethod
    def trade_key(trade):
        """
        Stable, hashable key for matching a trade between inform() and receive().
        """
        # Use port names, not port objects, so the key stays the same
        # even if MABLE passes a different copy of the port.
        def port_name(port):
            return getattr(port, "name", str(port))

        time_window = getattr(trade, "time_window", None)
        return (
            port_name(trade.origin_port),
            port_name(trade.destination_port),
            trade.cargo_type,
            round(float(trade.amount), 6),  # rounded so tiny float differences still match
            tuple(time_window) if time_window is not None else None,  # tuple: lists can't be dict keys
        )

    def pre_inform(self, trades, time):
        """
        Receive advance notice of future auctions.

        Integrate future-planning functionality.
        Never raises: a failure here only loses the future scores.
        """
        # Remember the upcoming trades so current bids can plan around them.
        self.future_trades = trades
        self.next_auction_time = time

        try:
            # Score how well each future trade fits our fleet.
            self.future_opportunity_scores = self.evaluate_future_trades(trades)
        except Exception:
            self.future_opportunity_scores = {}

    def inform(self, trades, *args, **kwargs):
        """
        Receive the current auction's cargoes and return bids within the time budget.
        """
        # Stop searching once the time budget runs out, so we never time out.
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

        # Save the auction results for bid analysis (optional: never stops scheduling).
        try:
            if auction_ledger is not None:
                self.auction_history.append(auction_ledger)
                self.record_auction_outcome(auction_ledger)
        except Exception:
            pass

        # Trades we won this round; nothing to schedule if there are none.
        try:
            won_trades = [contract.trade for contract in contracts]
        except Exception:
            return

        if not won_trades:
            return

        # Log each win with our cost estimate and bid, for the report.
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

        # Step 2: improve the plan with profit-ranked route optimisation if time remains.
        if monotonic() < deadline:
            try:
                final_schedules = self.optimise_routes(
                    proposed_schedules,
                    won_trades,
                    payments_by_trade={contract.trade: contract.payment for contract in contracts},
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

        # Sort key: bid order from inform(); trades without one go last,
        # ties keep their original position.
        def _order_key(item):
            idx, tr = item
            try:
                return (bid_order.get(self.trade_key(tr), float("inf")), idx)
            except Exception:
                return (float("inf"), idx)

        ordered_won_trades = [tr for _, tr in sorted(enumerate(won_trades), key=_order_key)]

        for trade in ordered_won_trades:
            # Vessel we planned for this trade at bid time, if any.
            try:
                planned = planned_vessels.get(self.trade_key(trade))
            except Exception:
                planned = None

            # Try order: planned vessel, then free vessels, then busy ones.
            free_vessels = [v for v in self.fleet if not self._is_vessel_busy(v)]
            busy_vessels = [v for v in self.fleet if self._is_vessel_busy(v)]
            vessel_order = free_vessels + busy_vessels
            if planned in vessel_order:
                vessel_order.remove(planned)
                vessel_order.insert(0, planned)

            for vessel in vessel_order:
                try:
                    # Build on this round's plan for the vessel, if it has one.
                    current_schedule = proposed_schedules.get(vessel, vessel.schedule)

                    if monotonic() < deadline:
                        # Fast search first, then the full search if it fails.
                        new_schedule, _ = self.find_cheapest_trade_insertion(
                            vessel, current_schedule, trade, distance_cache, deadline=deadline
                        )
                        if new_schedule is None and monotonic() < deadline:
                            new_schedule = self.find_best_trade_insertion(current_schedule, trade)
                    else:
                        # Out of time: just add the trade to the end.
                        new_schedule = self._append_as_fallback(current_schedule, trade)
                except Exception:
                    continue  # error on this vessel: try the next one

                # First vessel that fits gets the trade.
                if new_schedule is not None:
                    proposed_schedules[vessel] = new_schedule
                    break

        return proposed_schedules
    
    
    def _mable_first_fit(self, won_trades):
        """Fallback plan used when _assign_won_trades fails or finds nothing.

        MABLE's propose_schedules adds each trade to the end of the first
        vessel that can carry it. Returns vessel -> Schedule, or {} on error.
        """
        try:
            return self.propose_schedules(won_trades).schedules
        except Exception:
            return {}  # empty plan: nothing to apply, but no crash

    def _safe_apply_schedules(self, schedules):
        """Call apply_schedules without ever raising.

        apply_schedules is MABLE's method that commits the new schedules  to our fleet. If an error escaped
        from it, the company would crash in the middle of the auction
        round. So this wrapper catches any exception and lets
        receive carry on.

        Returns True if the call finished, or False if it raised.
        """
        try:
            # Hand the schedules to MABLE so the vessels will follow them.
            self.apply_schedules(schedules)
            return True
        except Exception:
            # Swallow the error on purpose: a failed apply must not stop the agent.
            return False
            