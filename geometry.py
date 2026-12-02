"""geometry.py - small, dependency-free distance helpers (metres).
Obstacle proximity is measured to the WHOLE edge polyline (point-to-segment), not to one end node."""
import math

EARTH_R = 6371009.0   # same radius OSMnx uses for edge 'length' (ox.distance.great_circle)


def haversine_m(lat1, lng1, lat2, lng2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R * math.asin(math.sqrt(a))


def point_to_segment_m(plat, plng, alat, alng, blat, blng):
    """Distance from point P to segment AB in metres (local equirectangular projection centred on P,
    accurate to well under 1% for the <2 km edges used here)."""
    ky = EARTH_R * math.pi / 180.0
    kx = ky * math.cos(math.radians(plat))
    ax, ay = (alng - plng) * kx, (alat - plat) * ky
    bx, by = (blng - plng) * kx, (blat - plat) * ky
    dx, dy = bx - ax, by - ay
    seg2 = dx * dx + dy * dy
    if seg2 == 0:
        return math.hypot(ax, ay)
    t = max(0.0, min(1.0, -(ax * dx + ay * dy) / seg2))
    return math.hypot(ax + t * dx, ay + t * dy)


def point_to_polyline_m(plat, plng, coords_latlng):
    """coords_latlng = [(lat, lng), ...]"""
    if not coords_latlng:
        return float("inf")
    if len(coords_latlng) == 1:
        return haversine_m(plat, plng, *coords_latlng[0])
    return min(point_to_segment_m(plat, plng, a[0], a[1], b[0], b[1])
               for a, b in zip(coords_latlng[:-1], coords_latlng[1:]))


def edge_polyline(G, u, v, attr):
    """[(lat, lng), ...] for an edge: its OSM geometry if present, else the straight node-to-node line."""
    geom = attr.get("geometry") if attr else None
    if geom is not None and hasattr(geom, "coords"):
        return [(lat, lng) for lng, lat in geom.coords]
    nu, nv = G.nodes[u], G.nodes[v]
    return [(nu["y"], nu["x"]), (nv["y"], nv["x"])]


def edge_obstacle_distances(G, u, v, attr, obstacles):
    """Distance (m) from each obstacle (lat, lng) to the full edge geometry."""
    line = edge_polyline(G, u, v, attr)
    return [point_to_polyline_m(la, lo, line) for la, lo in (obstacles or [])]
