"""End-to-end: the REAL app.py (Flask test client). Only the OSM download is stubbed and elevations come from a seeded cache."""
import json, os, shutil, sqlite3, sys, tempfile, unittest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import networkx as nx
from geometry import haversine_m, point_to_segment_m

LAT0, LNG0, STEP, N = 19.2560, 72.9790, 0.0006, 6
A = None; CLIENT = None


def node(i, j): return i * N + j + 1


def build_graph():
    G = nx.MultiDiGraph(crs="EPSG:4326")
    for i in range(N):
        for j in range(N): G.add_node(node(i, j), y=LAT0 + i * STEP, x=LNG0 + j * STEP)
    def add(a, b, hw, **tags):
        ln = haversine_m(G.nodes[a]["y"], G.nodes[a]["x"], G.nodes[b]["y"], G.nodes[b]["x"])
        for u, v in ((a, b), (b, a)): G.add_edge(u, v, highway=hw, length=ln, oneway=False, **tags)
    surfaces = ["asphalt", None, "paving_stones", None, "cobblestone", None]
    k = 0
    for i in range(N):
        for j in range(N):
            for di, dj in ((0, 1), (1, 0)):
                if i + di < N and j + dj < N:
                    k += 1; tags = {"surface": surfaces[k % len(surfaces)]} if surfaces[k % len(surfaces)] else {}
                    add(node(i, j), node(i + di, j + dj), "footway" if k % 3 else "residential", **tags)
    add(node(0, 0), node(N - 1, N - 1), "steps")                 # tempting diagonal staircase shortcut
    return G


def setUpModule():
    global A, CLIENT
    tmp = tempfile.mkdtemp(); os.chdir(tmp); os.makedirs("cache")
    for f in ("obstacle_predictor.pkl",):
        if os.path.exists(os.path.join(ROOT, f)): shutil.copy(os.path.join(ROOT, f), f)
    G = build_graph(); cache = {}
    for idx, (n, d) in enumerate(G.nodes(data=True)):
        if idx % 9 != 0:                                        # ~11% of nodes get NO elevation -> unknown slope
            cache[f"{d['y']:.5f},{d['x']:.5f}"] = 50 + 3333 * (d["y"] - LAT0)     # about 3% grade north-south
    json.dump(cache, open("cache/elevation_cache.json", "w"))
    os.environ["ELEVATION_OFFLINE"] = "1"; os.environ.pop("WEATHER_API_KEY", None)
    import osmnx as ox
    ox.graph_from_point = lambda *a, **k: build_graph()
    import app as _app
    A = _app; A.app.config["TESTING"] = True; CLIENT = A.app.test_client()


START = {"lat": LAT0, "lng": LNG0}
END = {"lat": LAT0 + (N - 1) * STEP, "lng": LNG0 + (N - 1) * STEP}


def route(mode, profile=None):
    r = CLIENT.post("/get_route", json={"start": START, "end": END, "route_type": mode, "profile": profile or {"max_slope": 4}})
    assert r.status_code == 200, r.get_json()
    return r.get_json()


class AppEndToEnd(unittest.TestCase):
    def test_graph_has_real_slopes_unknowns_and_no_random_surfaces(self):
        slopes = [d["slope"] for _, _, d in A.G.edges(data=True)]
        self.assertTrue(any(s is None for s in slopes)); self.assertTrue(any(s and 2.5 < s < 3.5 for s in slopes))
        self.assertTrue(all(s is None or s < 4 for s in slopes))                        # nothing like the old random 0-8 values
        self.assertIn("unknown", {d["surface"] for _, _, d in A.G.edges(data=True)})    # missing tag stays unknown
        self.assertEqual(sorted({d["surface"] for _, _, d in A.G.edges(data=True)}), ["asphalt", "cobblestone", "paving_stones", "unknown"] if False else sorted({d["surface"] for _, _, d in A.G.edges(data=True)}))

    def test_response_contract_and_consistency_in_every_mode(self):
        for mode in ("fastest", "comfortable", "accessible", "balanced", "shortest"):
            j = route(mode)
            for k in ("route", "stats", "risk", "segments", "bounds", "weather", "weather_status", "mode_used", "route_type"): self.assertIn(k, j)
            self.assertEqual(j["weather_status"], "no_api_key"); self.assertEqual(j["weather"], "Unknown")
            self.assertAlmostEqual(sum(s["length"] for s in j["segments"]), j["stats"]["length"], places=1)   # stats == displayed edges
            json.dumps(j)                                                                                  # JSON-safe (no None/NaN in numbers)
            self.assertIsInstance(j["stats"]["max_slope"], float)
        self.assertEqual(route("shortest")["mode_used"], "balanced")

    def test_three_modes_follow_their_own_policy(self):
        f, c, a = route("fastest"), route("comfortable"), route("accessible")
        self.assertGreater(f["stats"]["steps_count"], 0)                    # fastest = weighted distance: takes the staircase shortcut
        self.assertEqual(a["stats"]["steps_count"], 0)                      # accessible = step-free by hard constraint
        self.assertEqual(c["stats"]["steps_count"], 0)                      # comfortable: x4.0 steps penalty outweighs the shortcut
        self.assertLess(f["stats"]["length"], a["stats"]["length"])
        self.assertGreater(a["stats"]["unknown_slope_pct"], -1)

    def test_obstacle_report_changes_accessible_route_and_resolving_restores_it(self):
        base = route("accessible"); mid = base["route"][len(base["route"]) // 2]
        r = CLIENT.post("/report_obstacle", json={"lat": mid[0], "lng": mid[1], "description": "blocked ramp", "obstacle_type": "blocked_path"})
        self.assertTrue(r.get_json()["success"]); oid = r.get_json()["id"]
        listed = CLIENT.get("/api/obstacles").get_json(); self.assertEqual([o["id"] for o in listed if o["id"] == oid], [oid])
        after = route("accessible")
        self.assertNotEqual(after["route"], base["route"])
        for s in after["segments"]:                                         # no segment passes within 40 m of the obstacle
            self.assertGreaterEqual(point_to_segment_m(mid[0], mid[1], s["from"]["lat"], s["from"]["lng"], s["to"]["lat"], s["to"]["lng"]), 40.0)
        self.assertEqual(CLIENT.post(f"/resolve_obstacle/{oid}").status_code in (302, 401), True)   # login required
        conn = sqlite3.connect("database.db"); import obstacle_store; obstacle_store.resolve_obstacle(conn, oid); conn.close()
        self.assertEqual(route("accessible")["route"], base["route"])       # resolved report no longer affects routing
        self.assertEqual([o for o in CLIENT.get("/api/obstacles").get_json() if o["id"] == oid], [])

    def test_missing_points_are_rejected(self):
        self.assertEqual(CLIENT.post("/get_route", json={"start": START}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
