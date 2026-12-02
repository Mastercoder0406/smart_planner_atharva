"""graph_data.py - turn raw OSM edge tags into routing attributes and attach real elevation/slope.
No random data. Missing information stays explicit ('unknown' / None)."""
import re
from elevation import calculate_slope_percent, get_elevations

# OSMnx only keeps a short default tag list. Add these BEFORE ox.graph_from_point(...):
EXTRA_OSM_TAGS = ["surface", "incline", "wheelchair", "kerb", "barrier", "foot", "access",
                  "sidewalk", "smoothness", "crossing", "railway"]

# raw OSM surface value -> (label kept on the edge, penalty class used by the cost tables)
# Penalty classes are the three that already existed (asphalt / concrete / gravel); no new coefficients.
_SURFACE = {
    "asphalt": ("asphalt", "asphalt"), "paved": ("asphalt", "asphalt"), "chipseal": ("asphalt", "asphalt"),
    "concrete": ("concrete", "concrete"), "concrete:plates": ("concrete", "concrete"),
    "concrete:lanes": ("concrete", "concrete"), "cement": ("concrete", "concrete"),
    "paving_stones": ("paving_stones", "concrete"), "paving_stones:30": ("paving_stones", "concrete"),
    "cobblestone": ("cobblestone", "gravel"), "sett": ("cobblestone", "gravel"),
    "unhewn_cobblestone": ("cobblestone", "gravel"), "cobblestone:flattened": ("cobblestone", "gravel"),
    "gravel": ("gravel", "gravel"), "fine_gravel": ("gravel", "gravel"), "pebblestone": ("gravel", "gravel"),
    "compacted": ("gravel", "gravel"),
    "unpaved": ("unpaved", "gravel"), "dirt": ("unpaved", "gravel"), "earth": ("unpaved", "gravel"),
    "mud": ("unpaved", "gravel"), "grass": ("unpaved", "gravel"), "clay": ("unpaved", "gravel"),
    "ground": ("ground", "gravel"), "sand": ("sand", "gravel"),
}
_ROUGHNESS = {"asphalt": 0, "concrete": 1, "gravel": 2}


def _as_list(v):
    return v if isinstance(v, list) else ([] if v is None else [v])


def normalize_surface(raw):
    """-> (label, penalty_class or None, known). Lists (merged OSM ways) use the ROUGHEST known surface."""
    best = None
    for item in _as_list(raw):
        m = _SURFACE.get(str(item).strip().lower())
        if m and (best is None or _ROUGHNESS[m[1]] > _ROUGHNESS[best[1]]):
            best = m
    return (best[0], best[1], True) if best else ("unknown", None, False)


def parse_incline_percent(raw):
    """OSM incline like '10%', '-6 %', '5°' -> percent grade (absolute). 'up'/'down'/'steep' -> None."""
    for item in _as_list(raw):
        s = str(item).strip().lower().replace(" ", "")
        m = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)(%|°|deg)?", s)
        if m:
            val = abs(float(m.group(1)))
            if m.group(2) in ("°", "deg"):
                import math
                val = math.tan(math.radians(val)) * 100.0
            return val
    return None


def annotate_edges(G):
    """Attach routing attributes from OSM tags. Keeps existing attribute names (highway_type, surface, is_train_line)."""
    counts = {"edges": 0, "surface_known": 0, "steps": 0, "wheelchair_tagged": 0, "access_restricted": 0, "incline_tagged": 0}
    for u, v, k, d in G.edges(keys=True, data=True):
        counts["edges"] += 1
        hw_list = [str(h) for h in _as_list(d.get("highway"))] or ["unknown"]
        d["highway_type"] = hw_list[0]
        d["is_steps"] = "steps" in hw_list
        d["is_train_line"] = ("railway" in d and d.get("railway") not in (None, "")) or any(h in ("rail", "light_rail", "subway") for h in hw_list)
        if d["is_train_line"]:
            d["highway_type"] = "train_line"
        label, cls, known = normalize_surface(d.get("surface"))
        d["surface"], d["surface_class"], d["surface_known"] = label, cls, known
        wc = [str(x).lower() for x in _as_list(d.get("wheelchair"))]
        d["wheelchair_tag"] = "no" if "no" in wc else ("limited" if "limited" in wc else (wc[0] if wc else None))
        acc = [str(x).lower() for x in _as_list(d.get("access"))]
        foot = [str(x).lower() for x in _as_list(d.get("foot"))]
        restricted = ("no" in foot) or (any(a in ("no", "private") for a in acc) and not any(f in ("yes", "designated", "permissive") for f in foot))
        d["access_restricted"] = bool(restricted)
        d["incline_pct"] = parse_incline_percent(d.get("incline"))
        counts["surface_known"] += known
        counts["steps"] += d["is_steps"]
        counts["wheelchair_tagged"] += d["wheelchair_tag"] is not None
        counts["access_restricted"] += d["access_restricted"]
        counts["incline_tagged"] += d["incline_pct"] is not None
    return counts


def enrich_graph_with_elevation(G, cache_path="cache/elevation_cache.json", fetchers=None, offline=False, **kw):
    """1) unique node coordinates  2) batched, cached lookups  3) node 'elevation'  4) edge slope attributes.
    Edge attributes: slope_percent, slope (alias used by existing code), elevation_start_m/end_m, elevation_gain_m/loss_m,
    elevation_valid, slope_source ('dem' | 'osm_incline' | 'unknown'). Unknown slope is None - never 0."""
    coords = [(d["y"], d["x"]) for _, d in G.nodes(data=True)]
    elev, stats = get_elevations(coords, cache_path=cache_path, fetchers=fetchers, offline=offline, **kw)
    for n, d in G.nodes(data=True):
        d["elevation"] = elev.get(f"{d['y']:.5f},{d['x']:.5f}")
    src = {"dem": 0, "osm_incline": 0, "unknown": 0}
    for u, v, k, d in G.edges(keys=True, data=True):
        z1, z2 = G.nodes[u].get("elevation"), G.nodes[v].get("elevation")
        s = calculate_slope_percent(z1, z2, d.get("length"))
        d["elevation_start_m"], d["elevation_end_m"] = z1, z2
        d["elevation_valid"] = s is not None
        d["elevation_gain_m"] = max(z2 - z1, 0.0) if s is not None else None
        d["elevation_loss_m"] = max(z1 - z2, 0.0) if s is not None else None
        if s is not None:
            d["slope_source"] = "dem"
        elif d.get("incline_pct") is not None:
            s, d["slope_source"] = d["incline_pct"], "osm_incline"
        else:
            d["slope_source"] = "unknown"
        d["slope_percent"] = s
        d["slope"] = s
        src[d["slope_source"]] += 1
    stats["edge_slope_sources"] = src
    return stats


def graph_quality_summary(G, annot, elev_stats):
    n = max(annot["edges"], 1)
    s = elev_stats["edge_slope_sources"]
    return (f"Graph data quality: {annot['edges']} edges | surface known {100*annot['surface_known']/n:.0f}% | "
            f"steps {annot['steps']} | wheelchair-tagged {annot['wheelchair_tagged']} | access-restricted {annot['access_restricted']} | "
            f"slope from DEM {100*s['dem']/n:.0f}%, OSM incline {100*s['osm_incline']/n:.0f}%, unknown {100*s['unknown']/n:.0f}% | "
            f"elevation points: {elev_stats['from_cache']} cached, {elev_stats['fetched']} fetched, {elev_stats['missing']} missing")
