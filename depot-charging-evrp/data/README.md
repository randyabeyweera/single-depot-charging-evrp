# Data

## delivery_points.csv

Orders of the selected day, the busiest day of one supermarket outlet. The 171 delivery points have a total payload of 2,417 kg. Orders for the same location are combined. The day has 202 orders. Orders placed by the same customer for the same time window are recorded as one entry, which gives 200 entries.

| Column | Unit | Description |
|---|---|---|
| `point_id` | | Number of the delivery point. The depot is 0 |
| `orders` | | Number of entries combined at the point, 200 in total |
| `payload_kg` | kg | Total weight of these orders |

## Distance and travel time matrices


| File | Content |
|---|---|
| `distance_matrix_m.csv` | Road distance in metres |
| `travel_time_matrix_s.csv` | Travel time in seconds |

Rows are origins and columns are destinations. The first row and the first column, named `from_point`, hold the `point_id`. The two directions of a pair can differ.

The model can be applied to another depot with three files in this format. The parameters of the vehicles, costs and emissions are in `evrp/parameters.py`.

## Benchmark data

The folder `benchmarks` contains published routing instances and has its own description.
