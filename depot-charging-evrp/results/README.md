# Results

Results of the complete study. Costs are in Sri Lankan rupees (LKR) per day.

| Path | Content |
|---|---|
| `paper` | Tables 7 and 8 and Figures 4 to 7, written by `make_paper_outputs.py` |
| `data` | Values behind all tables and figures |

## Names

The selected day is named `day`. The problem `v100_g2_d8` has 100 delivery points from sample group 2 and a delivery distance of 8 km. Sensitivity cases are named after the changed value, such as `stop5` for 5 minutes per stop or `energy+10` for 10% more energy use. The case `notax` has vehicle prices without import taxes.

## Files in the data folder

### best_solutions.csv

The best solution of every problem in every scenario. The tables and figures of the paper are based on this file.

| Column | Description |
|---|---|
| `problem`, `scenario` | Problem and scenario |
| `delivery_points`, `distance_level_km`, `group` | Size, delivery distance and sample group |
| `battery_extension_kwh`, `battery_kwh` | Added and total battery size per vehicle |
| `total_cost_lkr` | Operational cost plus carbon cost |
| `operational_cost_lkr`, `carbon_cost_lkr` | Parts of the total cost |
| `vehicle_cost_lkr` to `charger_cost_lkr` | Components of the operational cost |
| `emissions_kg_co2e` | Well-to-wheel emissions |
| `fuel_l_or_energy_kwh` | Fuel in litres for S1 and battery energy in kWh for S2 to S5 |
| `break_even_grid_factor` | Break-even grid factor in kg CO2e/kWh, Equation (15) |
| `daytime_charging_kwh`, `overnight_charging_kwh` | Energy charged by period |
| `vehicles`, `chargers`, `trips`, `distance_km` | Size of the solution |
| `paid_driver_h`, `longest_duty_h` | Paid time and longest working day of a vehicle |
| `same_solution_as_s2` | Whether S3 or S5 uses the solution of S2 |
| `average_total_cost_lkr` | Average over the runs with different random seeds |
| `lower_bound_lkr`, `gap_percent` | Lower bound and gap, Equation (13), where computed |

### selected_day_schedule.csv

Trips and daytime charging of the best solutions for the selected day. Times are in hours after 9:00.

### solver_runs.csv

One row per run of the solver.

| Column | Description |
|---|---|
| `run` | Name of the run |
| `problem`, `scenario` | Problem and scenario |
| `battery_extension_kwh` | Battery added in S5 |
| `seed` | Random seed |
| `feasible` | Whether a feasible solution was found |
| `total_cost_lkr` | Operational cost plus carbon cost |
| `operational_cost_lkr`, `carbon_cost_lkr` | Parts of the total cost |
| `vehicle_cost_lkr` to `charger_cost_lkr` | Components of the operational cost |
| `emissions_kg_co2e` | Well-to-wheel emissions |
| `fuel_l_or_energy_kwh` | Fuel in litres for S1 and battery energy in kWh for S2 to S5 |
| `daytime_charging_kwh`, `overnight_charging_kwh` | Energy charged by period |
| `vehicles`, `chargers`, `trips` | Size of the solution |
| `distance_km` | Total distance |
| `driving_h`, `depot_h`, `paid_driver_h` | Driving time, time at the depot between trips and paid time of all vehicles |
| `longest_duty_h` | Longest working day of a vehicle |
| `iterations`, `run_time_s`, `version` | Details of the run |

### cost_difference_intervals.csv

Interval of Equation (14) for the difference in optimal cost between two scenarios on the selected day. A difference is established when the interval excludes zero.

### small_instances.csv

Proven optimum, best cost found and lower bound for eight instances of seven delivery points in the five scenarios. Payloads and distances are enlarged so that several trips, several vehicles and daytime charging occur.

### lower_bounds.csv

| Column | Description |
|---|---|
| `lower_bound_lkr` | Proven lower bound on the total cost |
| `capacity_cuts`, `arcs` | Size of the linear relaxation |
| `bound_by_fleet_size` | Bound for each number of vehicles |

### battery_search.csv

| Column | Description |
|---|---|
| `battery_extension_kwh`, `battery_kwh` | Added and total battery size |
| `allowed_vehicles` | Fleet size of S1, which S5 may not exceed |
| `status` | Result for this battery size |
| `best_cost_lkr` | Lowest total cost found |

### convergence.csv

| Column | Description |
|---|---|
| `run_time_s`, `iterations` | Moment of the improvement |
| `best_cost_lkr` | Total cost of the new best solution |

### benchmark_results.csv

| Column | Description |
|---|---|
| `instance` | Name of the instance |
| `best_known_distance`, `distance` | Published and obtained distance |
| `routes`, `iterations` | Number of routes and iterations |

### trips.csv

One row per trip of every feasible run. The column `stop_sequence` lists the `point_id` values in the order of delivery. Times are in hours after 9:00.

### charging_events.csv

Daytime charging events and overnight charging hours of every vehicle.

### problem_instances.csv

Delivery points in each problem. The column `distance_factor` is the factor by which all distances and travel times are multiplied.
