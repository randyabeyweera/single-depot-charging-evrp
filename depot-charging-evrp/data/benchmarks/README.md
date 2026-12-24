# Benchmark instances

The file `cvrplib_x_instances.json` contains ten instances of the X set by Uchoa et al. (2017), published in CVRPLIB. They are used to test the routing part of the solver.

| Field | Description |
|---|---|
| `capacity` | Vehicle capacity |
| `best_known_distance` | Total distance of the best-known solution |
| `coordinates` | Coordinates of the depot, followed by the customers |
| `demand` | Demand in the same order. The depot has demand 0 |

Distances are Euclidean and rounded to the nearest integer, as defined for this set.

## Source

Uchoa, E., Pecin, D., Pessoa, A., Poggi, M., Vidal, T. and Subramanian, A. (2017). New benchmark instances for the capacitated vehicle routing problem. *European Journal of Operational Research*, 257(3), 845-858.
