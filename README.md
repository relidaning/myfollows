# myfollows

A self-hosted follow-feed browser for Douyin **and YouTube subscriptions**.
Logs into your accounts via Playwright, syncs recent videos into a local
SQLite database, and serves a web UI to browse thumbnails, watch videos
inline, and track watched/unwatched state — all without needing Claude or
any other LLM at runtime.

## Overview

- **web** serves the browser UI and REST API using Starlette and Uvicorn
  (`src/web/server.py`). It listens on `0.0.0.0:8082` and owns scheduled sync.
- **media-mcp** serves MCP on `127.0.0.1:8085/mcp`
  (`src/media-mcp/mcp_server.py`). The web service calls its tools for Douyin
  and YouTube browser operations. The MCP process owns both browser sessions.
- **The web UI at `http://localhost:8082/` is the whole app.** It shows a
  thumbnail grid of videos from both platforms (filterable by platform or
  creator), lets you mark videos watched/unwatched, play videos inline, and
  trigger a sync — entirely self-service from your browser.
- Videos and creators from both platforms live in one local SQLite DB
  (`data/videos.db`), distinguished by a `platform` column.
- **Douyin login** is fully headless and self-service — the UI shows a QR
  code to scan with your phone.
- **YouTube login is different**: Google blocks automated credential entry,
  so there's no QR flow. Instead the UI's "Login to YouTube" button opens a
  real, interactive Chromium window directly on your desktop (the container
  passes through your host's own X display) that you drive yourself — see
  "YouTube login" below. Only works because the container runs on the same
  machine as the desktop it pops up on.
- The server also exposes `@mcp.tool()` functions and an `/mcp` endpoint
  (FastMCP's built-in MCP protocol support) purely as an optional
  convenience — a Claude Code session *can* trigger login/sync from chat if
  ever wanted, but nothing in normal operation needs it. See "MCP tools"
  below if you want to wire it into a Claude Code project's `.mcp.json`.

## Interface

MyFollows uses an icon and compact wordmark. Settings opens a full page with
Feed preferences, Channels & creators, and Accounts & maintenance sections;
Back to feed, Escape and browser navigation return to browsing. Creator search
filters the full creator list independently of feed search. Settings shows
20 creators per page with Previous and Next controls. Choose a creator
to return to their videos, or use Unlist/Relist to manage feed visibility.
Unwatched, starred, watch-later, platform and AI tag filters live in Settings.
Search is in the feed header and Sync is in Settings.

Phones use larger touch targets, safe-area spacing and a single-column settings
layout with ordinary page scrolling. Playback adapts to portrait and landscape;
laptops/desktops use the available browser window without entering browser
fullscreen. The expand button or F hides/restores the description to give the
video more space while retaining access to native playback and rating controls. Landscape YouTube videos
fit the available viewport without the former 960px cap.

The player uses plain caption text aligned with the video's left edge and
places app controls above the YouTube embed and beside Douyin videos. Progress and seeking use the native
YouTube or browser video controls. You can use the full YouTube embed,
including its timeline, buttons, and menus. Swipe or scroll outside the embed
to navigate the feed.

UI markup lives in `src/web/ui.html`. The styles and browser scripts live in
`src/web/assets/`. The server assembles them in the order defined by
`src/web/ui.py` and caches the compressed page. Rebuild the image to serve
changes. Feed queries and pagination live in `src/web/feed.py`.

The homepage fetches 50 videos initially and appends the next 50 near the
bottom. A Load more/Retry button also supports keyboard use and failed requests.
Search runs over the full filtered library before pagination, including Unicode
creator names. Changing search or filters resets the cursor; stale requests are
aborted and ignored. Player
navigation fetches the next batch at the boundary and keeps its own queue when
watched videos leave the grid. Thumbnails remain browser-lazy-loaded.

The list API accepts optional `limit` (1–200), opaque `cursor` from the previous
response, and literal `q` search. Paginated responses include `has_more` and
`next_cursor`. Ordering uses published date then video ID so equal timestamps
and watched removals do not shift later pages. Requests without `limit` retain
the legacy full-list contract. New sync arrivals appear on refresh. The UI batch
size is the product constant `FEED_BATCH_SIZE` in `assets/feed.js`.

The creator name beneath playback links to the original video; there is no
separate “Open on…” row. Star, watch-later and rating controls use consistent inline
SVG icons, accessible labels and visible pressed states with touch-sized targets.

## Sync and playback reliability

The Sync button in Settings calls `POST /api/sync/start`, which returns HTTP 202
immediately and runs Douyin then YouTube in one server-owned daemon thread.
Closing/reloading the browser does not cancel it. Repeated starts return the
existing job; startup and scheduled syncs share the coordinator and skip overlap.
No job queue or new service is introduced. A server restart interrupts active work
and resets its process-local status; retrying upserts safely into the existing
SQLite database. Existing blocking platform APIs/MCP tools retain their contracts
and remain outside this combined-job deduplication.

Detailed status lives in Settings → Sync. “New videos added” counts new database
rows from that platform, “videos fetched” includes existing rows, and “Library”
is the shared total across both platforms at the last update. Failed operations
without a result show unavailable counts, not zero. Manual and scheduled jobs use
`SYNC_LIMIT` from `config.toml` (environment overrides apply); the optional start
endpoint `limit` parameter accepts 1–500. This change removes UI blocking, not
the external platforms’ scraping latency.


Automatic sync runs at startup, every 60 minutes after a run finishes, and at
06:00 in the container timezone. Each platform fails independently; failed or
partial runs remain visible through `GET /api/sync/status` and the UI polls
that endpoint every 2.5 seconds while a sync is active and every 15 seconds
while idle, pausing while hidden. Cached videos remain usable
without waiting for login or sync. Status is process-local and resets on restart;
manual and scheduled runs share the same background coordinator and status endpoint.

The YouTube sync reads `/feed/channels` separately from recent uploads, so
quiet subscribed channels can enter the sidebar. Collection is bounded by the
existing scroll limits and is additive: incomplete pages never delete creators.
A channel-list failure saves collected videos and reports an incomplete sync.
Douyin also saves scraped creators when its video feed is empty. Neither
platform guarantees an exhaustive inventory; selectors and page behavior still
need validation against a live account.

Douyin playback automatically refreshes its link once on a media error; a
second failure offers manual retry and the source link. Switching or closing
videos invalidates pending refresh results. Videos become watched only when
playback starts (Douyin `playing`, YouTube player-state messages), rather than
when opening a card. The default **Unwatched or unrated** feed keeps played
videos visible until a rating is saved. Playback starts at 1× speed.
YouTube timeouts show only a small source-link hint and never hide or reload
the iframe: missing cross-origin messages cannot establish a playback failure.
Only explicit player errors show a fallback. Embedded playback can still be
restricted by YouTube. Event meanings follow the
[YouTube IFrame API reference](https://developers.google.com/youtube/iframe_api_reference).

Edit the root `config.toml` for runtime settings, including the database
directory and filename:

```toml
db_dir = '/mnt/storage/myfollows'
db_filename = 'library.sqlite3'
```

Relative directories resolve from the project root. Keep the file flat and
use single quotes for database paths. Compose reads `db_dir` through its
`include` directive and mounts the directory at `/var/lib/myfollows` in both
containers so SQLite can keep its journal beside the database. The two Python
processes read `db_filename` directly from `config.toml`.

To relocate an existing database, stop both services, move the database to
the new path, and update `config.toml` before starting again. Choose a directory
outside the checkout or inside its ignored `data/` directory.

Matching uppercase environment variables can override the other app settings.
For the Compose listener ports, set `WEB_PORT` and `MCP_PORT` to update the
health checks along with the services. The web service uses loopback for its
MCP connection and supports `MCP_URL` for an explicit endpoint. Both containers
use host networking for the local MCP connection, desktop display, and YouTube
proxy.

Operational logs append to `logs/YYYY-MM-DD.log` in UTC, with 14-day retention.
Compose persists `/app/logs` to `./logs` at the repository root. Only payload-free
startup and background sync operation events are written there; browser/library
diagnostics still go to the console. Generate a local seven-day report with:

```bash
python3 scripts/sync_report.py --days 7 --output /tmp/myfollows-sync-report.html
```

Open the generated HTML locally. It shows daily per-platform run counts,
failure rate, mean duration and fetched-item counts, plus missing/malformed log
coverage. Partial results count as failures. Background manual, startup and
scheduled runs are included; legacy blocking API calls and retries are excluded.
Reads are limited to 31 days and 8 MiB per day. The report contains aggregate
metrics and never includes raw log lines.

The UI, REST API, and scheduler live in `src/web/`. The MCP server and browser
adapters live in `src/media-mcp/`. Both services use the SQLite store
(`common.py`), configuration and logging (`runtime.py`), and base dependencies
(`requirements-base.txt`) from `src/web/`. The web scheduler owns its
process-local state in `src/web/sync_state.py`.
Maintenance commands live in `scripts/`, checks in `tests/`, and mutable
data in the ignored `data/` and `logs/` directories.
Both containers use the same SQLite database. The MCP service writes
platform data and owns the saved sessions, while the web service manages
viewer state. Only the web process runs the scheduler.

| Role | Implementation / source of truth | Replacement boundary |
| --- | --- | --- |
| HTTP and MCP | Starlette/Uvicorn in `src/web/server.py`, FastMCP in `src/media-mcp/mcp_server.py` | Preserve the REST and MCP contracts when replacing either server. |
| Platform collection | Playwright, `douyin.py` / `youtube.py` | Selector/API changes require adapter code and live verification; session formats are browser-specific. |
| Storage | SQLite, `src/web/common.py`, database settings in `config.toml` | A database engine change needs SQL/schema adaptation and explicit data migration. |
| Playback/UI | Native video, YouTube iframe, `ui.html` | A provider change needs player/event integration; changing a URL alone is insufficient. |
| Scheduling/operations | Standard library, `src/web/sync_state.py`, `config.toml` | Timing settings are value changes; external scheduling must disable/replace the internal loop to avoid duplicates. |

Offline validation (no saved sessions or production database required):

```bash
python3 -m unittest discover -s tests -v
node tests/playback.test.cjs
```

## Install MyFollows as an app

Open MyFollows in Chrome or Edge and use the browser's **Install** action.
On iPhone or iPad, open the site in Safari and choose **Share → Add to Home Screen**.
Use `http://localhost:8082/` on the server itself. On another device, serve
MyFollows through a reverse proxy with a certificate trusted by that device
and open the proxy's HTTPS address. A plain HTTP WireGuard IP can serve the
website but cannot activate the service worker.

With the service worker installed, launching while disconnected shows a
reconnect screen. Feed data, account actions, and playback require access
to the server.

## Comments and replies

Comments load in the background when you open a video. Tap the speech bubble
at the bottom right, opposite **AI info**, to read them while the video keeps
playing. The spinner means loading, the number counts loaded comments
(including zero), and **!** means the request failed. Tap to retry.
The media service reads the original
YouTube or Douyin page using its existing browser session. It shows the
first visible batch. Use the video title to open the original if the
platform requires login, verification or additional scrolling.

On the server itself, use `http://localhost:8082/` or `http://127.0.0.1:8082/`.
The server supplies the posting key internally for direct same-origin requests.
The key stays out of the page. This trusts users and processes on the host.

Other devices and reverse proxies still require the private posting key.
On the Compose host, retrieve it with `docker compose exec web cat /var/lib/myfollows/comment-key`.
Keep it private and use HTTPS for remote access. The page remembers a
manually entered key in memory after successful use until reloaded.

Check which account is signed in. Write up to 500 characters
and select **Post publicly**. Confirm the destination and text before posting.
This creates a top-level comment on the original video. If confirmation
fails, check the original before trying again to avoid duplicates.

**Replies** shows responses to confirmed comments posted through MyFollows.
If prompted, enter the key and choose **Check replies**.
The server checks one due thread per minute, revisiting each at most once
every 15 minutes. The open page refreshes its unread badge every minute
after unlock. The check button reads the saved inbox. No email or push
notifications are sent. The database retains confirmed comment text and
detected responses. The inbox displays up to 100 rows with unread items first.

Detection depends on the currently signed-in account and the platform's
visible comments. Moderated or deleted posts, older replies, changes to
page controls and threads outside Douyin's first page can cause gaps.
Background checks open the video page and may affect watch history.

## Local video summaries

In **Settings → AI summaries**, check what the worker is doing, the current
video and attempt, and counts for YouTube and Douyin. The page refreshes
every five seconds while visible. Select **Idle only** to see historical
processing and automatic retries. Select an hour to inspect its counts.
The timeline covers the current partial hour and 23 previous hours, using
UTC log buckets displayed in local time. Each finished attempt counts once.
The all-attempt metrics include new videos even when filtering the chart.
Missing log files or malformed entries can leave gaps.

One worker processes new and individually requested videos first. Idle means
no feed sync is running and the configured delay (30 seconds by default)
has elapsed since the last sync. Using the app does not prevent idle work.
The worker finishes its current item if a sync starts. Idle work prioritizes
rated YouTube videos, then unwatched videos, then the remaining library,
newest first within each group. Fetching YouTube evidence uses the signed-in
browser and can affect watch history.

Queued includes the current job. Waiting counts delayed retries. Unavailable
or failed items retry after 5 minutes and then 30 minutes, up to three
attempts per cycle. Previous attempts count. Older failures with no retry
timestamp are eligible immediately. Stopped means all attempts were used
without obtaining a summary or tags. The one-pass estimate multiplies the
remaining jobs by average recorded duration plus the worker's one-second
gap. It excludes sync pauses, waiting periods and future extra attempts.

**Backfill summaries** starts another cycle for stopped and title-only jobs.
**AI info → Retry AI summary** prioritizes a single failed, unavailable or
title-only video. Both preserve existing full summaries.

The worker samples up to four frames under five minutes, six under fifteen
minutes, and eight for longer videos. The local Ollama model uses those
frames first. When frames are missing on YouTube, the worker tries captions
and then the description. On a final attempt without usable evidence it can
classify the title. Title-only tags are searchable and appear separately
from summaries. They do not pass the summary-only feed filter. For You
weights tag matches from captions at 90%, descriptions at 60% and titles
at 25% of the frame-based weight, on both the rated and candidate sides.

Tap **AI info** in the bottom-left corner of the video to see the summary,
its source, and any AI tags. Choose a tag to filter the feed. Feed search also
includes AI labels. In **Rate video**, enter comma-separated keywords in **My tags**
and choose **Save & next**. Clear the field and save to remove your tags.
Use **All tags** to filter by a personal tag. AI tags stay separate.

Tap an AI tag in **Rate video** to disable it for that video. A line through
the tag means it is excluded from AI tag filters, search by tag, and For You
recommendations. Tap again to restore it. Both changes save immediately,
even without a score. The original summary and title remain unchanged.
The SQLite queue survives restarts.

Configure `SUMMARY_ENABLED`, `SUMMARY_IDLE_SECONDS`, `SUMMARY_MODEL`,
`SUMMARY_TIMEOUT_SECONDS`, and `OLLAMA_URL` through `config.toml`
or environment overrides. Generate
an attempt and latency report from the daily UTC logs:

```bash
python3 scripts/sync_report.py --mode summary --output /tmp/myfollows-summaries.html
```

## Running it

```bash
docker compose up -d --build --wait
```

The first run builds both images. The MCP image supplies Playwright and
Chromium. Both services share the SQLite database configured in `config.toml`.
It holds synced videos, viewer state, and Playwright login snapshots for
Douyin and YouTube. The Douyin login QR lives in memory for the active login
attempt. Treat database copies and backups as sensitive because they contain
session cookies.

If upgrading from standalone session files, run the migration with both
services stopped. It verifies the two snapshots in SQLite before removing
the old files. A differing existing database session or an invalid snapshot
leaves the files in place.

```bash
docker compose stop
docker compose build media-mcp
docker compose run --rm --no-deps media-mcp python -c 'from common import migrate_browser_sessions; print(migrate_browser_sessions())'
docker compose up -d --build --wait
```

Then open `http://localhost:8082/` — the page handles Douyin login (shows
the QR, polls for scan completion) and syncing itself. Use the "Login to
YouTube" button for the YouTube session (see below); both are optional
independently of each other.

Network access to douyin.com/youtube.com from this host is required, and
Douyin runs anti-bot risk-control that can outright block a session — see
the CAPTCHA note below.

### Login troubleshooting

If Douyin login returns `{"status": "error", "reason": "captcha_wall"}`:
Douyin served a `验证码中间页` CAPTCHA interstitial before any page JS ran —
server-side IP/fingerprint risk-control, not a bug, and no retry-immediately
or client-side flag fixes it. Confirmed 2026-07-28 on a flagged sandbox
network; resolved by running the container from a normal residential/office
network. A `reason: stale_selector` error instead means Douyin's login DOM
changed — fix `QR_SELECTOR`/`LOGGED_IN_SELECTOR` in `douyin.py`.

## YouTube login

Google actively blocks automated sign-in (the classic "This browser or app
may not be secure" wall), and there's no public QR-based login like
Douyin's — so this can't be a fully headless, self-service flow the way
Douyin's is. Both login options save the browser session in SQLite.

### Option A: interactive login via a real desktop window

1. Click **"Login to YouTube"** in the UI. This launches a real, headed
   Chromium **directly on your own desktop** — the container passes
   through your host's X display (`/tmp/.X11-unix` mount + `DISPLAY=:0` in
   `docker-compose.yml`) instead of running a virtual display, so what
   appears is an ordinary Chromium window on your taskbar, pointed at
   Google's sign-in page. This only works because the container runs on
   the same machine as the desktop it pops up on — a headless remote host
   would need a different approach (real OAuth, most likely).
2. In that window, sign in normally — email, password, 2FA/passkey,
   whatever your account requires. This is a real interaction with
   Google's actual login UI, not automation, so it isn't treated as bot
   activity.
3. Once `youtube.py` detects the logged-in avatar button, it saves the
   session in `data/videos.db` and closes the window.
   From then on, syncs reuse that saved session headlessly — no window
   needed again unless the session expires.

If the window doesn't appear: confirm `xhost` on the host allows local
root connections (`xhost` should list `SI:localuser:root`, the default on
most desktop distros) and that `/tmp/.X11-unix` is actually mounted into
the container (`docker-compose.yml`). If a login window is left open from
a previous attempt, clicking "Login to YouTube" again closes it and opens
a fresh one (`youtube.py`'s `_get_headed_context`).

### Option B: import your local Chrome's session

If you're already logged into YouTube in your own Chrome on this machine,
`scripts/import_youtube_cookies.py` skips the interactive step entirely:
it reads `.youtube.com`/`.google.com` cookies straight out of Chrome's local
cookie DB (decrypting them via the OS keyring — Secret Service D-Bus API),
saves the YouTube browser session in `data/videos.db`,
and pings the running container so it picks up the change immediately (no
restart needed). Run it from the repo root on the host (not in the
container):

```
python3 scripts/import_youtube_cookies.py
```

The importer needs write access to the database. Its host user must own
`data/videos.db` when using the default owner-only database permissions.

Google rotates some of these cookies as your real Chrome session keeps
being used, so an imported session can go stale — if a sync suddenly
reports `"Session looks logged out"`, just re-run the script.

### Troubleshooting

If YouTube's subscriptions feed comes back empty while logged in,
YouTube's DOM likely changed — inspect
`https://www.youtube.com/feed/subscriptions` with devtools and update
`VIDEO_CARD_SELECTOR`/`_scrape_subscriptions` in `youtube.py`.

## MCP tools (media-mcp)

The web service calls these tools for login and sync. To use them from
Claude Code on the same host, configure `http://127.0.0.1:8085/mcp` in the
project's `.mcp.json`.

| Tool | Purpose |
|---|---|
| `douyin_login_status()` | `{logged_in: bool}` |
| `douyin_login_start()` | Opens douyin.com and returns the current login QR URL |
| `douyin_login_wait(timeout_sec=90)` | Blocks until the QR is scanned, then persists the session |
| `douyin_sync_feed(limit=30)` | Fetches recent followed-creator videos + the creator sidebar list, upserts into the DB. Returns `{fetched, new, total_in_db, creators}` — not the video list, since browsing happens in the UI |
| `douyin_backfill_play_urls(limit=50)` | Fetches playable links for rows synced before that field existed (one page load per video, ~2-3s each — slower than a sync, call repeatedly until `remaining` is 0). Also a "Fix old links" button in the UI |
| `youtube_login_status()` | `{logged_in: bool}` |
| `youtube_login_start()` | Opens an interactive Chromium window directly on the host desktop, at Google sign-in. Returns `{status: "window_opened"}` — a human needs to actually sign in in that window; this can't be automated |
| `youtube_login_wait(timeout_sec=180)` | Blocks until the interactive login completes, then persists the session |
| `youtube_sync_feed(limit=30)` | Fetches recent videos from `youtube.com/feed/subscriptions`, upserts into the DB. Returns `{fetched, new, total_in_db, creators}` |

## REST API (web service, used by the UI)

| Endpoint | Purpose |
|---|---|
| `GET /` | The UI page |
| `GET /api/status` | Douyin: `{logged_in, in_progress}` — cheap poll, doesn't navigate away from an in-progress login |
| `POST /api/login/start` | Starts Douyin login, saves QR |
| `GET /api/login/qr.png` | The current Douyin QR image |
| `POST /api/sync/start?limit=100` | Start combined background sync; HTTP 202, or existing job if already running. |
| `GET /api/sync/status` | Fast process-local combined job and per-platform status. |
| `POST /api/sync?limit=30` | Same as `douyin_sync_feed` |
| `GET /api/summaries/status` | Live worker state, library coverage, queue counts and 24 hourly buckets of attempts |
| `POST /api/summaries/backfill` | Restart exhausted and title-only jobs in the background |
| `POST /api/videos/{id}/summary/retry` | Request another attempt for one unsuccessful or title-only item |
| `POST /api/backfill?limit=50` | Same as `douyin_backfill_play_urls` |
| `GET /api/youtube/status` | Same as `youtube_login_status`/poll — `{logged_in, in_progress}` |
| `POST /api/youtube/login/start` | Same as `youtube_login_start` — returns `{status: "window_opened"}` |
| `POST /api/youtube/sync?limit=30` | Same as `youtube_sync_feed` |
| `GET /api/videos?watched=false&user=&platform=&label=&starred=` | List videos (JSON), filterable by watched state, creator, `platform` (`douyin`/`youtube`), `label` (one of `label_categories` in the response), and `starred=true`. Each video includes `interest_score` (1-5 or null), `labels` (array), and `starred` (bool) |
| `POST /api/videos/{id}/watched` | Body `{"watched": true\|false}` |
| `POST /api/videos/{id}/score` | Body `{"score": 1-5\|null}` with optional `"labels": ["deep learning", "music"]`. An empty array clears personal tags. Omitting labels preserves them. |
| `POST /api/videos/{id}/ai-tag` | Send `{"tag":"music","enabled":false}` to disable one AI tag on this video. Use `true` to restore it. |
| `POST /api/videos/{id}/labels` | Disabled. Save personal tags via the score endpoint. |
| `POST /api/videos/{id}/starred` | Body `{"starred": true\|false}` — plain bookmark flag, independent of watched/score, for a later review pass |
| `POST /api/videos/{id}/watch_later` | Body `{"watch_later": true\|false}` — queue flag for long videos, independent of starred/score |
| `GET /api/videos/recommended` | Ranked selection of unwatched, unrated videos. Same filters as Latest, default limit 50, maximum 200, no cursor. |
| `POST /api/interactions` | Batch of up to 100 visible-card impressions or playback starts with video ID, feed and one-based position. |
| `GET /api/creators?platform=` | Creators (name, avatar, unread/unwatched counts) for the sidebar, optionally filtered by platform |
| `GET /api/play/{id}` | Proxies a **Douyin** video's actual playable stream (see below) — YouTube videos instead play via the official `youtube.com/embed/{id}` iframe, no proxying needed |
| `POST /api/videos/{id}/refresh_play_url` | Re-fetches this one video's `play_url` even if already populated — for a 403 caused by an *expired* signed CDN URL, not a missing one (see gotcha below); `/api/backfill` only targets rows where `play_url` is empty |
| `POST /api/videos/{id}/unfollow_creator` | Starts an unfollow or unsubscribe job and returns `202` with a `job_id`. |
| `GET /api/creator_removals/{job_id}` | Reports pending, completed, or failed status. Completed results include whether the platform change was confirmed. |

## Keyboard shortcuts (ui.html)

On a phone, swipe in from the left edge of the main feed to open its menu. On a channel page, that gesture goes back to the screen where you selected the channel.
The MyFollows icon returns to the main feed. On desktop, click **Settings** next to Search. On phones, swipe in from the left edge to open the menu, then tap **Settings**. Swipe in from the left edge again to return to the feed. Press `s` on the main feed to open the menu with a keyboard.
**Sync** is in Settings. Use the magnifying glass to search and **×** to clear the search and close its bar.
Swipe left in the player or swipe in from its left edge to return to the main feed. For YouTube, start on the header or beside the embedded video.

Grid (player closed):
- `Space` — open/play the first video in the current filtered list
- `m` — mark the first video watched; `<N>m` (e.g. `5m`, vim-style count
  prefix) marks the first N. Digit buffer resets after 1.5s or any
  non-digit/non-m key.
- `<N>i` (N = 1-5, e.g. `3i`) — sets the **first** video's interest score to
  N. Unlike `<N>m`, the digit here is the score itself, not a count — bare
  `i` with no digit buffered does nothing (no sensible default score).
  Clicking a star on a card directly, or clicking the same score again,
  toggles it back to unscored.

Player (open):
- `1`–`5` — score the current video; the rating dialog shows five clickable stars followed by a single matching description (Bad / Not interested / Fine / Great / Excellent). Text fields retain normal number entry.
- Click or tap the center of the playing video to pause. Click or tap again to resume.
- `Space` — pause/resume
- `↑` — volume +10%, clamped at 100%
- `↓` — next video. If a score is missing, pauses playback and opens **Rate video**.
- `←`/`→` — seek ±5s
- `p` — pause playback; `Space` resumes
- `f` — expand the video within the browser window by hiding the description; press again to restore it. No browser fullscreen is requested.
- `Escape` or the MyFollows icon — return to the feed

The player fills the browser window without requesting browser fullscreen.
Plain title/channel text sits below the video, aligned to its left edge, with
no panel background or border. Desktop descriptions are capped at 96px;
long descriptions scroll without navigating videos. P pauses playback from
the app and Space resumes it. The YouTube embed handles keys when it has focus.
The separate custom progress bar has been removed.

While the player is open, an early window-capture handler owns unmodified Space
on keydown, keypress and keyup, so document-level speed-controller extensions
cannot toggle playback a second time. Text inputs and modified shortcuts keep
their normal behavior; Space activates the focused control in the rating dialog.
A webpage
cannot override an extension that has already stopped the event in an earlier
window-capture listener, or intercept keys inside a cross-origin YouTube frame.
Those cases may require changing the extension's Space shortcut.
Offline conflict checks: `python3 tests/keyboard_conflict_browser.py` uses
simulated extension handlers, not the user's browser profile.

In **Rate video**, click a star or press **1–5** to score the video. Press **Enter** or choose **Save & next** to save the score before advancing. Failed saves keep the dialog open for retry. When AI tags are available, they appear in the rating dialog and the pop-up opened by the **AI info** icon.

Offline browser verification: `python3 tests/tagging_browser.py` for ratings and automatic tags and `python3 tests/playback_browser.py` for window sizing and pause/resume (requires Python Playwright and its Chromium browser; all requests use synthetic fixtures).

Playback repeats when the video ends on either platform. Scrolling or swiping
toward the next video opens **Rate video** if the current video is unrated.
Text fields keep their normal keyboard behavior.

Playback defaults to 1× speed (`DEFAULT_PLAYBACK_RATE` in `assets/player.js`) —
set directly via `playerVideo.playbackRate` for Douyin's native `<video>`,
and via a `setPlaybackRate` postMessage command once YouTube's embed iframe
finishes loading (has to wait for `load`, not `openPlayer()`'s `src`
assignment, or the command lands before YouTube's own listener attaches and
is silently dropped — same constraint as the volume/play/pause commands).

All driven by one `document` keydown listener that branches on whether
`#playerOverlay` has the `show` class — don't add a second listener, extend
the existing branch. Space is intentionally context-dependent (grid vs
player) since native browser video controls don't reliably have keyboard
focus when the player opens via a button click elsewhere on the page —
confirmed 2026-07-28, native pause wasn't responding for this reason, fixed
by handling Space explicitly rather than relying on it.

**Player sizing gotcha**: `#playerCard video` must keep `width: auto;
height: auto;` with `max-width`/`max-height` doing the capping, plus
`aspect-ratio: 9/16` as a placeholder only (to avoid a small-then-grows pop
when the modal opens, before real metadata loads). Setting an explicit
`height` (not auto) broke sizing for any video whose real ratio isn't
9:16 — confirmed 2026-07-28, this regressed once already after a
well-intentioned "fix" for the pop-in. If touching this CSS, verify against
a video with `videoWidth`/`videoHeight` that isn't 1080×1920, not just the
first one you happen to click.

**CSS `aspect-ratio` does NOT get overridden by real intrinsic size —
confirmed the opposite of what's intuitive, cost a full debugging round
2026-07-28.** Per spec, a *specified* (non-`auto`) `aspect-ratio` value on a
replaced element wins over the element's natural ratio, always — the
natural ratio only applies as a fallback when the CSS property is literally
`auto`. So the `aspect-ratio: 9/16` placeholder was silently force-fitting
*every* video (landscape ones included) into a portrait box, and the real
footage then letterboxed a second time inside that wrong box — a landscape
16:9 video was rendering at ~26% viewport width instead of ~83%. This is
NOT a caching artifact (checked and ruled out first, then added
`Cache-Control: no-store` on `/` anyway since it had none). Fix:
`playerVideo`'s `loadedmetadata` listener sets `style.aspectRatio =
"${videoWidth} / ${videoHeight}"` once real dimensions are known (inline
style beats the CSS class rule), and `openPlayer()` clears that inline
style (`style.aspectRatio = ''`) before loading the next video so it starts
from the 9:16 placeholder again. If you ever add a new `aspect-ratio`
placeholder anywhere in this UI, it needs the same real-dimensions-override
pairing or it will have this exact bug.

**`#playerMark`/`#playerMeta` need an explicit `max-width`, not `width:100%`
or `align-self:stretch` — confirmed 2026-07-29 on a portrait (9:16) Douyin
video.** `#playerCard` is `width: fit-content`, and a flex-wrap row's
contribution to an ancestor's fit-content size is its *unwrapped*
max-content width — wrapping only kicks in once the container's width is
already constrained some other way. The label row has ~11 chips that, laid
out on one line, come to ~945px, so fit-content sized the whole modal to
that even when the actual video rendered at only ~534px wide — the video
looked squeezed into a narrow column while the marking controls below it
spilled out past its edges. `align-self:stretch` looked like a fix (matches
the container's resolved width instead of computing its own) but actually
made it worse in a different way: it fills from the flex start edge, so
under a *wide* landscape video the row would hug the left side instead of
sitting centered like the video above it. The actual fix is a plain
`max-width: min(90vw, 480px)` on both — that caps their own contribution to
`#playerCard`'s fit-content calculation (so labels wrap like they're
supposed to) while leaving `#playerCard`'s own `align-items: center` to
center them normally under videos of any aspect ratio.

**`.label-chip` needs `white-space: nowrap; flex-shrink: 0;`, and `.star`
needs `color: var(--text-dim)` not `var(--line)` — confirmed 2026-07-29,
both shipped visually broken in the same round as the max-width fix
above.** Without `flex-shrink:0`, a chip shrinks below its own text's width
once the row runs low on space (flex-shrink defaults to 1), and the text
wraps *inside* the chip instead of the whole chip wrapping to the next row
— "english learning" was rendering as "english" / "learning" stacked on
two lines rather than staying one pill. Separately, unfilled score stars
used `var(--line)` (`#25252b`) on `var(--panel)` (`#16161a`) — those two
colors are close enough to be effectively invisible, not just "dim"; an
unscored video's star row looked like it wasn't rendering at all. Fixed by
matching the visible-but-secondary treatment already used for `.user`/
`.date` elsewhere (`var(--text-dim)`).

## Watch history

Open **Settings → History** to replay videos from either platform. The list uses recorded playback starts across this installation, including unlisted creators. Each video appears once, ordered by its latest play. Manually marking a video watched does not add it. Videos skipped for playback problems stay hidden.

## For You and rating history

**Latest** is the default chronological feed. **For You** selects up to 50
unwatched, unrated videos within your current filters. Each card shows its
strongest positive match or a discovery label. Select For You again to refresh.
Closing the player also refreshes the selection. With no ratings it shows
the newest eligible videos.

The local ranker in `src/web/recommendations.py` learns from your explicit
scores across both platforms. Scores 1 and 2 discourage similar videos, 3 is
neutral, and 4 and 5 encourage similar videos. The outer scores carry twice
the weight of 2 and 4. This applies to existing ratings too. It matches title words and Chinese character
pairs, legacy categories, available AI tags and creators within each platform.
It gives sparse matches less weight, favors recent uploads, penalizes repeated
creators and reserves every tenth slot for discovery. The ranker uses no
external API. Missing tags and unwatched videos are not negative feedback.

On first database access the app adds `video_interactions`. Existing scores
remain usable without inventing historical rating dates. Future ratings,
clears, star and queue changes, skips and completions are recorded with UTC
timestamps in the same transaction as the change. The browser also sends
best-effort impressions (half a card visible) and playback starts. Impressions,
starts and in-feed ratings include feed and position, and For You adds the
ranker version. Events stay in the local database until removed. The app
shares one preference profile across browsers.

Run `python scripts/evaluate_recommendations.py` to compare average top-five
ratings with Latest using 100 repeatable random 80/20 splits of eligible
ratings. The evaluation uses the configured database read-only. It measures
ranking among previously rated items and cannot estimate future engagement.
The daily UTC log records pick counts and ranking time in milliseconds.

When a YouTube embed reports a playback error or Douyin link recovery fails,
**Skip** hides the video from the feed and advances without a rating. The `recommendation_feedback` database view
excludes playback skips, including videos that already have a score and AI tags.
The view also includes `play_count`, the number of completed in-app playback
cycles, including repeats. Resuming a paused video does not add a count.

## Starring videos for later review (added 2026-07-29)

A third, separate marking dimension from score/labels: **`starred`**
(`videos.starred`, plain 0/1) — a bookmark flag with no scale and no
content classification, just "come back to this." Toggled via the
`☆ Star` / `★ Starred` button in the player dialog (`#playerStarToggle`,
top of `#playerMark`, next to the score stars) — wired once as a static
listener rather than rebuilt per `renderPlayerMark()` call like the score/
label controls, since it doesn't need to regenerate a chip list. A
**"Starred only"** checkbox in the header passes
`starred=true` to `GET /api/videos`. Turn off **Unwatched or unrated** to
include starred videos you've already watched and rated.

## Unfollowing/unsubscribing from the player dialog (added 2026-07-29)

Choose **Unfollow channel** or **Unsubscribe channel** in the rating dialog,
then confirm. The task runs on the server while you browse. MyFollows
reports whether the platform change was confirmed. Local removal blocks videos
with the same Douyin sec_uid or YouTube channel ID, even if the platform
attempt fails. Without a verified ID, only the selected video is removed.
Sync fills in IDs for older videos when available. The creator directory and
Unlist still group by display name, so a listing can remain after removal.
Existing name-based blocks are preserved.

**Both are UNVERIFIED against a live logged-in session as of 2026-07-29** —
written from typical/documented DOM patterns, not confirmed against
Douyin's or YouTube's actual current markup (unlike e.g. `QR_SELECTOR`,
which was reverse-engineered from a real devtools session). Both functions
verify their own success — checking that the follow/subscribe button
actually changed state afterward — and report `{"ok": false, "error": ...}`
honestly rather than assuming a click that didn't error means it worked. If
one reports failure (or silently does nothing), that's the first place to
check: inspect a real followed-creator profile / subscribed-channel page
with devtools and update `DOUYIN_FOLLOWED_BUTTON_SELECTOR`/
`DOUYIN_UNFOLLOW_CONFIRM_SELECTOR` in `douyin.py` or `CHANNEL_LINK_SELECTOR`/
`SUBSCRIBE_BUTTON_SELECTOR`/`UNSUBSCRIBE_CONFIRM_SELECTOR` in `youtube.py`.

## How the feed sync actually works (read before touching `douyin.py`)

Confirmed 2026-07-28, don't relitigate without checking devtools first:

- **`/follow` is a single-video story-style player**, not a scrollable card
  grid — one followed creator's video at a time, a "next" arrow advances,
  the URL never changes. DOM scraping doesn't apply here.
- **The real data source is the JSON API** the page itself calls,
  `/aweme/v1/web/follow/feed/`, fired on page load and again on each "next"
  click (cursor-based pagination, no URL change). `douyin.py` intercepts
  these responses (`_parse_feed_response`) rather than scraping the DOM —
  far more stable, and gives an exact `create_time` unix timestamp, a real
  `share_url`, and a hotlinkable `video.cover.url_list[0]` thumbnail
  (confirmed: no Referer/auth needed, direct `<img src>` works).
  Clicking "next" is what drives pagination forward — a single page load
  only returns the first batch (~6 items).
- **The feed is non-deterministic across calls.** Two back-to-back syncs
  can surface different videos — it's ranked/personalized, not strict
  reverse-chronological. Upserting on the DB (keyed by video id) is what
  makes repeated syncs safe and eventually-complete; no single sync is
  exhaustive.
- If a sync returns an error about the API shape changing, or the UI shows
  an empty grid while logged in: inspect a live `/aweme/v1/web/follow/feed/`
  response in devtools and update `_parse_feed_response`.
- **The followed-creator sidebar** (`_scrape_creators`) is DOM-scraped, not
  API-intercepted, unlike the feed — the sidebar's `<li>` items have no
  href/user-id, only display text (name + optional "N个作品未看" unread
  line) and an avatar `<img>`. Name is used as the natural key; fragile if
  two followed accounts share a display name, acceptable for a personal
  follow list. Runs as part of `_run_sync`, reusing the same `/follow` page
  load rather than a separate navigation.
- **The sidebar lazy-loads ~40 `<li>` at a time** — confirmed 2026-07-28
  with 126 followed creators, only 40 were in the DOM until scrolled (it's
  append-only, not windowed — already-rendered items stay put, so this is
  safe to just keep scrolling). `_scroll_load_all_creators` handles this,
  scrolling `ul.VifoXYqW`'s actual scroll ancestor (`.closest('.MkTWFeTR')`,
  not the `<ul>` itself) to `scrollHeight` repeatedly. Two non-obvious
  requirements found by trial: small fixed-increment scrolls (e.g. +600px)
  don't reliably cross whatever threshold triggers the next batch — jump to
  `scrollHeight` (bottom) each time instead; and breaking on the first
  no-growth poll is too eager since the count can read flat for one cycle
  right after a scroll before the next batch renders — wait for
  `CREATOR_LIST_STALL_LIMIT` (3) consecutive flat reads before giving up.
- **Video playback needs a Referer-header proxy; thumbnails don't.**
  Confirmed 2026-07-28: `video.cover.url_list[0]` (thumbnail) hotlinks with
  zero headers, but `video.play_addr_h264`/`play_addr` 403s without
  `Referer: https://www.douyin.com/` — a bare `<video src=...>` pointed at
  the CDN sends the *page's own* origin as Referer, so it 403s too. The UI's
  player points at `/api/play/{id}` instead, which proxies the real CDN
  request server-side with the right header (and forwards `Range` for
  seeking — confirmed 206 Partial Content responses work). Rows synced
  before this existed have no `play_url`; the UI shows a fallback message
  + "Open on Douyin" link rather than a dead black video box (check
  `#playerFallback` in `ui.html` before assuming a playback bug is new).
- **Douyin's `play_url` is a short-lived signed URL, not a stable
  link — confirmed 2026-07-29.** It carries a `dy_q` unix-timestamp query
  param that expires roughly a day after the video was synced/backfilled;
  `/api/play/{id}` 403s once that passes even though `play_url` is
  populated (not null/empty), which is a *different* failure than the
  "never had a play_url" case above but the player's `error` event handler
  can't distinguish them client-side — both show the same `#playerFallback`
  message. `/api/backfill` (targets rows with no `play_url` at all) doesn't
  help here since the row already has one, just a stale one; use
  `/api/videos/{id}/refresh_play_url` instead, which always re-fetches
  regardless of the current value (wired to a "Refresh link" button in the
  fallback UI). There's no long-term fix for this short of resyncing more
  aggressively — it's inherent to how Douyin signs its CDN URLs.
- **SQLite schema changes need an explicit migration.** `CREATE TABLE IF
  NOT EXISTS` does not add columns to an already-existing table — adding
  `play_url` without an `ALTER TABLE ... ADD COLUMN` migration in `_db()`
  broke every sync with "table videos has no column named play_url" against
  the pre-existing `data/videos.db`. Any future column addition needs the
  same treatment (check `existing_cols` pattern in `_db()`).

## YouTube subscriptions sync (youtube.py)

Unlike Douyin's `/follow`, YouTube's `/feed/subscriptions` page is already
the exact "recent uploads from channels I'm subscribed to" view, sorted
newest-first — no per-channel enumeration or pagination-arrow clicking
needed, just scroll-to-load-more and scrape the `<ytd-rich-item-renderer>`
cards that appear (title, channel, video id, thumbnail, relative time text).

- **`published_at` is approximate.** The feed DOM only exposes relative
  text ("3 hours ago", "2 days ago"), not an exact timestamp —
  `_parse_relative_time` converts that to an ISO timestamp by subtracting
  from "now" at scrape time. Fine for newest-first ordering and display, not
  exact to the second. (Douyin's `create_time` field, by contrast, is an
  exact unix timestamp from the real API.)
- **No CDN proxy needed for playback** — YouTube videos play via the
  official `youtube.com/embed/{id}` iframe in the UI, so `play_url` is
  always left empty for YouTube rows; don't be surprised it's blank, that's
  expected (see `/api/play/{id}` note above, which is Douyin-only).
- **Creator avatars are left blank** — the subscriptions feed's per-video
  card doesn't reliably expose a per-channel avatar image the way Douyin's
  follow sidebar does, so YouTube creator rows just have no avatar (the UI
  hides the broken-image icon via `onerror`).
- **YouTube errors 101/150 mean embedding is disallowed.** On narrow screens (up to 860px), an Open in YouTube button is always present below the media for YouTube videos, even when the iframe sends no error event. Wide screens keep embedded playback without that extra footer button. The fallback also provides the link and hides Retry for these errors. The user returns manually to MyFollows to rate the video; external playback completion cannot be observed by this app. Other errors retain Retry.

- **YouTube iframe silence is not evidence of bot blocking.** Playback may
  work while no state messages arrive. `armYtFallbackTimer` only adds a
  source-link hint after nine seconds; it must never hide, reload or replace
  the iframe. Explicit player errors may show the fallback. The regression
  checks in `tests/playback.test.cjs` cover silence and explicit errors.

## Rules of thumb

- **Never fabricate video data.** If a field can't be extracted, leave it
  empty rather than guessing.
- **Don't loop login attempts unattended** — Douyin's QR scan and YouTube's
  interactive desktop-window login both need a human present.
- **Selectors and the feed API will drift.** Treat an empty feed or missing
  QR as a maintenance signal — check `douyin.py`'s selector constants and
  `_parse_feed_response` (Douyin) or `youtube.py`'s `VIDEO_CARD_SELECTOR`/
  `_scrape_subscriptions` (YouTube) first, per the sections above.
