# OneTrick Atlas — connected backend

This project turns the uploaded OneTrick Atlas page into a hosted app with a real scheduled data pipeline.

## Data source

The primary statistics engine is the exact PyPI package you linked: `rivals-api==4.0.0`.
It is an unofficial, multi-source Python tracker that combines public RivalsData, RivalsTracker,
and Tracker.gg information. The package documentation describes player profiles, competitive
hero win rates, match history, global leaderboards, hero tier lists, and source coverage metadata.

The uploaded `MarvelRivalsAPI-Wrapper-main.zip` is a separate official Node.js wrapper for
MarvelRivalsAPI.com. It requires a MarvelRivalsAPI key. It is not the same library as `rivals-api`.
This implementation uses the Python package for player discovery because it exposes global
leaderboards and player hero stats needed for a one-trick index. The Node wrapper is retained as
an optional separate integration, not required to run this app.

## What happens automatically (no manual steps)

- **Scans on its own.** A scheduler checks every minute whether a scan is due. The due time is stored in the
  database, so restarts and redeploys never skip a scan, and never re-scan data that is still fresh.
- **Fills in live.** Each player is saved the moment it is scanned; the dashboard shows progress
  ("scanning 40/75") and the tables populate during the scan.
- **Survives upstream problems.** Every API call retries with backoff. If a whole scan fails, the previous
  data stays on screen and a new scan is retried automatically after `RETRY_MINUTES`.
- **Prunes safely.** Players who left the leaderboard are removed only after a scan that actually succeeded.
- **Stays awake on free hosts.** When `RENDER_EXTERNAL_URL` / `KEEPALIVE_URL` is present, the app pings its own
  `/api/health` every 10 minutes.
- **Browser updates itself.** The page polls every 10 s while a scan runs and every 60 s otherwise. There is no
  refresh button or token prompt.
- No synthetic data is ever generated.

## Important limits

A public leaderboard is not a census of every Marvel Rivals player. The one-trick finder discovers
specialists among the accounts scanned from that leaderboard. The default scan is 75 players;
increase it cautiously after checking provider rate limits and source availability.

The package documentation explicitly says match-history coverage can be incomplete. The site
therefore labels the cohort and reports that the hero-share calculation is based on the competitive
hero records returned by the upstream providers. A player missing from the indexed leaderboard
cohort can still be looked up by UID through `/api/player/{uid}`.

This app cannot be deployed into your hosting account from this chat. Deploy it once to a Python host
(Render: New > Blueprint > pick the repo, `render.yaml` does the rest). After that it runs by itself.
On hosts with an ephemeral disk (Render free), a restart resets the local database, but the app simply rescans by itself on boot. A persistent disk (`ATLAS_DB=/data/atlas.sqlite3`) only avoids that short warm-up.

## Run locally (Windows)

1. Install Python 3.10 or newer.
2. Extract this project.
3. Open a terminal in the extracted folder.
4. Create a virtual environment and install dependencies:

   ```powershell
   py -3.11 -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   ```

5. Copy `.env.example` to `.env` and set `ATLAS_ADMIN_TOKEN` to a long random value.
6. Start the app:

   ```powershell
   uvicorn app:app --host 127.0.0.1 --port 8000
   ```

7. Open http://127.0.0.1:8000

No MarvelRivalsAPI key is required for the Python package's public multi-source flow. The first scan
runs in the background on startup and may take time depending on provider response speed and rate limits.

## Deployment

- Build command: `pip install -r requirements.txt`
- Start command: `uvicorn app:app --host 0.0.0.0 --port $PORT`
- Set environment variables from `.env.example`.
- Attach a persistent disk and set `ATLAS_DB` to a path on that disk.
- Keep one worker/replica for the built-in APScheduler. Multiple replicas would each run their own scan.
- `POST /api/refresh` is optional and token-protected; nothing in the app depends on it.
- Monitor logs and adjust `SCAN_LIMIT` / `REFRESH_HOURS` to respect provider limits.

## API routes

- `GET /api/status`
- `GET /api/one-tricks?hero=Magik&threshold=85&min_games=20`
- `GET /api/heroes`
- `GET /api/player/{uid}`
- `GET /api/search?q=playername`
- `GET /api/scan-history`
- `POST /api/refresh` with `X-Atlas-Token: <ATLAS_ADMIN_TOKEN>`

## Scoring

Candidates must meet the selected hero-share threshold and minimum match count.
The Atlas score is intentionally transparent and rewards specialization, a meaningful match sample,
and performance above a 50% win rate. It is a discovery score, not an official game ranking.


## RivalsLab-style site + browser visit refresh

The refreshed frontend is served at `/` by the FastAPI backend. Deploy the whole project as one
web service; do not open `static/index.html` as a local file if you expect live stats.

When a visitor opens the site, the browser calls `POST /api/visit`. The backend checks whether
the cached dataset is older than `VISIT_REFRESH_MINUTES` (default 60 minutes). If it is stale or
missing, it starts a background scan. While the page remains open, the browser polls status and
data every 60 seconds so scan progress and newly indexed records appear automatically.

The Python `rivals-api` package runs on the backend, not inside browser JavaScript. This is
intentional: the browser cannot safely run a Python package and API credentials must not be
exposed to every visitor. The browser initiates/observes the refresh; the hosted backend makes
the upstream requests. The scheduled server-side refresh continues even if no one is visiting,
provided the host keeps the service process running.

### Deploy as a website

1. Push the extracted `onetrick-atlas-connected` folder to a private or public GitHub repository.
2. Create a new Web Service on Render (or equivalent Python host) and connect the repository.
3. Build command: `pip install -r requirements.txt`
4. Start command: `uvicorn app:app --host 0.0.0.0 --port $PORT`
5. Set `SCAN_LIMIT`, `REFRESH_HOURS`, `VISIT_REFRESH_MINUTES`, and `REQUEST_DELAY_SECONDS`.
6. Set `ATLAS_DB` to a persistent disk path if the host supports persistent storage.
7. Open the generated HTTPS URL. That is the permanent website address.

Keep a single running service instance when using the built-in APScheduler. If the host sleeps or
restarts the service, the next visit wakes it and the `/api/visit` route triggers a scan when data
is stale. For uninterrupted scheduled refreshes, use an always-on service/worker and persistent
storage.

The current hero roster and learning notes are an editorial starter library based on the supplied
reference roster. Hero performance and player specialists come from the backend's live indexed
data; hero coaching notes are not fetched from the stats API.

## RivalsLab visual overhaul (December 2026)

The frontend has been redesigned around a darker competitive analytics dashboard:

- Refined navigation, branding, responsive spacing, and typography.
- New high-contrast landing banner and metric cards.
- Reworked roster cards, tables, filters, player rows, and hero profile panels.
- Updated page naming and copy to position the product as a Marvel Rivals competitive intelligence hub.
- Existing API routes, scan scheduler, filters, profile lookup, and polling behavior are retained.

### Hero portrait asset note

The supplied `marvel_rivals_avatars_through_nightcrawler.zip` contains a 55-hero manifest and a downloader script, not the actual portrait image files. The downloader is included under `assets/hero-avatars/`. Run it in an environment with internet access and the `requests` and `beautifulsoup4` packages installed to fetch the source catalog's default portraits. The current UI intentionally keeps a styled initials fallback until actual image binaries are available.


## RivalsLab expanded analytics pages

The current frontend includes dedicated pages for: overview, hero roster and hero profiles, specialist discovery, player and hero leaderboards, a sample-qualified hero tier estimate, a searchable game-terms library, Season 11 balance changes transcribed from the supplied reference screenshots, and a competitive-data reference guide.

### New data endpoints

- `GET /api/leaderboards?mode=players&min_games=20&limit=100` — players with a reported competitive win rate, ordered by win rate and match sample within the indexed cohort. This is not the official in-game ladder.
- `GET /api/leaderboards?mode=heroes&min_games=20&limit=100` — aggregate hero performance in the indexed cohort.
- `GET /api/tier-list?min_games=50&role=All` — descriptive tiers derived from indexed hero win rates. Thresholds: S+ ≥60%, S ≥56%, A ≥53%, B ≥50%, C ≥47%, D <47%. A minimum match sample is required. These are cohort estimates, not official or pro-player rankings.

All ranking pages state their cohort scope. Missing data is not treated as zero, and no synthetic records are generated. Player ordering is not represented as the official ranked ladder because the available stored fields do not provide a complete official leaderboard snapshot.

### Hero portraits

The avatar ZIP supplied for this project contains a roster manifest and downloader script, not image binaries. Run `python assets/hero-avatars/download_avatars.py` after installing `requests` and `beautifulsoup4` in an internet-connected environment. The script saves discovered image files into `static/hero-avatars/`; the UI falls back to initials when a portrait is not available. Review the source catalog's terms before redistributing artwork.

### Known data limitations

The current Python data pipeline stores competitive aggregate player and hero records, not a complete per-match history feed. The site therefore does not invent match-by-match timelines, rank movement, season history, or official pro tiers. The supplied Season 11 patch reference includes only the visible changes transcribed from the uploaded screenshots; it is not presented as a complete patch-note archive.


## RivalsLab overhaul — live Steam, season archive, and faster dashboard reads

This revision adds the following:

- **Steam live-player endpoint:** `GET /api/steam/players` calls Steam's `ISteamUserStats/GetNumberOfCurrentPlayers` endpoint for app ID `2767030` (Marvel Rivals), caches the result for 90 seconds by default, and returns a stale cached value if Steam temporarily fails. This count is Steam-connected players only; it is not the total across all platforms.
- **Faster dashboard:** `GET /api/dashboard` returns the hero aggregates and top specialist rows together. The backend keeps a 15-second in-process player snapshot to avoid repeatedly reading and JSON-decoding the entire SQLite cohort for every page request. Writes invalidate that snapshot.
- **RivalsData API integration:** the supplied `rivalsdata_api-1.1.1` source is vendored under `vendor/rivalsdata_api` and installed by `requirements.txt`. The backend prefers `RivalsDataClient` and retains the original `rivals-api` adapter as a compatibility fallback. Competitive hero rows are read through the new package's `player.stats.heroes()` response.
- **Season archive:** a new Lore & Seasons page includes season 0–11 gallery covers and direct links to each season's story gallery on rivals.gs. The covers are loaded from the source site's CDN, not redistributed in this repository.
- **Hero reference links:** hero profiles now link to the hero data sheets for current ability names, descriptions, cooldowns, and icons, plus the hero portrait and character-story catalogs. The supplied archives did not contain the actual ability icon image files, so the site links to the live game-data pages rather than fabricating or substituting icons.

### New settings

- `STEAM_APP_ID=2767030` — Marvel Rivals Steam app ID.
- `STEAM_CACHE_SECONDS=90` — minimum Steam count cache lifetime.

### New API routes

- `GET /api/steam/players`
- `GET /api/dashboard`

The Steam player count is sourced from Steam's official Web API. Rivals.gs and Rivals Compendium are independent fan-maintained game-data/story indexes; they are not official Marvel or NetEase properties. Review their terms and attribution requirements before using their artwork or data commercially.


## Player self-lookup

The navigation now includes a dedicated **Player lookup** page, separate from the Specialist Finder.
Players can search their own public profile by in-game username or numeric UID without signing in.
Username searches are normalized to a selectable result list, and selecting a result opens the full
profile through the existing live `/api/player/{uid}` route. Search/profile availability depends on
the upstream provider's public data and name-resolution behavior.

## Hero encyclopedia profiles

Hero detail pages now include dedicated **Abilities & Team-Ups**, **Lore & Stories**, and **Matchups** sections alongside overview, indexed competitive stats, specialists, and coaching guidance. Ability sheets link to the matching Rivals.GS hero record for current ability names, icons, descriptions, cooldowns, and mechanics. Team-Up details link to the official Marvel Rivals Team-Up directory. Story discovery links to the Rivals Compendium hero-lore archive and Rivals.GS lore index.

Matchup content is deliberately framed as role-based tactical guidance rather than a fabricated hard-counter chart. Competitive statistics remain based on RivalsLab's scanned player cohort. Hero portrait files are not bundled in this archive; run `assets/hero-avatars/download_avatars.py` with `requests` and `beautifulsoup4` installed to populate `static/hero-avatars/`, subject to the source site's availability and image terms.
