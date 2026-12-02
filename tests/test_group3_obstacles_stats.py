import os, sys, sqlite3, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import networkx as nx
from obstacle_store import ensure_obstacle_columns, add_obstacle, active_obstacles, list_active_obstacles, resolve_obstacle, OBSTACLE_TTL_S
from route_stats import compute_route_stats, route_to_coords, build_route_segments
from routing_costs import make_cost_function
from shapely.geometry import LineString


def legacy_db():                       # the ORIGINAL schema + a pre-existing report
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE obstacles (id INTEGER PRIMARY KEY AUTOINCREMENT, lat REAL NOT NULL, lng REAL NOT NULL, reported_at INTEGER NOT NULL, description TEXT)")
    c.execute("INSERT INTO obstacles (lat, lng, reported_at, description) VALUES (19.0, 73.0, 1000, 'old report')"); c.commit()
    return c


class ObstacleLifecycle(unittest.TestCase):
    def test_migration_is_idempotent_and_keeps_old_reports(self):
        c = legacy_db(); ensure_obstacle_columns(c); ensure_obstacle_columns(c)
        self.assertEqual(c.execute("SELECT COUNT(*), status, obstacle_type FROM obstacles").fetchone(), (1, "active", "other"))
        self.assertEqual(active_obstacles(c, now=1000 + 60), [(19.0, 73.0)])          # old row still usable

    def test_expired_reports_are_ignored(self):
        c = legacy_db(); ensure_obstacle_columns(c)
        self.assertEqual(active_obstacles(c, now=1000 + OBSTACLE_TTL_S + 1), [])

    def test_resolved_reports_do_not_affect_routing(self):
        c = legacy_db(); ensure_obstacle_columns(c); oid = add_obstacle(c, 19.1, 73.1, "blocked ramp", "stairs", now=5000)
        self.assertIn((19.1, 73.1), active_obstacles(c, now=5100))
        self.assertTrue(resolve_obstacle(c, oid, now=5200)); self.assertNotIn((19.1, 73.1), active_obstacles(c, now=5300))
        self.assertFalse(resolve_obstacle(c, oid))                                     # already resolved
        self.assertEqual([o["id"] for o in list_active_obstacles(c, now=5300)], [1] if True else [])

    def test_unknown_type_falls_back_to_other(self):
        c = legacy_db(); ensure_obstacle_columns(c); add_obstacle(c, 1, 1, "x", "<script>", now=5000)
        self.assertEqual(c.execute("SELECT obstacle_type FROM obstacles ORDER BY id DESC LIMIT 1").fetchone()[0], "other")


class _Risk:
    def multiplier(self, *a, **k): return 1.0


def two_route_graph():
    G = nx.MultiDiGraph()
    for n, (y, x) in {1: (19.0, 73.0), 2: (19.0, 73.0094), 3: (19.003, 73.0047)}.items(): G.add_node(n, y=y, x=x)
    G.add_edge(1, 2, length=990.0, highway_type="footway", surface="asphalt", surface_class="asphalt", slope=2.0, slope_source="dem")
    G.add_edge(1, 2, length=1500.0, highway_type="footway", surface="asphalt", surface_class="asphalt", slope=0.5,
               geometry=LineString([(73.0, 19.0), (73.0047, 19.003), (73.0094, 19.0)]), slope_source="dem")
    return G


class StatsAndGeometryUseTheCostedEdge(unittest.TestCase):
    def test_parallel_edge_geometry_and_stats_match_the_edge_the_mode_chose(self):
        G = two_route_graph(); obs = [(19.000135, 73.0047)]                           # beside the straight edge's middle
        cost = make_cost_function("accessible", G, None, {"weather": "Clear", "obstacles": obs, "profile": {}}, _Risk())
        route = [1, 2]
        self.assertEqual(cost.best_edge(1, 2)["length"], 1500.0)                       # straight edge is blocked -> curved edge chosen
        coords = route_to_coords(G, route, cost.best_edge)
        self.assertEqual(len(coords), 3)                                               # the curved geometry, not the straight line
        st = compute_route_stats(G, route, obs, "Clear", cost.best_edge)
        self.assertEqual(st["length"], 1500.0); self.assertEqual(st["obstacle_count"], 0)
        self.assertEqual(build_route_segments(G, route, cost.best_edge)[0]["length"], 1500.0)
        wrong = compute_route_stats(G, route, obs, "Clear")                            # default getter = shortest edge
        self.assertEqual(wrong["length"], 990.0); self.assertEqual(wrong["obstacle_count"], 1)

    def test_unknown_slope_reported_not_zeroed_and_json_safe(self):
        G = nx.MultiDiGraph(); G.add_node(1, y=19.0, x=73.0); G.add_node(2, y=19.0, x=73.001); G.add_node(3, y=19.0, x=73.002)
        G.add_edge(1, 2, length=100.0, highway_type="footway", surface="asphalt", slope=4.0)
        G.add_edge(2, 3, length=100.0, highway_type="steps", surface="unknown", slope=None, is_steps=True)
        st = compute_route_stats(G, [1, 2, 3], [], "Clear")
        self.assertEqual(st["avg_slope"], 4.0); self.assertEqual(st["max_slope"], 4.0)     # unknown edge excluded, not averaged as 0
        self.assertEqual(st["unknown_slope_pct"], 50.0); self.assertEqual(st["unknown_surface_pct"], 50.0)
        self.assertEqual((st["steps_count"], st["barrier_count"]), (1, 1))
        import json; json.dumps(st); json.dumps(build_route_segments(G, [1, 2, 3]))        # no None / NaN reaches the frontend
        self.assertFalse(build_route_segments(G, [1, 2, 3])[1]["slope_known"])

    def test_all_unknown_slope_gives_numeric_zero_with_flag(self):
        G = nx.MultiDiGraph(); G.add_node(1, y=19.0, x=73.0); G.add_node(2, y=19.0, x=73.001)
        G.add_edge(1, 2, length=100.0, highway_type="footway", surface="asphalt", slope=None)
        st = compute_route_stats(G, [1, 2], [], "Clear"); self.assertEqual((st["max_slope"], st["unknown_slope_pct"]), (0.0, 100.0))


if __name__ == "__main__":
    unittest.main()
