"""
validate_routes.py - Automated validation of Smart Planner routes (all modes, many routes).
Run from project folder (next to app.py):
    python validate_routes.py                 # exact live graph (imports app.py), 30 routes
    python validate_routes.py --pairs 50      # more routes
    python validate_routes.py --csmt          # South Mumbai graph + the paper's CSMT -> Marine Drive case
    python validate_routes.py --grid          # offline self-test on a synthetic grid (logic check only)
Outputs: validation_results.csv, validation_summary.json, validation_summary.md, validation_chart.png
HONESTY: slope and surface are SIMULATED (seeded) in the current graph, so this validates routing
LOGIC (correctness, constraints, ML effect), not real-world pavement accuracy.
"""
import argparse, csv, json, os, random, statistics, sys, time
from datetime import datetime
import networkx as nx
sys.path.insert(0, os.getcwd())
from ml_risk import RISK, haversine_m, road_class_of
from routing_costs import make_cost_function, HEURISTIC_SCALE

MODES = ["fastest", "comfortable", "accessible"]
RUSH, NIGHT = datetime(2026, 11, 16, 8, 30), datetime(2026, 11, 15, 3, 0)   # Mon 08:30 / Sun 03:00

def annotate(G, seed):
    rnd = random.Random(seed)
    for u, v, k, d in G.edges(keys=True, data=True):
        d["slope"] = abs(rnd.uniform(0.0, 8.0)); d["surface"] = rnd.choice(["asphalt", "concrete", "gravel"])
        hw = d.get("highway", "unknown"); hw = (hw[0] if hw else "unknown") if isinstance(hw, list) else hw
        d["highway_type"] = hw
        if "railway" in d or hw in ["rail", "light_rail", "subway"]:
            d["is_train_line"] = True; d["highway_type"] = "train_line"
        else:
            d["is_train_line"] = False

def default_getter(G, u, v):
    d = G.get_edge_data(u, v)
    if not d: return {}
    return min(d.values(), key=lambda e: e.get("length", 1e18)) if G.is_multigraph() else d

def grid_graph(n=22, seed=1):
    rnd = random.Random(seed); G = nx.MultiDiGraph(); step = 0.00045
    for i in range(n):
        for j in range(n): G.add_node(i * n + j, y=19.0 + i * step, x=73.0 + j * step)
    for i in range(n):
        for j in range(n):
            for di, dj in ((0, 1), (1, 0)):
                a, b = i * n + j, (i + di) * n + (j + dj)
                if i + di < n and j + dj < n:
                    hw = rnd.choices(["footway", "residential", "tertiary", "primary"], [3, 4, 2, 1])[0]
                    ln = haversine_m(G.nodes[a]["y"], G.nodes[a]["x"], G.nodes[b]["y"], G.nodes[b]["x"])
                    for u, v in ((a, b), (b, a)): G.add_edge(u, v, length=ln, highway=hw)
    annotate(G, seed); return G

def load(args):
    if args.grid:
        return grid_graph(), default_getter, "synthetic grid (self-test)", None
    if args.csmt:
        import osmnx as ox
        G = ox.graph_from_point((18.9420, 72.8290), dist=2500, dist_type="bbox", network_type="walk", simplify=True)
        annotate(G, args.seed)
        case = (ox.distance.nearest_nodes(G, X=72.8355, Y=18.9398), ox.distance.nearest_nodes(G, X=72.8230, Y=18.9437))
        return G, default_getter, "South Mumbai (CSMT area)", case
    import app as A
    annotate(A.G, args.seed)
    return A.G, A.get_best_edge_data, "live app graph (Hiranandani Estate, Thane)", None

def ctx_of(now, obstacles=(), weather="Clear"):
    return {"weather": weather, "obstacles": list(obstacles), "profile": {}, "now": now}

def solve(G, getter, mode, s, t, ctx):
    cost = make_cost_function(mode, G, getter, ctx, RISK); hs = HEURISTIC_SCALE.get(mode, 1.0)
    h = lambda u, v: hs * haversine_m(G.nodes[u]["y"], G.nodes[u]["x"], G.nodes[v]["y"], G.nodes[v]["x"])
    t0 = time.perf_counter(); route = nx.astar_path(G, s, t, weight=cost, heuristic=h); ms = (time.perf_counter() - t0) * 1000
    total = sum(cost(u, v, None) for u, v in zip(route[:-1], route[1:]))
    best = nx.dijkstra_path_length(G, s, t, weight=cost)
    return route, total, best, ms

def metrics(G, getter, route, obstacles, now):
    L = gravel = busy = steep = 0.0; mx = 0.0; train = 0
    for u, v in zip(route[:-1], route[1:]):
        e = getter(G, u, v); l = e.get("length", 0); L += l; s = e.get("slope", 0); mx = max(mx, s)
        steep += l if s > 5 else 0; gravel += l if e.get("surface") == "gravel" else 0
        busy += l if road_class_of(e.get("highway_type", "unknown")) >= 3 else 0; train += 1 if e.get("is_train_line") else 0
    r = RISK.route_risk(G, route, getter, list(obstacles), now)
    near = min((haversine_m(G.nodes[u]["y"], G.nodes[u]["x"], a, b) for u in route[:-1] for a, b in obstacles), default=None)
    return {"length_m": round(L, 1), "max_slope": round(mx, 2), "steep_pct": round(100 * steep / L, 1) if L else 0,
            "gravel_pct": round(100 * gravel / L, 1) if L else 0, "busy_road_pct": round(100 * busy / L, 1) if L else 0,
            "risk": r["avg_probability"], "train_edges": train, "nearest_obstacle_m": near}

def admissible_violations(G, getter, mode, ctx, targets):
    cost = make_cost_function(mode, G, getter, ctx, RISK); hs = HEURISTIC_SCALE.get(mode, 1.0); H = nx.DiGraph()
    for u, v in G.edges():
        w = cost(u, v, None)
        if w != float("inf") and (not H.has_edge(u, v) or w < H[u][v]["w"]): H.add_edge(u, v, w=w)
    bad = checked = 0
    for t in targets:
        if t not in H: continue
        dist = nx.single_source_dijkstra_path_length(H.reverse(copy=False), t, weight="w")
        for n, d in dist.items():
            checked += 1; hv = hs * haversine_m(G.nodes[n]["y"], G.nodes[n]["x"], G.nodes[t]["y"], G.nodes[t]["x"])
            if hv > d * (1 + 1e-9) + 1e-6: bad += 1
    return bad, checked

def pick_pairs(G, n, lo, hi, seed):
    rnd = random.Random(seed); big = max(nx.strongly_connected_components(G), key=len); nodes = list(big); out = []; tries = 0
    while len(out) < n and tries < 20000:
        tries += 1; a, b = rnd.sample(nodes, 2)
        d = haversine_m(G.nodes[a]["y"], G.nodes[a]["x"], G.nodes[b]["y"], G.nodes[b]["x"])
        if lo <= d <= hi: out.append((a, b))
    return out

def mean(xs): return round(statistics.mean(xs), 3) if xs else None

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--pairs", type=int, default=30); ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--min", type=int, default=400); ap.add_argument("--max", type=int, default=1100)
    ap.add_argument("--csmt", action="store_true"); ap.add_argument("--grid", action="store_true"); args = ap.parse_args()
    G, getter, label, case = load(args)
    pairs = pick_pairs(G, args.pairs, args.min, args.max * (2 if args.csmt else 1), args.seed)
    if case: pairs = [case] + pairs
    print(f"\nGraph: {label} | nodes={G.number_of_nodes()} edges={G.number_of_edges()} | routes={len(pairs)} | seed={args.seed}")
    rows = []; opt_ok = opt_n = 0; obs_pass = obs_n = obs_infeasible = ign_ok = ign_n = 0
    tod = {m: {"changed": 0, "n": 0, "red": []} for m in ("comfortable", "accessible")}; rain = {}
    for i, (s, t) in enumerate(pairs):
        res = {}
        for m in MODES:
            try: route, total, best, ms = solve(G, getter, m, s, t, ctx_of(RUSH))
            except nx.NetworkXNoPath: continue
            res[m] = route; opt_n += 1; opt_ok += abs(total - best) <= 1e-6 * max(best, 1)
            row = {"pair": i, "case_study": bool(case and i == 0), "mode": m, "cost": round(total, 1), "ms": round(ms, 1)}
            row.update(metrics(G, getter, route, [], RUSH)); rows.append(row)
        if "fastest" in res and len(res["fastest"]) > 4:
            mid = res["fastest"][len(res["fastest"]) // 2]; ob = [(G.nodes[mid]["y"], G.nodes[mid]["x"])]
            try:
                ra = solve(G, getter, "accessible", s, t, ctx_of(RUSH, ob))[0]; obs_n += 1
                near = min(haversine_m(G.nodes[u]["y"], G.nodes[u]["x"], *ob[0]) for u in ra[:-1])
                obs_pass += near >= 40
            except nx.NetworkXNoPath: obs_infeasible += 1
            try: rf = solve(G, getter, "fastest", s, t, ctx_of(RUSH, ob))[0]; ign_n += 1; ign_ok += rf == res["fastest"]
            except nx.NetworkXNoPath: pass
        for m in tod:
            try:
                rr = solve(G, getter, m, s, t, ctx_of(RUSH))[0]; rn = solve(G, getter, m, s, t, ctx_of(NIGHT))[0]
            except nx.NetworkXNoPath: continue
            tod[m]["n"] += 1; tod[m]["changed"] += rr != rn
            kr, kn = RISK.route_risk(G, rr, getter, [], RUSH)["avg_probability"], RISK.route_risk(G, rn, getter, [], RUSH)["avg_probability"]
            if kn > 0: tod[m]["red"].append(100 * (kn - kr) / kn)
        try:
            for m in ("comfortable", "accessible"):
                rc = solve(G, getter, m, s, t, ctx_of(RUSH))[0]; rr_ = solve(G, getter, m, s, t, ctx_of(RUSH, weather="Rain"))[0]
                rain.setdefault(m, []).append((metrics(G, getter, rc, [], RUSH)["gravel_pct"], metrics(G, getter, rr_, [], RUSH)["gravel_pct"], rc != rr_))
        except nx.NetworkXNoPath: pass
    rnd = random.Random(args.seed); nodes = list(G.nodes); targets = rnd.sample(nodes, min(3, len(nodes)))
    adm = {m: admissible_violations(G, getter, m, ctx_of(RUSH), targets) for m in MODES}
    by = {m: [r for r in rows if r["mode"] == m] for m in MODES}
    S = {"graph": label, "routes": len(pairs), "seed": args.seed, "slope_surface": "simulated (seeded)",
         "check_astar_equals_dijkstra": f"{opt_ok}/{opt_n}",
         "check_heuristic_admissible": {m: f"{v[0]} violations / {v[1]} nodes checked" for m, v in adm.items()},
         "check_accessible_avoids_injected_obstacle": f"{obs_pass}/{obs_n} (blocked-by-design infeasible: {obs_infeasible})",
         "check_fastest_ignores_obstacle": f"{ign_ok}/{ign_n}",
         "check_no_train_edges": sum(r["train_edges"] for r in rows) == 0,
         "ml_effect_rush_vs_night": {m: {"routes_that_change_%": round(100 * v["changed"] / v["n"], 1) if v["n"] else None,
                                         "avg_risk_reduction_at_rush_%": mean(v["red"])} for m, v in tod.items()},
         "rain_effect_on_route": {m: {"gravel_pct_clear": mean([a for a, _, _ in v]), "gravel_pct_rain": mean([b for _, b, _ in v]), "routes_that_change_%": round(100 * sum(c for _, _, c in v) / len(v), 1)} for m, v in rain.items()},
         "mode_means": {m: {k: mean([r[k] for r in by[m]]) for k in ("length_m", "max_slope", "steep_pct", "gravel_pct", "busy_road_pct", "risk", "ms")} for m in MODES}}
    if by["fastest"]:
        ratios = [a["length_m"] / b["length_m"] for a, b in zip(by["accessible"], by["fastest"]) if b["length_m"]]
        S["accessible_vs_fastest_length_ratio"] = mean(ratios)
    if case: S["case_study_csmt_marine_drive"] = [r for r in rows if r["case_study"]]
    with open("validation_results.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys())); w.writeheader(); w.writerows(rows)
    json.dump(S, open("validation_summary.json", "w"), indent=2, default=str)
    md = [f"# Smart Planner route validation", f"Graph: {label}; routes: {len(pairs)}; seed {args.seed}; slope/surface simulated.", "",
          "| Check | Result |", "|---|---|", f"| A* cost equals Dijkstra cost | {S['check_astar_equals_dijkstra']} |"]
    md += [f"| Heuristic admissible ({m}) | {v} |" for m, v in S["check_heuristic_admissible"].items()]
    md += [f"| Accessible avoids injected obstacle | {S['check_accessible_avoids_injected_obstacle']} |", f"| Fastest ignores obstacle | {S['check_fastest_ignores_obstacle']} |",
           f"| No train-line edges used | {S['check_no_train_edges']} |", "", "| Mode | length m | max slope | steep % | gravel % | busy-road % | risk | ms |", "|---|---|---|---|---|---|---|---|"]
    md += [f"| {m} | " + " | ".join(str(S['mode_means'][m][k]) for k in ("length_m", "max_slope", "steep_pct", "gravel_pct", "busy_road_pct", "risk", "ms")) + " |" for m in MODES]
    md += ["", f"ML effect (rush vs 3 AM): {json.dumps(S['ml_effect_rush_vs_night'])}", f"Accessible/fastest length ratio: {S.get('accessible_vs_fastest_length_ratio')}"]
    open("validation_summary.md", "w", encoding="utf-8").write("\n".join(md))
    try:
        import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
        fig, ax = plt.subplots(1, 4, figsize=(14, 3.2)); cols = ["#3D5AFE", "#25A577", "#5C30DD"]
        for a, (k, t) in zip(ax, [("length_m", "Length (m)"), ("max_slope", "Max slope"), ("gravel_pct", "Gravel %"), ("risk", "Obstacle risk")]):
            a.bar(MODES, [S["mode_means"][m][k] for m in MODES], color=cols); a.set_title(t, fontsize=10); a.tick_params(axis="x", labelsize=8)
        plt.tight_layout(); plt.savefig("validation_chart.png", dpi=150)
    except Exception: pass
    print(json.dumps({k: v for k, v in S.items() if k != "case_study_csmt_marine_drive"}, indent=2, default=str))
    print("\nSaved: validation_results.csv, validation_summary.json, validation_summary.md, validation_chart.png")

if __name__ == "__main__": main()
