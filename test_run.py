from mable.examples import environment, fleets
from group12 import Company12

if __name__ =='__main__': 
    specifications_builder = environment.get_specification_builder(environment_files_path=".")
fleet = fleets.example_fleet_1()

# Make sure it's spelled correctly here:
specifications_builder.add_company(Company12.Data(Company12, fleet, "Group 12 Shipping"))

sim = environment.generate_simulation(specifications_builder)
sim.run()