# app.py

from flask import Flask, redirect, render_template, request, jsonify, url_for
import osmnx as ox
import networkx as nx
import random
import sqlite3
import time
import joblib
from datetime import datetime 
import pandas as pd
import requests 
import json 
from graph_data import EXTRA_OSM_TAGS, annotate_edges, enrich_graph_with_elevation, graph_quality_summary
from elevation import calculate_slope_percent
from obstacle_store import ensure_obstacle_columns, active_obstacles, add_obstacle, resolve_obstacle, list_active_obstacles
from weather import fetch_weather
from region_config import REGION
from route_stats import (edge_to_coords as _rs_edge_to_coords, route_to_coords as _rs_route_to_coords,
                         build_route_segments as _rs_build_segments, get_route_bounds as _rs_bounds, compute_route_stats)


#login management
from flask import Flask, render_template, request, jsonify, redirect, url_for
from flask_login import LoginManager, UserMixin, login_user, login_required, logout_user, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from functools import wraps
import os

app = Flask(__name__)
#login manager

app.secret_key = os.getenv("SECRET_KEY", "change-this-secret")
app.config["SECRET_KEY"] = "super-secret-key"
app.secret_key = app.config["SECRET_KEY"]

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "login"

class User(UserMixin):
    def __init__(self, row):
        self.id = row["id"]
        self.name = row["name"]
        self.email = row["email"]
        self.is_admin = row["is_admin"]
        self.max_slope = row["max_slope"]
        self.comfort_weight = row["comfort_weight"]
        self.disliked_surfaces = json.loads(row["disliked_surfaces"] or "[]")
        self.route_type = row["route_type"]

@login_manager.user_loader
def load_user(user_id):
    conn = sqlite3.connect("database.db")
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute("SELECT * FROM users WHERE id = ?", (user_id,))
    row = cur.fetchone()
    conn.close()
    return User(row) if row else None


# --- Weather api---
WEATHER_API_KEY = os.getenv("WEATHER_API_KEY")# 
# ----------------------------------------------

# --- Load the pre-trained ML model (Phase 4) ---
try:
    predictor_model = joblib.load('obstacle_predictor.pkl')
    print("Obstacle prediction model loaded successfully.")
except FileNotFoundError:
    print("Warning: obstacle_predictor.pkl not found. Predictive routing will be disabled.")
    predictor_model = None

# --- Edge-aware ML risk + route cost functions ---
from ml_risk import RISK
from routing_costs import make_cost_function, make_heuristic
print(f"Risk model source: {RISK.source}")

# --- Database Setup (Phase 3) ---
def init_db():
    conn = sqlite3.connect('database.db')
    print("Opened database successfully")

    # Existing obstacles table
    conn.execute('''
        CREATE TABLE IF NOT EXISTS obstacles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lat REAL NOT NULL,
            lng REAL NOT NULL,
            reported_at INTEGER NOT NULL,
            description TEXT
        );
    ''')

    # New user_profiles table
    conn.execute('''
        CREATE TABLE IF NOT EXISTS user_profiles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            profile_name TEXT NOT NULL,
            max_slope REAL DEFAULT 6.0,
            disliked_surfaces TEXT DEFAULT '[]', -- JSON array
            comfort_weight REAL DEFAULT 0.5,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        );
    ''')

    # New route_history table
    conn.execute('''
    CREATE TABLE IF NOT EXISTS route_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        start_lat REAL NOT NULL,
        start_lng REAL NOT NULL,
        end_lat REAL NOT NULL,
        end_lng REAL NOT NULL,
        route_length REAL,
        route_time REAL,
        weather_condition TEXT,
        created_at INTEGER NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users (id)
    );
''')

    # New ml_training_data table
    conn.execute('''
        CREATE TABLE IF NOT EXISTS ml_training_data (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            hour INTEGER NOT NULL,
            day_of_week INTEGER NOT NULL,
            is_rush_hour INTEGER NOT NULL,
            is_weekend INTEGER NOT NULL,
            obstacle_occurred INTEGER NOT NULL, -- 0 or 1
            collected_at INTEGER NOT NULL
        );
    ''')

    #new user 
    conn.execute('''
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        email TEXT NOT NULL UNIQUE,
        password_hash TEXT NOT NULL,
        is_admin INTEGER DEFAULT 0,
        max_slope REAL DEFAULT 6.0,
        comfort_weight REAL DEFAULT 0.5,
        disliked_surfaces TEXT DEFAULT '[]',
        route_type TEXT DEFAULT 'balanced',
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL
    );
''')

    print("All tables created successfully")
    conn.close()

init_db()
def migrate_db():
    conn = sqlite3.connect("database.db")
    cur = conn.cursor()

    try:
        cur.execute("ALTER TABLE route_history ADD COLUMN user_id INTEGER")
    except:
        pass

    ensure_obstacle_columns(conn)
    conn.commit()
    conn.close()

migrate_db()

# --- Load map data and add accessibility data from OSM tags + real elevation ---
# Region comes from region_config.py (default: South Mumbai, the IEEE CSMT -> Marine Drive case study)
center_point = REGION["center"]  # latitude, longitude

print(f"Loading map data for {REGION['name']} (first run downloads from OpenStreetMap, then it is cached)...")

# OSMnx keeps only a short default tag list: add the accessibility tags the routing uses.
ox.settings.useful_tags_way = sorted(set(ox.settings.useful_tags_way) | set(EXTRA_OSM_TAGS))

G = ox.graph_from_point(
    center_point,
    dist=REGION["dist"],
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
    max_seconds=int(os.getenv("ELEVATION_MAX_SECONDS", "1500")),   # first run in a dense city needs minutes
)
print(graph_quality_summary(G, _annot, _elev))


def get_recent_obstacles():
    """Active (not resolved) reports from the last 24 h, as (lat, lng) tuples."""
    conn = sqlite3.connect('database.db')
    try:
        return active_obstacles(conn)
    finally:
        conn.close()

# --- NEW: HELPER FUNCTION TO GET WEATHER (Phase 5) ---
# import os

# WEATHER_API_KEY = os.getenv("OPENWEATHER_API_KEY", "")

def get_current_weather(api_key, city_name="Mumbai"):
    if not api_key:
        return "Unknown"

    base_url = "https://api.openweathermap.org/data/2.5/weather?"
    complete_url = f"{base_url}q={city_name}&appid={api_key}"

    try:
        response = requests.get(complete_url, timeout=10)
        data = response.json()
        if data.get("cod") != 200:
            return "Unknown"
        return data["weather"][0]["main"]
    except Exception:
        return "Unknown"

    # base_url = "https://api.openweathermap.org/data/2.5/weather?"
    # complete_url = f"{base_url}q={city_name}&appid={api_key}"

    # try:
    #     response = requests.get(complete_url)
    #     data = response.json()
    #     if data.get("cod") != 200:
    #         print(f"Weather API Error: {data.get('message', 'Unknown Error')}")
    #         return "Unknown"

    #     # We only care about the main condition (e.g., "Rain", "Clouds", "Clear")
    #     weather_condition = data["weather"][0]["main"]
    #     print(f"Current weather in {city_name}: {weather_condition}")
    #     return weather_condition
    # except Exception as e:
    #     print(f"Could not connect to weather API: {e}")
    #     return "Unknown"

# --- NEW: DEM API FUNCTION (Phase 1) ---
def get_elevation(lat, lng):
    """Elevation (m) from the batched/cached pipeline in elevation.py. Returns None when unavailable - never 0.0."""
    from elevation import get_elevations
    out, _ = get_elevations([(lat, lng)], cache_path=os.path.join("cache", "elevation_cache.json"))
    return out.get(f"{lat:.5f},{lng:.5f}")

def calculate_slope(elev1, elev2, distance):
    """Percent grade |z2 - z1| / distance * 100. None when it cannot be computed (missing elevation, distance <= 0)."""
    return calculate_slope_percent(elev1, elev2, distance)

from shapely.geometry import LineString
import math

def best_edge_attr(edge_data):
    """
    Supports both:
    - single edge attr dict
    - MultiDiGraph edge dict {key: attr_dict}
    """
    if not edge_data:
        return {}

    # Single-edge attr dict
    if "length" in edge_data or "geometry" in edge_data or "highway" in edge_data:
        return edge_data

    # Multi-edge dict
    candidates = [v for v in edge_data.values() if isinstance(v, dict)]
    if not candidates:
        return {}

    return min(candidates, key=lambda a: a.get("length", float("inf")))


def get_best_edge_data(G, u, v):
    edge_data = G.get_edge_data(u, v)
    if not edge_data:
        return {}

    # If this is already a flat attribute dict
    if isinstance(edge_data, dict) and ("length" in edge_data or "geometry" in edge_data or "highway" in edge_data):
        return edge_data

    # MultiDiGraph case: choose the shortest edge
    candidates = [attr for attr in edge_data.values() if isinstance(attr, dict)]
    if not candidates:
        return {}

    return min(candidates, key=lambda a: a.get("length", float("inf")))


def edge_to_coords(G, u, v, edge_getter=None):
    return _rs_edge_to_coords(G, u, v, edge_getter or get_best_edge_data)


def route_to_coords(G, route, edge_getter=None):
    return _rs_route_to_coords(G, route, edge_getter or get_best_edge_data)


def build_route_segments(G, route, edge_getter=None):
    return _rs_build_segments(G, route, edge_getter or get_best_edge_data)


def get_route_bounds(route_coords):
    return _rs_bounds(route_coords)

# --- ADVANCED COST FUNCTION WITH PATH TYPE PENALTIES (Phase 4) ---
def calculate_custom_cost(G, u, v, user_profile, obstacles=None, current_weather="Unknown"):
    if obstacles is None:
        obstacles = []

    edge_data = get_best_edge_data(G, u, v)
    if not edge_data:
        return float("inf")

    # Base cost
    cost = edge_data.get("length", 0)

    # Hard block only for very close obstacles
    node_u_data = G.nodes[u]
    for obs_lat, obs_lng in obstacles:
        dist = ox.distance.great_circle(node_u_data["y"], node_u_data["x"], obs_lat, obs_lng)
        if dist < 40:
            return float("inf")

    # ML risk, but kept moderate
    if predictor_model:
        now = datetime.now()
        features = pd.DataFrame([[
            now.hour,
            now.weekday(),
            1 if (7 <= now.hour <= 9 or 17 <= now.hour <= 19) else 0,
            1 if now.weekday() >= 5 else 0
        ]], columns=["hour", "day_of_week", "is_rush_hour", "is_weekend"])

        prob = predictor_model.predict_proba(features)[0][1]
        cost *= (1 + prob * 1.2)

    highway = edge_data.get("highway_type", "unknown")
    path_penalty = {
        "footway": 0.8,
        "pedestrian": 0.8,
        "path": 0.9,
        "residential": 1.2,
        "living_street": 1.1,
        "primary": 2.0,
        "secondary": 1.7,
        "tertiary": 1.4,
        "motorway": 5.0,
        "trunk": 4.0,
        "train_line": float("inf"),
        "unknown": 1.0
    }
    cost *= path_penalty.get(highway, 1.0)

    surface = edge_data.get("surface", "asphalt")
    weather_penalty = {
        "Rain": {"gravel": 3.0, "concrete": 1.3, "asphalt": 1.1},
        "Snow": {"gravel": 5.0, "concrete": 2.5, "asphalt": 1.8},
        "Clear": {"gravel": 1.0, "concrete": 1.0, "asphalt": 1.0}
    }
    cost *= weather_penalty.get(current_weather, weather_penalty["Clear"]).get(surface, 1.0)

    slope = edge_data.get("slope", 0)
    max_slope = user_profile.get("max_slope", 6)

    # Do not kill the route for normal slope differences
    if slope > max_slope:
        cost *= 4.0 + ((slope - max_slope) * 0.5)
    else:
        cost *= (1 + slope / 12)

    disliked = user_profile.get("disliked_surfaces", [])
    if isinstance(disliked, str):
        try:
            disliked = json.loads(disliked)
        except Exception:
            disliked = []

    if surface in disliked:
        cost *= 2.0

    comfort = user_profile.get("comfort_weight", 0.5)
    cost *= (1 + comfort * slope / 8)

    return cost

# --- Flask Routes ---
@app.route('/')
def index():
    return render_template('home.html')



#routes for login
# @app.route("/")
# def home():
#     if current_user.is_authenticated:
#         return redirect(url_for("map_page"))
#     return redirect(url_for("login"))


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "GET":
        return render_template("register.html")

    if request.is_json:
          data = request.get_json()
          disliked_surfaces = data.get("disliked_surfaces", [])
    else:
        data = request.form
        disliked_surfaces = request.form.getlist("disliked_surfaces")

    

    name = data.get("name")
    email = data.get("email")
    password = data.get("password")
    max_slope = float(data.get("max_slope", 6.0))
    comfort_weight = float(data.get("comfort_weight", 0.5))
   # disliked_surfaces = data.get("disliked_surfaces", [])
    route_type = data.get("route_type", "balanced")
    print("REGISTER DATA:", data)
    print("SURFACES:", disliked_surfaces)

    if isinstance(disliked_surfaces, str):
        try:
            disliked_surfaces = json.loads(disliked_surfaces)
        except:
            disliked_surfaces = []

    if not name or not email or not password:
        if request.is_json:
            return jsonify({"error": "Name, email and password are required"}), 400
        return render_template("register.html", error="Name, email and password are required"), 400

    conn = sqlite3.connect("database.db")
    cur = conn.cursor()
    cur.execute("SELECT id FROM users WHERE email = ?", (email,))
    if cur.fetchone():
        conn.close()
        if request.is_json:
            return jsonify({"error": "Email already registered"}), 400
        return render_template("register.html", error="Email already registered"), 400

    now = int(time.time())
    password_hash = generate_password_hash(password)

    cur.execute("""
        INSERT INTO users
        (name, email, password_hash, max_slope, comfort_weight, disliked_surfaces, route_type, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        name, email, password_hash, max_slope, comfort_weight,
        json.dumps(disliked_surfaces), route_type, now, now
    ))

    conn.commit()
    conn.close()

    if request.is_json:
        return jsonify({"success": True, "redirect": url_for("login")})

    return redirect(url_for("login"))



@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return render_template("login.html")

    data = request.get_json(silent=True) if request.is_json else request.form
    email = data.get("email")
    password = data.get("password")

    conn = sqlite3.connect("database.db")
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute("SELECT * FROM users WHERE email = ?", (email,))
    row = cur.fetchone()
    conn.close()

    if not row or not check_password_hash(row["password_hash"], password):
        if request.is_json:
            return jsonify({"error": "Invalid email or password"}), 401
        return render_template("login.html", error="Invalid email or password"), 401

    user = User(row)
    login_user(user)

    if request.is_json:
        return jsonify({"success": True, "redirect": url_for("map_page")})

    return redirect(url_for("map_page"))


@app.route("/map")
@login_required
def map_page():
    return render_template("index.html")



@app.route("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("login"))




@app.route("/api/me")
def api_me():
    if not current_user.is_authenticated:
        return jsonify({"authenticated": False}), 401

    return jsonify({
        "id": current_user.id,
        "name": current_user.name,
        "email": current_user.email,
        "is_admin": bool(current_user.is_admin),
        "max_slope": current_user.max_slope,
        "comfort_weight": current_user.comfort_weight,
        "disliked_surfaces": current_user.disliked_surfaces,
        "route_type": current_user.route_type,
        "authenticated": True
    })


#admin dashboard
def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not current_user.is_authenticated or not current_user.is_admin:
            return redirect(url_for("map_page"))
        return fn(*args, **kwargs)
    return wrapper

@app.route("/admin/dashboard")
@login_required
@admin_required
def admin_dashboard():
    return render_template("admin_dashboard.html")

@app.route('/create_profile', methods=['POST'])
def create_profile():
    try:
        data = request.get_json()
        if not data:
            return jsonify({"error": "No JSON data provided"}), 400

        profile_name = data.get('profile_name')
        max_slope = data.get('max_slope', 6.0)
        disliked_surfaces = request.form.getlist("disliked_surfaces")
        comfort_weight = data.get('comfort_weight', 0.5)

        if not profile_name:
            return jsonify({"error": "Profile name is required"}), 400

        # Validate inputs
        if not (0 <= max_slope <= 20):
            return jsonify({"error": "Max slope must be between 0 and 20"}), 400
        if not (0 <= comfort_weight <= 1):
            return jsonify({"error": "Comfort weight must be between 0 and 1"}), 400

        current_time = int(time.time())

        conn = sqlite3.connect('database.db')
        cursor = conn.cursor()
        cursor.execute('''
            INSERT INTO user_profiles
            (profile_name, max_slope, disliked_surfaces, comfort_weight, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', (profile_name, max_slope, json.dumps(disliked_surfaces), comfort_weight, current_time, current_time))

        profile_id = cursor.lastrowid
        conn.commit()
        conn.close()

        return jsonify({
            "success": True,
            "message": "Profile created successfully",
            "profile_id": profile_id
        })

    except Exception as e:
        return jsonify({"error": f"Failed to create profile: {str(e)}"}), 500

@app.route('/get_profiles', methods=['GET'])
def get_profiles():
    try:
        conn = sqlite3.connect('database.db')
        cursor = conn.cursor()
        cursor.execute('SELECT id, profile_name, max_slope, disliked_surfaces, comfort_weight, created_at, updated_at FROM user_profiles ORDER BY updated_at DESC')
        profiles = cursor.fetchall()
        conn.close()

        profile_list = []
        for profile in profiles:
            profile_list.append({
                'id': profile[0],
                'profile_name': profile[1],
                'max_slope': profile[2],
                'disliked_surfaces': json.loads(profile[3]) if profile[3] else [],
                'comfort_weight': profile[4],  # Fixed: was profile[3], should be profile[4]
                'created_at': profile[5],
                'updated_at': profile[6]
            })

        return jsonify({"profiles": profile_list})

    except Exception as e:
        return jsonify({"error": f"Failed to get profiles: {str(e)}"}), 500

@app.route('/update_profile/<int:profile_id>', methods=['PUT'])
def update_profile(profile_id):
    try:
        data = request.get_json()
        if not data:
            return jsonify({"error": "No JSON data provided"}), 400

        # Get current profile
        conn = sqlite3.connect('database.db')
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM user_profiles WHERE id = ?', (profile_id,))
        current_profile = cursor.fetchone()

        if not current_profile:
            conn.close()
            return jsonify({"error": "Profile not found"}), 404

        # Update fields
        updates = {}
        if 'profile_name' in data:
            updates['profile_name'] = data['profile_name']
        if 'max_slope' in data:
            if not (0 <= data['max_slope'] <= 20):
                conn.close()
                return jsonify({"error": "Max slope must be between 0 and 20"}), 400
            updates['max_slope'] = data['max_slope']
        if 'disliked_surfaces' in data:
            updates['disliked_surfaces'] = json.dumps(data['disliked_surfaces'])
        if 'comfort_weight' in data:
            if not (0 <= data['comfort_weight'] <= 1):
                conn.close()
                return jsonify({"error": "Comfort weight must be between 0 and 1"}), 400
            updates['comfort_weight'] = data['comfort_weight']

        if updates:
            set_clause = ', '.join(f'{k} = ?' for k in updates.keys())
            values = list(updates.values()) + [int(time.time()), profile_id]

            cursor.execute(f'UPDATE user_profiles SET {set_clause}, updated_at = ? WHERE id = ?', values)
            conn.commit()

        conn.close()
        return jsonify({"success": True, "message": "Profile updated successfully"})

    except Exception as e:
        return jsonify({"error": f"Failed to update profile: {str(e)}"}), 500

@app.route('/delete_profile/<int:profile_id>', methods=['DELETE'])
def delete_profile(profile_id):
    try:
        conn = sqlite3.connect('database.db')
        cursor = conn.cursor()

        # Check if profile exists
        cursor.execute('SELECT id FROM user_profiles WHERE id = ?', (profile_id,))
        if not cursor.fetchone():
            conn.close()
            return jsonify({"error": "Profile not found"}), 404

        # Delete profile
        cursor.execute('DELETE FROM user_profiles WHERE id = ?', (profile_id,))
        conn.commit()
        conn.close()

        return jsonify({"success": True, "message": "Profile deleted successfully"})

    except Exception as e:
        return jsonify({"error": f"Failed to delete profile: {str(e)}"}), 500

@app.route('/report_obstacle', methods=['POST'])
def report_obstacle():
    try:
        data = request.get_json()
        if not data:
            return jsonify({"error": "No JSON data provided"}), 400

        lat = data.get('lat')
        lng = data.get('lng')
        description = data.get('description', 'User-reported obstacle.')

        if lat is None or lng is None:
            return jsonify({"error": "Latitude and longitude are required"}), 400

        # Validate coordinates
        if not (-90 <= lat <= 90) or not (-180 <= lng <= 180):
            return jsonify({"error": "Invalid coordinates"}), 400

        conn = sqlite3.connect('database.db')
        obstacle_id = add_obstacle(conn, lat, lng, description, data.get('obstacle_type', 'other'))
        conn.close()

        # Also add to ML training data
        try:
            now = datetime.now()
            hour = now.hour
            day_of_week = now.weekday()
            is_rush_hour = 1 if (7 <= hour <= 9) or (17 <= hour <= 19) else 0
            is_weekend = 1 if day_of_week >= 5 else 0

            conn = sqlite3.connect('database.db')
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO ml_training_data
                (hour, day_of_week, is_rush_hour, is_weekend, obstacle_occurred, collected_at)
                VALUES (?, ?, ?, ?, ?, ?)
            ''', (hour, day_of_week, is_rush_hour, is_weekend, 1, int(time.time())))
            conn.commit()
            conn.close()
        except Exception as e:
            print(f"Could not save ML training data: {e}")

        return jsonify({"success": True, "message": "Obstacle reported successfully.", "id": obstacle_id})

    except Exception as e:
        return jsonify({"error": f"Failed to report obstacle: {str(e)}"}), 500


def calculate_route_stats(G, route, obstacles, current_weather, edge_getter=None):
    """Route statistics from the SAME edges A* costed (see route_stats.py)."""
    return compute_route_stats(G, route, obstacles, current_weather, edge_getter or get_best_edge_data)


@app.route('/get_route', methods=['POST'])
def get_route():
    try:
        data = request.get_json()
        if not data:
            return jsonify({"error": "No JSON data provided"}), 400

        start_point = data.get('start')
        end_point = data.get('end')
        user_profile = data.get('profile', {})

        if current_user.is_authenticated:
                  user_profile = {
        "max_slope": current_user.max_slope,
        "comfort_weight": current_user.comfort_weight,
        "disliked_surfaces": current_user.disliked_surfaces
    }
        route_type = data.get('route_type', 'balanced')  # fastest, comfortable, accessible, balanced
        profile_id = data.get('profile_id')  # Optional: use saved profile

        # If profile_id is provided, load the saved profile
        if profile_id:
            try:
                conn = sqlite3.connect('database.db')
                cursor = conn.cursor()
                cursor.execute('SELECT max_slope, disliked_surfaces, comfort_weight FROM user_profiles WHERE id = ?', (profile_id,))
                profile_data = cursor.fetchone()
                conn.close()

                if profile_data:
                    user_profile = {
                        'max_slope': profile_data[0],
                        'disliked_surfaces': json.loads(profile_data[1]) if profile_data[1] else [],
                        'comfort_weight': profile_data[2]
                    }
                    print(f"Loaded profile {profile_id}: {user_profile}")
            except Exception as e:
                print(f"Could not load profile {profile_id}: {e}")
                # Continue with provided user_profile

        if not start_point or not end_point:
            return jsonify({"error": "Start and end points are required"}), 400

        # --- NEW: Get weather ONCE per request ---
        weather_info = fetch_weather(WEATHER_API_KEY,
                                     (start_point['lat'] + end_point['lat']) / 2,
                                     (start_point['lng'] + end_point['lng']) / 2)
        current_weather = weather_info["condition"]
        # -----------------------------------------

        recent_obstacles = get_recent_obstacles()

        try:
            start_node = ox.distance.nearest_nodes(G, X=start_point['lng'], Y=start_point['lat'])
            end_node = ox.distance.nearest_nodes(G, X=end_point['lng'], Y=end_point['lat'])

            # Validate that nodes exist and are connected
            if start_node not in G.nodes or end_node not in G.nodes:
                return jsonify({"error": "Start or end point is outside the mapped area"}), 400

        except Exception as e:
            return jsonify({"error": f"Could not find nearest nodes: {str(e)}"}), 400

        try:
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

            # Calculate route with improved efficiency for long distances
            try:
                # Use A* with optimized parameters for better performance
                route = nx.astar_path(
                    G,
                    source=start_node,
                    target=end_node,
                    weight=cost_func,
                    heuristic=heuristic
                )
            except nx.NetworkXNoPath:
                # If A* fails, try Dijkstra as fallback for complex paths
                try:
                    route = nx.dijkstra_path(
                        G,
                        source=start_node,
                        target=end_node,
                        weight=cost_func
                    )
                except nx.NetworkXNoPath:
                    raise nx.NetworkXNoPath("No path found with current constraints")

            # route_coords = []
            # for node in route:
            #     point = G.nodes[node]
            #     route_coords.append([point['y'], point['x']])
            route_coords = route_to_coords(G, route, edge_getter)

           # Calculate route statistics
            route_stats = calculate_route_stats(G, route, recent_obstacles, current_weather, edge_getter)

            # Store route in history
            try:
                conn = sqlite3.connect('database.db')
                cursor = conn.cursor()
                cursor.execute('''
    INSERT INTO route_history
    (user_id, start_lat, start_lng, end_lat, end_lng, route_length, route_time, weather_condition, created_at)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
''', (
    current_user.id if current_user.is_authenticated else None,
                    start_point['lat'], start_point['lng'],
                    end_point['lat'], end_point['lng'],
                    route_stats['length'], route_stats['estimated_time'],
                    current_weather, int(time.time())
                ))
                conn.commit()
                conn.close()
            except Exception as e:
                print(f"Could not save route history: {e}")

            route_stats = calculate_route_stats(G, route, recent_obstacles, current_weather, edge_getter)

            segments = build_route_segments(G, route, edge_getter)
            route_bounds = get_route_bounds(route_coords)
            risk_info = RISK.route_risk(G, route, edge_getter, recent_obstacles)

            return jsonify({
                "risk": risk_info,
                "route": route_coords,
                "stats": route_stats,
                "route_type": route_type,
                "weather": current_weather,
                "weather_status": weather_info["status"],
                "mode_used": cost_func.mode,
                "segments": segments,
                "bounds": route_bounds
            })

        except nx.NetworkXNoPath:
            return jsonify({"error": "No path could be found with the given constraints. Try adjusting your preferences or selecting different start/end points."}), 400
        except Exception as e:
            return jsonify({"error": f"Routing calculation failed: {str(e)}"}), 500

    except Exception as e:
        return jsonify({"error": f"Request processing failed: {str(e)}"}), 500
    
# for map markers, obstacles reported in the last 24 hours
@app.route('/api/obstacles')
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

#for ML risk snapshot (UI badge + demo)
@app.route('/api/region')
def api_region():
    """Map region + IEEE case-study points for the frontend."""
    return jsonify(REGION)


@app.route('/api/risk')
def api_risk():
    """Current ML obstacle-risk snapshot (UI badge + demo)."""
    return jsonify(RISK.summary())


# --- NEW: DASHBOARD ROUTES ---

@app.route('/dashboard')
def dashboard():
    """Serves the main dashboard page."""
    return render_template('dashboard.html')

@app.route('/api/dashboard_stats')
def get_dashboard_stats():
    """Provides aggregate statistics for the dashboard."""
    try:
        conn = sqlite3.connect('database.db')
        cursor = conn.cursor()

        # --- MODIFICATION: Updated KPIs to be more insightful ---
        
        # 1. Main KPIs
        cursor.execute("SELECT COUNT(*), COALESCE(AVG(route_length), 0), COALESCE(AVG(route_time), 0) FROM route_history")
        total_routes, avg_distance, avg_time = cursor.fetchone()

        # 2. Routes Today
        today_start = int(datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        cursor.execute("SELECT COUNT(*) FROM route_history WHERE created_at > ?", (today_start,))
        routes_today = cursor.fetchone()[0]

        # 3. Obstacles This Week
        seven_days_ago = int(time.time()) - 7 * 86400
        cursor.execute("SELECT COUNT(*) FROM obstacles WHERE reported_at > ?", (seven_days_ago,))
        obstacles_week = cursor.fetchone()[0]

        # 4. Total Profiles
        cursor.execute("SELECT COUNT(*) FROM user_profiles")
        total_profiles = cursor.fetchone()[0]
        
        # --- END MODIFICATION ---

        # Routes by Day (for chart) - Last 7 days
        cursor.execute("""
            SELECT 
                strftime('%Y-%m-%d', created_at, 'unixepoch') as date, 
                COUNT(*) as count
            FROM route_history
            WHERE created_at > ?
            GROUP BY date
            ORDER BY date ASC
        """, (seven_days_ago,)) # Re-use seven_days_ago
        
        routes_by_day = cursor.fetchall()
        
        # --- REMOVED Weather Query ---

        conn.close()

        # Format chart data
        chart_labels = [row[0] for row in routes_by_day]
        chart_data = [row[1] for row in routes_by_day]
        
        # --- MODIFICATION: Updated KPI dictionary ---
        return jsonify({
            "kpis": {
                "total_routes": total_routes,
                "routes_today": routes_today,
                "avg_distance_km": round(avg_distance / 1000, 2),
                "avg_time_min": round(avg_time, 1),
                "obstacles_week": obstacles_week,
                "total_profiles": total_profiles
            },
            "routes_by_day_chart": {
                "labels": chart_labels,
                "data": chart_data
            }
            # --- REMOVED weather_chart ---
        })

    except Exception as e:
        print(f"Error getting dashboard stats: {e}")
        return jsonify({"error": str(e)}), 500

@app.route('/api/recent_routes')
def get_recent_routes():
    """Provides a list of the 10 most recent routes."""
    try:
        conn = sqlite3.connect('database.db')
        cursor = conn.cursor()
        
        # --- MODIFICATION: Use COALESCE to handle NULL values in old rows ---
        cursor.execute("""
            SELECT start_lat, start_lng, end_lat, end_lng, 
                   COALESCE(route_length, 0) as route_length, 
                   COALESCE(route_time, 0) as route_time, 
                   COALESCE(weather_condition, 'Unknown') as weather_condition, 
                   created_at
            FROM route_history
            ORDER BY created_at DESC
            LIMIT 10
        """)
        # --- END OF MODIFICATION ---
        
        routes = cursor.fetchall()
        conn.close()
        
        recent_routes = []
        for row in routes:
            recent_routes.append({
                "start": f"{round(row[0], 4)}, {round(row[1], 4)}",
                "end": f"{round(row[2], 4)}, {round(row[3], 4)}",
                "length_km": round(row[4] / 1000, 2),
                "time_min": round(row[5], 1),
                "weather": row[6],
                "date": datetime.fromtimestamp(row[7]).strftime('%Y-%m-%d %H:%M')
            })
            
        return jsonify(recent_routes)
        
    except Exception as e:
        print(f"Error getting recent routes: {e}")
        return jsonify({"error": str(e)}), 500

# --- END OF DASHBOARD ROUTES ---

if __name__ == '__main__':
    app.run(debug=True)