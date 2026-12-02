"""route_stats.py - route geometry, segments and statistics computed from the SAME edges A* costed
(pass edge_getter = cost_function.best_edge). Unknown slope/surface are reported, never counted as flat/smooth."""
from geometry import edge_obstacle_distances
from routing_costs import OBSTACLE_BLOCK_M


def default_edge_getter(G, u, v):
    data = G.get_edge_data(u, v)
    if not data:
        return {}
    if "length" in data or "geometry" in data or "highway" in data:
        return data
    cands = [a for a in data.values() if isinstance(a, dict)]
    return min(cands, key=lambda a: a.get("length", float("inf"))) if cands else {}


def edge_to_coords(G, u, v, edge_getter=None):
    data = (edge_getter or default_edge_getter)(G, u, v)
    geom = data.get("geometry") if data else None
    if geom is not None and hasattr(geom, "coords"):
        return [(lat, lng) for lng, lat in geom.coords]
    pu, pv = G.nodes[u], G.nodes[v]
    return [(pu["y"], pu["x"]), (pv["y"], pv["x"])]


def route_to_coords(G, route, edge_getter=None):
    coords = []
    for i in range(len(route) - 1):
        seg = edge_to_coords(G, route[i], route[i + 1], edge_getter)
        coords.extend(seg[1:] if coords and coords[-1] == seg[0] else seg)
    return coords


def build_route_segments(G, route, edge_getter=None):
    getter, segments = edge_getter or default_edge_getter, []
    for i in range(len(route) - 1):
        u, v = route[i], route[i + 1]
        e = getter(G, u, v)
        if not e:
            continue
        s = e.get("slope")
        segments.append({"index": i + 1, "from": {"lat": G.nodes[u]["y"], "lng": G.nodes[u]["x"]},
                         "to": {"lat": G.nodes[v]["y"], "lng": G.nodes[v]["x"]}, "length": float(e.get("length", 0)),
                         "surface": e.get("surface", "unknown"), "highway_type": e.get("highway_type", "unknown"),
                         "slope": float(s) if s is not None else 0.0, "slope_known": s is not None,
                         "slope_source": e.get("slope_source", "unknown"), "is_steps": bool(e.get("is_steps", False)),
                         "is_train_line": bool(e.get("is_train_line", False))})
    return segments


def get_route_bounds(route_coords):
    if not route_coords:
        return None
    lats, lngs = [p[0] for p in route_coords], [p[1] for p in route_coords]
    return {"south": min(lats), "west": min(lngs), "north": max(lats), "east": max(lngs)}


def compute_route_stats(G, route, obstacles, current_weather, edge_getter=None):
    getter = edge_getter or default_edge_getter
    total_length = known_len = slope_len = max_slope = 0.0
    surface_counts = {"asphalt": 0, "concrete": 0, "gravel": 0}
    highway_counts = {}
    obstacle_count = barrier_count = steps_count = 0
    unknown_surface_len = estimated_time = 0.0
    for u, v in zip(route[:-1], route[1:]):
        e = getter(G, u, v)
        if not e:
            continue
        length = e.get("length", 0)
        total_length += length
        slope = e.get("slope")
        if slope is not None:                                   # unknown slope is excluded, not counted as 0
            known_len += length
            slope_len += slope * length
            max_slope = max(max_slope, slope)
        surface = e.get("surface", "unknown")
        surface_counts[surface] = surface_counts.get(surface, 0) + length
        if surface == "unknown":
            unknown_surface_len += length
        ht = e.get("highway_type", "unknown")
        highway_counts[ht] = highway_counts.get(ht, 0) + length

        # rough walking-time estimate (unchanged formula); unknown slope contributes no slope slowdown here
        slope_penalty = max(0, (slope or 0) / 5) * 0.5
        surface_penalty = {"asphalt": 0, "concrete": 0.2, "gravel": 1.0}.get(surface, 0.5)
        wet = 0
        if current_weather in ("Rain", "Snow", "Drizzle", "Thunderstorm"):
            wet = 1.0 if surface == "gravel" else 0.5
        speed = max(1.0, 5.0 - slope_penalty - surface_penalty - wet)
        estimated_time += (length / 1000) / speed * 60

        if obstacles and min(edge_obstacle_distances(G, u, v, e, obstacles), default=float("inf")) < OBSTACLE_BLOCK_M:
            obstacle_count += 1                                  # same 40 m / edge-geometry rule the cost uses
        if e.get("is_steps"):
            steps_count += 1
        if e.get("is_steps") or str(e.get("barrier")) in ("steps", "kerb", "bollard", "gate"):
            barrier_count += 1

    avg_slope = slope_len / known_len if known_len > 0 else 0.0
    weather_penalty = 0
    if current_weather == "Rain":
        weather_penalty = surface_counts.get("gravel", 0) * 4.0
    elif current_weather == "Snow":
        weather_penalty = total_length * 0.1
    score = 100
    if max_slope > 8: score -= 40
    elif max_slope > 5: score -= min(30, (max_slope - 5) * 6)
    elif max_slope > 3: score -= min(15, (max_slope - 3) * 5)
    score -= min(25, obstacle_count * 8)
    score -= min(25, barrier_count * 10)
    score -= min(20, (surface_counts.get("gravel", 0) / total_length * 100) if total_length else 0)
    ped = sum(l for h, l in highway_counts.items() if h in ("footway", "pedestrian", "path"))
    score += (ped / total_length * 10) if total_length else 0
    pct = lambda x: round(x / total_length * 100, 1) if total_length else 0
    return {"length": round(total_length, 2), "avg_slope": round(avg_slope, 2), "max_slope": round(max_slope, 2),
            "surface_breakdown": {k: pct(v) for k, v in surface_counts.items()},
            "highway_breakdown": {k: pct(v) for k, v in highway_counts.items()},
            "obstacle_count": obstacle_count, "barrier_count": barrier_count, "steps_count": steps_count,
            "weather_penalty": round(weather_penalty, 2), "estimated_time": round(estimated_time, 1),
            "accessibility_score": round(max(0, min(100, score)), 1),
            "unknown_slope_pct": round(100 - pct(known_len), 1) if total_length else 0.0,
            "unknown_surface_pct": pct(unknown_surface_len)}
