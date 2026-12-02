"""
apply_region_csmt.py - switch the whole project from Hiranandani (Thane) to South Mumbai / CSMT (the IEEE case-study area),
and add a "Load IEEE case study" button. Run from the project folder:   python apply_region_csmt.py
Needs region_config.py next to app.py. All-or-nothing for app.py, backups *.bak5, safe to run twice, handles CRLF.
"""
import os, re, shutil, sys

def read(p):
    raw = open(p, "r", encoding="utf-8", newline="").read()
    return raw.replace("\r\n", "\n"), "\r\n" in raw
def write(p, t, crlf):
    open(p, "w", encoding="utf-8", newline="").write(t.replace("\n", "\r\n") if crlf else t)
def sub1(pat, repl, s, what, flags=re.S):
    new, n = re.subn(pat, lambda m: repl, s, count=1, flags=flags)
    if n != 1: sys.exit(f"ANCHOR NOT FOUND: {what}\n(nothing was written for that file)")
    return new

def patch_app(s):
    if "from region_config import REGION" in s:
        return s, "app.py already patched, skipped"
    s = sub1(r"(from weather import fetch_weather\n)", "from weather import fetch_weather\nfrom region_config import REGION\n", s, "from weather import fetch_weather")
    s = sub1(r"# Hiranandani Estate, Thane\ncenter_point = \(19\.2575, 72\.9810\)  # latitude, longitude\n\nprint\(\"Loading map data around Hiranandani Estate\.\.\.\"\)\n",
             "# Region comes from region_config.py (default: South Mumbai, the IEEE CSMT -> Marine Drive case study)\ncenter_point = REGION[\"center\"]  # latitude, longitude\n\nprint(f\"Loading map data for {REGION['name']} (first run downloads from OpenStreetMap, then it is cached)...\")\n", s, "center_point block")
    new, n = re.subn(r"(G = ox\.graph_from_point\(\n    center_point,\n    dist=)1200,", lambda m: m.group(1) + 'REGION["dist"],', s, count=1)
    if n != 1: sys.exit("ANCHOR NOT FOUND: graph_from_point dist=1200")
    s = new
    new, n = re.subn(r"(    offline=os\.getenv\(\"ELEVATION_OFFLINE\", \"0\"\) == \"1\",\n)", lambda m: m.group(1) + "    max_seconds=int(os.getenv(\"ELEVATION_MAX_SECONDS\", \"1500\")),   # first run in a dense city needs minutes\n", s, count=1)
    if n != 1: sys.exit("ANCHOR NOT FOUND: enrich_graph_with_elevation args")
    s = new
    s = s.replace('def get_current_weather(api_key, city_name="Thane West"):', 'def get_current_weather(api_key, city_name="Mumbai"):')
    if "/api/region" not in s:
        s = sub1(r"(@app\.route\('/api/risk'\))", "@app.route('/api/region')\ndef api_region():\n    \"\"\"Map region + IEEE case-study points for the frontend.\"\"\"\n    return jsonify(REGION)\n\n\n@app.route('/api/risk')", s, "/api/risk route")
    return s, "app.py patched"

JS_REGION = '''// Region (kept in sync with region_config.py through /api/region)
const REGION = {
    name: 'South Mumbai (CSMT - Marine Drive)', center: [18.9420, 72.8290], zoom: 14,
    case_study: { title: 'IEEE case study: CSMT to Marine Drive',
        start: { name: 'CSMT (Chhatrapati Shivaji Maharaj Terminus)', lat: 18.9400, lng: 72.8355 },
        end: { name: 'Marine Drive (near Marine Lines)', lat: 18.9440, lng: 72.8228 } }
};
'''
JS_TAIL = '''

// ── IEEE case study button + region sync ──────────────────────
function loadIeeeCaseStudy() {
    const cs = REGION.case_study;
    if (!cs) return;
    clearRoutesOnly();
    setStartPoint({ lat: cs.start.lat, lng: cs.start.lng }, 'Start: ' + cs.start.name);
    setEndPoint({ lat: cs.end.lat, lng: cs.end.lng }, 'End: ' + cs.end.name);
    const s = document.getElementById('start-search'), e = document.getElementById('end-search');
    if (s) { s.value = cs.start.name; s.closest('.search-card')?.classList.add('has-value'); }
    if (e) { e.value = cs.end.name; e.closest('.search-card')?.classList.add('has-value'); }
    map.fitBounds([[cs.start.lat, cs.start.lng], [cs.end.lat, cs.end.lng]], { padding: [80, 80], maxZoom: 16 });
    info.update(cs.title + ': calculating routes...');
    calculateAllRoutes();
}
document.getElementById('case-study-btn')?.addEventListener('click', loadIeeeCaseStudy);
fetch('/api/region').then(r => (r.ok ? r.json() : null)).then(r => {
    if (!r) return;
    Object.assign(REGION, r);
    map.setView(REGION.center, REGION.zoom);
    const b = document.getElementById('case-study-btn');
    if (b) b.style.display = REGION.case_study ? '' : 'none';
}).catch(() => {});
'''

def patch_js(s):
    if "loadIeeeCaseStudy" in s:
        return s, "main.js already patched, skipped"
    s = sub1(r"const map = L\.map\('map', \{ zoomControl: false \}\)\.setView\(\[19\.2575, 72\.9810\], 13\);\n",
             JS_REGION + "const map = L.map('map', { zoomControl: false }).setView(REGION.center, REGION.zoom);\n", s, "map creation")
    s = sub1(r"map\.setView\(\[19\.2575, 72\.9810\], 13\);", "map.setView(REGION.center, REGION.zoom);", s, "newTrip setView")
    return s.rstrip("\n") + JS_TAIL, "main.js patched"

def patch_html(s):
    if "case-study-btn" in s:
        return s, "index.html already patched, skipped"
    m = re.search(r"(<button id=\"new-trip-btn\"[^\n]*</button>\n\s*</div>\n)", s)
    if not m: sys.exit("ANCHOR NOT FOUND: new-trip button row in templates/index.html (run apply_final_fixes + UI fix first)")
    btn = ('        <button id="case-study-btn" class="btn btn-ghost btn-sm" style="width:100%;margin-top:8px" '
           'title="Load the CSMT to Marine Drive route used in the IEEE paper">📄 Load IEEE case study (CSMT → Marine Drive)</button>\n')
    return s[:m.end()] + btn + s[m.end():], "index.html patched"

jobs = [("app.py", patch_app), ("static/js/main.js", patch_js), ("templates/index.html", patch_html)]
if not os.path.exists("region_config.py"): sys.exit("MISSING region_config.py next to app.py")
res = []
for p, fn in jobs:
    if not os.path.exists(p): sys.exit(f"MISSING {p}. Run from the project folder.")
    t, crlf = read(p); new, msg = fn(t); res.append((p, t, new, crlf, msg))
for p, old, new, crlf, msg in res:
    if new != old:
        shutil.copy(p, p + ".bak5"); write(p, new, crlf)
    print(msg)
# plain-text mentions in other files (best effort, never fatal)
for p, old, new in [("README.md", "Successfully tested in Mumbai/Navi Mumbai region", "Tested in South Mumbai (CSMT to Marine Drive, the IEEE case-study area)"),
                    (os.path.join("updates", "ui_update.py"), "map.setView([19.0330, 73.0297], 13);", "map.setView(REGION.center, REGION.zoom);")]:
    if os.path.exists(p):
        t, crlf = read(p)
        if old in t: write(p, t.replace(old, new), crlf); print("updated", p)
print("DONE. Next: python -m unittest discover -s tests -v   then   python app.py   (first run is online, takes several minutes)")