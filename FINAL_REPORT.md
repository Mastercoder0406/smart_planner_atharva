# Smart Planner - final-round audit, fixes and validation report

## 0. How to install (10 minutes)
1. `git add -A && git commit -m "before final fixes"`
2. Copy every `.py` file in this folder next to `app.py`, and the `tests/` folder into the project.
3. `python apply_final_fixes.py`  (all-or-nothing; backups `app.py.bak3`, `main.js.bak3`; safe to run twice)
4. `python -m unittest discover -s tests -v`  -> expect **62 tests OK**
5. `python train_risk_model.py`  (rebuilds the .pkl for YOUR scikit-learn version; removes the unpickle warning)
6. **First run ONLINE:** `python app.py`. It downloads elevations in batches (about 15 requests, 1-2 min) and prints one line:
   `Graph data quality: ... surface known X% | slope from DEM Y% ... unknown Z%`
   Commit `cache/elevation_cache.json`. After that the app never needs the elevation API (demo-safe). Offline: `ELEVATION_OFFLINE=1`.
7. `python validate_routes.py --pairs 30` on the real graph; keep `validation_summary.md` for the jury.

## 1. Audit: what was really implemented
| Feature | Before | Status |
|---|---|---|
| Slope | `random.uniform(0, 8)` in graph init (app.py ~188). `get_elevation` / `calculate_slope` existed but were never called; `get_elevation` returned **0.0 on failure** | SIMULATED |
| Surface | `random.choice([asphalt, concrete, gravel])`; OSMnx does not even download the `surface` tag by default | SIMULATED |
| Steps / barriers | Only a train-line flag (dead code: `railway` tag not downloaded). `highway=steps` had **no penalty**: accessible mode could use stairs | MISSING |
| Obstacle distance | Measured to the edge's **start node only**; cost used 40 m, statistics used 50 m | PARTIAL |
| Obstacle validity | 24 h window only; no status/type; reports could not be resolved | PARTIAL |
| Weather | One hard-coded city ("Thane West"), http, fetched on each of the 3 mode requests | PARTIAL |
| Parallel edges | `get_best_edge_data` = shortest-length edge, not cheapest under the mode | INCORRECT |
| Heuristic | Scale by mode name; an unknown `route_type` got the balanced cost but scale 1.0 (inadmissible) | BUG |
| User profile | Only the hidden "balanced" mode used `max_slope`; comfortable/accessible used fixed thresholds | PARTIAL |
| Accessible rain | `cost *= 1.4` on every segment: a uniform factor can never change a route (no-op) | BUG |
| Duplicates | `build_route_segments` and `get_route_bounds` defined twice | CLEANUP |

## 2. IEEE paper vs implementation
| Term | IEEE paper | Balanced (research model in code) | Fastest / Comfortable / Accessible |
|---|---|---|---|
| Cost | C = L * Prisk * Pweather * Ppath * Pslope * Psurface | Same structure (+ comfort term, steps) | Simplified prototype strategies, same graph and A* |
| Prisk | 1 + alpha*Prob_ML, alpha = 1.5 default; LR on time features | alpha = 1.2; **edge-aware 7-feature LR = extension** | none / alpha 1.0 / alpha 1.5 |
| Pweather | rain x1.5 (more on gravel) | table: rain gravel 3.0, concrete 1.3, asphalt 1.1 (extension values) | none / rain+gravel x2.5 / the same table as balanced |
| Ppath | footway/pedestrian 0.8, busy roads >1 | table (path 0.9 ... motorway 5.0) = extension | not used |
| Pslope | **threshold**: 1 if slope <= Umax else M (10.0 or inf) | **graduated**: 1+s/12, or 4+0.5(s-Umax) = EXTENSION, not identical to the paper | stepped ladders (existing values) with thresholds scaled by the user's max_slope = prototype |
| Psurface | multiplier if surface is in the user's disliked list | x2.0 disliked | class multipliers (existing values); disliked list not used |
| Heuristic | h = n_min * Euclid, n_min = 0.8 | k = 0.8 | k = 1.0 (every multiplier >= 1) |
| Slope units | slope = abs(dz)/L (a ratio) but Umax quoted in **degrees** (7, 10) | **percent grade** everywhere in code | percent grade |

Note for the Q&A: the paper's slope formula is a ratio while its limits are in degrees (7 deg = 12.3%). The code uses percent grade consistently. Say this yourself.

## 3. Priorities
**P0 (done):** real elevation -> slope (None when unknown, never 0); mode costs consistent and profile-aware; cheapest-parallel-edge selection; per-mode admissible heuristic; tests; accessible rain no-op fixed; steps handling (accessible = step-free).
**P1 (done):** OSM surface/incline/wheelchair/access tags; obstacle distance to full geometry; obstacle status + resolve endpoint (additive DB columns); weather by route midpoint + cache + status.
**P2 (not done, by design):** elevation sampling along the edge, `disliked_surfaces` in comfortable/accessible, kerb/crossing/sidewalk costs, per-edge weather, real-user audit.

## 4. Change log (files, functions, tests)
| # | Priority | File / function | Change | Tests |
|---|---|---|---|---|
| 1 | P0 | `elevation.py` (new) `calculate_slope_percent`, `get_elevations` | percent grade; None for missing/zero-distance; batches of 100; JSON cache; Open-Elevation then OpenTopoData fallback; fail-fast | 7 slope + 6 pipeline |
| 2 | P0 | `graph_data.py` (new) `annotate_edges`, `enrich_graph_with_elevation` | edge attrs `slope_percent`, `slope`, `elevation_start_m/end_m`, `elevation_gain_m/loss_m`, `elevation_valid`, `slope_source` | pipeline tests |
| 3 | P0 | `app.py` graph init | random loop removed; OSM tags requested; annotate + elevation + quality line | integration |
| 4 | P0 | `routing_costs.py` `CostFunction` | cheapest parallel edge + `best_edge`; user max_slope scaling; unknown handling; steps; `min_multiplier` | 25 routing tests |
| 5 | P0 | `routing_costs.py` `make_heuristic` / `app.py get_route` | k = `cost_func.min_multiplier`; unknown route_type -> balanced + 0.8 | admissibility + regression |
| 6 | P0 | `route_stats.py` + `app.py` wrappers | geometry, segments, stats use `cost_func.best_edge`; unknown slope reported, not averaged as 0 | 3 stats tests |
| 7 | P1 | `geometry.py`, `ml_risk.route_risk` | point-to-segment distance on the full polyline | 3 geometry tests |
| 8 | P1 | `obstacle_store.py`, `/report_obstacle`, `/api/obstacles`, `/resolve_obstacle/<id>` | status/type/resolved_at columns (migration idempotent, old rows kept) | 4 lifecycle tests |
| 9 | P1 | `weather.py`, `get_route` | midpoint lat/lon, https, 10-min cache, `weather_status`, Drizzle/Thunderstorm = Rain | 5 weather tests |
| 10 | P1 | `main.js` | obstacle popup with "Mark resolved"; segment slope shows "n/a" when unknown | integration |

Policies (all configurable constants in `routing_costs.py`):
- Unknown slope = at least the first existing rung (comfortable x1.35, accessible x1.8). `ACCESSIBLE_STRICT_SLOPE=1` blocks unknown-slope edges in accessible mode.
- Unknown surface = the middle class (concrete). Unknown weather = no penalty. Steps: accessible blocked, comfortable/balanced x4.0 (the minimum over-limit slope multiplier already in the balanced model), fastest unchanged.
- Hard constraints (INF): train line, access-restricted, and for accessible only: steps, wheelchair=no, obstacle within 40 m of the edge geometry.
- Slope tolerance: s_eff = slope * 6 / max_slope applied to the EXISTING ladders. No new coefficients. Default profile = old behaviour exactly.
- Invariant tested on 1,500 random edges: fastest <= comfortable <= accessible cost.

## 5. Validation status (be exact with the jury)
| Category | Result | Evidence type |
|---|---|---|
| Slope calculation | 7/7 cases pass (flat, up, down, steep, missing, zero distance, NaN) | unit tests |
| Elevation integration | pipeline, cache reuse, API failure, partial data, provider fallback, fail-fast all pass | **mocked** APIs |
| Real elevation data | **NOT yet verified**: the sandbox could not reach the APIs. Run step 6 above | pending |
| Surface data | mapping + unknown handling tested; real OSM coverage unknown until step 6 prints it | pending |
| Barriers | steps, wheelchair=no, access-restricted implemented and tested; kerb/crossing/sidewalk not costed | unit tests |
| Obstacles | mid-edge detection, multi-vertex geometry, status/expiry, resolve restores route | unit + end-to-end on the real app |
| Weather | success, no key, failure, cache TTL, mapping | **mocked** HTTP |
| Fastest / Comfortable / Accessible / Balanced | A* cost == Dijkstra cost, connected route, cheapest parallel edge, on random graphs x several seeds (incl. the real risk model) | synthetic graphs |
| Heuristic | cost >= k*length for 1,500 random edges per mode; reverse-Dijkstra admissibility 0 violations; negative control: k = 1.0 is inadmissible for balanced | synthetic graphs |
| Physical accessibility | **NOT validated.** No field audit or user test has been done | not done |

62 tests, all passing (unittest and pytest). Simulated data is only in tests. Nothing here proves real-world accessibility.

## 6. Known limitations (say them first)
1. Slope is endpoint-based; SRTM is 30 m. Short edges (< ~30 m) can have noisy slope. It is an average grade over the edge, as in the paper.
2. OSM surface tags are sparse in many Indian areas. If coverage is low, unknown dominates and surface penalties act almost uniformly.
3. Weather is current conditions at the route midpoint, not per-segment and not a forecast.
4. Accessible mode can return "no path" when an obstacle blocks the only access to the start or end.
5. `calculate_custom_cost` (legacy) is still in app.py but unused. Remove it after the competition.
6. Unrelated security items still open in app.py: hard-coded `SECRET_KEY = "super-secret-key"`, `debug=True`, and `.env` is committed (not in .gitignore).
