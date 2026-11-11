import json
import csv
import glob
import os

def build_metrics_csv():
    # Find all JSON output files produced by MABLE
    json_files = glob.glob("metrics_competition_*.json")
    
    if not json_files:
        print("No metrics files found. Run test_run.py first.")
        return

    csv_filename = "group12_report_data.csv"
    
    with open(csv_filename, mode='w', newline='') as csv_file:
        writer = csv.writer(csv_file)
        # Create the header row for the report table
        writer.writerow(['Simulation_Run', 'Cost', 'Penalty', 'Revenue', 'Income'])
        
        for file in json_files:
            try:
                with open(file, 'r') as f:
                    data = json.load(f)
                
                # Safely locate the Group 12 Shipping dictionary within the MABLE JSON schema
                company_data = {}
                companies_dict = data.get("companies", {})
                for key, value in companies_dict.items():
                    if "Group 12" in key:
                        company_data = value
                        break
                        
                # Extract the final financial metrics
                cost = company_data.get("cost", 0)
                penalty = company_data.get("penalty", 0)
                revenue = company_data.get("revenue", 0)
                income = company_data.get("income", 0)
                
                writer.writerow([os.path.basename(file), cost, penalty, revenue, income])
                
            except Exception as e:
                print(f"Failed to parse {file}: {e}")
                
    print(f"Exported financial metrics from {len(json_files)} simulations to {csv_filename}.")

if __name__ == "__main__":
    build_metrics_csv()