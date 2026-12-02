"""
routing_costs.py - edge-cost functions for the four route types, plus the matching A* heuristic.

IEEE paper (general model):  C(e) = L * P_risk * P_weather * P_path * P_slope * P_surface
  fastest / comfortable / accessible = simplified PROTOTYPE strategies built on the same graph and A*.
  balanced                           = the research model (kept, with documented extensions).

Design rules enforced here (and by tests/):
  * Parallel edges: the cost of (u, v) is the MINIMUM over the parallel edges under the mode's own cost,
    and best_edge(u, v) returns that same edge, so geometry/statistics always match what A* costed.
  * Heuristic: h(n) = k * d_great_circle(n, goal) with k = min_multiplier of the mode (a valid lower bound
    on cost / length). 1.0 for fastest/comfortable/accessible (every multiplier >= 1), 0.8 for balanced
    (footway benefit). An unknown route_type resolves to balanced AND gets balanced's k.
  * Unknown data is never treated as 'good': unknown slope -> first slope rung; unknown surface -> middle class.
  * Hard constraints (INF): train line, access-restricted edge, and for ACCESSIBLE: steps, wheelchair=no,
    obstacle within OBSTACLE_BLOCK_M of the edge geometry. Everything else is a finite penalty.
"""
import json
import os
from datetime import datetime

from geometry import edge_obstacle_distances, haversine_m
from graph_data import normalize_surface
from ml_risk import ALPHA, MAX_NEARBY, NEARBY_RADIUS_M
from weather import routing_condition

INF = float("inf")
MODES = ("fastest", "comfortable", "accessible", "balanced")

OBSTACLE_BLOCK_M = 40.0                  # existing value
REFERENCE_MAX_SLOPE = 6.0                # existing default max_slope; tolerance scales the thresholds relative to it
# Existing fixed thresholds/multipliers (unchanged). Thresholds are scaled by the user's max_slope.
SLOPE_LADDER = {"comfortable": [(3.0, 1.35), (5.0, 2.0), (8.0, 3.0)],
                "accessible": [(3.0, 1.8), (5.0, 3.5), (10.0, 6.0)]}
UNKNOWN_SLOPE_MULT = {m: lad[0][1] for m, lad in SLOPE_LADDER.items()}   # unknown slope = at least the first rung
ASSUMED_UNKNOWN_SLOPE_PCT = 3.0          # balanced model: the first existing threshold
SURFACE_MULT = {"comfortable": {"asphalt": 1.0, "concrete": 1.15, "gravel": 2.0},
                "accessible": {"asphalt": 1.0, "concrete": 1.3, "gravel": 3.5}}
UNKNOWN_SURFACE_CLASS = "concrete"       # middle class: neither smooth nor worst
FASTEST_GRAVEL = 1.15
COMFORTABLE_RAIN_GRAVEL = 2.5
COMFORTABLE_OBSTACLE = 2.5
STEPS_PENALTY = {"comfortable": 4.0, "balanced": 4.0}   # = the minimum over-limit slope multiplier in the balanced model
STRICT_UNKNOWN_SLOPE = os.getenv("ACCESSIBLE_STRICT_SLOPE", "0") == "1"   # accessible: block edges with unknown slope

PATH_PENALTY = {"footway": 0.8, "pedestrian": 0.8, "path": 0.9, "residential": 1.2,
                "living_street": 1.1, "primary": 2.0, "secondary": 1.7, "tertiary": 1.4,
                "motorway": 5.0, "trunk": 4.0, "unknown": 1.0}
WEATHER_PENALTY = {"Rain": {"gravel": 3.0, "concrete": 1.3, "asphalt": 1.1},
                   "Snow": {"gravel": 5.0, "concrete": 2.5, "asphalt": 1.8},
                   "Clear": {"gravel": 1.0, "concrete": 1.0, "asphalt": 1.0}}

# lower bound of (edge cost / edge length) per mode = product of the per-factor minima (see module docstring)
MIN_MULTIPLIER = {"fastest": 1.0, "comfortable": 1.0, "accessible": 1.0, "balanced": min(PATH_PENALTY.values())}
HEURISTIC_SCALE = dict(MIN_MULTIPLIER)   # backwards-compatible name


def resolve_mode(route_type):
    return route_type if route_type in MODES else "balanced"


def _num(v, default):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def slope_multiplier(mode, slope, max_slope=None):
    """Existing ladders, with thresholds scaled by the user's tolerance: s_eff = slope * REF / max_slope."""
    if slope is None:
        return UNKNOWN_SLOPE_MULT[mode]
    ms = _num(max_slope, REFERENCE_MAX_SLOPE)
    ms = ms if ms > 0 else REFERENCE_MAX_SLOPE
    ms = min(max(ms, REFERENCE_MAX_SLOPE / 4), REFERENCE_MAX_SLOPE * 4)
    s_eff = slope * REFERENCE_MAX_SLOPE / ms
    m = 1.0
    for thr, mult in SLOPE_LADDER[mode]:
        if s_eff > thr:
            m = mult
    return m


def surface_class_of(e):
    if "surface_class" in e:
        return e["surface_class"]
    return normalize_surface(e.get("surface"))[1]


def _class_or_default(cls):
    return cls if cls in ("asphalt", "concrete", "gravel") else UNKNOWN_SURFACE_CLASS


class CostFunction:
    """Callable for nx.astar_path(weight=...): cost(u, v, d). Also exposes best_edge, min_multiplier, mode."""

    def __init__(self, route_type, G, ctx, risk):
        self.mode = resolve_mode(route_type)
        self.G, self.risk = G, risk
        self.weather = routing_condition(ctx.get("weather", "Unknown"))
        self.obstacles = list(ctx.get("obstacles") or [])
        self.profile = ctx.get("profile") or {}
        self.now = ctx.get("now") or datetime.now()
        self.min_multiplier = MIN_MULTIPLIER[self.mode]
        self._obs_cache, self._best_cache = {}, {}

    # -- obstacle info for the WHOLE edge geometry (cached per edge) -------------------------
    def _obstacle_info(self, u, v, e):
        k = (u, v, id(e))
        if k not in self._obs_cache:
            ds = edge_obstacle_distances(self.G, u, v, e, self.obstacles)
            self._obs_cache[k] = (min(ds, default=INF), min(sum(1 for d in ds if d <= NEARBY_RADIUS_M), MAX_NEARBY))
        return self._obs_cache[k]

    def _risk(self, e, nearby, mode):
        return self.risk.multiplier(e.get("highway_type", "unknown"), nearby, ALPHA[mode], self.now)

    def edge_cost(self, u, v, e):
        mode = self.mode
        if not e or e.get("is_train_line") or e.get("access_restricted"):
            return INF
        length = _num(e.get("length"), 0.0)
        cls = surface_class_of(e)
        if mode == "fastest":
            return length * (FASTEST_GRAVEL if cls == "gravel" else 1.0)

        min_d, nearby = self._obstacle_info(u, v, e)
        slope = e.get("slope")
        steps = bool(e.get("is_steps"))
        wcls = _class_or_default(cls)

        if mode == "comfortable":
            m = slope_multiplier(mode, slope, self.profile.get("max_slope"))
            m *= SURFACE_MULT[mode][wcls]
            if self.weather == "Rain" and cls == "gravel":
                m *= COMFORTABLE_RAIN_GRAVEL
            if min_d < OBSTACLE_BLOCK_M:
                m *= COMFORTABLE_OBSTACLE
            if steps:
                m *= STEPS_PENALTY[mode]
            return length * m * self._risk(e, nearby, mode)

        if mode == "accessible":
            if steps or e.get("wheelchair_tag") == "no" or min_d < OBSTACLE_BLOCK_M:
                return INF
            if slope is None and STRICT_UNKNOWN_SLOPE:
                return INF
            m = slope_multiplier(mode, slope, self.profile.get("max_slope"))
            m *= SURFACE_MULT[mode][wcls]
            m *= WEATHER_PENALTY.get(self.weather, WEATHER_PENALTY["Clear"])[wcls]
            return length * m * self._risk(e, nearby, mode)

        # balanced = research model (+ documented extensions: graduated slope, comfort term, steps, unknown handling)
        if min_d < OBSTACLE_BLOCK_M:
            return INF
        m = self._risk(e, nearby, mode)
        m *= PATH_PENALTY.get(e.get("highway_type", "unknown"), 1.0)
        m *= WEATHER_PENALTY.get(self.weather, WEATHER_PENALTY["Clear"])[wcls]
        s = ASSUMED_UNKNOWN_SLOPE_PCT if slope is None else slope
        max_slope = _num(self.profile.get("max_slope"), REFERENCE_MAX_SLOPE)
        m *= (4.0 + (s - max_slope) * 0.5) if s > max_slope else (1 + s / 12)
        disliked = self.profile.get("disliked_surfaces", [])
        if isinstance(disliked, str):
            try:
                disliked = json.loads(disliked)
            except Exception:
                disliked = []
        if e.get("surface") in disliked or cls in disliked:
            m *= 2.0
        m *= 1 + _num(self.profile.get("comfort_weight"), 0.5) * s / 8
        if steps:
            m *= STEPS_PENALTY[mode]
        return length * m

    def _candidates(self, u, v):
        data = self.G.get_edge_data(u, v)
        if not data:
            return []
        return [a for a in data.values() if isinstance(a, dict)] if self.G.is_multigraph() else [data]

    def _best(self, u, v):
        k = (u, v)
        if k not in self._best_cache:
            best_c, best_e = INF, {}
            for e in self._candidates(u, v):
                c = self.edge_cost(u, v, e)
                if c < best_c:
                    best_c, best_e = c, e
            self._best_cache[k] = (best_c, best_e)
        return self._best_cache[k]

    def __call__(self, u, v, d=None):
        return self._best(u, v)[0]

    def best_edge(self, G_or_u, u_or_v=None, v=None):
        """best_edge(u, v) or (for drop-in use as an edge_getter) best_edge(G, u, v)."""
        if v is None:
            return self._best(G_or_u, u_or_v)[1]
        return self._best(u_or_v, v)[1]


def make_cost_function(route_type, G, edge_getter, ctx, risk):
    """Same signature as before (edge_getter kept for compatibility, no longer needed: parallel edges are handled here)."""
    return CostFunction(route_type, G, ctx, risk)


def make_heuristic(G, scale):
    def h(u, v):
        a, b = G.nodes[u], G.nodes[v]
        return scale * haversine_m(a["y"], a["x"], b["y"], b["x"])
    return h
