import os, sys, tempfile, unittest, math
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import networkx as nx
from shapely.geometry import LineString
from elevation import calculate_slope_percent, get_elevations
from graph_data import annotate_edges, enrich_graph_with_elevation, normalize_surface, parse_incline_percent
from geometry import point_to_segment_m, edge_obstacle_distances, haversine_m


class Slope(unittest.TestCase):
    def test_flat(self):      self.assertEqual(calculate_slope_percent(10, 10, 100), 0.0)
    def test_uphill(self):    self.assertAlmostEqual(calculate_slope_percent(10, 15, 100), 5.0)
    def test_downhill(self):  self.assertAlmostEqual(calculate_slope_percent(15, 10, 100), 5.0)   # absolute, as in the IEEE formula
    def test_steep(self):     self.assertAlmostEqual(calculate_slope_percent(0, 12, 60), 20.0)
    def test_missing(self):
        self.assertIsNone(calculate_slope_percent(None, 10, 100)); self.assertIsNone(calculate_slope_percent(10, None, 100))
    def test_zero_distance(self):
        self.assertIsNone(calculate_slope_percent(10, 12, 0)); self.assertIsNone(calculate_slope_percent(10, 12, -5))
    def test_nan(self):       self.assertIsNone(calculate_slope_percent(float("nan"), 12, 50))


def tiny_graph():
    G = nx.MultiDiGraph()
    G.add_node(1, y=19.0000, x=73.0); G.add_node(2, y=19.0009, x=73.0); G.add_node(3, y=19.0018, x=73.0)
    G.add_edge(1, 2, length=100.0, highway="footway", surface="asphalt")
    G.add_edge(2, 3, length=100.0, highway="steps", surface=["paving_stones", "gravel"], wheelchair="no")
    return G


class ElevationPipeline(unittest.TestCase):
    def setUp(self): self.tmp = tempfile.mkdtemp(); self.cache = os.path.join(self.tmp, "e.json")

    def test_real_values_become_edge_slope_and_are_cached(self):
        G = tiny_graph(); annotate_edges(G)
        table = {(19.0000, 73.0): 10.0, (19.0009, 73.0): 15.0, (19.0018, 73.0): 15.0}
        calls = []
        def fake(batch): calls.append(len(batch)); return [table[(round(a, 4), round(b, 4))] for a, b in batch]
        st = enrich_graph_with_elevation(G, self.cache, fetchers=[fake], pause_s=0)
        e12 = G[1][2][0]
        self.assertAlmostEqual(e12["slope_percent"], 5.0); self.assertEqual(e12["slope"], e12["slope_percent"])
        self.assertEqual(e12["slope_source"], "dem"); self.assertTrue(e12["elevation_valid"])
        self.assertEqual((e12["elevation_gain_m"], e12["elevation_loss_m"]), (5.0, 0.0))
        self.assertEqual(G[2][3][0]["slope_percent"], 0.0)
        self.assertEqual(st["fetched"], 3)
        n_calls = len(calls)
        st2 = enrich_graph_with_elevation(G, self.cache, fetchers=[fake], pause_s=0)   # second run: all from cache
        self.assertEqual(st2["from_cache"], 3); self.assertEqual(len(calls), n_calls)

    def test_api_failure_gives_unknown_not_zero(self):
        G = tiny_graph(); annotate_edges(G)
        def boom(batch): raise RuntimeError("API down")
        st = enrich_graph_with_elevation(G, self.cache, fetchers=[boom], pause_s=0)
        for _, _, d in G.edges(data=True):
            self.assertIsNone(d["slope_percent"]); self.assertFalse(d["elevation_valid"]); self.assertEqual(d["slope_source"], "unknown")
        self.assertEqual(st["missing"], 3); self.assertFalse(os.path.exists(self.cache))   # failures are not cached

    def test_fails_fast_when_all_providers_are_down(self):
        coords = [(19.0 + i * 1e-4, 73.0) for i in range(450)]            # 5 batches of 100
        calls = []
        def boom(batch): calls.append(1); raise RuntimeError("down")
        _, st = get_elevations(coords, os.path.join(self.tmp, "x.json"), fetchers=[boom], pause_s=0)
        self.assertEqual(st["missing"], 450); self.assertLessEqual(len(calls), 4)    # 2 batches x 2 attempts, not 10

    def test_partial_data(self):
        G = tiny_graph(); annotate_edges(G)
        def partial(batch): return [10.0 if round(a, 4) == 19.0 else (12.0 if round(a, 4) == 19.0009 else None) for a, b in batch]
        enrich_graph_with_elevation(G, self.cache, fetchers=[partial], pause_s=0)
        self.assertIsNotNone(G[1][2][0]["slope_percent"]); self.assertIsNone(G[2][3][0]["slope_percent"])

    def test_fallback_provider_fills_gaps(self):
        G = tiny_graph(); annotate_edges(G)
        first = lambda b: [None] * len(b)
        second = lambda b: [20.0 + i for i, _ in enumerate(b)]
        st = enrich_graph_with_elevation(G, self.cache, fetchers=[first, second], pause_s=0)
        self.assertEqual(st["missing"], 0)

    def test_osm_incline_used_only_when_dem_unknown(self):
        G = nx.MultiDiGraph(); G.add_node(1, y=19.0, x=73.0); G.add_node(2, y=19.0009, x=73.0)
        G.add_edge(1, 2, length=100.0, highway="footway", incline="8%"); annotate_edges(G)
        enrich_graph_with_elevation(G, self.cache, fetchers=[lambda b: [None] * len(b)], pause_s=0)
        d = G[1][2][0]; self.assertEqual((d["slope_percent"], d["slope_source"], d["elevation_valid"]), (8.0, "osm_incline", False))


class SurfaceAndBarriers(unittest.TestCase):
    def test_surface_mapping_and_unknown(self):
        self.assertEqual(normalize_surface("asphalt"), ("asphalt", "asphalt", True))
        self.assertEqual(normalize_surface("paving_stones")[:2], ("paving_stones", "concrete"))
        self.assertEqual(normalize_surface("sett")[:2], ("cobblestone", "gravel"))
        self.assertEqual(normalize_surface(["asphalt", "gravel"])[1], "gravel")        # roughest wins
        self.assertEqual(normalize_surface(None), ("unknown", None, False))
        self.assertEqual(normalize_surface("weird_value"), ("unknown", None, False))   # not silently smooth
    def test_incline_parse(self):
        self.assertEqual(parse_incline_percent("-6%"), 6.0); self.assertIsNone(parse_incline_percent("up"))
        self.assertAlmostEqual(parse_incline_percent("5°"), 8.749, places=2)
    def test_annotate(self):
        G = tiny_graph(); c = annotate_edges(G)
        self.assertEqual(c["steps"], 1); self.assertTrue(G[2][3][0]["is_steps"]); self.assertEqual(G[2][3][0]["wheelchair_tag"], "no")
        self.assertFalse(G[1][2][0]["is_steps"]); self.assertEqual(c["surface_known"], 2)
        self.assertIn("surface_class", G[1][2][0])
    def test_access_restricted(self):
        G = nx.MultiDiGraph(); G.add_node(1, y=0, x=0); G.add_node(2, y=0, x=0.001)
        G.add_edge(1, 2, highway="footway", access="private"); G.add_edge(1, 2, highway="footway", access="private", foot="yes")
        annotate_edges(G); self.assertTrue(G[1][2][0]["access_restricted"]); self.assertFalse(G[1][2][1]["access_restricted"])


class ObstacleGeometry(unittest.TestCase):
    def test_distance_to_midpoint_not_to_start_node(self):
        G = nx.MultiDiGraph(); G.add_node(1, y=19.0, x=73.0); G.add_node(2, y=19.0, x=73.0 + 0.0094)   # ~1 km east-west edge
        G.add_edge(1, 2, length=990.0)
        obs = (19.0002, 73.0047)                                    # ~22 m north of the MIDDLE of the edge
        d_edge = edge_obstacle_distances(G, 1, 2, G[1][2][0], [obs])[0]
        d_start = haversine_m(19.0, 73.0, *obs)
        self.assertLess(d_edge, 40); self.assertGreater(d_start, 400)   # old start-node rule would have missed it
    def test_multi_vertex_geometry(self):
        G = nx.MultiDiGraph(); G.add_node(1, y=19.0, x=73.0); G.add_node(2, y=19.0, x=73.002)
        line = LineString([(73.0, 19.0), (73.001, 19.001), (73.002, 19.0)])            # bends north
        G.add_edge(1, 2, length=300.0, geometry=line)
        self.assertLess(edge_obstacle_distances(G, 1, 2, G[1][2][0], [(19.001, 73.001)])[0], 1.0)
    def test_beyond_end_clamps_to_endpoint(self):
        d = point_to_segment_m(19.0, 73.003, 19.0, 73.0, 19.0, 73.001)
        self.assertAlmostEqual(d, haversine_m(19.0, 73.003, 19.0, 73.001), delta=5)


if __name__ == "__main__":
    unittest.main()
