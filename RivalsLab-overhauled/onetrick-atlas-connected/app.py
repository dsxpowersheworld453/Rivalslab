from __future__ import annotations
import os, json, time, sqlite3, logging, threading, urllib.request
from contextlib import asynccontextmanager
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Header
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from apscheduler.schedulers.background import BackgroundScheduler
from dotenv import load_dotenv

load_dotenv()
# Keep the package's on-disk cache in a temp dir (free hosts have small/ephemeral disks).
os.environ.setdefault("RIVALS_API_CACHE_DIR", "/tmp/rivals-api-cache")
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("onetrick-atlas")

BASE = Path(__file__).parent
STATIC = BASE / "static"
DB_PATH = Path(os.getenv("ATLAS_DB", str(BASE / "atlas.sqlite3")))
SCAN_LIMIT = max(10, min(int(os.getenv("SCAN_LIMIT", "1000")), 1000))   # leaderboard is top 1000
REFRESH_HOURS = max(1, int(os.getenv("REFRESH_HOURS", "6")))
ADMIN_TOKEN = os.getenv("ATLAS_ADMIN_TOKEN", "")
PLATFORM = int(os.getenv("RIVALS_PLATFORM", "1"))  # 1=PC in the package examples
RETRY_MINUTES = max(1, int(os.getenv("RETRY_MINUTES", "10")))       # retry delay after a failed scan
VISIT_REFRESH_MINUTES = max(5, int(os.getenv("VISIT_REFRESH_MINUTES", "60")))
REQUEST_DELAY = max(0.0, float(os.getenv("REQUEST_DELAY_SECONDS", "0.3")))  # polite pause between players
KEEPALIVE_URL = os.getenv("KEEPALIVE_URL") or os.getenv("RENDER_EXTERNAL_URL", "")
REFRESH_LOCK = threading.Lock()
LAST_ERROR = None
LAST_DIAG = 0.0
MAX_CONSECUTIVE_FAILS = int(os.getenv("MAX_CONSECUTIVE_FAILS", "25"))
SCAN_STATE = {"running": False, "done": 0, "total": 0, "started_at": None}
# Short-lived process cache keeps dashboard reads off SQLite's JSON deserialization hot path.
_PLAYERS_CACHE = {"at": 0.0, "value": None}
_PLAYERS_CACHE_LOCK = threading.Lock()
_STEAM_CACHE = {"at": 0.0, "value": None}
STEAM_APP_ID = int(os.getenv("STEAM_APP_ID", "2767030"))  # Marvel Rivals
STEAM_CACHE_SECONDS = max(30, int(os.getenv("STEAM_CACHE_SECONDS", "90")))

scheduler = BackgroundScheduler(timezone="UTC")

def utcnow():
    return datetime.now(timezone.utc).isoformat()

def db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    return con

def init_db():
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY, value TEXT NOT NULL
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS players (
            uid TEXT PRIMARY KEY, name TEXT, rank TEXT, level INTEGER,
            total_games INTEGER, overall_win REAL, heroes_json TEXT,
            updated_at TEXT
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS hero_catalog (
            hero_id TEXT PRIMARY KEY, name TEXT, role TEXT, raw_json TEXT
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS scan_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT, finished_at TEXT,
            scanned INTEGER, succeeded INTEGER, failed INTEGER, error TEXT
        )""")

def meta_get(key, default=None):
    with db() as con:
        row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    if not row:
        return default
    try: return json.loads(row["value"])
    except Exception: return row["value"]

def meta_set(key, value):
    with db() as con:
        con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                    (key, json.dumps(value, ensure_ascii=False)))

def plain(obj: Any):
    """Convert rivals-api DataModels and nested values into JSON-safe Python data."""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, dict):
        return {str(k): plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [plain(v) for v in obj]
    method = getattr(obj, "to_dict", None)
    if callable(method):
        try: return plain(method())
        except Exception: pass
    method = getattr(obj, "model_dump", None)
    if callable(method):
        try: return plain(method())
        except Exception: pass
    raw = getattr(obj, "raw", None)
    if isinstance(raw, dict):
        return plain(raw)
    try:
        return {str(k): plain(v) for k, v in obj.items()}
    except Exception:
        pass
    if hasattr(obj, "__dict__"):
        return {k: plain(v) for k, v in vars(obj).items() if not k.startswith("_")}
    return str(obj)

def val(obj, *keys, default=None):
    for key in keys:
        if isinstance(obj, dict) and key in obj:
            value = obj[key]
        else:
            value = getattr(obj, key, None)
        if value is not None:
            return value
    return default

def rows_from(obj, keys=()):
    if obj is None: return []
    if isinstance(obj, (list, tuple)): return list(obj)
    for key in keys:
        found = val(obj, key)
        if isinstance(found, (list, tuple)): return list(found)
    data = plain(obj)
    if isinstance(data, list): return data
    if isinstance(data, dict):
        for key in (*keys, "data", "results", "items", "players", "leaderboard"):
            if isinstance(data.get(key), list): return data[key]
    return []

def pct(value):
    try:
        n = float(value)
        return n * 100 if 0 <= n <= 1 else n
    except (TypeError, ValueError):
        return None

def rank_text(player):
    rank = val(player, "rank_game_season", "rank", "rank_info", default="")
    rank = plain(rank)
    if isinstance(rank, dict):
        return str(rank.get("name") or rank.get("rank_name") or rank.get("tier") or rank.get("level") or "")
    return str(rank or "")

def get_client():
    # Prefer the user's supplied RivalsData client. Keep compatibility with the
    # original rivals-api adapter so existing deployments can upgrade gradually.
    try:
        from rivalsdata import RivalsDataClient
        return RivalsDataClient(timeout=15)
    except ImportError:
        pass
    try:
        from rivals_api import RivalsClient
    except ImportError as exc:
        raise RuntimeError(
            "Install the supplied rivalsdata-api package or the legacy rivals-api package."
        ) from exc
    try:
        return RivalsClient(enrich=False)
    except TypeError:
        return RivalsClient()

def flex(fn, *args, **kwargs):
    """Call fn with optional keyword args, dropping them if this package version rejects them."""
    try:
        return fn(*args, **kwargs)
    except TypeError:
        return fn(*args)

def hero_label(h, raw):
    name = val(h, "hero_name", "name", default=val(raw, "hero_name", "name"))
    if name:
        return str(name)
    hid = val(h, "hero_id", "id", default=val(raw, "hero_id", "id"))
    if hid is not None:
        try:
            try:
                from rivalsdata import hero_name
            except ImportError:
                from rivals_api import hero_name
            found = hero_name(int(hid))
            if found:
                return str(found)
        except Exception:
            pass
        return f"Hero {hid}"
    return "Unknown"

def get_hero_rows(player):
    """Competitive hero rows. Tries the light provider-summary calls first."""
    errors = []
    attempts = []
    stats = val(player, "stats")
    if stats is not None:
        attempts.append(("stats.heroes(competitive)", lambda: stats.heroes(mode="competitive")))
        # rivalsdata-api 1.x exposes full competitive + quickplay rows without a mode kwarg.
        attempts.append(("stats.heroes()", lambda: stats.heroes()))
        summary = getattr(stats, "summary_heroes", None)
        if callable(summary):
            attempts.append(("stats.summary_heroes(competitive)", lambda: summary(mode="competitive")))
    heroes_mgr = val(player, "heroes")
    summary2 = getattr(heroes_mgr, "summary", None) if heroes_mgr is not None else None
    if callable(summary2):
        attempts.append(("heroes.summary()", lambda: summary2()))
    fetch_heroes = getattr(heroes_mgr, "fetch", None) if heroes_mgr is not None else None
    if callable(fetch_heroes):
        attempts.append(("heroes.fetch(all seasons)", lambda: fetch_heroes(season="all")))
    for label, fn in attempts:
        try:
            rows = rows_from(fn(), ("heroes", "data"))
            if rows:
                return rows, None
            errors.append(f"{label}: empty")
        except Exception as exc:
            errors.append(f"{label}: {exc}")
    return [], "; ".join(errors) or "no hero-stat method available"

def serialize_player(client, uid, board_row=None):
    """Returns the player dict, or raises RuntimeError if no hero data could be read."""
    key = int(uid) if str(uid).isdigit() else uid
    player = flex(client.get_player, key, enrich=False)
    name = str(val(player, "name", "username", default=val(board_row or {}, "name", "player_name", default=uid)))
    rank = rank_text(player)
    level = val(player, "level", default=None)

    hero_rows, why = get_hero_rows(player)
    parsed = []
    for h in hero_rows:
        raw = plain(h)
        block = raw.get("competitive") if isinstance(raw, dict) and isinstance(raw.get("competitive"), dict) else raw
        games = int(val(block, "games", "matches", default=0) or 0)
        wins = int(val(block, "wins", default=0) or 0)
        losses = int(val(block, "losses", default=max(0, games - wins)) or 0)
        win = pct(val(block, "win_rate_pct", "win_rate"))
        if win is None and games:
            win = wins / games * 100
        if games > 0:
            parsed.append({
                "name": hero_label(h, raw), "games": games, "wins": wins, "losses": losses,
                "win": round(float(win or 0), 2),
                "play_time": val(block, "play_time"),
                "source": "rivals-api competitive hero stats"
            })
    if not parsed:
        raise RuntimeError(f"no competitive hero data ({why or 'rows had 0 games'})")

    total_games = sum(x["games"] for x in parsed)
    total_wins = sum(x["wins"] for x in parsed)
    overall_win = round(total_wins / total_games * 100, 2) if total_games else None
    for h in parsed:
        h["share"] = round(h["games"] / total_games * 100, 2) if total_games else 0.0
    parsed.sort(key=lambda x: (x["share"], x["games"]), reverse=True)
    uid_out = str(val(player, "uid", "player_uid", "id", default=uid))
    return {
        "uid": uid_out, "name": name, "rank": rank, "level": level,
        "total_games": int(total_games or 0), "overall_win": overall_win,
        "heroes": parsed, "updated_at": utcnow(),
        "coverage": "Competitive mode; only hero rows returned by upstream providers are counted. History may be incomplete."
    }

def with_retry(fn, tries=3, base=2.0):
    """Retry a flaky/rate-limited upstream call with exponential backoff (honours Retry-After)."""
    for attempt in range(tries):
        try:
            return fn()
        except Exception as exc:
            if attempt == tries - 1:
                raise
            hint = getattr(exc, "retry_after", None)
            try: wait = min(float(hint), 90.0) if hint else base * (2 ** attempt)
            except (TypeError, ValueError): wait = base * (2 ** attempt)
            time.sleep(wait)

def save_player(p):
    with db() as con:
        con.execute("""INSERT OR REPLACE INTO players
            (uid,name,rank,level,total_games,overall_win,heroes_json,updated_at)
            VALUES(?,?,?,?,?,?,?,?)""",
            (p["uid"], p["name"], p["rank"], p["level"], p["total_games"],
             p["overall_win"], json.dumps(p["heroes"]), p["updated_at"]))
    with _PLAYERS_CACHE_LOCK:
        _PLAYERS_CACHE["at"] = 0.0

def schedule_next(minutes):
    meta_set("next_run", (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat())

def refresh_data():
    """One full scan. Players are saved as they are scanned, so the dashboard fills in live,
    and old data is only pruned after a scan that actually produced results."""
    global LAST_ERROR
    if not REFRESH_LOCK.acquire(blocking=False):
        return {"ok": False, "message": "A refresh is already running."}
    started = utcnow()
    succeeded = failed = 0
    entries = []
    SCAN_STATE.update(running=True, done=0, total=0, started_at=started)
    try:
        log.info("Starting OneTrick Atlas player scan; limit=%s", SCAN_LIMIT)
        with get_client() as client:
            board = with_retry(lambda: client.leaderboards.fetch(limit=SCAN_LIMIT, platform=PLATFORM))
            entries = rows_from(board, ("players", "leaderboard", "data", "results"))
            if not entries:
                raise RuntimeError("The global leaderboard returned no player rows.")
            SCAN_STATE["total"] = len(entries)
            log.info("Leaderboard returned %s rows (asked for %s)", len(entries), SCAN_LIMIT)
            seen_uids = set()
            consecutive = 0
            first_error = None
            for i, entry in enumerate(entries, 1):
                raw = plain(entry)
                uid = val(entry, "uid", "player_uid", "player_id", "id",
                          default=val(raw, "uid", "player_uid", "player_id", "id"))
                if uid is None:
                    failed += 1
                else:
                    seen_uids.add(str(uid))
                    try:
                        save_player(with_retry(lambda: serialize_player(client, str(uid), entry)))
                        succeeded += 1
                        consecutive = 0
                    except Exception as exc:
                        failed += 1
                        consecutive += 1
                        first_error = first_error or str(exc)
                        log.warning("Player scan failed for UID %s: %s", uid, exc)
                        if consecutive >= MAX_CONSECUTIVE_FAILS and succeeded == 0:
                            raise RuntimeError(f"First {consecutive} players all failed. Latest reason: {exc}")
                        if consecutive >= MAX_CONSECUTIVE_FAILS * 2:
                            raise RuntimeError(f"Upstream looks blocked/rate-limited ({consecutive} failures in a row). Latest reason: {exc}")
                SCAN_STATE["done"] = i
                if i % 25 == 0:
                    log.info("Scanned %s/%s leaderboard candidates (%s ok, %s failed)", i, len(entries), succeeded, failed)
                time.sleep(REQUEST_DELAY)
        if succeeded == 0:
            raise RuntimeError("No player on the leaderboard could be scanned (all upstream lookups failed).")
        with db() as con:
            # Drop players that left the cohort, but only after a scan that worked.
            if seen_uids:
                marks = ",".join("?" * len(seen_uids))
                con.execute(f"DELETE FROM players WHERE uid NOT IN ({marks})", tuple(seen_uids))
            con.execute("""INSERT INTO scan_log(started_at,finished_at,scanned,succeeded,failed,error)
                VALUES(?,?,?,?,?,?)""", (started, utcnow(), len(entries), succeeded, failed, None))
        meta_set("last_updated", utcnow())
        meta_set("source", "rivals-api 5.x (RivalsData top-1000 leaderboard)")
        meta_set("scan_limit", SCAN_LIMIT)
        meta_set("season", str(val(board, "season", default="Current competitive season")))
        meta_set("last_scan", {"scanned": len(entries), "succeeded": succeeded, "failed": failed})
        LAST_ERROR = None
        schedule_next(REFRESH_HOURS * 60)
        log.info("Refresh complete: %s succeeded, %s failed", succeeded, failed)
        return {"ok": True, "scanned": len(entries), "succeeded": succeeded, "failed": failed}
    except Exception as exc:
        LAST_ERROR = str(exc)
        log.exception("Refresh failed; retrying in %s minutes", RETRY_MINUTES)
        with db() as con:
            con.execute("""INSERT INTO scan_log(started_at,finished_at,scanned,succeeded,failed,error)
                VALUES(?,?,?,?,?,?)""", (started, utcnow(), len(entries), succeeded, failed, str(exc)))
        schedule_next(RETRY_MINUTES)   # automatic retry, no human needed
        return {"ok": False, "error": str(exc)}
    finally:
        SCAN_STATE["running"] = False
        REFRESH_LOCK.release()

def scheduler_tick():
    """Runs every minute. Starts a scan whenever one is due. The due time is stored in the
    database, so restarts/redeploys neither skip a scan nor re-scan needlessly."""
    due = meta_get("next_run")
    try:
        is_due = due is None or datetime.fromisoformat(due) <= datetime.now(timezone.utc)
    except Exception:
        is_due = True
    if is_due and not SCAN_STATE["running"]:
        refresh_data()

def keepalive():
    """Hosts like Render's free tier sleep after inactivity; pinging ourselves keeps the scheduler alive."""
    try:
        urllib.request.urlopen(KEEPALIVE_URL.rstrip("/") + "/api/health", timeout=20).read()
    except Exception as exc:
        log.debug("Keepalive ping failed: %s", exc)

def get_players():
    """Return a shared short-lived snapshot; avoids repeated full-table JSON parsing."""
    now = time.monotonic()
    with _PLAYERS_CACHE_LOCK:
        if _PLAYERS_CACHE["value"] is not None and now - _PLAYERS_CACHE["at"] < 15:
            return _PLAYERS_CACHE["value"]
        with db() as con:
            result = con.execute(
                "SELECT uid,name,rank,level,total_games,overall_win,heroes_json,updated_at FROM players"
            ).fetchall()
        output = [{
            "uid": row["uid"], "name": row["name"], "rank": row["rank"],
            "level": row["level"], "total_games": row["total_games"],
            "overall_win": row["overall_win"],
            "heroes": json.loads(row["heroes_json"] or "[]"),
            "updated_at": row["updated_at"]
        } for row in result]
        _PLAYERS_CACHE.update(at=now, value=output)
        return output

@asynccontextmanager
async def lifespan(_app):
    init_db()
    scheduler.add_job(scheduler_tick, "interval", minutes=1, id="atlas-tick",
                      replace_existing=True, max_instances=1, coalesce=True,
                      next_run_time=datetime.now(timezone.utc) + timedelta(seconds=3))
    if KEEPALIVE_URL:
        scheduler.add_job(keepalive, "interval", minutes=10, id="atlas-keepalive", replace_existing=True)
    scheduler.start()
    yield
    if scheduler.running:
        scheduler.shutdown(wait=False)

app = FastAPI(title="RivalsLab API", version="1.2.0", lifespan=lifespan)

@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/steam/players")
def steam_players():
    """Steam's official current-player count for Marvel Rivals (Steam-connected players only)."""
    now = time.monotonic()
    cached = _STEAM_CACHE.get("value")
    if cached is not None and now - _STEAM_CACHE["at"] < STEAM_CACHE_SECONDS:
        return {**cached, "cached": True}
    url = f"https://api.steampowered.com/ISteamUserStats/GetNumberOfCurrentPlayers/v1/?appid={STEAM_APP_ID}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "RivalsLab/2.0"})
        with urllib.request.urlopen(req, timeout=5) as response:
            payload = json.loads(response.read().decode("utf-8"))
        count = payload.get("response", {}).get("player_count")
        if count is None:
            raise ValueError("Steam did not return a player_count")
        result = {"available": True, "players": int(count), "appid": STEAM_APP_ID,
                  "source": "Steam Web API", "updated_at": utcnow(),
                  "note": "Steam-connected players only; excludes other platforms."}
        _STEAM_CACHE.update(at=now, value=result)
        return {**result, "cached": False}
    except Exception as exc:
        if cached is not None:
            return {**cached, "cached": True, "stale": True, "warning": str(exc)}
        return {"available": False, "players": None, "appid": STEAM_APP_ID,
                "source": "Steam Web API", "error": str(exc)}


@app.get("/api/dashboard")
def dashboard():
    """One request for the homepage's shared cohort aggregates."""
    players = get_players()
    hero_agg = {}
    specialist_count = 0
    top_specialists = []
    for player_row in players:
        for hero_row in player_row["heroes"]:
            agg = hero_agg.setdefault(hero_row["name"], {
                "name": hero_row["name"], "games": 0, "wins": 0, "players": 0
            })
            games = int(hero_row.get("games") or 0)
            wins = int(hero_row.get("wins") or 0)
            agg["games"] += games
            agg["wins"] += wins
            agg["players"] += 1
            if hero_row.get("share", 0) >= 85 and games >= 20:
                specialist_count += 1
                top_specialists.append({
                    "uid": player_row["uid"], "player": player_row["name"],
                    "rank": player_row["rank"], "hero": hero_row["name"],
                    "games": games, "wins": wins, "win_rate": hero_row.get("win"),
                    "pick_share": hero_row.get("share"), "total_games": player_row["total_games"],
                    "score": round(float(hero_row.get("share") or 0) * (
                        0.65 + 0.35 * min(1.0, games / 100.0)
                    ) * (0.75 + max(0, float(hero_row.get("win") or 0) - 50) / 100), 2),
                    "updated_at": player_row["updated_at"]
                })
    for row in hero_agg.values():
        row["win_rate"] = round(row["wins"] / row["games"] * 100, 2) if row["games"] else None
    heroes_data = sorted(hero_agg.values(), key=lambda x: (x["win_rate"] or 0, x["games"]), reverse=True)
    top_specialists.sort(key=lambda x: (x["score"], x["games"]), reverse=True)
    return {"indexed_players": len(players), "heroes": heroes_data,
            "specialists_total": specialist_count, "specialists": top_specialists[:8],
            "cohort": "Indexed competitive leaderboard cohort; not the full player population."}

@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.post("/api/visit")
def visit():
    """Called by the browser on page load. Wake the data pipeline and refresh if stale."""
    if SCAN_STATE.get("running"):
        return {"ok": True, "started": False, "scanning": True, "reason": "scan already running"}
    last = meta_get("last_updated")
    stale = last is None
    if last:
        try:
            stamp = datetime.fromisoformat(last)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            stale = datetime.now(timezone.utc) - stamp >= timedelta(minutes=VISIT_REFRESH_MINUTES)
        except Exception:
            stale = True
    if stale:
        threading.Thread(target=refresh_data, daemon=True).start()
        return {"ok": True, "started": True, "scanning": True, "reason": "first visit or cached data is stale"}
    return {"ok": True, "started": False, "scanning": False, "reason": "cached data is fresh"}

@app.get("/api/status")
def status():
    with db() as con:
        count = con.execute("SELECT COUNT(*) AS n FROM players").fetchone()["n"]
        last = con.execute("SELECT * FROM scan_log ORDER BY id DESC LIMIT 1").fetchone()
    return {
        "connected": count > 0, "indexed_players": count,
        "last_updated": meta_get("last_updated"), "source": meta_get("source", "rivals-api 5.x"),
        "scan_limit": meta_get("scan_limit", SCAN_LIMIT),
        "refresh_hours": REFRESH_HOURS, "last_scan": meta_get("last_scan"),
        "last_error": LAST_ERROR or (last["error"] if last else None),
        "season": meta_get("season"),
        "scanning": dict(SCAN_STATE), "next_run": meta_get("next_run"),
        "visit_refresh_minutes": VISIT_REFRESH_MINUTES
    }

@app.get("/api/one-tricks")
def one_tricks(hero: str | None = None, threshold: float = 85, min_games: int = 20,
               limit: int = 100, q: str | None = None):
    threshold = max(0, min(100, threshold))
    limit = max(1, min(500, limit))
    found = []
    for p in get_players():
        if q and q.lower() not in p["name"].lower() and q not in p["uid"]:
            continue
        for h in p["heroes"]:
            if hero and hero.lower() not in h["name"].lower():
                continue
            if h["share"] >= threshold and h["games"] >= min_games:
                # Transparent discovery score: specialization × evidence × performance.
                evidence = min(1.0, h["games"] / 100.0)
                score = h["share"] * (0.65 + 0.35 * evidence) * (0.75 + max(0, h["win"]-50) / 100)
                found.append({
                    "uid": p["uid"], "player": p["name"], "rank": p["rank"],
                    "hero": h["name"], "games": h["games"], "wins": h["wins"],
                    "win_rate": h["win"], "pick_share": h["share"],
                    "total_games": p["total_games"], "score": round(score, 2),
                    "updated_at": p["updated_at"]
                })
    found.sort(key=lambda x: (x["score"], x["games"]), reverse=True)
    return {"data": found[:limit], "total": len(found), "threshold": threshold,
            "min_games": min_games, "scope": f"Scanned global leaderboard cohort; top {SCAN_LIMIT} of the competitive leaderboard."}

@app.get("/api/heroes")
def heroes():
    aggregate = {}
    for p in get_players():
        for h in p["heroes"]:
            a = aggregate.setdefault(h["name"], {"name": h["name"], "games": 0, "wins": 0, "players": 0})
            a["games"] += h["games"]; a["wins"] += h["wins"]; a["players"] += 1
    data = []
    for a in aggregate.values():
        a["win_rate"] = round(a["wins"] / a["games"] * 100, 2) if a["games"] else None
        data.append(a)
    data.sort(key=lambda x: (x["win_rate"] or 0, x["games"]), reverse=True)
    return {"data": data, "cohort": "Players scanned from the global leaderboard; not the entire player population."}

@app.get("/api/leaderboards")
def leaderboards(mode: str = "players", limit: int = 100, min_games: int = 20):
    """Leaderboards calculated only from the successfully indexed player cohort."""
    limit = max(1, min(500, limit))
    min_games = max(1, min(10000, min_games))
    players = get_players()
    if mode == "heroes":
        aggregate = {}
        for p in players:
            for h in p["heroes"]:
                a = aggregate.setdefault(h["name"], {"name": h["name"], "games": 0, "wins": 0, "players": 0})
                a["games"] += int(h.get("games") or 0)
                a["wins"] += int(h.get("wins") or 0)
                a["players"] += 1
        data = []
        for a in aggregate.values():
            if a["games"] < min_games:
                continue
            a["win_rate"] = round(a["wins"] / a["games"] * 100, 2) if a["games"] else None
            data.append(a)
        data.sort(key=lambda x: (x["win_rate"] or 0, x["games"]), reverse=True)
        return {"mode": mode, "data": data[:limit], "total": len(data), "scope": "Hero records aggregated from RivalsLab's indexed player cohort."}
    data = []
    for p in players:
        games = int(p.get("total_games") or 0)
        wr = p.get("overall_win")
        if games < min_games or wr is None:
            continue
        data.append({"uid": p["uid"], "name": p["name"], "rank": p["rank"], "games": games,
                     "win_rate": round(float(wr), 2), "heroes": p["heroes"][:3], "updated_at": p["updated_at"]})
    data.sort(key=lambda x: (x["win_rate"], x["games"]), reverse=True)
    return {"mode": "players", "data": data[:limit], "total": len(data), "scope": "Players with a reported competitive win rate, sorted by win rate then match count within the indexed cohort. This is not the official in-game ladder."}

@app.get("/api/tier-list")
def tier_list(min_games: int = 50, role: str = "All"):
    """Descriptive cohort tiers; thresholds are transparent and never presented as official pro rankings."""
    min_games = max(1, min(10000, min_games))
    role_map = {"Vanguard": set(["Hulk", "Doctor Strange", "Captain America", "Groot", "Venom", "Magneto", "Thor", "Peni Parker", "The Thing", "Emma Frost", "Angela", "Devil Dinosaur", "Rogue", "The Hood", "Deadpool"]),
                "Duelist": set(["The Punisher", "Storm", "Human Torch", "Hawkeye", "Hela", "Black Panther", "Magik", "Moon Knight", "Squirrel Girl", "Black Widow", "Iron Man", "Spider-Man", "Scarlet Witch", "Mister Fantastic", "Winter Soldier", "Star-Lord", "Blade", "Namor", "Psylocke", "Wolverine", "Iron Fist", "Phoenix", "Daredevil", "Elsa Bloodstone", "Black Cat", "Cyclops", "Gorr the God Butcher", "Deadpool"]),
                "Strategist": set(["Loki", "Mantis", "Rocket Raccoon", "Cloak & Dagger", "Ultron", "Luna Snow", "Adam Warlock", "Jeff the Land Shark", "Invisible Woman", "Gambit", "White Fox", "Jubilee", "Nightcrawler", "Deadpool"])}
    agg = {}
    for p in get_players():
        for h in p["heroes"]:
            a = agg.setdefault(h["name"], {"name": h["name"], "games": 0, "wins": 0, "players": 0})
            a["games"] += int(h.get("games") or 0); a["wins"] += int(h.get("wins") or 0); a["players"] += 1
    tiers = {"S+": [], "S": [], "A": [], "B": [], "C": [], "D": []}
    for a in agg.values():
        if a["games"] < min_games or (role != "All" and a["name"] not in role_map.get(role, set())):
            continue
        wr = a["wins"] / a["games"] * 100 if a["games"] else 0
        tier = "S+" if wr >= 60 else "S" if wr >= 56 else "A" if wr >= 53 else "B" if wr >= 50 else "C" if wr >= 47 else "D"
        tiers[tier].append({**a, "win_rate": round(wr, 2)})
    for rows in tiers.values(): rows.sort(key=lambda x: (x["win_rate"], x["games"]), reverse=True)
    return {"tiers": tiers, "min_games": min_games, "role": role,
            "method": "Descriptive cohort estimate by indexed competitive win rate: S+ ≥60%, S ≥56%, A ≥53%, B ≥50%, C ≥47%, D <47%. Minimum hero-match sample applies. Not an official or pro-player tier list."}

@app.get("/api/player/{uid}")
def player(uid: str):
    for p in get_players():
        if p["uid"] == uid:
            return p
    # Live fallback lookup, without storing arbitrary profile lookups in the cohort table.
    try:
        with get_client() as client:
            return serialize_player(client, uid)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))

@app.get("/api/search")
def search(q: str):
    if not q.strip():
        raise HTTPException(status_code=400, detail="Search query is required.")
    try:
        with get_client() as client:
            search_method = getattr(client, "search_players", None)
            if callable(search_method):
                results = search_method(q.strip())
            else:
                # The supplied client resolves exact usernames to one result, not a list.
                # Normalize it so the browser can consistently render selectable profiles.
                results = client.resolve_player(q.strip())
            normalized = plain(results)
            if isinstance(normalized, dict):
                normalized = [normalized]
            elif not isinstance(normalized, list):
                normalized = []
            return {"data": normalized}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))

@app.post("/api/refresh")
def refresh(x_atlas_token: str | None = Header(default=None)):
    if ADMIN_TOKEN and x_atlas_token != ADMIN_TOKEN:
        raise HTTPException(status_code=403, detail="Invalid refresh token.")
    if not ADMIN_TOKEN:
        raise HTTPException(status_code=403, detail="Set ATLAS_ADMIN_TOKEN on the server to enable manual refresh.")
    threading.Thread(target=refresh_data, daemon=True).start()
    return {"ok": True, "message": "Refresh started."}

@app.get("/api/diagnose")
def diagnose():
    """One-click health check of the upstream data source (rate limited to once a minute)."""
    global LAST_DIAG
    if time.time() - LAST_DIAG < 60:
        raise HTTPException(status_code=429, detail="Try again in a minute.")
    LAST_DIAG = time.time()
    out = {"leaderboard": None, "sample_row_keys": None, "player": None, "hero_rows": None, "errors": []}
    try:
        with get_client() as client:
            board = client.leaderboards.fetch(limit=5, platform=PLATFORM)
            rows = rows_from(board, ("players", "leaderboard", "data", "results"))
            out["leaderboard"] = len(rows)
            if rows:
                out["sample_row_keys"] = sorted(plain(rows[0]).keys()) if isinstance(plain(rows[0]), dict) else None
                uid = val(rows[0], "uid", "player_uid", "player_id", "id")
                try:
                    p = serialize_player(client, str(uid), rows[0])
                    out["player"] = p["name"]; out["hero_rows"] = len(p["heroes"])
                except Exception as exc:
                    out["errors"].append(f"player {uid}: {exc}")
    except Exception as exc:
        out["errors"].append(str(exc))
    out["ok"] = not out["errors"]
    return out

@app.get("/api/scan-history")
def scan_history():
    with db() as con:
        rows = con.execute("SELECT * FROM scan_log ORDER BY id DESC LIMIT 20").fetchall()
    return {"data": [dict(r) for r in rows]}

app.mount("/static", StaticFiles(directory=STATIC), name="static")
