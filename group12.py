
# ==================================================
# COMP6203 INTELLIGENT AGENTS — GROUP N
# MABLE MARITIME SHIPPING AGENT
# ==================================================

from mable.cargo_bidding import TradingCompany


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

    def estimate_transport_cost(self, trade, vessel):
        """
        Estimate cargo transportation costs.

        Consider:
        - Loading and unloading
        - Loaded sailing
        - Empty repositioning
        - Additional scheduling costs
        """
        raise NotImplementedError

    def calculate_bid(self, trade, estimated_cost):
        """
        Determine an appropriate auction bid.

        Consider:
        - Reverse second-price auction rules
        - Incremental costs
        - Risks from simultaneously winning cargoes
        """
        raise NotImplementedError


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

    def receive(self, contracts, auction_ledger=None,
                *args, **kwargs):
        """
        Process won contracts.

        Coordinate verified vessel schedules
        and update the agent's commitments.
        """
        raise NotImplementedError
