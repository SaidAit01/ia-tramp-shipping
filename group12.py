
# ==================================================
# COMP6203 INTELLIGENT AGENTS — GROUP N
# MABLE MARITIME SHIPPING AGENT
# ==================================================

from mable.cargo_bidding import TradingCompany


class Company12(TradingCompany):
    def __init__(self, name, vessels, cargoes):
        #intialising the parent TradingCompany class
        super () .__init__(fleet, name)


    # ==============================================
    # DEVELOPER 1 — VESSEL SCHEDULING
    # ==============================================

    def find_feasible_schedules(self, trades):
        """ this function recieve all the availbale tradeds and then: 
        1. loop over our fleet of vessels.
        2. check the current vessel schedule and take a copy of it.
        3. add the new trade to the copied schedule and try to verify the coming trade with current vessel schedule. 
        4. if works? add the vessel to the list of available vessels for that trade.
        5. return a dictionary of all trades and their available vessels.
        """
        feasible_trades = {}

        for current_trade in trades:
            available_vessels = []

            # loop over our fleet to identify which vessel can take the current trade.
            for current_vessel in self._fleet:
                current_vessel_schedule = current_vessel.schedule.copy()
                current_vessel_schedule.add_transportation(current_trade)

                if current_vessel_schedule.verify_schedule():
                    available_vessels.append(current_vessel)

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
        # 
        #  
        """
        Compare available vessels for a cargo.
        """
        #1. get all vessels that can take this trade.
        feasible_vessels = self.find_feasible_schedules([trade])

        #2. check if there are vessels that can take this trade, if not return None.
        available_vessels = feasible_vessels.get(trade, [])
        if available_vessels:
            return available_vessels[0]

        return None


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
        proposed_schedules = {}
        for trade in won_trades: 
            is_assigned = False

            for vessel in self._fleet: 
                # checking if this vessel was already updated in this loop 
                current_schedule = proposed_schedules.get(vessel, vessel.schedule)
                new_schedule = current_schedule.copy()

                # Adding the won trade to the schedule and verify the time windows and the capacity. 
                new_schedule.add_transportation(trade)
                if new_schedule.verify_schedule(): 
                    proposed_schedules[vessel] = new_schedule
                    is_assigned = True 
                    break 

        # Passing the proposed schedule to the route optimiser 
        try: 
            final_schedules = self.optimise_routes(proposed_schedules)
        except NotImplementedError:
            final_schedules = proposed_schedules

        # Commit the verified schedules into MABLE
        if final_schedules: 
            rejected_trades = self.apply_schedules(final_schedules)