"""elevation.py - elevation retrieval (batched + cached) and slope maths.
Slope is stored as PERCENT GRADE: |z2 - z1| / horizontal_distance * 100.
Missing data is None, NEVER 0 (0 would claim 'verified flat')."""
import json, math, os, time
import requests

MIN_VALID_ELEV, MAX_VALID_ELEV = -500.0, 9000.0   # metres; outside = treated as a DEM void / error


def calculate_slope_percent(z1, z2, dist_m):
    """Percent grade, or None when it cannot be computed (missing elevation, zero/negative/invalid distance)."""
    if z1 is None or z2 is None or dist_m is None:
        return None
    try:
        z1, z2, dist_m = float(z1), float(z2), float(dist_m)
    except (TypeError, ValueError):
        return None
    if not all(map(math.isfinite, (z1, z2, dist_m))) or dist_m <= 0:
        return None
    return abs(z2 - z1) / dist_m * 100.0


def _valid(z):
    return z is not None and isinstance(z, (int, float)) and math.isfinite(z) and MIN_VALID_ELEV < z < MAX_VALID_ELEV


def fetch_open_elevation(batch, timeout=20):
    """Existing integration (Open-Elevation). batch = [(lat, lng)]. Returns list[float|None]; raises on transport/shape errors."""
    r = requests.post("https://api.open-elevation.com/api/v1/lookup",
                      json={"locations": [{"latitude": la, "longitude": lo} for la, lo in batch]}, timeout=timeout)
    r.raise_for_status()
    res = r.json()["results"]
    if len(res) != len(batch):
        raise ValueError("Open-Elevation returned a different number of results")
    return [float(x["elevation"]) if _valid(x.get("elevation")) else None for x in res]


def fetch_opentopodata(batch, timeout=20):
    """Optional fallback (SRTM 30 m, free, no key, max 100 points/request, 1 request/second)."""
    locs = "|".join(f"{la},{lo}" for la, lo in batch)
    r = requests.get(f"https://api.opentopodata.org/v1/srtm30m?locations={locs}", timeout=timeout)
    r.raise_for_status()
    res = r.json()["results"]
    if len(res) != len(batch):
        raise ValueError("OpenTopoData returned a different number of results")
    return [float(x["elevation"]) if _valid(x.get("elevation")) else None for x in res]


def _key(lat, lng):
    return f"{lat:.5f},{lng:.5f}"


def load_cache(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return {k: float(v) for k, v in json.load(f).items() if _valid(v)}
    except Exception:
        return {}


def save_cache(path, cache):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cache, f)
    os.replace(tmp, path)


def get_elevations(coords, cache_path="cache/elevation_cache.json", fetchers=None, batch_size=100,
                   pause_s=0.4, max_seconds=180, offline=False):
    """coords = [(lat, lng)]. Returns ({key: elevation|None}, stats). Only successful values are cached.
    fetchers: ordered list of callables(batch)->list[float|None]; the next one is tried for any point still missing."""
    if fetchers is None:
        fetchers = [fetch_open_elevation, fetch_opentopodata]
    cache = load_cache(cache_path)
    out, stats = {}, {"requested": 0, "from_cache": 0, "fetched": 0, "missing": 0, "errors": 0}
    unique = list(dict.fromkeys(_key(*c) for c in coords))
    stats["requested"] = len(unique)
    todo = []
    for k in unique:
        if k in cache:
            out[k] = cache[k]; stats["from_cache"] += 1
        else:
            todo.append(k)
    t0 = time.time()
    failed_in_a_row = 0
    if not offline:
        for i in range(0, len(todo), batch_size):
            if time.time() - t0 > max_seconds or failed_in_a_row >= 2:
                break                      # budget used up, or both providers are clearly down: stop retrying
            keys = todo[i:i + batch_size]
            batch = [tuple(map(float, k.split(","))) for k in keys]
            vals = [None] * len(batch)
            for fetch in fetchers:
                missing = [j for j, z in enumerate(vals) if z is None]
                if not missing:
                    break
                for attempt in range(2):
                    try:
                        got = fetch([batch[j] for j in missing])
                        for j, z in zip(missing, got):
                            if _valid(z):
                                vals[j] = z
                        break
                    except Exception:
                        stats["errors"] += 1
                        time.sleep(pause_s * (attempt + 1))
                time.sleep(pause_s)
            failed_in_a_row = 0 if any(v is not None for v in vals) else failed_in_a_row + 1
            for k, z in zip(keys, vals):
                if z is not None:
                    out[k] = z; cache[k] = z; stats["fetched"] += 1
            if len(keys) and any(v is not None for v in vals):
                save_cache(cache_path, cache)
    for k in todo:
        out.setdefault(k, None)
    stats["missing"] = sum(1 for k in unique if out.get(k) is None)
    return out, stats
