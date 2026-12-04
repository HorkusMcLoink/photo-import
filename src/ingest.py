#!/usr/bin/env python3
"""Photo Import - copy photos/videos from an SD card into
<Photos>/<YYYY>/<YYYY MM-DD City, City>/ using EXIF GPS + capture date.
Pure standard library (Python 3.8+). Uses a bundled copy of ExifTool (Perl).
Runs a tiny local web UI on 127.0.0.1 and opens it in your browser."""
import os, sys, json, threading, subprocess, shutil, hashlib, time, re, plistlib
import tempfile, secrets, socket, webbrowser, urllib.request, urllib.parse
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from datetime import datetime

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

HERE = os.path.dirname(os.path.abspath(__file__))
CFG_DIR = os.path.expanduser("~/Library/Application Support/PhotoIngest")
CFG_FILE = os.path.join(CFG_DIR, "config.json")
GEO_FILE = os.path.join(CFG_DIR, "geocache.json")

PHOTO_EXT = {".jpg", ".jpeg", ".jpe", ".heic", ".heif", ".hif", ".arw", ".srf", ".sr2",
             ".raw", ".dng", ".cr2", ".cr3", ".crw", ".nef", ".nrw", ".orf", ".raf",
             ".rw2", ".pef", ".srw", ".3fr", ".iiq", ".png", ".tif", ".tiff", ".gif", ".webp"}
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mxf", ".mts", ".m2ts", ".avi", ".3gp", ".mpg",
             ".mpeg", ".wmv", ".mkv", ".braw", ".r3d"}
SKIP_DIRS = {".trashes", ".spotlight-v100", ".fseventsd", ".temporaryitems", "thmbnl",
             "$recycle.bin", "system volume information"}

LOCK = threading.Lock()
STATE = {"phase": "idle", "msg": "", "done_bytes": 0, "total_bytes": 0,
         "files_done": 0, "files_total": 0, "plan": [], "log": [], "summary": None,
         "warnings": [], "cancel_req": False, "scan_pct": -1, "cancelled": None}
SCAN_CANCEL = threading.Event()
COPY_CANCEL = threading.Event()
SCAN_PROCS = []


class Cancelled(BaseException):
    """Raised inside the worker threads when the user presses a progress bar's X."""


def check_scan():
    if SCAN_CANCEL.is_set():
        raise Cancelled()
PLAN = {"source": None, "groups": []}
LAST_PING = [0.0]
TOKEN = secrets.token_urlsafe(16)
PORT = [0]
MODE = ["pending"]      # pending | native | browser
HELPER = [None]
BYE_AT = [0.0]


# ----------------------------------------------------------------- config
def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)
    except Exception:
        pass


def log(msg):
    with LOCK:
        STATE["log"].append(msg)
        STATE["log"] = STATE["log"][-400:]


def setstate(**kw):
    with LOCK:
        STATE.update(kw)


# ----------------------------------------------------------------- volumes
def diskutil_info(path):
    try:
        out = subprocess.run(["diskutil", "info", "-plist", path], capture_output=True, timeout=15).stdout
        return plistlib.loads(out)
    except Exception:
        return {}


def list_volumes():
    vols = []
    base = "/Volumes"
    if os.path.isdir(base):
        for name in sorted(os.listdir(base)):
            p = os.path.join(base, name)
            if not os.path.ismount(p):  # skips the 'Macintosh HD' symlink to /
                continue
            info = diskutil_info(p)
            proto = info.get("BusProtocol", "")
            removable = bool(info.get("RemovableMedia") or info.get("Removable") or info.get("Ejectable"))
            has_dcim = os.path.isdir(os.path.join(p, "DCIM")) or os.path.isdir(os.path.join(p, "PRIVATE", "M4ROOT"))
            score = (3 if proto == "Secure Digital" else 0) + (2 if has_dcim else 0) + (1 if removable else 0)
            try:
                du = shutil.disk_usage(p)
                free, total = du.free, du.total
            except Exception:
                free = total = 0
            vols.append({"name": name, "path": p, "sd": score >= 2, "score": score,
                         "protocol": proto, "free": free, "total": total, "ejectable": True})
    home = os.path.expanduser("~")
    try:
        du = shutil.disk_usage(home)
        vols.append({"name": "This Mac (home folder)", "path": home, "sd": False, "score": 0,
                     "protocol": "", "free": du.free, "total": du.total, "ejectable": False})
    except Exception:
        pass
    return vols


# ----------------------------------------------------------------- exiftool
def exiftool_cmd():
    bundled = os.path.join(HERE, "exiftool", "exiftool")
    if os.path.exists(bundled):
        perl = "/usr/bin/perl" if os.path.exists("/usr/bin/perl") else (shutil.which("perl") or "perl")
        return [perl, bundled]
    p = shutil.which("exiftool")
    return [p] if p else None


def parse_dt(s):
    if not s or not isinstance(s, str):
        return None
    try:
        d = datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")
        return d if d.year >= 1995 else None
    except Exception:
        return None


def read_meta(paths):
    cmd = exiftool_cmd()
    meta = {}
    for i in range(0, len(paths), 150):
        check_scan()
        chunk = paths[i:i + 150]
        with tempfile.NamedTemporaryFile("w", suffix=".args", delete=False, encoding="utf-8") as f:
            f.write("\n".join(chunk) + "\n")
            argfile = f.name
        try:
            pr = subprocess.Popen(
                cmd + ["-charset", "filename=UTF8", "-json", "-q", "-api", "QuickTimeUTC=1",
                       "-d", "%Y-%m-%d %H:%M:%S",
                       "-DateTimeOriginal", "-CreateDate", "-MediaCreateDate", "-FileModifyDate", "-OffsetTimeOriginal",
                       "-GPSLatitude#", "-GPSLongitude#", "-@", argfile],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            SCAN_PROCS.append(pr)
            out, _ = pr.communicate(timeout=600)
            if SCAN_CANCEL.is_set():
                raise Cancelled()
            data = json.loads(out.decode("utf-8", "replace") or "[]")
        except Cancelled:
            raise
        except Exception as e:
            log("ExifTool error: %s" % e)
            data = []
        finally:
            try:
                SCAN_PROCS.remove(pr)
            except Exception:
                pass
            try:
                os.unlink(argfile)
            except Exception:
                pass
        for m in data:
            meta[m.get("SourceFile")] = m
        done = min(i + 150, len(paths))
        setstate(msg="Reading metadata… %d / %d" % (done, len(paths)), scan_pct=0.05 + 0.65 * done / len(paths))
    return meta


# ----------------------------------------------------------------- geocoding
GEOCACHE = load_json(GEO_FILE, {})
_last_req = [0.0]
UA = "PhotoImportMac/1.0 (personal photo import tool)"


def _http_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def lookup_city(lat, lon):
    """Nearest city/town name for a coordinate (OpenStreetMap Nominatim,
    falling back to BigDataCloud). Returns None if both fail."""
    if os.environ.get("PHOTOINGEST_FAKE_GEO"):
        return "City%d" % int(abs(lat))
    wait = 1.1 - (time.time() - _last_req[0])
    if wait > 0:
        time.sleep(wait)
    _last_req[0] = time.time()
    try:
        q = urllib.parse.urlencode({"format": "jsonv2", "lat": "%.6f" % lat, "lon": "%.6f" % lon,
                                    "zoom": 10, "addressdetails": 1, "accept-language": "en"})
        a = _http_json("https://nominatim.openstreetmap.org/reverse?" + q).get("address", {})
        for k in ("city", "town", "village", "municipality", "hamlet", "suburb", "city_district", "county"):
            if a.get(k):
                return a[k]
    except Exception:
        pass
    try:
        q = urllib.parse.urlencode({"latitude": "%.6f" % lat, "longitude": "%.6f" % lon, "localityLanguage": "en"})
        d = _http_json("https://api.bigdatacloud.net/data/reverse-geocode-client?" + q)
        return d.get("city") or d.get("locality") or None
    except Exception:
        return None


def city_for(lat, lon):
    key = "%.2f,%.2f" % (round(lat / 0.05) * 0.05, round(lon / 0.05) * 0.05)  # ~5 km grid
    if key in GEOCACHE:
        return GEOCACHE[key]
    c = lookup_city(lat, lon)
    if c:
        GEOCACHE[key] = c
        save_json(GEO_FILE, GEOCACHE)
    return c


# ----------------------------------------------------------------- place database (GeoNames)
PLACES_FILE = "cities500.txt"          # GeoNames places with population >= 500 (CC BY 4.0)
PLACES_URL = "https://download.geonames.org/export/dump/cities500.zip"
RADIUS_M = 10 * 1609.344               # 10 miles
MAX_NAMES = 4                          # places listed in a folder name before "+more"
_DB = [None]


def haversine(lat1, lon1, lat2, lon2):
    from math import radians, sin, cos, asin, sqrt
    p1, p2 = radians(lat1), radians(lat2)
    a = sin((p2 - p1) / 2) ** 2 + cos(p1) * cos(p2) * sin(radians(lon2 - lon1) / 2) ** 2
    return 12742000.0 * asin(sqrt(a))


class PlaceDB:
    def __init__(self, path):
        self.names, self.lats, self.lons, self.grid, self.memo = [], [], [], {}, {}
        self.cc, self.a1, self.tz = [], [], []
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                c = line.split("\t")
                if len(c) < 15:
                    continue
                try:
                    lat, lon = float(c[4]), float(c[5])
                except ValueError:
                    continue
                i = len(self.names)
                self.names.append(c[1])
                self.lats.append(lat)
                self.lons.append(lon)
                self.cc.append(sys.intern(c[8]))
                self.a1.append(sys.intern(c[10]))
                self.tz.append(sys.intern(c[17]) if len(c) > 17 else "")
                self.grid.setdefault((int(lat // 1), int(lon // 1)), []).append(i)
        if not self.names:
            raise ValueError("place file is empty")

    def nearest(self, lat, lon):
        """(name, lat, lon, country code, admin1 code, timezone) of the nearest place within RADIUS_M, or None."""
        from math import cos, radians, floor
        key = (round(lat, 3), round(lon, 3))
        if key in self.memo:
            return self.memo[key]
        dlat = RADIUS_M / 111320.0
        dlon = min(180.0, dlat / max(cos(radians(lat)), 0.05))
        best, bd = None, RADIUS_M
        for la in range(int(floor(lat - dlat)), int(floor(lat + dlat)) + 1):
            for lo in range(int(floor(lon - dlon)), int(floor(lon + dlon)) + 1):
                lo_n = ((lo + 180) % 360) - 180
                for i in self.grid.get((la, lo_n), ()):
                    d = haversine(lat, lon, self.lats[i], self.lons[i])
                    if d <= bd:
                        best, bd = (self.names[i], self.lats[i], self.lons[i], self.cc[i], self.a1[i], self.tz[i]), d
        self.memo[key] = best
        return best


def find_places_file():
    app_dir = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))  # folder holding PhotoIngest.app
    for d in (CFG_DIR, HERE, app_dir):
        p = os.path.join(d, PLACES_FILE)
        if os.path.isfile(p) and os.path.getsize(p) > 100000:
            return p
    return None


def download_places():
    os.makedirs(CFG_DIR, exist_ok=True)
    import zipfile
    zpath = os.path.join(CFG_DIR, "cities500.zip.part")
    dest = os.path.join(CFG_DIR, PLACES_FILE)
    setstate(msg="Downloading place-name database (one time)…")
    try:
        pr = subprocess.Popen(["curl", "-fL", "--silent", "--show-error", "-A", UA, "-o", zpath, PLACES_URL],
                              stderr=subprocess.PIPE, text=True)
        SCAN_PROCS.append(pr)
        while pr.poll() is None:
            time.sleep(0.4)
            if os.path.exists(zpath):
                setstate(msg="Downloading place-name database (one time)… %.1f MB" % (os.path.getsize(zpath) / 1048576.0))
        if SCAN_CANCEL.is_set():
            try:
                os.unlink(zpath)
            except OSError:
                pass
            raise Cancelled()
        if pr.returncode != 0:
            raise RuntimeError((pr.stderr.read() or "download failed").strip())
    except FileNotFoundError:  # no curl: use urllib
        req = urllib.request.Request(PLACES_URL, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=60) as r, open(zpath, "wb") as f:
            shutil.copyfileobj(r, f)
    setstate(msg="Unpacking place-name database…")
    with zipfile.ZipFile(zpath) as z, z.open(PLACES_FILE) as src, open(dest + ".part", "wb") as out:
        shutil.copyfileobj(src, out)
    os.replace(dest + ".part", dest)
    os.unlink(zpath)
    return dest


def get_place_db(warns):
    if _DB[0]:
        return _DB[0]
    path = find_places_file()
    if not path:
        try:
            path = download_places()
        except Exception as e:
            warns.append("Couldn't download the place database (%s). Fell back to online lookups, which only find "
                         "larger cities. To fix: download cities500.zip from download.geonames.org/export/dump/, "
                         "unzip it and put cities500.txt in %s" % (e, CFG_DIR))
            return None
    setstate(msg="Loading place database…")
    try:
        _DB[0] = PlaceDB(path)
    except Exception as e:
        warns.append("Place database couldn't be read (%s). Delete %s and scan again to re-download it." % (e, path))
        return None
    ensure_aux()
    return _DB[0]


def day_place_names(files, db):
    """Places for one day's files, in the order shot. Photos within 10 miles of the first
    photo of a 'spot' belong to that spot; a spot is named after the nearest place (within
    10 miles) of most of its photos. Returns ([{name, lat, lon}], failed_lookups)."""
    spots, failed = [], 0
    for f in files:
        if f["lat"] is None:
            continue
        tgt = None
        for s in spots:
            if haversine(s["lat"], s["lon"], f["lat"], f["lon"]) <= RADIUS_M:
                tgt = s
                break
        if tgt is None:
            tgt = {"lat": f["lat"], "lon": f["lon"], "hits": []}
            spots.append(tgt)
            if db is None:  # fallback: online city lookup, one per spot
                c = city_for(f["lat"], f["lon"])
                tgt["fb"] = c
                if c is None:
                    failed += 1
                else:
                    tgt["hits"].append((c, f["lat"], f["lon"]))
        if db is not None:
            h = db.nearest(f["lat"], f["lon"])
            f["place"] = h[0] if h else None   # this photo's own nearest place (for file names)
            f["cc"], f["a1"], f["tz"] = (h[3], h[4], h[5]) if h else (None, None, None)
            if h:
                tgt["hits"].append(h)
        else:
            f["place"] = tgt.get("fb")
    out = []
    for s in spots:
        names = [h[0] for h in s["hits"]]
        if names:
            best = max(dict.fromkeys(names), key=names.count)  # most common; ties -> first seen
            if best not in [o["name"] for o in out]:
                h = next(h for h in s["hits"] if h[0] == best)
                out.append({"name": best, "lat": h[1], "lon": h[2]})
    return out, failed


# ----------------------------------------------------------------- scanning
def safe_name(s):
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "-", s).strip().strip(".")
    return s or "UNKNOWN"


def fmt_size(n):
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return ("%d %s" % (n, u)) if u == "B" else ("%.1f %s" % (n, u))
        n /= 1024.0


def new_filename(f):
    """'<YYYY MM-DD> <Place> <original name>'; place omitted if unknown."""
    t = f["time"]
    base = os.path.basename(f["path"])
    place = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "-", f.get("place") or "").strip()
    prefix = "%04d %02d-%02d" % (t.year, t.month, t.day)
    return "%s %s %s" % (prefix, place, base) if place else "%s %s" % (prefix, base)


def do_scan(source):
    try:
        setstate(phase="scanning", msg="Finding photos and videos…", plan=[], summary=None,
                 log=[], warnings=[], done_bytes=0, total_bytes=0, files_done=0, files_total=0,
                 cancel_req=False, scan_pct=-1, cancelled=None)
        if not exiftool_cmd():
            raise RuntimeError("ExifTool was not found (the bundled copy is missing).")
        files = []
        for root, dirs, names in os.walk(source):
            parent = os.path.basename(root).lower()
            check_scan()
            dirs[:] = [d for d in dirs if not d.startswith(".") and d.lower() not in SKIP_DIRS
                       and not (d.lower() == "sub" and parent == "m4root")]
            for n in names:
                if n.startswith("."):
                    continue
                ext = os.path.splitext(n)[1].lower()
                kind = "photo" if ext in PHOTO_EXT else "video" if ext in VIDEO_EXT else None
                if kind:
                    p = os.path.join(root, n)
                    try:
                        files.append((p, os.path.getsize(p), kind))
                        if len(files) % 100 == 0:
                            setstate(msg="Finding photos and videos… %d found" % len(files))
                    except OSError:
                        pass
        if not files:
            PLAN.update(source=source, groups=[])
            setstate(phase="ready", msg="No photos or videos found on this drive.", plan=[])
            return
        setstate(msg="Reading metadata…", scan_pct=0.05)
        meta = read_meta([f[0] for f in files])

        by_date = {}
        for p, size, kind in files:
            m = meta.get(p, {})
            t = (parse_dt(m.get("DateTimeOriginal")) or parse_dt(m.get("CreateDate"))
                 or parse_dt(m.get("MediaCreateDate")) or parse_dt(m.get("FileModifyDate"))
                 or datetime.fromtimestamp(os.path.getmtime(p)))
            lat, lon = m.get("GPSLatitude"), m.get("GPSLongitude")
            try:
                lat, lon = float(lat), float(lon)
                if (lat == 0 and lon == 0) or abs(lat) > 90 or abs(lon) > 180:
                    lat = lon = None
            except (TypeError, ValueError):
                lat = lon = None
            by_date.setdefault(t.date(), []).append(
                {"path": p, "size": size, "kind": kind, "time": t, "lat": lat, "lon": lon,
                 "offset": m.get("OffsetTimeOriginal")})

        db_warns = []
        db = None
        if any(f["lat"] is not None for fl_ in by_date.values() for f in fl_):
            setstate(scan_pct=-1)
            db = get_place_db(db_warns)
            check_scan()
        groups = []
        failed = 0
        ndates = len(by_date)
        for di, d in enumerate(sorted(by_date)):
            fl = sorted(by_date[d], key=lambda x: x["time"])
            check_scan()
            setstate(msg="Naming folders… day %d of %d" % (di + 1, ndates), scan_pct=0.7 + 0.3 * di / max(ndates, 1))
            cities, nfail = day_place_names(fl, db)
            failed += nfail
            shown = ", ".join(c["name"] for c in cities[:MAX_NAMES]) + (" +more" if len(cities) > MAX_NAMES else "")
            name = safe_name("%04d %02d-%02d %s" % (d.year, d.month, d.day, shown or "UNKNOWN"))
            groups.append({"id": di, "date": d.isoformat(), "year": d.year, "name": name,
                           "files": fl, "cities": cities[:MAX_NAMES]})
        warnings = list(db_warns)
        if failed:
            warnings.append("Couldn't look up %d location(s) (offline?). Those days may show UNKNOWN or be missing a city." % failed)
        PLAN.update(source=source, groups=groups)
        ui = [{"id": g["id"], "date": g["date"], "year": g["year"], "name": g["name"], "places": g["cities"],
               "keywords": day_keywords(g["files"]),
               "example": new_filename(g["files"][0]), "orig": os.path.basename(g["files"][0]["path"]),
               "photos": sum(1 for f in g["files"] if f["kind"] == "photo"),
               "videos": sum(1 for f in g["files"] if f["kind"] == "video"),
               "size": sum(f["size"] for f in g["files"]),
               "no_gps": sum(1 for f in g["files"] if f["lat"] is None)} for g in groups]
        setstate(phase="ready", msg="Scan complete.", plan=ui, warnings=warnings, scan_pct=1.0)
    except Cancelled:
        PLAN.update(source=None, groups=[])
        SCAN_CANCEL.clear()
        setstate(phase="idle", msg="", plan=[], warnings=[], scan_pct=-1, cancel_req=False)
    except Exception as e:
        setstate(phase="error", msg="Scan failed: %s" % e)


# ----------------------------------------------------------------- keywords / title / description
COUNTRIES, ADMIN1 = {}, {}
AUX_FILES = {"countryInfo.txt": "https://download.geonames.org/export/dump/countryInfo.txt",
             "admin1CodesASCII.txt": "https://download.geonames.org/export/dump/admin1CodesASCII.txt"}
LABEL_BLOCKLIST = {"structure", "material", "other", "outdoor", "indoor", "machine", "textile",
                   "wood_processed", "container", "utensil", "fabric", "blue_sky", "cloudy"}
JPEG_LIKE = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff", ".gif", ".webp"}
TAG_W, TAG_W_VISION = 1 << 20, 6 << 20   # progress-bar weight of tagging one photo (bytes-equivalent)


def ensure_aux():
    """Country and region names for the place database (small files; failure just means fewer keywords)."""
    for fname, url in AUX_FILES.items():
        path = os.path.join(CFG_DIR, fname)
        if not os.path.isfile(path) or os.path.getsize(path) < 1000:
            try:
                tmp = path + ".part"
                subprocess.run(["curl", "-fsSL", "--connect-timeout", "10", "--max-time", "60", "-A", UA, "-o", tmp, url],
                               capture_output=True, timeout=90)
                if os.path.isfile(tmp) and os.path.getsize(tmp) > 1000:
                    os.replace(tmp, path)
            except Exception:
                pass
    try:
        p = os.path.join(CFG_DIR, "countryInfo.txt")
        if os.path.isfile(p):
            for line in open(p, encoding="utf-8"):
                if line.startswith("#"):
                    continue
                c = line.rstrip("\n").split("\t")
                if len(c) > 4:
                    COUNTRIES[c[0]] = c[4]
        p = os.path.join(CFG_DIR, "admin1CodesASCII.txt")
        if os.path.isfile(p):
            for line in open(p, encoding="utf-8"):
                c = line.rstrip("\n").split("\t")
                if len(c) > 1:
                    ADMIN1[c[0]] = c[1]
    except Exception:
        pass


def region_country(f):
    cc = f.get("cc")
    return ADMIN1.get("%s.%s" % (cc, f.get("a1"))) if cc else None, COUNTRIES.get(cc) if cc else None


def season_tag(lat, month):
    if abs(lat) < 23.5:
        return None  # tropics: seasons aren't meaningful
    names = {12: "winter", 1: "winter", 2: "winter", 3: "spring", 4: "spring", 5: "spring",
             6: "summer", 7: "summer", 8: "summer", 9: "autumn", 10: "autumn", 11: "autumn"}
    n = names[month]
    if lat < 0:
        n = {"winter": "summer", "summer": "winter", "spring": "autumn", "autumn": "spring"}[n]
    return n


def add_unique(lst, x):
    if x and x.strip() and x.strip().lower() not in {k.lower() for k in lst}:
        lst.append(x.strip())


def day_keywords(files):
    """Default keywords for every photo of one day: places, regions, countries, season."""
    out, regs, cnts, season = [], [], [], None
    for f in files:
        add_unique(out, f.get("place"))
        r, c = region_country(f)
        add_unique(regs, r)
        add_unique(cnts, c)
        if season is None and f.get("lat") is not None:
            season = season_tag(f["lat"], f["time"].month)
    for x in regs + cnts + [season]:
        add_unique(out, x)
    return out


def sun_times(d, lat, lon):
    """Approximate sunrise/sunset as minutes after 00:00 UTC (NOAA equations); None near the poles."""
    from math import pi, sin, cos, tan, acos, radians, degrees
    g = 2 * pi / 365 * (d.timetuple().tm_yday - 1)
    eq = 229.18 * (0.000075 + 0.001868 * cos(g) - 0.032077 * sin(g) - 0.014615 * cos(2 * g) - 0.040849 * sin(2 * g))
    de = (0.006918 - 0.399912 * cos(g) + 0.070257 * sin(g) - 0.006758 * cos(2 * g)
          + 0.000907 * sin(2 * g) - 0.002697 * cos(3 * g) + 0.00148 * sin(3 * g))
    x = cos(radians(90.833)) / (cos(radians(lat)) * cos(de)) - tan(radians(lat)) * tan(de)
    if abs(x) > 1:
        return None
    ha = degrees(acos(x))
    return 720 - 4 * (lon + ha) - eq, 720 - 4 * (lon - ha) - eq


def tod_tags(f):
    """sunrise / sunset / golden hour / blue hour / night, assuming the camera clock shows local time
    (or using the camera's own UTC offset when it recorded one)."""
    from datetime import timedelta
    if f.get("lat") is None:
        return []
    t = f["time"]
    off = None
    m = re.match(r"^([+-])(\d\d):(\d\d)$", str(f.get("offset") or ""))
    if m:
        off = (1 if m.group(1) == "+" else -1) * (int(m.group(2)) * 60 + int(m.group(3)))
    elif f.get("tz"):
        try:
            from zoneinfo import ZoneInfo
            off = t.replace(tzinfo=ZoneInfo(f["tz"])).utcoffset().total_seconds() / 60
        except Exception:
            off = None
    if off is None:
        return []  # unknown timezone: skip rather than guess
    u = t - timedelta(minutes=off)
    ev = sun_times(u.date(), f["lat"], f["lon"])
    if not ev:
        return []
    mm = u.hour * 60 + u.minute
    dr = ((mm - ev[0] + 720) % 1440) - 720
    ds = ((mm - ev[1] + 720) % 1440) - 720
    tags = []
    if -45 <= dr < -15:
        tags = ["blue hour"]
    elif -15 <= dr < 25:
        tags = ["sunrise", "golden hour"]
    elif 25 <= dr <= 75:
        tags = ["golden hour"]
    elif -75 <= ds < -25:
        tags = ["golden hour"]
    elif -25 <= ds <= 15:
        tags = ["sunset", "golden hour"]
    elif 15 < ds <= 45:
        tags = ["blue hour"]
    elif ds > 60 or dr < -60:
        tags = ["night"]
    return tags


def vision_keywords(labels, n=10):
    out = []
    for name, conf in labels:
        if conf >= 0.3 and name not in LABEL_BLOCKLIST:
            add_unique(out, name.replace("_", " "))
        if len(out) >= n:
            break
    return out


def build_meta(f, day_kw, labels, opts):
    """Keywords, title, description and location fields for one photo (all derived, see README)."""
    place = f.get("place")
    region, country = region_country(f)
    vk = vision_keywords(labels)
    kws = []
    for k in list(day_kw) + vk:
        add_unique(kws, k)
    if opts.get("tod"):
        for k in tod_tags(f):
            add_unique(kws, k)
    loc = ", ".join(x for x in (place, region, country) if x)
    short = ", ".join(x for x in (place, country) if x)
    t = f["time"]
    if vk and short:
        title = "%s near %s" % (vk[0].capitalize(), short)
    elif vk:
        title = vk[0].capitalize()
    else:
        title = loc or None
    desc = None
    if vk:
        subj = vk[:3]
        subj = (", ".join(subj[:-1]) + " and " + subj[-1]) if len(subj) > 1 else subj[0]
        desc = "%s near %s." % (subj.capitalize(), loc) if loc else "%s." % subj.capitalize()
    elif loc:
        desc = "Photographed near %s." % loc
    if desc:
        desc += " Taken %s %d, %d." % (t.strftime("%B"), t.day, t.year)
    if not (kws or title or desc):
        return None
    return {"title": (title or "")[:60] or None, "description": desc, "keywords": [k[:60] for k in kws],
            "city": place, "state": region, "country": country, "cc": f.get("cc")}


def embed_args(path, md):
    a = ["-charset", "iptc=utf8", "-overwrite_original", "-P", "-m", "-IPTC:CodedCharacterSet=UTF8"]
    if md["title"]:
        a += ["-XMP-dc:Title=" + md["title"], "-IPTC:ObjectName=" + md["title"]]
    if md["description"]:
        a += ["-XMP-dc:Description=" + md["description"], "-IPTC:Caption-Abstract=" + md["description"]]
    if md["keywords"]:
        a += ["-XMP-dc:Subject=", "-IPTC:Keywords="]
        for k in md["keywords"]:
            a += ["-XMP-dc:Subject+=" + k, "-IPTC:Keywords+=" + k]
    if md["city"]:
        a += ["-IPTC:City=" + md["city"], "-XMP-photoshop:City=" + md["city"]]
    if md["state"]:
        a += ["-IPTC:Province-State=" + md["state"], "-XMP-photoshop:State=" + md["state"]]
    if md["country"]:
        a += ["-IPTC:Country-PrimaryLocationName=" + md["country"], "-XMP-photoshop:Country=" + md["country"]]
    if md["cc"]:
        a += ["-XMP-iptcCore:CountryCode=" + md["cc"]]
    return a + [path, "-execute"]


def embed_jpegs(batch, notes):
    """Write IPTC + XMP into JPEG copies (one ExifTool process per 100 files)."""
    bad = 0
    for i in range(0, len(batch), 100):
        lines = []
        for path, md in batch[i:i + 100]:
            lines += embed_args(path, md)
        with tempfile.NamedTemporaryFile("w", suffix=".args", delete=False, encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
            argfile = f.name
        try:
            r = subprocess.run(exiftool_cmd() + ["-charset", "filename=UTF8", "-@", argfile],
                               capture_output=True, timeout=900)
            out = (r.stdout + r.stderr).decode("utf-8", "replace")
            bad += len(re.findall(r"^Error", out, re.M))
        except Exception as e:
            bad += len(batch[i:i + 100])
            log("metadata write error: %s" % e)
        finally:
            try:
                os.unlink(argfile)
            except OSError:
                pass
    if bad:
        notes.append("%d JPEG file(s) couldn't be tagged." % bad)


def xml_esc(s):
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def write_sidecar(dst, md, created, notes):
    """<name>.xmp next to a RAW/HEIC/other file (Lightroom, Capture One, etc. read it)."""
    path = os.path.splitext(dst)[0] + ".xmp"
    if os.path.exists(path):
        notes.append("Kept existing sidecar %s" % os.path.basename(path))
        return False
    created.append(path)
    def alt(tag, text):
        return '   <dc:%s><rdf:Alt><rdf:li xml:lang="x-default">%s</rdf:li></rdf:Alt></dc:%s>\n' % (tag, xml_esc(text), tag) if text else ""
    x = ('<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>\n<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
         ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
         '  <rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/"'
         ' xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/"'
         ' xmlns:Iptc4xmpCore="http://iptc.org/std/Iptc4xmpCore/1.0/xmlns/">\n')
    x += alt("title", md["title"]) + alt("description", md["description"])
    if md["keywords"]:
        x += "   <dc:subject><rdf:Bag>\n" + "".join("    <rdf:li>%s</rdf:li>\n" % xml_esc(k) for k in md["keywords"]) + "   </rdf:Bag></dc:subject>\n"
    for tag, key in (("City", "city"), ("State", "state"), ("Country", "country")):
        if md[key]:
            x += "   <photoshop:%s>%s</photoshop:%s>\n" % (tag, xml_esc(md[key]), tag)
    if md["cc"]:
        x += "   <Iptc4xmpCore:CountryCode>%s</Iptc4xmpCore:CountryCode>\n" % xml_esc(md["cc"])
    x += '  </rdf:Description>\n </rdf:RDF>\n</x:xmpmeta>\n<?xpacket end="w"?>\n'
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(x)
    return True


class ExifServer:
    """One long-lived ExifTool process (avoids Perl start-up cost per file)."""
    def __init__(self):
        self.p = subprocess.Popen(exiftool_cmd() + ["-stay_open", "True", "-@", "-"],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def run(self, args):
        self.p.stdin.write(("\n".join(args) + "\n-execute\n").encode("utf-8"))
        self.p.stdin.flush()
        while True:
            line = self.p.stdout.readline()
            if not line or line.strip() == b"{ready}":
                break

    def close(self):
        try:
            self.p.stdin.write(b"-stay_open\nFalse\n")
            self.p.stdin.flush()
            self.p.wait(timeout=5)
        except Exception:
            try:
                self.p.kill()
            except Exception:
                pass


def extract_preview(et, path, tmp, tags=("PreviewImage", "JpgFromRaw", "OtherImage", "ThumbnailImage")):
    """Embedded JPEG preview of a RAW file, for classification. JPEG-like files are used as they are."""
    if os.path.splitext(path)[1].lower() in JPEG_LIKE:
        return path
    out = os.path.join(tmp, "preview.jpg")
    for tag in tags:
        try:
            os.unlink(out)
        except OSError:
            pass
        et.run(["-b", "-" + tag, "-W!", out, path])
        if os.path.isfile(out) and os.path.getsize(out) > 1500:
            return out
    return None


class VisionRunner:
    def __init__(self, binary):
        self.p = subprocess.Popen([binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        self.dead = False

    def labels(self, path):
        if self.dead:
            return []
        try:
            self.p.stdin.write(path + "\n")
            self.p.stdin.flush()
            line = self.p.stdout.readline()
            if not line:
                self.dead = True
                return []
            return [(l[0], float(l[1])) for l in json.loads(line).get("l", [])]
        except Exception:
            self.dead = True
            return []

    def close(self):
        try:
            self.p.stdin.close()
            self.p.wait(timeout=5)
        except Exception:
            try:
                self.p.kill()
            except Exception:
                pass


class FakeVision:  # for tests on machines without Apple Vision
    def labels(self, path):
        return [("mountain", 0.91), ("volcano", 0.82), ("sky", 0.7), ("structure", 0.6), ("hiker", 0.2)]

    def close(self):
        pass


def start_vision(notes):
    if os.environ.get("PHOTOIMPORT_FAKE_VISION"):
        return FakeVision()
    b = ensure_vision()
    if not b:
        notes.append("Image analysis needs the Xcode Command Line Tools (see README); added location keywords only.")
        return None
    try:
        return VisionRunner(b)
    except Exception as e:
        notes.append("Image analysis couldn't start (%s); added location keywords only." % e)
        return None


def tag_photos(items, opts, day_kw, created, notes):
    """items: [(file dict, destination path, group id)] of photos copied (and verified) in this run."""
    tmp = tempfile.mkdtemp(prefix="photoimport-")
    vis = et = None
    tagged, jpegs = 0, []
    try:
        if opts.get("vision"):
            setstate(msg="Preparing image analysis…")
            vis = start_vision(notes)
            if vis:
                et = ExifServer()
        weight = TAG_W_VISION if vis else TAG_W
        for n, (f, dst, gid) in enumerate(items):
            bump(0)
            labels = []
            if vis:
                pv = extract_preview(et, dst, tmp)
                if pv:
                    labels = vis.labels(pv)
            md = build_meta(f, day_kw.get(gid, []), labels, opts)
            if md:
                if os.path.splitext(dst)[1].lower() in (".jpg", ".jpeg"):
                    jpegs.append((dst, md))
                    tagged += 1
                elif write_sidecar(dst, md, created, notes):
                    tagged += 1
            bump(weight)
            setstate(msg="Adding keywords & descriptions… %d / %d" % (n + 1, len(items)))
        if jpegs:
            embed_jpegs(jpegs, notes)
    finally:
        if vis:
            vis.close()
        if et:
            et.close()
        shutil.rmtree(tmp, ignore_errors=True)
    return tagged


# ----------------------------------------------------------------- copying
def file_hash(path, nocache=False, progress=None):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        if nocache and fcntl is not None and hasattr(fcntl, "F_NOCACHE"):
            try:
                fcntl.fcntl(f.fileno(), fcntl.F_NOCACHE, 1)
            except Exception:
                pass
        while True:
            b = f.read(4 * 1024 * 1024)
            if not b:
                break
            h.update(b)
            if progress:
                progress(len(b))
    return h.hexdigest()


def bump(n):
    if COPY_CANCEL.is_set():
        raise Cancelled()
    with LOCK:
        STATE["done_bytes"] += n


def copy_verified(src, dst_dir, errors, newname=None, created=None):
    """Copy src into dst_dir. Verifies by SHA-256 of source vs a fresh re-read of the
    copy. Never overwrites a different file and never touches the source.
    Returns ('copied', path), ('skipped', None) or (None, None) on failure."""
    base = newname or os.path.basename(src)
    size = os.path.getsize(src)
    stem, ext = os.path.splitext(base)
    dst = os.path.join(dst_dir, base)
    n = 0
    src_hash = None
    while os.path.exists(dst):
        if os.path.getsize(dst) == size:
            src_hash = src_hash or file_hash(src)
            if file_hash(dst) == src_hash:
                bump(size * 2)
                return "skipped", None  # identical file already there (e.g. re-run)
        n += 1
        dst = os.path.join(dst_dir, "%s_%d%s" % (stem, n, ext))
    part = dst + ".part"
    if created is not None:
        created.extend([part, dst])  # everything this run may create, for undo on cancel
    h = hashlib.sha256()
    try:
        with open(src, "rb") as fi, open(part, "wb") as fo:
            while True:
                b = fi.read(4 * 1024 * 1024)
                if not b:
                    break
                fo.write(b)
                h.update(b)
                bump(len(b))
            fo.flush()
            os.fsync(fo.fileno())
        os.replace(part, dst)
        d_hash = file_hash(dst, nocache=True, progress=bump)
        if d_hash != h.hexdigest():
            errors.append("VERIFY FAILED: %s (copy kept at %s)" % (base, dst))
            return None, None
        try:
            shutil.copystat(src, dst)
        except Exception:
            pass
        return "copied", dst
    except Cancelled:
        raise
    except Exception as e:
        errors.append("%s: %s" % (base, e))
        try:
            if os.path.exists(part):
                os.unlink(part)
        except Exception:
            pass
        return None, None


def do_copy(photos_root, selected, eject, rename=True, meta=None):
    meta = meta or {}
    created_files, created_dirs, tag_items, notes = [], [], [], []
    """Creates ONLY the day folder. It goes in <photos_root>/<year> if that folder already exists,
    otherwise directly in <photos_root>. Never creates the Photos root or a year folder."""
    try:
        groups = {g["id"]: g for g in PLAN["groups"]}
        chosen, errors = [], []
        if not os.path.isdir(photos_root):
            raise RuntimeError("Photos folder not found: %s" % photos_root)
        for sel in selected:
            g = groups.get(sel["id"])
            if not g:
                continue
            year_dir = os.path.join(photos_root, str(g["year"]))
            parent = year_dir if os.path.isdir(year_dir) else photos_root
            chosen.append((g, safe_name(sel["name"]), parent))
        total = sum(f["size"] for g, _, _p in chosen for f in g["files"])
        nfiles = sum(len(g["files"]) for g, _, _p in chosen)
        free = shutil.disk_usage(photos_root).free
        if total > free:
            raise RuntimeError("Not enough free space: need %s, have %s." % (fmt_size(total), fmt_size(free)))
        day_kw = {s_["id"]: [k.strip() for k in str(s_.get("keywords", "")).split(",") if k.strip()] for s_ in selected}
        nphotos = sum(1 for g, _, _p in chosen for f in g["files"] if f["kind"] == "photo") if meta.get("on") else 0
        tag_total = nphotos * (TAG_W_VISION if meta.get("vision") else TAG_W)
        setstate(phase="copying", msg="Copying…", done_bytes=0, total_bytes=total * 2 + tag_total,
                 files_done=0, files_total=nfiles, log=[], summary=None)
        copied = skipped = 0
        for g, name, parent in chosen:
            dst_dir = os.path.join(parent, name)
            try:
                os.mkdir(dst_dir)  # one level only; parents must exist
                created_dirs.append(dst_dir)
            except FileExistsError:
                pass
            log("→ %s  (%d files)" % (os.path.relpath(dst_dir, photos_root), len(g["files"])))
            for f in g["files"]:
                setstate(msg="Copying %s" % os.path.basename(f["path"]))
                r, dstp = copy_verified(f["path"], dst_dir, errors, new_filename(f) if rename else None, created_files)
                if r == "copied":
                    copied += 1
                    if meta.get("on") and f["kind"] == "photo":
                        tag_items.append((f, dstp, g["id"]))
                elif r == "skipped":
                    skipped += 1
                with LOCK:
                    STATE["files_done"] += 1
        if COPY_CANCEL.is_set():
            raise Cancelled()
        tagged = 0
        if meta.get("on") and tag_items:
            tagged = tag_photos(tag_items, meta, day_kw, created_files, notes)
            if COPY_CANCEL.is_set():
                raise Cancelled()
        with LOCK:
            STATE["done_bytes"] = STATE["total_bytes"]
        eject_msg = None
        if eject and not errors:
            src = PLAN["source"]
            try:
                res = subprocess.run(["diskutil", "eject", src], capture_output=True, text=True)
                eject_msg = (res.stdout or res.stderr).strip() or "Eject requested."
            except Exception as e:
                eject_msg = "Couldn't eject: %s" % e
        elif eject and errors:
            eject_msg = "Not ejected because of the problems above."
        setstate(phase="done", msg="Finished.", summary={
            "copied": copied, "skipped": skipped, "errors": errors, "eject": eject_msg,
            "bytes": total, "root": photos_root, "tagged": tagged, "notes": notes})
    except Cancelled:
        # Undo: delete only what THIS run created (never the card, never pre-existing files)
        setstate(msg="Cancelling… removing files copied in this run")
        removed = 0
        for pth in created_files:
            try:
                if os.path.isfile(pth):
                    os.unlink(pth)
                    if not pth.endswith(".part"):
                        removed += 1
            except OSError:
                pass
        for d in reversed(created_dirs):
            try:
                os.rmdir(d)  # only succeeds if empty
            except OSError:
                pass
        COPY_CANCEL.clear()
        setstate(phase="cancelled", msg="Cancelled.", summary=None, cancel_req=False,
                 cancelled={"removed": removed})
    except Exception as e:
        setstate(phase="error", msg="Copy failed: %s" % e)


# ----------------------------------------------------------------- web UI
HTML = r"""<!doctype html><html><head><meta charset="utf-8"><title>Photo Import</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{--bg:#f5f5f7;--card:#fff;--fg:#1d1d1f;--mut:#6e6e73;--line:#d2d2d7;--acc:#0a7aff;--ok:#1a8f3c;--bad:#d70015;--warn:#b25e00}
@media(prefers-color-scheme:dark){:root{--bg:#1c1c1e;--card:#2c2c2e;--fg:#f5f5f7;--mut:#98989d;--line:#48484a;--acc:#0a84ff;--ok:#30d158;--bad:#ff453a;--warn:#ff9f0a}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:14px -apple-system,BlinkMacSystemFont,"Helvetica Neue",sans-serif}
main{max-width:860px;margin:0 auto;padding:24px 20px 60px}h1{font-size:22px;margin:0 0 16px}
section{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px;margin-bottom:14px}
label.t{display:block;font-weight:600;margin-bottom:8px}.row{display:flex;gap:8px;align-items:center}
select,input[type=text]{flex:1;padding:8px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--fg);font:inherit;min-width:0}
button{padding:8px 14px;border-radius:8px;border:1px solid var(--line);background:var(--card);color:var(--fg);font:inherit;cursor:pointer}
button.p{background:var(--acc);border-color:var(--acc);color:#fff;font-weight:600}button:disabled{opacity:.45;cursor:default}
.mut{color:var(--mut);font-size:12px;margin-top:6px}.warn{color:var(--warn)}.bad{color:var(--bad)}.ok{color:var(--ok)}
table{width:100%;border-collapse:collapse}td{padding:7px 6px;border-top:1px solid var(--line);vertical-align:middle}
td.n{width:100%}td.n input{width:100%}td.s{white-space:nowrap;color:var(--mut);font-size:12px;text-align:right}
.bar{height:10px;background:var(--line);border-radius:6px;overflow:hidden;margin:10px 0}.bar>div{height:100%;width:0;background:var(--acc);transition:width .3s}
a{color:var(--acc);text-decoration:none}a:hover{text-decoration:underline}.pl{margin-top:4px;font-size:12px}
.x{padding:4px 10px;border-radius:50%;font-size:15px;line-height:1.2}
.bar>div.ind{width:35%!important;animation:ind 1.1s linear infinite}@keyframes ind{0%{margin-left:-35%}100%{margin-left:100%}}
.ov{position:fixed;inset:0;background:rgba(0,0,0,.45);display:flex;align-items:center;justify-content:center;z-index:9}.ov[hidden]{display:none}
.dlg{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:22px 24px;max-width:420px;text-align:center}.dlg h3{margin:0 0 8px}.dlg p{margin:0 0 16px;color:var(--mut)}
.kwrow{margin-top:6px;display:flex;gap:8px;align-items:center}.kwrow input{flex:1}.sub{margin-left:22px}
pre{background:var(--bg);border-radius:8px;padding:10px;max-height:160px;overflow:auto;font-size:12px;margin:8px 0 0;white-space:pre-wrap}
</style></head><body><main>
<h1>📷 Photo Import</h1>
<div id="banner"></div>
<section><label class="t">1 · Source (memory card)</label>
 <div class="row"><select id="src"></select><button id="refresh">Refresh drives</button></div>
 <div class="mut" id="srcnote"></div></section>
<section><label class="t">2 · Destination "Photos" folder</label>
 <div class="row"><input type="text" id="dest" spellcheck="false"><button id="browse">Browse…</button></div>
 <div class="row" style="margin-top:8px"><select id="quick"></select></div>
 <div class="mut">Day folders go in the matching year folder (e.g. 2026) if it exists here; otherwise straight into this folder (handy for a portable drive).</div></section>
<button class="p" id="scan">Scan card</button>
<div id="scanmsg" class="mut" style="margin:10px 0"></div>
<section id="scansec" hidden><div class="row"><div style="flex:1"><div id="smsg"></div><div class="bar"><div id="sbar"></div></div></div><button class="x" id="scancel" title="Cancel scan">✕</button></div></section>
<section id="plansec" hidden><label class="t">3 · Folders to create <span class="mut" id="tot"></span></label>
 <div class="mut" style="margin:0 0 8px">Suggested folder names. Edit any name before copying (your edit becomes the folder name), or uncheck a day to skip it. Use the map links to confirm each place. Only the day folder is created: inside the year folder (e.g. 2026) if one exists in your chosen folder, otherwise directly in it.</div><div id="rootwarn" style="margin-bottom:8px"></div>
 <table id="plan"></table>
 <div style="margin-top:14px"><b>Keywords for stock / SEO</b>
 <div><label><input type="checkbox" id="meta" checked> Add keywords, title &amp; description (IPTC/XMP)</label></div>
 <div class="sub"><label><input type="checkbox" id="vision" checked> Analyze image content with Apple Vision (on this Mac)</label></div>
 <div class="sub"><label><input type="checkbox" id="tod"> Add time-of-day tags (assumes camera clock = local time)</label></div></div>
 <div class="row" style="margin-top:14px"><div><label><input type="checkbox" id="rename" checked> Prefix file names with date &amp; place</label><br><label><input type="checkbox" id="eject" checked> Eject card when done</label></div>
 <span style="flex:1"></span><button class="p" id="copy">Copy</button></div></section>
<section id="progsec" hidden><div class="row"><div style="flex:1"><div id="pmsg"></div><div class="bar"><div id="pbar"></div></div></div><button class="x" id="ccancel" title="Cancel copy and remove the files copied so far">✕</button></div>
 <div class="mut" id="pcount"></div><pre id="plog"></pre><div id="sum" style="margin-top:10px"></div></section>
<div class="mut"><button id="quit">Quit Photo Import</button><br><br>Place names: GeoNames (geonames.org), CC BY 4.0. Each GPS point is matched to the nearest place within 10 miles.</div>
</main>
<div id="modal" class="ov" hidden><div class="dlg"><h3>Copy cancelled</h3><p id="mtxt"></p><button class="p" id="mok">OK</button></div></div>
<script>
function setBar(el,p){if(p===undefined||p<0){el.classList.add('ind');el.style.width='';}else{el.classList.remove('ind');el.style.width=Math.min(100,p*100)+'%';}}
const T=new URLSearchParams(location.search).get('t');
const $=id=>document.getElementById(id);
async function api(p,body){const r=await fetch(p,{method:body?'POST':'GET',headers:{'X-Token':T,'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});return r.json();}
const fmt=n=>{const u=['B','KB','MB','GB','TB'];let i=0;while(n>=1024&&i<4){n/=1024;i++}return (i?n.toFixed(1):n)+' '+u[i]};
const esc=s=>s.replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
let vols=[],cfg={},plan=[],polling=null;
async function loadState(keepSel){
 const s=await api('/api/init');vols=s.volumes;cfg=s.config;
 if(!s.exiftool)$('banner').innerHTML='<section class="bad">ExifTool is missing from the app bundle – re-download the app.</section>';
 const prev=$('src').value;
 $('src').innerHTML=vols.map(v=>`<option value="${esc(v.path)}">${esc(v.name)}${v.sd?'  ⟵ SD card / camera card':''}  (${fmt(v.free)} free of ${fmt(v.total)})</option>`).join('');
 const sd=vols.filter(v=>v.sd).sort((a,b)=>b.score-a.score)[0];
 if(keepSel&&prev)$('src').value=prev;else if(sd)$('src').value=sd.path;
 $('srcnote').textContent=sd?'Detected camera card: '+sd.name:'No SD card detected – pick the source drive manually.';
 $('quick').innerHTML='<option value="">Quick-pick a drive for the Photos folder…</option>'+vols.map(v=>`<option value="${esc(v.path)}">${esc(v.name)}</option>`).join('');
 if(!keepSel||!$('dest').value)$('dest').value=cfg.photos_root||'';
 if(cfg.photos_root&&!s.root_exists)$('srcnote').innerHTML+='<br><span class="warn">Last Photos folder ('+esc(cfg.photos_root)+') isn\'t available – is the destination drive connected?</span>';
}
$('refresh').onclick=()=>loadState(true);
$('quick').onchange=async e=>{const v=e.target.value;if(!v)return;const r=await api('/api/photos_guess',{drive:v});$('dest').value=r.path;e.target.value='';checkDest();};
$('browse').onclick=async()=>{const r=await api('/api/choose_folder',{start:$('dest').value});if(r.path){$('dest').value=r.path;checkDest();}};
$('scan').onclick=async()=>{
 if(!$('src').value)return;
 $('plansec').hidden=true;$('progsec').hidden=true;$('scan').disabled=true;$('scanmsg').textContent='';$('scansec').hidden=false;$('smsg').textContent='Starting…';setBar($('sbar'),-1);$('scancel').disabled=false;
 await api('/api/scan',{source:$('src').value});poll();
};
let yearOk={},rootOk=true;
const safe=n=>n.replace(/[\\/:*?"<>|]/g,'-').trim()||'UNKNOWN';
async function checkDest(){
 if(!plan.length)return;
 const r=await api('/api/check_dest',{photos_root:$('dest').value.trim()});
 yearOk=r.years;rootOk=r.root_exists;renderPlan();
}
$('dest').addEventListener('change',checkDest);
$('rename').onchange=()=>{if(plan.length)renderPlan();};
$('meta').onchange=()=>{$('vision').disabled=$('tod').disabled=!$('meta').checked;if(plan.length)renderPlan();};
window.addEventListener('focus',checkDest);
function renderPlan(){
 const root=$('dest').value.trim().replace(/\/$/,'');
 $('rootwarn').innerHTML=!root?'<span class="warn">Choose your Photos folder above.</span>':!rootOk?'<span class="bad">Can\'t find '+esc(root)+' – is the drive connected?</span>':'';
 $('plan').innerHTML=plan.map(g=>{
  const ok=rootOk;
  const links=(g.places||[]).map(p=>`<a href="https://www.google.com/maps/search/${encodeURIComponent(p.name)}/@${p.lat.toFixed(5)},${p.lon.toFixed(5)},11z" target="_blank" rel="noopener">${esc(p.name)} ↗</a>`).join(' &nbsp;·&nbsp; ');
  return `<tr><td><input type="checkbox" class="ck" data-id="${g.id}" ${ok&&g.sel?'checked':''} ${ok?'':'disabled'}></td>
  <td class="n"><input type="text" class="nm" data-id="${g.id}" value="${esc(g.name)}" ${ok?'':'disabled'}>
  <div class="mut">${esc(root)}/${yearOk[g.year]?g.year+'/':''}<b class="pp" data-id="${g.id}">${esc(safe(g.name))}</b></div>
  ${$('meta').checked?`<div class="kwrow"><span class="mut">Keywords, all photos this day:</span><input type="text" class="kw" data-id="${g.id}" value="${esc(g.kwtext!==undefined?g.kwtext:(g.keywords||[]).join(', '))}"></div>`:''}
  <div class="mut">Files, e.g. <b>${esc($('rename').checked?g.example:g.orig)}</b></div>
  <div class="pl">${links?'Check on Google Maps: '+links:'<span class="warn">No place within 10 miles – rename later</span>'}${g.no_gps&&links?' <span class="mut">&nbsp;('+g.no_gps+' file(s) without GPS)</span>':''}</div></td>
  <td class="s">${g.photos} photo${g.photos==1?'':'s'}${g.videos?', '+g.videos+' video'+(g.videos==1?'':'s'):''}<br>${fmt(g.size)}</td></tr>`}).join('');
 updTot();
}
$('plan').addEventListener('input',e=>{if(e.target.classList.contains('kw')){plan.find(x=>x.id==e.target.dataset.id).kwtext=e.target.value;return;}if(e.target.classList.contains('nm')){const g=plan.find(x=>x.id==e.target.dataset.id);g.name=e.target.value;document.querySelector('.pp[data-id="'+g.id+'"]').textContent=safe(g.name);}});
$('plan').addEventListener('change',e=>{if(e.target.classList.contains('ck')){plan.find(x=>x.id==e.target.dataset.id).sel=e.target.checked;updTot();}});
const usable=g=>g.sel&&rootOk;
function updTot(){let n=0,b=0;plan.forEach(g=>{if(usable(g)){n+=g.photos+g.videos;b+=g.size}});
 $('tot').textContent='— '+n+' files, '+fmt(b);$('copy').disabled=!n;$('copy').textContent='Copy '+n+' files';}
$('copy').onclick=async()=>{
 const root=$('dest').value.trim();if(!root){alert('Choose a destination Photos folder.');return;}
 const sel=plan.filter(usable).map(g=>({id:g.id,name:g.name,keywords:g.kwtext!==undefined?g.kwtext:(g.keywords||[]).join(', ')}));
 $('copy').disabled=true;$('plansec').querySelectorAll('input').forEach(i=>i.disabled=true);
 const r=await api('/api/copy',{photos_root:root,selected:sel,eject:$('eject').checked,rename:$('rename').checked,meta:{on:$('meta').checked,vision:$('vision').checked,tod:$('tod').checked}});
 if(r.error){alert(r.error);renderPlan();return;}
 $('sum').innerHTML='';$('plog').textContent='';$('progsec').hidden=false;$('ccancel').hidden=false;setBar($('pbar'),0);poll();
};
$('quit').onclick=async()=>{await api('/api/quit',{});document.body.innerHTML='<main><h1>Photo Import has quit. You can close this tab.</h1></main>';};
function poll(){clearInterval(polling);polling=setInterval(tick,600);tick();}
async function tick(){
 const s=await api('/api/status');
 window.__busy=(s.phase=='copying'||s.phase=='scanning');
 if(s.phase=='scanning'){
  $('scansec').hidden=false;$('smsg').textContent=s.cancel_req?'Cancelling…':s.msg;
  setBar($('sbar'),s.scan_pct);$('scancel').disabled=!!s.cancel_req;return;}
 if(s.phase=='idle'){  // scan cancelled: back to the pre-scan state
  clearInterval(polling);$('scansec').hidden=true;$('progsec').hidden=true;$('plansec').hidden=true;
  $('scanmsg').textContent='';$('scan').disabled=false;return;}
 if(s.phase=='ready'||(s.phase=='error'&&!s.files_total)){
  $('scansec').hidden=true;$('scan').disabled=false;
  if(s.phase=='ready'){plan=s.plan;$('scanmsg').innerHTML=esc(s.msg)+s.warnings.map(w=>'<br><span class="warn">'+esc(w)+'</span>').join('');
   $('plansec').hidden=!plan.length;if(plan.length){plan.forEach(g=>g.sel=true);checkDest();}}else{$('scanmsg').innerHTML='<span class="bad">'+esc(s.msg)+'</span>';$('plansec').hidden=true;}
  clearInterval(polling);return;}
 if(s.phase=='cancelled'){
  clearInterval(polling);const n=(s.cancelled||{}).removed||0;
  $('mtxt').textContent='The last copy job was cancelled.'+(n?' The '+n+' file'+(n==1?'':'s')+' copied during it '+(n==1?'was':'were')+' deleted.':'')+' Nothing on the card was changed.';
  $('modal').hidden=false;return;}
 if(s.phase=='copying'||s.phase=='done'||(s.phase=='error'&&s.files_total)){
  $('progsec').hidden=false;const pct=s.total_bytes?Math.min(100,s.done_bytes/s.total_bytes*100):0;setBar($('pbar'),pct/100);
  $('ccancel').hidden=s.phase!='copying';$('ccancel').disabled=!!s.cancel_req;
  $('pmsg').textContent=s.cancel_req?'Cancelling and removing copied files…':s.phase=='copying'?s.msg:s.phase=='done'?'Done.':s.msg;
  $('pcount').textContent=s.files_done+' / '+s.files_total+' files · copy + verify '+pct.toFixed(0)+'%';
  $('plog').textContent=s.log.join('\n');$('plog').scrollTop=1e9;
  if(s.phase=='done'||s.phase=='error'){clearInterval(polling);$('scan').disabled=false;const m=s.summary;
   if(m){let h=m.errors.length?'<span class="bad"><b>'+m.errors.length+' problem(s):</b><br>'+m.errors.map(esc).join('<br>')+'</span><br>':'<span class="ok"><b>✓ All files copied and verified.</b></span><br>';
    h+=m.copied+' copied'+(m.skipped?', '+m.skipped+' already present (skipped)':'')+' · '+fmt(m.bytes)+'<br>Nothing was deleted from the card.';
    if(m.tagged)h+='<br>Keywords, titles &amp; descriptions added to '+m.tagged+' photo'+(m.tagged==1?'':'s')+' (JPEGs embedded; other formats get a .xmp sidecar).';
    (m.notes||[]).forEach(n=>{h+='<br><span class="warn">'+esc(n)+'</span>'});
    if(m.eject)h+='<br>'+esc(m.eject);$('sum').innerHTML=h;}else $('sum').innerHTML='<span class="bad">'+esc(s.msg)+'</span>';}
 }
}
$('scancel').onclick=()=>{$('scancel').disabled=true;$('smsg').textContent='Cancelling…';api('/api/cancel',{what:'scan'});};
$('ccancel').onclick=()=>{$('ccancel').disabled=true;$('pmsg').textContent='Cancelling and removing copied files…';api('/api/cancel',{what:'copy'});};
$('mok').onclick=async()=>{await api('/api/ack',{});$('modal').hidden=true;$('progsec').hidden=true;$('sum').innerHTML='';
 $('plansec').querySelectorAll('input').forEach(i=>i.disabled=false);renderPlan();checkDest();};
window.addEventListener('pagehide',()=>{try{navigator.sendBeacon('/api/bye?t='+encodeURIComponent(T),'')}catch(e){}});
setInterval(()=>api('/api/ping',{}),20000);api('/api/ping',{});
loadState(false);
</script></body></html>"""


def choose_folder(start):
    script = 'POSIX path of (choose folder with prompt "Choose your Photos folder"'
    if start and os.path.isdir(start):
        script += ' default location (POSIX file "%s")' % start.replace('"', '')
    script += ")"
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=600)
        return r.stdout.strip().rstrip("/") if r.returncode == 0 else ""
    except Exception:
        return ""


def photos_guess(drive):
    for n in ("Photos", "photos", "Pictures"):
        p = os.path.join(drive, n)
        if os.path.isdir(p):
            return p
    return drive  # e.g. a portable drive: day folders go straight onto it


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _authorized(self, query_ok=False):
        host = self.headers.get("Host", "")
        if host not in ("127.0.0.1:%d" % PORT[0], "localhost:%d" % PORT[0]):
            return False
        if self.headers.get("X-Token") == TOKEN:
            return True
        if query_ok:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            return q.get("t", [""])[0] == TOKEN
        return False

    def _send(self, obj, code=200, ctype="application/json"):
        body = obj if isinstance(obj, bytes) else json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/":
            if not self._authorized(query_ok=True):
                return self._send(b"Forbidden", 403, "text/plain")
            return self._send(HTML.encode("utf-8"), 200, "text/html; charset=utf-8")
        if not self._authorized():
            return self._send({"error": "forbidden"}, 403)
        LAST_PING[0] = time.time()
        if path == "/api/init":
            cfg = load_json(CFG_FILE, {})
            return self._send({"volumes": list_volumes(), "config": cfg,
                               "root_exists": bool(cfg.get("photos_root")) and os.path.isdir(cfg["photos_root"]),
                               "exiftool": exiftool_cmd() is not None})
        if path == "/api/status":
            with LOCK:
                return self._send(dict(STATE))
        self._send({"error": "not found"}, 404)

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if not self._authorized(query_ok=(path == "/api/bye")):
            return self._send({"error": "forbidden"}, 403)
        if path == "/api/bye":  # browser tab closed/reloaded
            BYE_AT[0] = time.time()
            return self._send({"ok": True})
        LAST_PING[0] = time.time()
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            body = {}
        if path == "/api/ping":
            return self._send({"ok": True})
        if path == "/api/choose_folder":
            return self._send({"path": choose_folder(body.get("start", ""))})
        if path == "/api/cancel":
            what = body.get("what")
            if what == "scan" and STATE["phase"] == "scanning":
                SCAN_CANCEL.set()
                setstate(cancel_req=True)
                for pr in list(SCAN_PROCS):
                    try:
                        pr.kill()
                    except Exception:
                        pass
            elif what == "copy" and STATE["phase"] == "copying":
                COPY_CANCEL.set()
                setstate(cancel_req=True)
            return self._send({"ok": True})
        if path == "/api/ack":
            if STATE["phase"] == "cancelled":
                setstate(phase="ready", msg="Scan complete.", cancelled=None)
            return self._send({"ok": True})
        if path == "/api/check_dest":
            root = os.path.expanduser(body.get("photos_root", "").strip())
            ok = bool(root) and os.path.isdir(root)
            years = {str(y): ok and os.path.isdir(os.path.join(root, str(y)))
                     for y in sorted({g["year"] for g in PLAN["groups"]})}
            return self._send({"root_exists": ok, "years": years})
        if path == "/api/photos_guess":
            return self._send({"path": photos_guess(body.get("drive", ""))})
        if path == "/api/scan":
            src = body.get("source", "")
            if not os.path.isdir(src):
                return self._send({"error": "Source not found"})
            if STATE["phase"] in ("scanning", "copying"):
                return self._send({"error": "Busy"})
            SCAN_CANCEL.clear()
            setstate(phase="scanning", msg="Starting…", cancel_req=False, scan_pct=-1)
            threading.Thread(target=do_scan, args=(src,), daemon=True).start()
            return self._send({"ok": True})
        if path == "/api/copy":
            root = os.path.expanduser(body.get("photos_root", "").strip())
            if STATE["phase"] in ("scanning", "copying"):
                return self._send({"error": "Busy"})
            if not root or not os.path.isabs(root):
                return self._send({"error": "Choose a valid destination folder."})
            src = PLAN.get("source") or ""
            if src and os.path.realpath(root).startswith(os.path.realpath(src) + os.sep):
                return self._send({"error": "Destination can't be on the source card."})
            cfg = load_json(CFG_FILE, {})
            cfg["photos_root"] = root
            cfg["last_source"] = src
            save_json(CFG_FILE, cfg)
            COPY_CANCEL.clear()
            setstate(phase="copying", msg="Starting…", summary=None, cancel_req=False, cancelled=None)
            threading.Thread(target=do_copy, args=(root, body.get("selected", []), bool(body.get("eject")), bool(body.get("rename", True)), body.get("meta") or {}),
                             daemon=True).start()
            return self._send({"ok": True})
        if path == "/api/quit":
            self._send({"ok": True})
            threading.Thread(target=quit_now, daemon=True).start()
            return
        self._send({"error": "not found"}, 404)


def busy():
    return STATE["phase"] in ("scanning", "copying")


def quit_now():
    time.sleep(0.3)
    h = HELPER[0]
    if h is not None and h.poll() is None:
        try:
            h.terminate()
        except Exception:
            pass
    os._exit(0)


def watchdog():
    """Browser mode only: quit a few seconds after the tab is closed (or after 2 idle minutes),
    but never while a scan/copy is running."""
    while True:
        time.sleep(2)
        if MODE[0] != "browser" or busy():
            continue
        now = time.time()
        if BYE_AT[0] and LAST_PING[0] <= BYE_AT[0] and now - BYE_AT[0] > 6:
            os._exit(0)
        if LAST_PING[0] and now - LAST_PING[0] > 120:
            os._exit(0)


SWIFT_SRC = os.path.join(HERE, "PhotoIngestWindow.swift")
ICON = os.path.join(HERE, "AppIcon.icns")


COMPILE_LOCK = threading.Lock()
VISION_SRC = os.path.join(HERE, "PhotoImportVision.swift")


def ensure_swift(src, out_name, what):
    """Compile a small Swift source once (needs Xcode Command Line Tools); None if not possible."""
    with COMPILE_LOCK:
        try:
            if not os.path.isfile(src):
                return None
            out_dir = os.path.join(CFG_DIR, "bin")
            out = os.path.join(out_dir, out_name)
            with open(src, "rb") as f:
                h = hashlib.sha256(f.read()).hexdigest()
            stamp, failed = out + ".stamp", out + ".failed"
            clt = "/Library/Developer/CommandLineTools/usr/include/swift/"
            if os.path.exists(clt + "module.modulemap") and os.path.exists(clt + "bridging.modulemap"):
                h += "|dup-modulemap"
            if os.path.exists(out) and os.path.exists(stamp) and open(stamp).read().strip() == h.split("|")[0]:
                return out
            if os.path.exists(failed) and open(failed).read().strip() == h:
                return None  # already failed for this version; don't retry on every launch
            if subprocess.run(["xcode-select", "-p"], capture_output=True).returncode != 0:
                return None
            os.makedirs(out_dir, exist_ok=True)
            subprocess.run(["osascript", "-e", 'display notification "Setting up %s (first time only, can take up to a minute)…" with title "Photo Import"' % what],
                           capture_output=True)
            r = subprocess.run(["swiftc", "-O", "-o", out + ".new", src], capture_output=True, text=True, timeout=900)
            if r.returncode != 0 or not os.path.exists(out + ".new"):
                print("swiftc failed (%s):\n" % what + (r.stderr or "")[-3000:], flush=True)
                open(failed, "w").write(h)
                return None
            os.replace(out + ".new", out)
            open(stamp, "w").write(h.split("|")[0])
            return out
        except Exception as e:
            print("setup error (%s): %s" % (what, e), flush=True)
            return None


def ensure_native():
    return ensure_swift(SWIFT_SRC, "Photo Import", "the Photo Import window")


def ensure_vision():
    return ensure_swift(VISION_SRC, "photo-import-vision", "image analysis")


def open_browser(url):
    MODE[0] = "browser"
    LAST_PING[0] = time.time()
    webbrowser.open(url)


def run_helper(binary, url):
    t0 = time.time()
    try:
        proc = subprocess.Popen([binary, url, ICON])
    except Exception as e:
        print("couldn't start native window: %s" % e, flush=True)
        return open_browser(url)
    HELPER[0] = proc
    MODE[0] = "native"
    rc = proc.wait()
    if time.time() - t0 < 4 and rc != 0:
        print("native window exited immediately (code %s); using the browser instead" % rc, flush=True)
        HELPER[0] = None
        return open_browser(url)
    while busy():  # window closed mid-copy: let the copy finish
        time.sleep(1)
    os._exit(0)


def open_ui(url):
    if "--browser" in sys.argv:
        return open_browser(url)
    binary = ensure_native()
    threading.Thread(target=ensure_vision, daemon=True).start()  # build the image-analysis helper in the background
    if binary:
        run_helper(binary, url)
    else:
        open_browser(url)


def main():
    os.makedirs(CFG_DIR, exist_ok=True)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    PORT[0] = srv.server_address[1]
    LAST_PING[0] = time.time()
    threading.Thread(target=watchdog, daemon=True).start()
    url = "http://127.0.0.1:%d/?t=%s" % (PORT[0], TOKEN)
    print(url, flush=True)
    if "--no-browser" not in sys.argv:
        threading.Thread(target=open_ui, args=(url,), daemon=True).start()
    srv.serve_forever()


if __name__ == "__main__":
    main()
