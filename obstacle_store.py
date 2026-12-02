"""obstacle_store.py - obstacle reports with a lifecycle (active / resolved) and a time window.
Backward compatible: existing rows keep working (status defaults to 'active', type to 'other')."""
import time

OBSTACLE_TTL_S = 86400      # existing 24-hour window
OBSTACLE_TYPES = ("stairs", "blocked_path", "construction", "broken_surface", "other")


def ensure_obstacle_columns(conn):
    """Idempotent migration: adds status / obstacle_type / resolved_at to an existing obstacles table."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(obstacles)")}
    if not cols:
        return
    if "status" not in cols:
        conn.execute("ALTER TABLE obstacles ADD COLUMN status TEXT DEFAULT 'active'")
    if "obstacle_type" not in cols:
        conn.execute("ALTER TABLE obstacles ADD COLUMN obstacle_type TEXT DEFAULT 'other'")
    if "resolved_at" not in cols:
        conn.execute("ALTER TABLE obstacles ADD COLUMN resolved_at INTEGER")
    conn.commit()


def add_obstacle(conn, lat, lng, description, obstacle_type="other", now=None):
    now = int(time.time()) if now is None else int(now)
    otype = obstacle_type if obstacle_type in OBSTACLE_TYPES else "other"
    cur = conn.execute("INSERT INTO obstacles (lat, lng, reported_at, description, status, obstacle_type) VALUES (?, ?, ?, ?, 'active', ?)",
                       (lat, lng, now, description, otype))
    conn.commit()
    return cur.lastrowid


def active_obstacles(conn, now=None, ttl=OBSTACLE_TTL_S):
    """(lat, lng) of reports that are active AND not older than ttl. Resolved / expired reports never reach routing."""
    now = int(time.time()) if now is None else int(now)
    return conn.execute("SELECT lat, lng FROM obstacles WHERE COALESCE(status, 'active') = 'active' AND reported_at > ?",
                        (now - ttl,)).fetchall()


def list_active_obstacles(conn, now=None, ttl=OBSTACLE_TTL_S):
    now = int(time.time()) if now is None else int(now)
    rows = conn.execute("SELECT rowid, lat, lng, description, COALESCE(obstacle_type, 'other'), reported_at FROM obstacles "
                        "WHERE COALESCE(status, 'active') = 'active' AND reported_at > ?", (now - ttl,)).fetchall()
    return [{"id": r[0], "lat": r[1], "lng": r[2], "description": r[3], "obstacle_type": r[4], "reported_at": r[5]} for r in rows]


def resolve_obstacle(conn, obstacle_id, now=None):
    now = int(time.time()) if now is None else int(now)
    cur = conn.execute("UPDATE obstacles SET status = 'resolved', resolved_at = ? WHERE rowid = ? AND COALESCE(status, 'active') = 'active'",
                       (now, obstacle_id))
    conn.commit()
    return cur.rowcount > 0
