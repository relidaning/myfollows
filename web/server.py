"""MyFollows web UI, REST API, and scheduled sync."""

import base64
import binascii
import datetime
import gzip
import json
import logging
import os
import threading
import time
from typing import Optional

import httpx
import uvicorn
from fastmcp import Client
from fastmcp.exceptions import ToolError
from starlette.applications import Starlette
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse

import common
import runtime
import summaries
from common import LABEL_CATEGORIES, QR_IMAGE_PATH, _VIDEO_COLUMNS, _classify_labels, _db

_log = logging.getLogger(__name__)
UI_HTML_PATH = os.path.join(os.path.dirname(__file__), "ui.html")
PWA_DIR = os.path.join(os.path.dirname(__file__), "pwa")
routes = [Mount("/pwa", app=StaticFiles(directory=PWA_DIR))]


def route(path, methods):
    def register(endpoint):
        routes.append(Route(path, endpoint, methods=methods))
        return endpoint
    return register


class ToolUnavailable(Exception):
    pass


async def call_tool(name: str, **arguments) -> dict:
    try:
        async with Client(runtime.MCP_URL, timeout=runtime.MCP_TIMEOUT) as client:
            result = await client.call_tool(name, arguments)
            return result.data
    except ToolError as exc:
        raise ToolUnavailable(str(exc)) from exc
    except Exception as exc:
        _log.warning("MCP call %s failed (%s)", name, type(exc).__name__)
        raise ToolUnavailable("The platform service is unavailable. Try again.") from exc


async def tool_error(request, exc):
    return JSONResponse({"error": str(exc)}, status_code=502)


# (mtime_ns, raw bytes, gzipped bytes) of ui.html — see ui_index.
_ui_cache: Optional[tuple[int, bytes, bytes]] = None


@route("/service-worker.js", methods=["GET"])
async def service_worker(request: Request) -> Response:
    return FileResponse(os.path.join(PWA_DIR, "service-worker.js"),
                        media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@route("/", methods=["GET"])
async def ui_index(request: Request) -> Response:
    # No cache headers were being sent at all, which let some browsers serve
    # a stale copy of ui.html across edits during active development —
    # confirmed 2026-07-28 (user kept seeing old player sizing after fixes
    # that tested correctly server-side). Force a fresh fetch every time.
    # no-store also means the whole page (~85 KB) is downloaded on every
    # open, so gzip it — compressed once per version of the file, not per
    # request.
    global _ui_cache
    mtime = os.stat(UI_HTML_PATH).st_mtime_ns
    if _ui_cache is None or _ui_cache[0] != mtime:
        raw = open(UI_HTML_PATH, "rb").read()
        _ui_cache = (mtime, raw, gzip.compress(raw, compresslevel=9))
    headers = {"Cache-Control": "no-store, must-revalidate", "Vary": "Accept-Encoding"}
    body = _ui_cache[1]
    if "gzip" in request.headers.get("accept-encoding", "").lower():
        body = _ui_cache[2]
        headers["Content-Encoding"] = "gzip"
    return Response(body, media_type="text/html; charset=utf-8", headers=headers)


@route("/api/sync/status", methods=["GET"])
async def api_sync_status(request: Request) -> Response:
    return JSONResponse({'platforms': runtime.sync_snapshot(),
                         'job': runtime.sync_jobs.snapshot(),
                         'interval_minutes': runtime.SYNC_INTERVAL // 60})


@route("/api/sync/start", methods=["POST"])
async def api_sync_start(request: Request) -> Response:
    try:
        limit = int(request.query_params.get("limit", str(runtime.SYNC_LIMIT)))
        if not 1 <= limit <= 500:
            raise ValueError()
    except ValueError:
        return JSONResponse({'error': 'limit must be an integer between 1 and 500'}, status_code=400)
    started = runtime.sync_jobs.start(lambda: _perform_sync("Manual", limit), source='manual')
    return JSONResponse({'status': 'started' if started else 'already_running',
                         'job': runtime.sync_jobs.snapshot()}, status_code=202 if started else 200)


@route("/api/status", methods=["GET"])
async def api_status(request: Request) -> Response:
    return JSONResponse(await call_tool("douyin_login_poll"))


@route("/api/login/start", methods=["POST"])
async def api_login_start(request: Request) -> Response:
    return JSONResponse(await call_tool("douyin_login_start"))


@route("/api/login/qr.png", methods=["GET"])
async def api_login_qr(request: Request) -> Response:
    if not os.path.exists(QR_IMAGE_PATH):
        return JSONResponse({"error": "no QR available"}, status_code=404)
    return FileResponse(QR_IMAGE_PATH)


@route("/api/sync", methods=["POST"])
async def api_sync(request: Request) -> Response:
    limit = int(request.query_params.get("limit", "30"))
    with summaries.sync_activity():
        return JSONResponse(await call_tool("douyin_sync_feed", limit=limit))


@route("/api/backfill", methods=["POST"])
async def api_backfill(request: Request) -> Response:
    limit = int(request.query_params.get("limit", "50"))
    return JSONResponse(await call_tool("douyin_backfill_play_urls", limit=limit))


@route("/api/videos/{video_id}/refresh_play_url", methods=["POST"])
async def api_refresh_play_url(request: Request) -> Response:
    """Re-fetches this one video's play_url even if it's already populated —
    for when playback 403s because the previously-saved signed CDN URL
    expired, not because play_url was never captured (see
    _refresh_play_url's docstring)."""
    video_id = request.path_params["video_id"]
    return JSONResponse(await call_tool("douyin_refresh_play_url", video_id=video_id))


@route("/api/youtube/status", methods=["GET"])
async def api_youtube_status(request: Request) -> Response:
    return JSONResponse(await call_tool("youtube_login_poll"))


@route("/api/youtube/login/start", methods=["POST"])
async def api_youtube_login_start(request: Request) -> Response:
    return JSONResponse(await call_tool("youtube_login_start"))


@route("/api/youtube/reload_session", methods=["POST"])
async def api_youtube_reload_session(request: Request) -> Response:
    """Called by scripts/import_youtube_cookies.py after writing a fresh
    youtube_storage_state.json, so the import takes effect immediately
    instead of needing a container restart."""
    return JSONResponse(await call_tool("youtube_reload_session"))


@route("/api/youtube/sync", methods=["POST"])
async def api_youtube_sync(request: Request) -> Response:
    limit = int(request.query_params.get("limit", "30"))
    with summaries.sync_activity():
        return JSONResponse(await call_tool("youtube_sync_feed", limit=limit))


# Below this size gzip's saving isn't worth the CPU.
_GZIP_MIN_BYTES = 1024


def _json_gz(request: Request, data: dict) -> Response:
    """JSONResponse, gzipped when the client accepts it. The video list is
    unpaginated (~720 KB for 670 videos, measured 2026-10-02) and the UI
    re-fetches it on every page open and filter change. Done per-handler
    rather than with Starlette's GZipMiddleware so the /api/play video
    stream and the MCP transport are left untouched."""
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    headers = {"Vary": "Accept-Encoding"}
    if len(body) >= _GZIP_MIN_BYTES and "gzip" in request.headers.get("accept-encoding", "").lower():
        body = gzip.compress(body, compresslevel=6)
        headers["Content-Encoding"] = "gzip"
    return Response(body, media_type="application/json", headers=headers)


@route("/api/videos", methods=["GET"])
async def api_videos(request: Request) -> Response:
    page_limit = request.query_params.get('limit')
    cursor = request.query_params.get('cursor')
    search = request.query_params.get('q', '').strip().casefold()
    position = None
    try:
        if page_limit is not None:
            page_limit = int(page_limit)
            if not 1 <= page_limit <= 200:
                raise ValueError()
        if cursor:
            if page_limit is None or len(cursor) > 2048:
                raise ValueError()
            position = json.loads(base64.urlsafe_b64decode(cursor + '=' * (-len(cursor) % 4)))
            if not isinstance(position, list) or len(position) != 2 or not all(isinstance(v, str) for v in position):
                raise ValueError()
    except (ValueError, TypeError, binascii.Error, UnicodeDecodeError):
        return JSONResponse({'error': 'Invalid pagination: limit must be 1–200 and cursor must come from the previous page.'}, status_code=400)
    watched_param = request.query_params.get("watched")
    show_filtered = request.query_params.get("show_filtered") == "true"
    user_param = request.query_params.get("user")
    platform_param = request.query_params.get("platform")
    label_param = request.query_params.get("label")
    starred_param = request.query_params.get("starred")
    watch_later_param = request.query_params.get("watch_later")
    show_unlisted = request.query_params.get("show_unlisted") == "true"

    # LEFT JOIN creators to know whether this video's creator is unlisted —
    # unlisted is a creator-level flag (see /api/creators/unlist), not a
    # videos column, so it isn't in _VIDEO_COLUMNS.
    query = (
        f"SELECT {', '.join('v.' + c for c in _VIDEO_COLUMNS)}, COALESCE(cr.unlisted, 0) "
        "FROM videos v LEFT JOIN creators cr ON cr.platform = v.platform AND cr.name = v.user"
    )
    conditions = []
    params: list = []
    if watched_param is not None:
        conditions.append("v.watched = ?")
        params.append(1 if watched_param == "true" else 0)
    if not show_filtered:
        conditions.append("v.filtered_category IS NULL")
    if not show_unlisted:
        conditions.append("COALESCE(cr.unlisted, 0) = 0")
    if user_param:
        conditions.append("v.user = ?")
        params.append(user_param)
    if platform_param:
        conditions.append("v.platform = ?")
        params.append(platform_param)
    if starred_param == "true":
        conditions.append("v.starred = 1")
    if watch_later_param == "true":
        conditions.append("v.watch_later = 1")
    if label_param:
        # labels is a comma-joined string (e.g. "ai_tech,programming") — match
        # label_param as one of the comma-separated entries, not a substring
        # of a different label name.
        conditions.append("(',' || v.labels || ',') LIKE ?")
        params.append(f"%,{label_param},%")
    ai_label = request.query_params.get('ai_label', '').strip().casefold()
    if ai_label:
        conditions.append("""EXISTS (
            SELECT 1 FROM video_summaries AS s, json_each(s.tags) AS tag
            WHERE s.video_id = v.id AND s.status = 'ready' AND CASEFOLD(tag.value) = ?
        )""")
        params.append(ai_label)
    if search:
        conditions.append("""(INSTR(CASEFOLD(v.title), ?) > 0
            OR INSTR(CASEFOLD(v.user), ?) > 0
            OR EXISTS (
                SELECT 1 FROM video_summaries AS s, json_each(s.tags) AS tag
                WHERE s.video_id = v.id AND s.status = 'ready'
                  AND INSTR(CASEFOLD(tag.value), ?) > 0
            ))""")
        params.extend([search, search, search])
    if position:
        conditions.append("(COALESCE(v.published_at, ''), v.id) < (?, ?)")
        params.extend(position)
    if conditions:
        query += " WHERE " + " AND ".join(conditions)
    query += " ORDER BY COALESCE(v.published_at, '') DESC, v.id DESC"
    if page_limit is not None:
        query += ' LIMIT ?'
        params.append(page_limit + 1)

    conn = _db()
    conn.create_function('CASEFOLD', 1, lambda value: (value or '').casefold(), deterministic=True)
    rows = conn.execute(query, params).fetchall()
    has_more = page_limit is not None and len(rows) > page_limit
    if page_limit is not None:
        rows = rows[:page_limit]
    users = [r[0] for r in conn.execute("SELECT DISTINCT user FROM videos ORDER BY user").fetchall()]
    label_groups = [
        r[0] for r in conn.execute(
            "SELECT DISTINCT labels FROM videos WHERE labels IS NOT NULL AND labels != ''"
        ).fetchall()
    ]
    conn.close()

    videos = [dict(zip(_VIDEO_COLUMNS + ["unlisted"], row)) for row in rows]
    for v in videos:
        v["watched"] = bool(v["watched"])
        v["starred"] = bool(v["starred"])
        v["watch_later"] = bool(v["watch_later"])
        v["unlisted"] = bool(v["unlisted"])
        v["labels"] = v["labels"].split(",") if v["labels"] else []

    # Custom labels (added ad hoc via the "+" chip, not in LABEL_CATEGORIES)
    # are promoted here so they become a selectable chip on every video and
    # a real option in the top-bar filter dropdown, not just an active chip
    # on the one video they were first typed on.
    custom_labels = sorted({
        label
        for group in label_groups
        for label in group.split(",")
        if label not in LABEL_CATEGORIES
    })
    label_categories = list(LABEL_CATEGORIES.keys()) + custom_labels
    payload = {"videos": videos, "users": users, "label_categories": label_categories}
    if page_limit is not None:
        next_cursor = None
        if has_more and videos:
            last = videos[-1]
            next_cursor = base64.urlsafe_b64encode(json.dumps([last['published_at'] or '', last['id']]).encode()).decode().rstrip('=')
        payload.update(has_more=has_more, next_cursor=next_cursor)
    return _json_gz(request, payload)


@route("/api/videos/recommended", methods=["GET"])
async def api_recommended(request: Request) -> Response:
    """Ranks unwatched, non-filtered, non-unlisted videos and returns the
    top `limit` (default 40) — a way to cut an overwhelming backlog down to
    a manageable slice using signals already in the DB instead of adding a
    new ML/LLM dependency. Score per video is:
      own interest_score * 2   (explicit, if this particular video was pre-scored)
    + 3 if starred            (explicit "come back to this")
    + 2 if watch_later        (explicit "queued")
    + avg interest_score of OTHER already-scored videos sharing a label
      (the only signal that generalizes past ratings to unscored videos)
    Ties (including the common all-zero case, e.g. a fresh DB with nothing
    marked yet) fall back to published_at desc, so the feature still does
    something useful — surface the newest 40 — before any marking has
    happened. See README's "Recommended Top 40" section for the rationale."""
    limit = int(request.query_params.get("limit", 40))

    conn = _db()
    rows = conn.execute(
        f"SELECT {', '.join('v.' + c for c in _VIDEO_COLUMNS)}, COALESCE(cr.unlisted, 0) "
        "FROM videos v LEFT JOIN creators cr ON cr.platform = v.platform AND cr.name = v.user "
        "WHERE v.watched = 0 AND v.filtered_category IS NULL AND COALESCE(cr.unlisted, 0) = 0"
    ).fetchall()
    scored_rows = conn.execute(
        "SELECT labels, interest_score FROM videos WHERE interest_score IS NOT NULL"
    ).fetchall()
    conn.close()

    label_totals: dict[str, list[int]] = {}
    for labels_str, score in scored_rows:
        for label in (labels_str or "").split(","):
            if label:
                label_totals.setdefault(label, []).append(score)
    label_affinity = {label: sum(scores) / len(scores) for label, scores in label_totals.items()}

    videos = [dict(zip(_VIDEO_COLUMNS + ["unlisted"], row)) for row in rows]
    for v in videos:
        v["watched"] = bool(v["watched"])
        v["starred"] = bool(v["starred"])
        v["watch_later"] = bool(v["watch_later"])
        v["unlisted"] = bool(v["unlisted"])
        v["labels"] = v["labels"].split(",") if v["labels"] else []

        rec_score = 0.0
        if v["interest_score"]:
            rec_score += v["interest_score"] * 2
        if v["starred"]:
            rec_score += 3
        if v["watch_later"]:
            rec_score += 2
        affinities = [label_affinity[label] for label in v["labels"] if label in label_affinity]
        if affinities:
            rec_score += sum(affinities) / len(affinities)
        v["recommend_score"] = round(rec_score, 2)

    videos.sort(key=lambda v: (v["recommend_score"], v["published_at"] or ""), reverse=True)
    return _json_gz(request, {"videos": videos[:limit]})


@route("/api/videos/{video_id}/watched", methods=["POST"])
async def api_toggle_watched(request: Request) -> Response:
    video_id = request.path_params["video_id"]
    body = await request.json()
    watched = bool(body.get("watched", True))
    conn = _db()
    conn.execute("UPDATE videos SET watched = ? WHERE id = ?", (1 if watched else 0, video_id))
    conn.commit()
    conn.close()
    return JSONResponse({"ok": True})


@route("/api/videos/{video_id}/starred", methods=["POST"])
async def api_toggle_starred(request: Request) -> Response:
    """Body {"starred": true|false} — a plain bookmark flag, independent of
    watched state and interest_score, so a starred video stays easy to find
    for a later review pass even after you've watched and marked it."""
    video_id = request.path_params["video_id"]
    body = await request.json()
    starred = bool(body.get("starred", True))
    conn = _db()
    conn.execute("UPDATE videos SET starred = ? WHERE id = ?", (1 if starred else 0, video_id))
    conn.commit()
    conn.close()
    return JSONResponse({"ok": True})


@route("/api/videos/{video_id}/watch_later", methods=["POST"])
async def api_toggle_watch_later(request: Request) -> Response:
    """Body {"watch_later": true|false} — a separate queue flag from
    `starred`, meant for long videos you don't have time to watch right now
    but want to come back to (as opposed to `starred`'s "worth a second
    look" bookmark). Independent of watched state, interest_score, and
    starred, so all four dimensions can be set in any combination."""
    video_id = request.path_params["video_id"]
    body = await request.json()
    watch_later = bool(body.get("watch_later", True))
    conn = _db()
    conn.execute("UPDATE videos SET watch_later = ? WHERE id = ?", (1 if watch_later else 0, video_id))
    conn.commit()
    conn.close()
    return JSONResponse({"ok": True})


@route("/api/videos/{video_id}/score", methods=["POST"])
async def api_set_score(request: Request) -> Response:
    """Body {"score": 1-5} to set, {"score": null} to clear. Purely
    subjective — never inferred, always set by the user."""
    video_id = request.path_params["video_id"]
    body = await request.json()
    score = body.get("score")
    if score is not None:
        score = int(score)
        if not 1 <= score <= 5:
            return JSONResponse({"error": "score must be 1-5 or null"}, status_code=400)
    conn = _db()
    conn.execute("UPDATE videos SET interest_score = ? WHERE id = ?", (score, video_id))
    conn.commit()
    conn.close()
    return JSONResponse({"ok": True})


@route("/api/videos/{video_id}/labels", methods=["POST"])
async def api_set_labels(request: Request) -> Response:
    """Body {"labels": ["ai_tech", "programming"]} — manual override of the
    auto-classified labels (replaces them entirely, doesn't merge)."""
    video_id = request.path_params["video_id"]
    body = await request.json()
    labels = body.get("labels", [])
    conn = _db()
    conn.execute("UPDATE videos SET labels = ? WHERE id = ?", (",".join(labels), video_id))
    conn.commit()
    conn.close()
    return JSONResponse({"ok": True})


@route("/api/labels/backfill", methods=["POST"])
async def api_labels_backfill(request: Request) -> Response:
    """Re-runs the keyword classifier over every row (not just NULL ones) so
    edits to LABEL_CATEGORIES take effect on already-synced videos without
    waiting for a resync. Manual overrides made via /labels are overwritten —
    that's a deliberate tradeoff for a personal single-user feed, not
    something to build reconciliation for."""
    conn = _db()
    rows = conn.execute("SELECT id, title, content FROM videos").fetchall()
    updated = 0
    for video_id, title, content in rows:
        labels = ",".join(_classify_labels(title or "", content or ""))
        conn.execute("UPDATE videos SET labels = ? WHERE id = ?", (labels, video_id))
        updated += 1
    conn.commit()
    conn.close()
    return JSONResponse({"updated": updated})


@route("/api/videos/{video_id}/unfollow_creator", methods=["POST"])
async def api_unfollow_creator(request: Request) -> Response:
    """Unfollows/unsubscribes from this video's creator on their actual
    platform, then always purges them locally — deletes the `creators` row
    and every one of their videos, and records them in `blocked_creators` so
    a later sync can't bring them back (see block_creator's docstring).

    The local purge happens even if the live platform action fails/can't be
    verified (both Douyin's and YouTube's unfollow automation are fragile —
    selector drift is a known, recurring risk here), because the user-facing
    requirement is "this creator disappears from the app," not "the app's
    best-effort click on a third-party page succeeded." `live_unfollowed`
    tells the caller whether the real account-level action is confirmed, so
    the UI can warn that manual cleanup on the actual platform may still be
    needed."""
    video_id = request.path_params["video_id"]
    conn = _db()
    row = conn.execute("SELECT platform, user FROM videos WHERE id = ?", (video_id,)).fetchone()
    conn.close()
    if not row:
        return JSONResponse({"ok": False, "error": "Unknown video"}, status_code=404)
    platform, creator = row

    tool = "youtube_unsubscribe" if platform == "youtube" else "douyin_unfollow_creator"
    try:
        result = await call_tool(tool, video_id=video_id)
    except ToolUnavailable as exc:
        result = {"error": str(exc)}

    deleted = common.block_creator(platform, creator)
    return JSONResponse({
        "ok": True,
        "live_unfollowed": bool(result.get("ok")),
        "live_error": result.get("error"),
        "videos_deleted": deleted,
    })


@route("/api/creators/unlist", methods=["POST"])
async def api_unlist_creator(request: Request) -> Response:
    """Body {"platform": ..., "name": ..., "unlisted": true|false} — hides
    (or reveals) this creator's videos from the default feed view, without
    touching the real Douyin/YouTube follow relationship at all. Unlike
    /api/videos/{id}/unfollow_creator (a real, hard-to-reverse action on the
    live account), this is a plain local DB flag: you stay followed/
    subscribed, their videos just stop showing up in the list. Upserts the
    creator row so this still works even if the sidebar hasn't synced them
    yet (name-only, no other data available at that point)."""
    body = await request.json()
    platform = body.get("platform")
    name = body.get("name")
    unlisted = bool(body.get("unlisted", True))
    if not platform or not name:
        return JSONResponse({"error": "platform and name are required"}, status_code=400)
    conn = _db()
    conn.execute(
        "INSERT INTO creators (name, platform, unlisted) VALUES (?, ?, ?) "
        "ON CONFLICT(platform, name) DO UPDATE SET unlisted = excluded.unlisted",
        (name, platform, 1 if unlisted else 0),
    )
    conn.commit()
    conn.close()
    return JSONResponse({"ok": True, "unlisted": unlisted})


@route("/api/creators", methods=["GET"])
async def api_creators(request: Request) -> Response:
    platform_param = request.query_params.get("platform")
    conn = _db()
    # Unwatched counts come from one grouped pass over videos, joined to
    # creators. This used to be a correlated COUNT(*) per creator, i.e. a
    # full videos scan for each of them (~155 ms at 193 creators x 2.5k
    # videos, measured 2026-10-10) — and the UI reloads this list after
    # every watched toggle.
    query = (
        "SELECT c.name, c.platform, c.avatar_url, c.unread_count, c.unlisted, "
        "COALESCE(u.n, 0) AS unwatched_synced "
        "FROM creators c LEFT JOIN ("
        "SELECT user, platform, COUNT(*) AS n FROM videos "
        "WHERE watched = 0 AND filtered_category IS NULL GROUP BY user, platform"
        ") u ON u.user = c.name AND u.platform = c.platform"
    )
    params: list = []
    if platform_param:
        query += " WHERE c.platform = ?"
        params.append(platform_param)
    # Unlisted creators sort after listed ones (c.unlisted ASC: 0s first),
    # keeping the existing unwatched-count/name ordering within each group.
    query += " ORDER BY c.unlisted ASC, unwatched_synced DESC, c.name ASC"
    rows = conn.execute(query, params).fetchall()
    conn.close()
    creators = [
        {
            "name": r[0], "platform": r[1], "avatar_url": r[2], "unread_count": r[3],
            "unlisted": bool(r[4]), "unwatched_synced": r[5],
        }
        for r in rows
    ]
    return _json_gz(request, {"creators": creators})


# One shared client for the play proxy instead of one per request: a <video>
# element fires a fresh Range request on every seek, and building an
# AsyncClient each time (SSL context + empty pool) cost ~20 ms of CPU and a
# new TCP/TLS handshake to the CDN per request. Created lazily so it binds to
# the server's own event loop.
_play_client: Optional[httpx.AsyncClient] = None


def _get_play_client() -> httpx.AsyncClient:
    global _play_client
    if _play_client is None:
        _play_client = httpx.AsyncClient(follow_redirects=True, timeout=30.0)
    return _play_client


@route("/api/play/{video_id}", methods=["GET"])
async def api_play(request: Request) -> Response:
    """Proxy a video's play_url with the Referer header its CDN requires.

    Confirmed 2026-07-28: unlike thumbnails (which hotlink freely), Douyin's
    video CDN 403s a bare request but accepts one with
    Referer: https://www.douyin.com/ — a <video src=...> pointed straight at
    the CDN would send our own page's origin as Referer instead, so this
    proxy exists purely to set that header server-side. Forwards Range
    requests so the browser's scrubber/seek still works.
    """
    video_id = request.path_params["video_id"]
    conn = _db()
    row = conn.execute("SELECT play_url FROM videos WHERE id = ?", (video_id,)).fetchone()
    conn.close()
    if not row or not row[0]:
        return JSONResponse({"error": "no play_url for this video"}, status_code=404)
    play_url = row[0]

    headers = {
        "Referer": "https://www.douyin.com/",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    }
    range_header = request.headers.get("range")
    if range_header:
        headers["Range"] = range_header

    client = _get_play_client()
    try:
        upstream = await client.send(
            client.build_request("GET", play_url, headers=headers), stream=True
        )
    except httpx.HTTPError as e:
        _log.warning("play proxy upstream error for %s: %r", video_id, e)
        return JSONResponse({"error": "upstream fetch failed"}, status_code=502)

    async def body():
        try:
            async for chunk in upstream.aiter_bytes():
                yield chunk
        finally:
            await upstream.aclose()

    passthrough_headers = {}
    for h in ("content-type", "content-length", "content-range", "accept-ranges"):
        if h in upstream.headers:
            passthrough_headers[h] = upstream.headers[h]
    passthrough_headers.setdefault("accept-ranges", "bytes")

    return StreamingResponse(
        body(), status_code=upstream.status_code, headers=passthrough_headers
    )


_BASE_URL = f"http://127.0.0.1:{runtime.PORT}"


def _sync_both_platforms(label_prefix: str) -> None:
    runtime.sync_jobs.run(lambda: _perform_sync(label_prefix, runtime.SYNC_LIMIT),
                          source=label_prefix.lower())


def _perform_sync(label_prefix: str, limit: int) -> None:
    """POST both platform sync endpoints over loopback, recording outcomes.

    Shared by manual, startup and scheduled background syncs so all get the
    same locking and not-logged-in handling the REST endpoints already have.
    """
    with httpx.Client(timeout=runtime.MCP_TIMEOUT + 10) as client:
        for label, path in (("Douyin", "/api/sync"), ("YouTube", "/api/youtube/sync")):
            try:
                started = time.monotonic()
                platform = label.lower()
                runtime.sync_update(platform, running=True, queued=False,
                    started_at=datetime.datetime.now(datetime.timezone.utc).isoformat(), error='')
                resp = client.post(f"{_BASE_URL}{path}?limit={limit}")
                resp.raise_for_status()
                result = resp.json()
                runtime.sync_update(platform, running=False,
                    completed_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    ok=not bool(result.get('error') or result.get('stopped_early')),
                    fetched=result.get('fetched', 0), new=result.get('new', 0),
                    total_in_db=result.get('total_in_db'),
                    error=result.get('error') or result.get('stopped_early') or '')
                _log.info('sync_operation %s', json.dumps({
                    'platform': platform, 'source': label_prefix.lower(), 'ok': not bool(result.get('error') or result.get('stopped_early')),
                    'duration_seconds': round(time.monotonic() - started, 3),
                    'fetched': result.get('fetched', 0)}))
            except Exception:
                runtime.sync_update(label.lower(), running=False, ok=False, new=None, fetched=None, total_in_db=None,
                    completed_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    error='Sync request failed; check connectivity and login.')
                _log.info('sync_operation %s', json.dumps({'platform': label.lower(), 'source': label_prefix.lower(),
                    'ok': False, 'duration_seconds': round(time.monotonic() - started, 3), 'fetched': 0}))


def _wait_for_server(timeout: float = 60.0) -> bool:
    """Poll until our own HTTP server is accepting connections.

    The startup-sync thread is started before mcp.run() binds the socket, so
    a fixed retry/backoff here avoids racing the very server it's about to
    call.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            httpx.get(f"{_BASE_URL}/api/videos?limit=1", timeout=2.0)
            return True
        except Exception:
            time.sleep(1.0)
    return False


def _startup_sync_once() -> None:
    """Re-sync from Douyin and YouTube every time the server relaunches.

    Runs once, right after boot, in addition to the existing daily
    SYNC_HOUR schedule below — a container restart/redeploy shouldn't have
    to wait until the next scheduled hour to pick up new videos.
    """
    if not _wait_for_server():
        _log.error("Startup sync skipped: server never came up")
        return
    _log.info("Startup sync starting")
    _sync_both_platforms("Startup")


# Longest single sleep while waiting for SYNC_HOUR — see _sleep_until.
_SLEEP_CHUNK_SEC = 300.0
# After waking up past a missed SYNC_HOUR (host was suspended), wait this
# long before syncing so the network/proxy has a chance to come back.
_RESUME_GRACE_SEC = 60.0


def _sleep_until(target: datetime.datetime) -> None:
    """Sleep until wall-clock `target`, re-checking the clock every
    _SLEEP_CHUNK_SEC.

    One long time.sleep() counts monotonic time, which stands still while
    the host is suspended — and this container runs on a desktop that is
    suspended most nights. A single sleep-until-6am started the day before
    therefore fires late by however long the machine was asleep (and the
    next one drifts again), instead of right after it wakes up.
    """
    while True:
        remaining = (target - datetime.datetime.now()).total_seconds()
        if remaining <= 0:
            return
        time.sleep(min(remaining, _SLEEP_CHUNK_SEC))


def _scheduled_sync_loop() -> None:
    """Sync periodically and at the daily SYNC_HOUR slot.

    Runs in a plain background thread (not an asyncio task) so it doesn't
    need to run on the web server event loop — it sleeps and
    then makes a normal loopback HTTP call, reusing the same locking
    (_lock / _headless_lock) and not-logged-in handling the REST endpoints
    already have. Container time is Asia/Shanghai (see docker-compose.yml),
    so SYNC_HOUR=6 means 6am Beijing time regardless of host timezone.
    """
    _startup_sync_once()
    while True:
        now = datetime.datetime.now()
        next_run = runtime.next_sync_time(now)
        _sleep_until(next_run)

        late = (datetime.datetime.now() - next_run).total_seconds()
        if late > _SLEEP_CHUNK_SEC:
            _log.warning(
                "Scheduled sync slot %s missed by %.0f min (host suspended?) — running it now",
                next_run.isoformat(timespec="minutes"), late / 60,
            )
            time.sleep(_RESUME_GRACE_SEC)

        _log.info("Scheduled sync starting")
        _sync_both_platforms("Scheduled")


@route("/api/videos/{video_id}/summary", methods=["GET"])
async def api_summary(request: Request) -> Response:
    return JSONResponse(summaries.get_summary(request.path_params["video_id"]))


@route("/health", methods=["GET"])
async def health(request: Request) -> Response:
    return JSONResponse({"status": "ok"})


app = Starlette(routes=routes, exception_handlers={ToolUnavailable: tool_error})


if __name__ == "__main__":
    runtime.configure_logging()
    _log.info("Application started")
    threading.Thread(target=_scheduled_sync_loop, daemon=True).start()
    if runtime.SUMMARY_ENABLED:
        threading.Thread(target=summaries.run_worker, args=(call_tool,), daemon=True,
                         name="myfollows-summary").start()
    uvicorn.run(app, host="0.0.0.0", port=runtime.PORT)
