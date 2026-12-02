import os, sys, random, unittest
from datetime import datetime
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import networkx as nx
import routing_costs as RC
from routing_costs import make_cost_function, make_heuristic, slope_multiplier, MODES, MIN_MULTIPLIER, resolve_mode
from geometry import haversine_m
from ml_risk import RISK

NOW = datetime(2026, 11, 16, 8, 30)


class RiskStub:                      # deterministic: P_risk = 1 + alpha * 0.1 (alpha still differs by mode)
    def multiplier(self, highway, nearby, alpha, now): return 1.0 + alpha * 0.1


def cf(mode, G, weather="Clear", obstacles=(), profile=None, risk=None):
    return make_cost_function(mode, G, None, {"weather": weather, "obstacles": list(obstacles), "profile": profile or {}, "now": NOW}, risk or RiskStub())


def diamond(a_attrs, b_attrs):
    """S -> A -> T (route A) and S -> B -> T (route B); each route's two edges share the given attributes."""
    G = nx.MultiDiGraph()
    for n, (y, x) in {"S": (19.0, 73.0), "A": (19.001, 73.0005), "T": (19.002, 73.0), "B": (19.001, 72.9995)}.items():
        G.add_node(n, y=y, x=x)
    for u, v in (("S", "A"), ("A", "T")): G.add_edge(u, v, **dict(highway_type="residential", **a_attrs))
    for u, v in (("S", "B"), ("B", "T")): G.add_edge(u, v, **dict(highway_type="residential", **b_attrs))
    return G


def pick(G, mode, **kw):
    return nx.dijkstra_path(G, "S", "T", weight=cf(mode, G, **kw))[1]


class ThreeModesDiffer(unittest.TestCase):
    def test_fastest_prefers_lower_weighted_distance(self):
        G = diamond(dict(length=100, surface_class="gravel", slope=0), dict(length=110, surface_class="asphalt", slope=0))
        self.assertEqual(pick(G, "fastest"), "B")          # 2*115=230 > 2*110=220 although A is shorter in metres

    def test_comfortable_avoids_steep_but_fastest_does_not(self):
        G = diamond(dict(length=100, surface_class="asphalt", slope=6), dict(length=150, surface_class="asphalt", slope=0))
        self.assertEqual(pick(G, "fastest"), "A"); self.assertEqual(pick(G, "comfortable"), "B")

    def test_accessible_reacts_where_comfortable_does_not(self):
        G = diamond(dict(length=100, surface_class="asphalt", slope=4.5), dict(length=150, surface_class="asphalt", slope=0))
        self.assertEqual(pick(G, "comfortable"), "A")      # moderate penalty (x1.35) is still cheaper than the detour
        self.assertEqual(pick(G, "accessible"), "B")       # stronger penalty (x1.8) tips it to the detour

    def test_modes_may_agree_when_one_route_dominates(self):
        G = diamond(dict(length=100, surface_class="asphalt", slope=0), dict(length=200, surface_class="asphalt", slope=0))
        self.assertEqual({pick(G, m) for m in MODES}, {"A"})

    def test_rain_now_changes_accessible_routes(self):     # previously a uniform x1.4 = no-op
        G = diamond(dict(length=110, surface_class="concrete", slope=0), dict(length=150, surface_class="asphalt", slope=0))
        self.assertEqual(pick(G, "accessible", weather="Clear"), "A"); self.assertEqual(pick(G, "accessible", weather="Rain"), "B")


class UserSlopeTolerance(unittest.TestCase):
    def test_default_profile_equals_existing_fixed_ladders(self):
        for s, c, a in [(0, 1.0, 1.0), (3.5, 1.35, 1.8), (6, 2.0, 3.5), (9, 3.0, 3.5), (11, 3.0, 6.0)]:
            self.assertEqual(slope_multiplier("comfortable", s), c); self.assertEqual(slope_multiplier("accessible", s), a)

    def test_tolerance_changes_comfortable_and_accessible_but_not_fastest(self):
        G = diamond(dict(length=100, surface_class="asphalt", slope=4.0), dict(length=100, surface_class="asphalt", slope=0))
        e = G["S"]["A"][0]
        for mode in ("comfortable", "accessible"):
            lo, mid, hi = (cf(mode, G, profile=p).edge_cost("S", "A", e) for p in ({"max_slope": 3}, {}, {"max_slope": 10}))
            self.assertGreater(lo, mid); self.assertGreater(mid, hi)
        f = [cf("fastest", G, profile=p).edge_cost("S", "A", e) for p in ({"max_slope": 3}, {}, {"max_slope": 10})]
        self.assertEqual(len(set(f)), 1)

    def test_profile_flips_route_choice(self):
        G = diamond(dict(length=100, surface_class="asphalt", slope=4.0), dict(length=135, surface_class="asphalt", slope=0))
        self.assertEqual(pick(G, "comfortable", profile={"max_slope": 10}), "A"); self.assertEqual(pick(G, "comfortable", profile={"max_slope": 3}), "B")

    def test_bad_profile_values_do_not_crash(self):
        for p in ({"max_slope": None}, {"max_slope": "abc"}, {"max_slope": 0}, {"max_slope": -5}):
            self.assertGreater(slope_multiplier("accessible", 5, p["max_slope"]), 0)


class HardConstraintsAndUnknowns(unittest.TestCase):
    def setUp(self):
        G = nx.MultiDiGraph(); G.add_node(1, y=19.0, x=73.0); G.add_node(2, y=19.0, x=73.0094)   # ~990 m edge
        self.G = G; self.base = dict(length=990.0, highway_type="footway", surface_class="asphalt", slope=0.0)

    def e(self, **kw):
        self.G.remove_edges_from(list(self.G.edges)); self.G.add_edge(1, 2, **{**self.base, **kw}); return self.G[1][2][0]

    def test_steps(self):
        e0, e1 = self.e(), self.e(is_steps=True)
        self.assertEqual(cf("accessible", self.G).edge_cost(1, 2, e1), float("inf"))
        self.assertAlmostEqual(cf("comfortable", self.G).edge_cost(1, 2, e1) / cf("comfortable", self.G).edge_cost(1, 2, e0), 4.0)
        self.assertEqual(cf("fastest", self.G).edge_cost(1, 2, e1), cf("fastest", self.G).edge_cost(1, 2, e0))

    def test_wheelchair_no_and_restricted_access(self):
        self.assertEqual(cf("accessible", self.G).edge_cost(1, 2, self.e(wheelchair_tag="no")), float("inf"))
        self.assertLess(cf("comfortable", self.G).edge_cost(1, 2, self.e(wheelchair_tag="no")), float("inf"))
        for m in MODES: self.assertEqual(cf(m, self.G).edge_cost(1, 2, self.e(access_restricted=True)), float("inf"))

    def test_obstacle_in_middle_of_edge_blocks_accessible_penalises_comfortable(self):
        obs = (19.000135, 73.0047)                                    # ~15 m beside the MIDDLE of the edge
        self.assertGreater(haversine_m(19.0, 73.0, *obs), 400); self.assertGreater(haversine_m(19.0, 73.0094, *obs), 400)
        e = self.e()
        self.assertEqual(cf("accessible", self.G, obstacles=[obs]).edge_cost(1, 2, e), float("inf"))
        free, hit = cf("comfortable", self.G).edge_cost(1, 2, e), cf("comfortable", self.G, obstacles=[obs]).edge_cost(1, 2, e)
        self.assertAlmostEqual(hit / free, 2.5)
        far = (19.001, 73.0047)                                       # ~110 m away: no effect
        self.assertEqual(cf("accessible", self.G, obstacles=[far]).edge_cost(1, 2, e), cf("accessible", self.G).edge_cost(1, 2, e))

    def test_unknown_slope_is_not_flat(self):
        for mode in ("comfortable", "accessible"):
            unk, flat, rung = (cf(mode, self.G).edge_cost(1, 2, self.e(slope=s)) for s in (None, 0.0, 3.5))
            self.assertGreater(unk, flat); self.assertAlmostEqual(unk, rung)

    def test_strict_mode_blocks_unknown_slope_only(self):
        old = RC.STRICT_UNKNOWN_SLOPE
        try:
            RC.STRICT_UNKNOWN_SLOPE = True
            self.assertEqual(cf("accessible", self.G).edge_cost(1, 2, self.e(slope=None)), float("inf"))
            self.assertLess(cf("accessible", self.G).edge_cost(1, 2, self.e(slope=2.0)), float("inf"))
        finally: RC.STRICT_UNKNOWN_SLOPE = old

    def test_unknown_surface_is_neither_smooth_nor_worst(self):
        for mode in ("comfortable", "accessible"):
            a, c, g, u = (cf(mode, self.G).edge_cost(1, 2, self.e(surface_class=s)) for s in ("asphalt", "concrete", "gravel", None))
            self.assertGreater(u, a); self.assertLess(u, g); self.assertAlmostEqual(u, c)

    def test_unknown_weather_applies_no_penalty(self):
        e = self.e(surface_class="gravel")
        self.assertEqual(cf("accessible", self.G, weather="Unknown").edge_cost(1, 2, e), cf("accessible", self.G, weather="Clear").edge_cost(1, 2, e))
        self.assertGreater(cf("accessible", self.G, weather="Drizzle").edge_cost(1, 2, e), cf("accessible", self.G, weather="Clear").edge_cost(1, 2, e))


def rand_attrs(rnd):
    return dict(highway_type=rnd.choice(["footway", "pedestrian", "path", "residential", "primary", "tertiary", "steps", "unknown"]),
                surface_class=rnd.choice(["asphalt", "concrete", "gravel", None]), slope=rnd.choice([None, 0, 1, 2.5, 4, 6, 9, 14]),
                is_steps=rnd.random() < 0.05, wheelchair_tag=rnd.choice([None, None, None, "no", "yes"]))


def random_grid(seed, n=8, parallel=0.35):
    rnd = random.Random(seed); G = nx.MultiDiGraph(); st = 0.0005
    for i in range(n):
        for j in range(n): G.add_node(i * n + j, y=19.0 + i * st, x=73.0 + j * st)
    for i in range(n):
        for j in range(n):
            for di, dj in ((0, 1), (1, 0)):
                if i + di < n and j + dj < n:
                    a, b = i * n + j, (i + di) * n + j + dj
                    chord = haversine_m(G.nodes[a]["y"], G.nodes[a]["x"], G.nodes[b]["y"], G.nodes[b]["x"])
                    for u, v in ((a, b), (b, a)):
                        for _ in range(2 if rnd.random() < parallel else 1):
                            G.add_edge(u, v, length=chord * (1 + rnd.random() * 0.3), **rand_attrs(rnd))
    return G, rnd


class Invariants(unittest.TestCase):
    def test_fastest_le_comfortable_le_accessible_per_edge_and_min_multiplier(self):
        G, rnd = random_grid(1); nodes = list(G.nodes); edges = list(G.edges(keys=True, data=True)); bad = 0
        for t in range(1500):
            u, v, k, e = rnd.choice(edges)
            obs = [(G.nodes[u]["y"] + rnd.uniform(-3e-4, 3e-4), G.nodes[u]["x"] + rnd.uniform(-3e-4, 3e-4))] if rnd.random() < 0.4 else []
            kw = dict(weather=rnd.choice(["Clear", "Rain", "Snow", "Unknown"]), obstacles=obs, profile={"max_slope": rnd.choice([None, 2, 6, 12])})
            c = {m: cf(m, G, **kw).edge_cost(u, v, e) for m in MODES}
            self.assertLessEqual(c["fastest"], c["comfortable"] + 1e-9); self.assertLessEqual(c["comfortable"], c["accessible"] + 1e-9)
            for m in MODES:
                if c[m] != float("inf"): self.assertGreaterEqual(c[m], MIN_MULTIPLIER[m] * e["length"] - 1e-9, (m, e))

    def test_unknown_route_type_gets_balanced_heuristic_scale(self):   # regression: used to get k=1.0 with the balanced cost
        G, _ = random_grid(2)
        c = make_cost_function("shortest", G, None, {}, RiskStub())
        self.assertEqual(resolve_mode("shortest"), "balanced"); self.assertEqual(c.min_multiplier, 0.8)

    def test_real_risk_model_keeps_multiplier_at_least_one(self):
        for hw in ("footway", "primary", "steps", "unknown", "train_line"):
            for h in (3, 8, 18): self.assertGreaterEqual(RISK.multiplier(hw, 3, 1.5, datetime(2026, 11, 16, h)), 1.0)


def reverse_dijkstra_violations(G, cost, scale, target):
    H = nx.DiGraph()
    for u, v in set((a, b) for a, b in G.edges()):
        w = cost(u, v)
        if w != float("inf"): H.add_edge(u, v, w=w)
    if target not in H: return 0, 0                      # every edge into/out of the target is a hard block
    h = make_heuristic(G, scale); dist = nx.single_source_dijkstra_path_length(H.reverse(copy=False), target, weight="w")
    return sum(1 for n, d in dist.items() if h(n, target) > d * (1 + 1e-9) + 1e-6), len(dist)


class AStarMatchesDijkstra(unittest.TestCase):
    def run_mode(self, mode, risk, seed):
        G, rnd = random_grid(seed); nodes = list(G.nodes); checked = 0
        obs = [(G.nodes[n]["y"], G.nodes[n]["x"]) for n in rnd.sample(nodes, 4)]
        cost = cf(mode, G, weather=rnd.choice(["Clear", "Rain"]), obstacles=obs, profile={"max_slope": 5}, risk=risk)
        h = make_heuristic(G, cost.min_multiplier)
        for _ in range(12):
            s, t = rnd.sample(nodes, 2)
            try: dj = nx.dijkstra_path_length(G, s, t, weight=cost)
            except nx.NetworkXNoPath:
                with self.assertRaises(nx.NetworkXNoPath): nx.astar_path(G, s, t, weight=cost, heuristic=h)
                continue
            route = nx.astar_path(G, s, t, weight=cost, heuristic=h)
            total = sum(cost(u, v) for u, v in zip(route[:-1], route[1:]))
            self.assertAlmostEqual(total, dj, delta=1e-6 * max(dj, 1)); checked += 1
            self.assertEqual((route[0], route[-1]), (s, t))
            for u, v in zip(route[:-1], route[1:]):
                self.assertTrue(G.has_edge(u, v))                                           # connected
                best = cost.best_edge(u, v); self.assertEqual(cost.edge_cost(u, v, best), cost(u, v))
                self.assertLessEqual(cost(u, v), min(cost.edge_cost(u, v, a) for a in G[u][v].values()) + 1e-12)   # cheapest parallel edge
        self.assertGreater(checked, 3)
        bad, n = reverse_dijkstra_violations(G, cost, cost.min_multiplier, rnd.choice(nodes)); self.assertEqual(bad, 0, (mode, n))

    def test_each_mode_stub_risk(self):
        for mode in MODES:
            for seed in (3, 4, 5): self.run_mode(mode, RiskStub(), seed)

    def test_each_mode_real_risk_model(self):
        for mode in MODES: self.run_mode(mode, RISK, 11)

    def test_heuristic_scale_1_would_be_inadmissible_for_balanced(self):   # shows the 0.8 is necessary, not decorative
        G, rnd = random_grid(7, parallel=0)
        for _, _, e in G.edges(data=True): e.update(highway_type="footway", slope=0, surface_class="asphalt", is_steps=False, wheelchair_tag=None, length=haversine_m(0, 0, 0, 0) or e["length"])
        cost = cf("balanced", G, risk=RiskStub()); t = list(G.nodes)[-1]
        bad1, _ = reverse_dijkstra_violations(G, cost, 1.0, t); bad08, _ = reverse_dijkstra_violations(G, cost, 0.8, t)
        self.assertGreater(bad1, 0); self.assertEqual(bad08, 0)


class ParallelEdges(unittest.TestCase):
    def test_cheapest_not_shortest_parallel_edge_is_used(self):
        G = nx.MultiDiGraph(); G.add_node(1, y=19.0, x=73.0); G.add_node(2, y=19.0, x=73.001)
        G.add_edge(1, 2, length=100, highway_type="residential", surface_class="gravel", slope=6)       # shorter but rough + steep
        G.add_edge(1, 2, length=140, highway_type="residential", surface_class="asphalt", slope=0)      # longer but easy
        self.assertEqual(cf("fastest", G).best_edge(1, 2)["length"], 100)        # 115 < 140
        self.assertEqual(cf("comfortable", G).best_edge(1, 2)["length"], 140)    # shortest-length rule would have picked 100
        self.assertEqual(cf("accessible", G).best_edge(1, 2)["length"], 140)

    def test_best_edge_usable_as_edge_getter(self):
        G = nx.MultiDiGraph(); G.add_node(1, y=19.0, x=73.0); G.add_node(2, y=19.0, x=73.001)
        G.add_edge(1, 2, length=50, highway_type="footway", surface_class="asphalt", slope=0)
        c = cf("comfortable", G); self.assertIs(c.best_edge(G, 1, 2), c.best_edge(1, 2))

    def test_route_risk_uses_edge_geometry(self):
        G = nx.MultiDiGraph(); G.add_node(1, y=19.0, x=73.0); G.add_node(2, y=19.0, x=73.0094)
        G.add_edge(1, 2, length=990, highway_type="residential")
        g = lambda G_, u, v: G_[u][v][0]; obs = [(19.000135, 73.0047)]
        self.assertGreater(RISK.route_risk(G, [1, 2], g, obs, NOW)["avg_probability"], RISK.route_risk(G, [1, 2], g, [], NOW)["avg_probability"])


if __name__ == "__main__":
    unittest.main()
