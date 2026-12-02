"""region_config.py - ONE place for the map region. Default = South Mumbai (the IEEE paper's CSMT -> Marine Drive case study).
Switch back to Thane with:  set SMART_PLANNER_REGION=thane   (Windows)   /   export SMART_PLANNER_REGION=thane
The case-study end points are APPROXIMATE: the paper names CSMT and Marine Drive but gives no coordinates."""
import os

REGIONS = {
    "csmt": {
        "name": "South Mumbai (CSMT - Marine Drive)",
        "center": (18.9420, 72.8290),     # midpoint of CSMT and Marine Drive
        "dist": 1800,                     # metres from centre (bbox) -> covers both ends with room for detours
        "zoom": 14,
        "case_study": {
            "title": "IEEE case study: CSMT to Marine Drive",
            "start": {"name": "CSMT (Chhatrapati Shivaji Maharaj Terminus)", "lat": 18.9400, "lng": 72.8355},
            "end": {"name": "Marine Drive (near Marine Lines)", "lat": 18.9440, "lng": 72.8228},
            # numbers printed in the IEEE paper (Table 3), wheelchair / elderly profiles
            "paper": {"dijkstra_m": 2181.12, "astar_m": 2821.93, "dmoa_wheelchair_m": 1583.95, "dmoa_elderly_m": 1719.98},
        },
    },
    "thane": {
        "name": "Hiranandani Estate, Thane",
        "center": (19.2575, 72.9810),
        "dist": 1200,
        "zoom": 13,
        "case_study": None,
    },
}

ACTIVE = os.getenv("SMART_PLANNER_REGION", "csmt").strip().lower()
REGION = REGIONS.get(ACTIVE, REGIONS["csmt"])
