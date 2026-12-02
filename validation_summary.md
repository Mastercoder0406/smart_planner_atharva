# Smart Planner route validation
Graph: live app graph (Hiranandani Estate, Thane); routes: 30; seed 42; slope/surface simulated.

| Check | Result |
|---|---|
| A* cost equals Dijkstra cost | 86/90 |
| Heuristic admissible (fastest) | 0 violations / 6246 nodes checked |
| Heuristic admissible (comfortable) | 0 violations / 6246 nodes checked |
| Heuristic admissible (accessible) | 0 violations / 3937 nodes checked |
| Accessible avoids injected obstacle | 27/30 (blocked-by-design infeasible: 0) |
| Fastest ignores obstacle | 30/30 |
| No train-line edges used | True |

| Mode | length m | max slope | steep % | gravel % | busy-road % | risk | ms |
|---|---|---|---|---|---|---|---|
| fastest | 945.107 | 7.472 | 31.733 | 41.917 | 36.423 | 0.196 | 1.96 |
| comfortable | 986.12 | 7.368 | 18.033 | 38.267 | 36.693 | 0.2 | 12.67 |
| accessible | 1052.137 | 7.256 | 13.127 | 34.627 | 31.37 | 0.19 | 25.093 |

ML effect (rush vs 3 AM): {"comfortable": {"routes_that_change_%": 26.7, "avg_risk_reduction_at_rush_%": 1.811}, "accessible": {"routes_that_change_%": 30.0, "avg_risk_reduction_at_rush_%": 3.789}}
Accessible/fastest length ratio: 1.118