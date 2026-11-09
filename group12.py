# ==================================================
# COMP6203 INTELLIGENT AGENTS — GROUP N
# MABLE MARITIME SHIPPING AGENT
# ==================================================

from mable.cargo_bidding import TradingCompany
from mable.examples import environment, fleets, shipping  # noqa: F401
from mable.transport_operation import Bid, ScheduleProposal  # noqa: F401


class Companyn(TradingCompany):
    # ==============================================
    # DEVELOPER 1 — VESSEL SCHEDULING
    # ==============================================

    def find_feasible_schedules(self, trades):
        """
        Find vessels capable of transporting cargoes.

        Responsibilities:
        - Check ship capacity.
        - Check pickup and delivery deadlines.
        - Consider existing commitments.
        - Find valid pickup/drop-off orders.
        """
        raise NotImplementedError

    def select_best_vessel(self, trade):
        """
        Compare available vessels for a cargo.
        """
        raise NotImplementedError

    # ==============================================
    # DEVELOPER 2 — COST ESTIMATION & BIDDING
    # ==============================================

    def estimate_transport_cost(self, trade, vessel):T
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

        # Ballast time (Shcedule for cahnging vessel locaiton start if it is from previous trade)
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
        return shipCost

    def calculate_bid(self, trade, estimated_cost):
        """
        Determine an appropriate auction bid.

        Consider:
        - Reverse second-price auction rules
        - Incremental costs
        - Risks from simultaneously winning cargoes
        """
        profit_factor = 1.2  # This can be tuned or changed as needed
        bid_amount = estimated_cost * profit_factor
        return Bid(amount=bid_amount, trade=trade)

    # ==============================================
    # DEVELOPER 3 — ROUTE OPTIMISATION
    # ==============================================

    def optimise_routes(self, proposed_schedules):
        """
        Improve cargo and vessel schedules.

        Possible approaches:
        - Multi-start insertion
        - Local search
        - Reduced empty sailing
        - Better cargo combinations
        """
        raise NotImplementedError

    def evaluate_future_trades(self, future_trades):
        """
        Evaluate next month's cargo opportunities.

        Consider:
        - Future vessel locations
        - Repositioning costs
        - Potential future profitability
        """
        raise NotImplementedError

    # ==============================================
    # DEVELOPER 4 — MABLE INTEGRATION
    # ==============================================

    def pre_inform(self, trades, time):
        """
        Receive advance notice of future auctions.

        Integrate future-planning functionality.
        """
        raise NotImplementedError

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
        raise NotImplementedError

    def receive(self, contracts, auction_ledger=None, *args, **kwargs):
        """
        Process won contracts.

        Coordinate verified vessel schedules
        and update the agent's commitments.
        """
        raise NotImplementedError
