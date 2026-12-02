"""
apply_final_fixes.py - applies the final-round fixes to app.py and static/js/main.js by exact text anchors.
Run from the project folder:   python apply_final_fixes.py
 - Nothing is written unless EVERY app.py anchor is found (all-or-nothing). Backups: app.py.bak3, main.js.bak3.
 - Safe to run twice. Handles Windows CRLF.
New modules it expects next to app.py: geometry.py elevation.py graph_data.py routing_costs.py ml_risk.py
                                       weather.py obstacle_store.py route_stats.py
"""
import os, re, shutil, sys

def read(p):
    raw = open(p, "r", encoding="utf-8", newline="").read()
    return raw.replace("\r\n", "\n"), "\r\n" in raw
def write(p, t, crlf):
    open(p, "w", encoding="utf-8", newline="").write(t.replace("\n", "\r\n") if crlf else t)
def sub1(pattern, repl, s, what, flags=re.S):
    new, n = re.subn(pattern, lambda m: repl, s, count=1, flags=flags)
    if n != 1: sys.exit(f"ANCHOR NOT FOUND in app.py: {what}\n(nothing was written)")
    return new

NEW_IMPORTS = ("from graph_data import EXTRA_OSM_TAGS, annotate_edges, enrich_graph_with_elevation, graph_quality_summary\n"
               "from elevation import calculate_slope_percent\n"
               "from obstacle_store import ensure_obstacle_columns, active_obstacles, add_obstacle, resolve_obstacle, list_active_obstacles\n"
               "from weather import fetch_weather\n"
               "from route_stats import (edge_to_coords as _rs_edge_to_coords, route_to_coords as _rs_route_to_coords,\n"
               "                         build_route_segments as _rs_build_segments, get_route_bounds as _rs_bounds, compute_route_stats)\n")

GRAPH_BLOCK = '''# --- Load map data and add accessibility data from OSM tags + real elevation ---
# Hiranandani Estate, Thane
center_point = (19.2575, 72.9810)  # latitude, longitude

print("Loading map data around Hiranandani Estate...")

# OSMnx keeps only a short default tag list: add the accessibility tags the routing uses.
ox.settings.useful_tags_way = sorted(set(ox.settings.useful_tags_way) | set(EXTRA_OSM_TAGS))

G = ox.graph_from_point(
    center_point,
    dist=1200,
    dist_type="bbox",
    network_type="walk",
    simplify=True,
    retain_all=False
)

print("Map data loaded successfully!")

print("Adding accessibility data to the graph (OSM tags + elevation)...")
_annot = annotate_edges(G)
_elev = enrich_graph_with_elevation(
    G,
    cache_path=os.path.join("cache", "elevation_cache.json"),
    offline=os.getenv("ELEVATION_OFFLINE", "0") == "1",
)
print(graph_quality_summary(G, _annot, _elev))

'''

OBST_FN = '''def get_recent_obstacles():
    """Active (not resolved) reports from the last 24 h, as (lat, lng) tuples."""
    conn = sqlite3.connect('database.db')
    try:
        return active_obstacles(conn)
    finally:
        conn.close()

'''

ELEV_FN = '''def get_elevation(lat, lng):
    """Elevation (m) from the batched/cached pipeline in elevation.py. Returns None when unavailable - never 0.0."""
    from elevation import get_elevations
    out, _ = get_elevations([(lat, lng)], cache_path=os.path.join("cache", "elevation_cache.json"))
    return out.get(f"{lat:.5f},{lng:.5f}")

def calculate_slope(elev1, elev2, distance):
    """Percent grade |z2 - z1| / distance * 100. None when it cannot be computed (missing elevation, distance <= 0)."""
    return calculate_slope_percent(elev1, elev2, distance)

'''

HELPERS = '''def edge_to_coords(G, u, v, edge_getter=None):
    return _rs_edge_to_coords(G, u, v, edge_getter or get_best_edge_data)


def route_to_coords(G, route, edge_getter=None):
    return _rs_route_to_coords(G, route, edge_getter or get_best_edge_data)


def build_route_segments(G, route, edge_getter=None):
    return _rs_build_segments(G, route, edge_getter or get_best_edge_data)


def get_route_bounds(route_coords):
    return _rs_bounds(route_coords)

'''

STATS_FN = '''def calculate_route_stats(G, route, obstacles, current_weather, edge_getter=None):
    """Route statistics from the SAME edges A* costed (see route_stats.py)."""
    return compute_route_stats(G, route, obstacles, current_weather, edge_getter or get_best_edge_data)


'''

COST_BLOCK = '''        try:
            # Edge-cost function for this route type (ML risk applied inside). Parallel edges are resolved by cost.
            cost_func = make_cost_function(
                route_type, G, None,
                {"weather": current_weather, "obstacles": recent_obstacles, "profile": user_profile},
                RISK,
            )
            # Admissible heuristic: k x straight-line distance, k = lowest possible cost multiplier of THIS mode
            # (1.0 for fastest/comfortable/accessible, 0.8 for balanced). Unknown route types resolve to balanced.
            heuristic = make_heuristic(G, cost_func.min_multiplier)
            edge_getter = cost_func.best_edge   # geometry, segments, statistics and risk use the edges A* costed
'''

OBST_EP = '''@app.route('/api/obstacles')
def api_obstacles():
    """Active (unresolved, last 24 h) obstacle reports for the map."""
    conn = sqlite3.connect('database.db')
    try:
        return jsonify(list_active_obstacles(conn))
    finally:
        conn.close()


@app.route('/resolve_obstacle/<int:obstacle_id>', methods=['POST'])
@login_required
def resolve_obstacle_endpoint(obstacle_id):
    conn = sqlite3.connect('database.db')
    try:
        ok = resolve_obstacle(conn, obstacle_id)
    finally:
        conn.close()
    if not ok:
        return jsonify({"error": "Obstacle not found or already resolved"}), 404
    return jsonify({"success": True})

'''

def patch_app(s):
    if "from graph_data import" in s:
        return s, "app.py already patched, skipped"
    s = sub1(r"(import json ?\n)", "import json \n" + NEW_IMPORTS, s, "import json")
    s = sub1(r"from routing_costs import make_cost_function, HEURISTIC_SCALE", "from routing_costs import make_cost_function, make_heuristic", s, "routing_costs import line")
    s = sub1(r"    conn\.commit\(\)\n    conn\.close\(\)\n\nmigrate_db\(\)", "    ensure_obstacle_columns(conn)\n    conn.commit()\n    conn.close()\n\nmigrate_db()", s, "migrate_db end")
    s = sub1(r"# --- Load map data and add simulated accessibility data ---.*?print\(\"Accessibility data added \(using simulated data for development\)\.\"\)\n", GRAPH_BLOCK, s, "graph load + simulated loop")
    s = sub1(r"def get_recent_obstacles\(\):.*?(?=# --- NEW: HELPER FUNCTION TO GET WEATHER)", OBST_FN, s, "get_recent_obstacles")
    s = sub1(r"def get_elevation\(lat, lng\):.*?(?=from shapely\.geometry import LineString)", ELEV_FN, s, "get_elevation/calculate_slope")
    s = sub1(r"def edge_to_coords\(G, u, v\):.*?(?=# --- ADVANCED COST FUNCTION WITH PATH TYPE PENALTIES \(Phase 4\) ---)", HELPERS, s, "edge/route helpers")
    s = sub1(r"def calculate_route_stats\(G, route, obstacles, current_weather\):.*?(?=@app\.route\('/get_route', methods=\['POST'\]\))", STATS_FN, s, "calculate_route_stats")
    s = sub1(r"        current_weather = get_current_weather\(WEATHER_API_KEY\)\n",
             "        weather_info = fetch_weather(WEATHER_API_KEY,\n                                     (start_point['lat'] + end_point['lat']) / 2,\n                                     (start_point['lng'] + end_point['lng']) / 2)\n        current_weather = weather_info[\"condition\"]\n", s, "weather call in get_route")
    s = sub1(r"        # A\* heuristic: straight-line distance\..*?RISK,\n            \)\n", COST_BLOCK, s, "heuristic + cost function block")
    s = sub1(r"route_coords = route_to_coords\(G, route\)\n", "route_coords = route_to_coords(G, route, edge_getter)\n", s, "route_to_coords call")
    s, n = re.subn(r"calculate_route_stats\(G, route, recent_obstacles, current_weather\)", "calculate_route_stats(G, route, recent_obstacles, current_weather, edge_getter)", s)
    if n < 1: sys.exit("ANCHOR NOT FOUND in app.py: calculate_route_stats calls")
    s = sub1(r"segments = build_route_segments\(G, route\)\n", "segments = build_route_segments(G, route, edge_getter)\n", s, "build_route_segments call")
    s = sub1(r"RISK\.route_risk\(G, route, get_best_edge_data, recent_obstacles\)", "RISK.route_risk(G, route, edge_getter, recent_obstacles)", s, "route_risk call")
    s = sub1(r"(                \"weather\": current_weather,\n)", "\\1", s, "jsonify weather line") if False else s
    s = sub1(r"\"weather\": current_weather,\n", "\"weather\": current_weather,\n                \"weather_status\": weather_info[\"status\"],\n                \"mode_used\": cost_func.mode,\n", s, "jsonify weather field")
    s = sub1(r"        conn = sqlite3\.connect\('database\.db'\)\n        cursor = conn\.cursor\(\)\n        cursor\.execute\(\n            \"INSERT INTO obstacles \(lat, lng, reported_at, description\) VALUES \(\?, \?, \?, \?\)\",\n            \(lat, lng, int\(time\.time\(\)\), description\)\n        \)\n        conn\.commit\(\)\n        conn\.close\(\)\n",
             "        conn = sqlite3.connect('database.db')\n        obstacle_id = add_obstacle(conn, lat, lng, description, data.get('obstacle_type', 'other'))\n        conn.close()\n", s, "report_obstacle insert")
    s = sub1(r"return jsonify\(\{\"success\": True, \"message\": \"Obstacle reported successfully\.\"\}\)", "return jsonify({\"success\": True, \"message\": \"Obstacle reported successfully.\", \"id\": obstacle_id})", s, "report_obstacle response")
    s = sub1(r"@app\.route\('/api/obstacles'\).*?(?=#for ML risk snapshot)", OBST_EP, s, "/api/obstacles")
    s = sub1(r"#Helper function for routes\ndef build_route_segments\(G, route\):.*?(?=# --- NEW: DASHBOARD ROUTES ---)", "", s, "duplicate build_route_segments/get_route_bounds")
    s = s.replace("http://api.openweathermap.org", "https://api.openweathermap.org")
    return s, "app.py patched"

def patch_js(s):
    if "resolveObstacle" in s:
        return s, "main.js already patched, skipped"
    notes = []
    new_fn = ('''function addObstacleMarker(lat, lng, description, id, type) {
    const text = description ? ': ' + String(description).replace(/[<>&]/g, '') : '';
    const kind = type && type !== 'other' ? ' (' + String(type).replace(/[<>&_]/g, ' ') + ')' : '';
    const btn = id ? `<br><button onclick="resolveObstacle(${Number(id)})" style="margin-top:6px;padding:3px 8px;cursor:pointer">✓ Mark resolved</button>` : '';
    L.marker([lat, lng], { icon: OBSTACLE_ICON, zIndexOffset: -100 }).addTo(obstacleLayer)
        .bindPopup('⚠ Reported obstacle' + kind + text + btn);
}
async function resolveObstacle(id) {
    try {
        const res = await fetch('/resolve_obstacle/' + id, { method: 'POST' });
        if (res.status === 401 || res.redirected) { alert('Please log in to mark an obstacle as resolved.'); return; }
        const data = await res.json();
        if (data.success) { map.closePopup(); await loadObstacles(); } else { alert(data.error || 'Could not resolve.'); }
    } catch (e) { alert('Could not resolve obstacle.'); }
}
''')
    s, n1 = re.subn(r"function addObstacleMarker\(lat, lng, description\) \{.*?\n\}\n", lambda m: new_fn, s, count=1, flags=re.S)
    s, n2 = re.subn(r"addObstacleMarker\(o\.lat, o\.lng, o\.description\)", "addObstacleMarker(o.lat, o.lng, o.description, o.id, o.obstacle_type)", s)
    s, n3 = re.subn(r"addObstacleMarker\(e\.latlng\.lat, e\.latlng\.lng, description\);", "loadObstacles();", s)
    s, n4 = re.subn(r"\$\{seg\.slope\.toFixed\(1\)\}% slope", "${seg.slope_known === false ? 'slope n/a' : seg.slope.toFixed(1) + '% slope'}", s)
    return s, f"main.js patched (obstacle popup {bool(n1)}, load {bool(n2)}, report {bool(n3)}, slope n/a {bool(n4)})"

for need in ("geometry.py", "elevation.py", "graph_data.py", "routing_costs.py", "ml_risk.py", "weather.py", "obstacle_store.py", "route_stats.py"):
    if not os.path.exists(need): sys.exit(f"MISSING {need} next to app.py")
if not os.path.exists("app.py"): sys.exit("Run from the project folder (app.py not found)")
app_t, app_crlf = read("app.py")
new_app, msg_app = patch_app(app_t)
js_path = os.path.join("static", "js", "main.js")
js_t = js_crlf = None
if os.path.exists(js_path):
    js_t, js_crlf = read(js_path); new_js, msg_js = patch_js(js_t)
if new_app != app_t:
    shutil.copy("app.py", "app.py.bak3"); write("app.py", new_app, app_crlf)
print(msg_app)
if js_t is not None:
    if new_js != js_t:
        shutil.copy(js_path, js_path + ".bak3"); write(js_path, new_js, js_crlf)
    print(msg_js)
print("DONE. Next: python -m unittest discover -s tests -v   then   python app.py")
