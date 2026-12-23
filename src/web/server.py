"""MyFollows web UI, REST API, and scheduled sync."""
import asyncio
from contextlib import closing
import base64
import binascii
import datetime
import gzip
import json
import logging
import os
import threading
import time
import uuid
from typing import Optional

import httpx
import uvicorn
from fastmcp import Client
from fastmcp.exceptions import ToolError
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse

import comments
import recommendations
import common
import runtime
import sync_state
import summaries
from common import _VIDEO_COLUMNS, _db

_log = logging.getLogger(__name__)
UI_HTML_PATH = os.path.join(os.path.dirname(__file__), "ui.html")
PWA_DIR = os.path.join(os.path.dirname(__file__), "pwa")
routes = [Mount("/pwa", app=StaticFiles(directory=PWA_DIR))]
_HAS_SUMMARY_SQL = (
    "EXISTS (SELECT 1 FROM video_summaries AS s "
    "WHERE s.video_id = v.id AND s.status = 'ready' AND s.summary <> '')"
)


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
    return JSONResponse({'platforms': sync_state.sync_snapshot(),
                         'job': sync_state.sync_jobs.snapshot(),
                         'interval_minutes': runtime.SYNC_INTERVAL // 60})


@route("/api/sync/start", methods=["POST"])
async def api_sync_start(request: Request) -> Response:
    try:
        limit = int(request.query_params.get("limit", str(runtime.SYNC_LIMIT)))
        if not 1 <= limit <= 500:
            raise ValueError()
    except ValueError:
        return JSONResponse({'error': 'limit must be an integer between 1 and 500'}, status_code=400)
    started = sync_state.sync_jobs.start(lambda: _perform_sync("Manual", limit), source='manual')
    return JSONResponse({'status': 'started' if started else 'already_running',
                         'job': sync_state.sync_jobs.snapshot()}, status_code=202 if started else 200)


@route("/api/status", methods=["GET"])
async def api_status(request: Request) -> Response:
    return JSONResponse(await call_tool("douyin_login_poll"))


@route("/api/login/start", methods=["POST"])
async def api_login_start(request: Request) -> Response:
    return JSONResponse(await call_tool("douyin_login_start"))


@route("/api/login/qr.png", methods=["GET"])
async def api_login_qr(request: Request) -> Response:
    image = (await call_tool("douyin_login_qr"))["png"]
    if image is None:
        return JSONResponse({"error": "no QR available"}, status_code=404)
    return Response(base64.b64decode(image), media_type="image/png",
                    headers={"Cache-Control": "no-store"})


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
    try:
        async with asyncio.timeout(30):
            result = await call_tool("douyin_refresh_play_url", video_id=video_id)
    except TimeoutError:
        _log.warning("Douyin playback link refresh timed out")
        return JSONResponse({"error": "Douyin took too long to refresh the link."}, status_code=504)
    return JSONResponse(result)


@route("/api/youtube/status", methods=["GET"])
async def api_youtube_status(request: Request) -> Response:
    return JSONResponse(await call_tool("youtube_login_poll"))


@route("/api/youtube/login/start", methods=["POST"])
async def api_youtube_login_start(request: Request) -> Response:
    return JSONResponse(await call_tool("youtube_login_start"))


@route("/api/youtube/reload_session", methods=["POST"])
async def api_youtube_reload_session(request: Request) -> Response:
    """Reload the SQLite session after scripts/import_youtube_cookies.py saves it."""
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
    return await asyncio.to_thread(_list_videos, request)


def _list_videos(request, recommended=False):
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
            if recommended or page_limit is None or len(cursor) > 2048:
                raise ValueError()
            position = json.loads(base64.urlsafe_b64decode(cursor + '=' * (-len(cursor) % 4)))
            if not isinstance(position, list) or len(position) != 2 or not all(isinstance(v, str) for v in position):
                raise ValueError()
    except (ValueError, TypeError, binascii.Error, UnicodeDecodeError):
        return JSONResponse({'error': 'Invalid pagination: limit must be 1–200 and cursor must come from the previous page.'}, status_code=400)
    watched_param = request.query_params.get("watched")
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
        f"SELECT {', '.join('v.' + c for c in _VIDEO_COLUMNS)}, "
        f"COALESCE(cr.unlisted, 0), {_HAS_SUMMARY_SQL} "
        "FROM videos v LEFT JOIN creators cr ON cr.platform = v.platform AND cr.name = v.user"
    )
    conditions = ["v.playback_skipped = 0"]
    params: list = []
    if watched_param is not None:
        conditions.append("v.watched = ?")
        params.append(1 if watched_param == "true" else 0)
    if request.query_params.get("needs_review") == "true":
        conditions.append("(v.watched = 0 OR v.interest_score IS NULL)")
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
    if request.query_params.get("has_summary") == "true":
        conditions.append(_HAS_SUMMARY_SQL)
    if label_param:
        # labels is a comma-joined string (e.g. "ai_tech,programming") — match
        # label_param as one of the comma-separated entries, not a substring
        # of a different label name.
        conditions.append("instr(',' || v.labels || ',', ?) > 0")
        params.append(f",{label_param},")
    ai_label = request.query_params.get('ai_label', '').strip().casefold()
    if ai_label:
        conditions.append("""EXISTS (
            SELECT 1 FROM active_summary_tags AS s, json_each(s.tags) AS tag
            WHERE s.video_id = v.id AND s.status IN ('ready','classified') AND CASEFOLD(tag.value) = ?
        )""")
        params.append(ai_label)
    if search:
        conditions.append("""(INSTR(CASEFOLD(v.title), ?) > 0
            OR INSTR(CASEFOLD(v.user), ?) > 0
            OR EXISTS (
                SELECT 1 FROM active_summary_tags AS s, json_each(s.tags) AS tag
                WHERE s.video_id = v.id AND s.status IN ('ready','classified')
                  AND INSTR(CASEFOLD(tag.value), ?) > 0
            ))""")
        params.extend([search, search, search])
    if recommended:
        conditions.extend(["v.interest_score IS NULL", "v.watched = 0"])
    if position:
        conditions.append("(COALESCE(v.published_at, ''), v.id) < (?, ?)")
        params.extend(position)
    if conditions:
        query += " WHERE " + " AND ".join(conditions)
    conn = _db()
    conn.create_function('CASEFOLD', 1, lambda value: (value or '').casefold(), deterministic=True)
    reasons = {}
    if recommended:
        started = time.monotonic()
        page_limit = page_limit or 50
        try:
            conn.execute("BEGIN")
            reasons = dict(recommendations.select_picks(conn, query, params, page_limit))
            placeholders = ','.join('?' for _ in reasons)
            by_id = {row[0]: row for row in conn.execute(
                query + f" AND v.id IN ({placeholders})", [*params, *reasons])}
            rows = [by_id[vid] for vid in reasons]
        except Exception:
            conn.close()
            raise
        _log.info("For You picks=%d elapsed_ms=%.1f", len(rows), (time.monotonic()-started)*1000)
    else:
        query += " ORDER BY COALESCE(v.published_at, '') DESC, v.id DESC"
        if page_limit is not None:
            query += ' LIMIT ?'
            params.append(page_limit + 1)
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

    videos = [dict(zip(_VIDEO_COLUMNS + ["unlisted", "has_summary"], row)) for row in rows]
    for v in videos:
        if recommended:
            v["reason"] = reasons[v["id"]]
        v["watched"] = bool(v["watched"])
        v["starred"] = bool(v["starred"])
        v["watch_later"] = bool(v["watch_later"])
        v["unlisted"] = bool(v["unlisted"])
        v["has_summary"] = bool(v["has_summary"])
        v["labels"] = v["labels"].split(",") if v["labels"] else []

    label_categories = sorted({label for group in label_groups for label in group.split(",") if label})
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
    return await asyncio.to_thread(_list_videos, request, True)


@route("/api/interactions", methods=["POST"])
async def api_interactions(request: Request) -> Response:
    body = await request.json()
    events = body.get("events") if isinstance(body, dict) else None
    if not isinstance(events, list) or not 1 <= len(events) <= 100:
        return JSONResponse({"error": "Invalid batch"}, status_code=400)
    rows = []
    for event in events:
        if (not isinstance(event, dict) or event.get("type") not in ("impression", "play_start")
                or event.get("feed") not in ("latest", "for_you")
                or type(event.get("position")) is not int or not 1 <= event["position"] <= 1000000
                or not isinstance(event.get("id"), str)):
            return JSONResponse({"error": "Invalid interaction"}, status_code=400)
        rows.append((event["type"], event["feed"], event["position"],
                     "local-v1" if event["feed"] == "for_you" else None, event["id"]))
    return await asyncio.to_thread(_record_events, rows)


def _record_events(rows):
    conn = _db()
    try:
        with conn:
            conn.executemany("""
                INSERT INTO video_interactions(video_id,event_type,feed_type,position,recommendation_version)
                SELECT id,?,?,?,? FROM videos WHERE id = ?
            """, rows)
    finally:
        conn.close()
    return JSONResponse({"ok": True})


@route("/api/videos/{video_id}/skip_playback", methods=["POST"])
async def api_skip_playback(request: Request) -> Response:
    """Exclude a playback skip from recommendation feedback without changing its rating."""
    video_id = request.path_params["video_id"]
    return await asyncio.to_thread(_skip_video, video_id)


def _skip_video(video_id):
    conn = _db()
    try:
        with conn:
            updated = conn.execute("UPDATE videos SET playback_skipped = 1 WHERE id = ?", (video_id,))
            if not updated.rowcount:
                return JSONResponse({"error": "Unknown video."}, status_code=404)
            conn.execute("INSERT INTO video_interactions(video_id,event_type) VALUES (?, 'skip_playback')", (video_id,))
    finally:
        conn.close()
    return JSONResponse({"ok": True})


@route("/api/videos/{video_id}/play_completed", methods=["POST"])
def api_play_completed(request: Request) -> Response:
    video_id = request.path_params["video_id"]
    conn = _db()
    try:
        with conn:
            updated = conn.execute(
                "UPDATE videos SET play_count = play_count + 1 WHERE id = ? AND playback_skipped = 0",
                (video_id,),
            )
            if updated.rowcount:
                conn.execute("INSERT INTO video_interactions(video_id,event_type) VALUES (?, 'play_completed')", (video_id,))
    finally:
        conn.close()
    return JSONResponse({"ok": True})


@route("/api/videos/{video_id}/watched", methods=["POST"])
async def api_toggle_watched(request: Request) -> Response:
    video_id = request.path_params["video_id"]
    body = await request.json()
    watched = bool(body.get("watched", True))
    return await asyncio.to_thread(_set_watched, video_id, watched)


def _set_watched(video_id, watched):
    conn = _db()
    conn.execute("UPDATE videos SET watched = ? WHERE id = ?", (1 if watched else 0, video_id))
    conn.commit()
    conn.close()
    return JSONResponse({"ok": True})


def _save_feedback(video_id, field, value, event, exposure=None, labels=None):
    feed = position = version = None
    if isinstance(exposure, dict) and exposure.get("id") == video_id:
        if (exposure.get("feed") in ("latest", "for_you")
                and type(exposure.get("position")) is int and 1 <= exposure["position"] <= 1000000):
            feed, position = exposure["feed"], exposure["position"]
            version = "local-v1" if feed == "for_you" else None
    conn = _db()
    try:
        with conn:
            updated = conn.execute(f"UPDATE videos SET {field} = ? WHERE id = ?", (value, video_id))
            if not updated.rowcount:
                return JSONResponse({"error": "Unknown video."}, status_code=404)
            if labels is not None:
                conn.execute("UPDATE videos SET labels = ? WHERE id = ?", (labels, video_id))
            conn.execute("""
                INSERT INTO video_interactions(video_id,event_type,value,feed_type,position,recommendation_version)
                VALUES (?,?,?,?,?,?)
            """, (video_id, event, value, feed, position, version))
    finally:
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
    return await asyncio.to_thread(_save_feedback, video_id, "starred", starred, "starred")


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
    return await asyncio.to_thread(_save_feedback, video_id, "watch_later", watch_later, "watch_later")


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
    event = "rating" if score is not None else "rating_cleared"
    labels = None
    if "labels" in body:
        items = body["labels"]
        if not isinstance(items, list) or any(not isinstance(t, str) or "," in t or "，" in t for t in items):
            return JSONResponse({"error": "Expected a list of individual tags."}, status_code=400)
        labels = ",".join(dict.fromkeys(t.strip() for t in items if t.strip()))
    return await asyncio.to_thread(_save_feedback, video_id, "interest_score", score, event, body.get("exposure"), labels)


@route("/api/videos/{video_id}/ai-tag", methods=["POST"])
async def api_ai_tag(request: Request) -> Response:
    video_id = request.path_params["video_id"]
    body = await request.json()
    tag, enabled = body.get("tag"), body.get("enabled")
    if not isinstance(tag, str) or not isinstance(enabled, bool):
        return JSONResponse({"error": "Expected tag and enabled."}, status_code=400)
    return await asyncio.to_thread(_set_ai_tag, video_id, tag, enabled)


def _set_ai_tag(video_id, tag, enabled):
    conn = _db()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("""
                SELECT tags, disabled_tags FROM video_summaries
                WHERE video_id = ? AND status IN ('ready', 'classified')
            """, (video_id,)).fetchone()
            if not row or tag not in json.loads(row[0] or "[]"):
                return JSONResponse({"error": "Unknown AI tag."}, status_code=404)
            disabled = set(json.loads(row[1]))
            if enabled:
                disabled.discard(tag)
            else:
                disabled.add(tag)
            conn.execute("UPDATE video_summaries SET disabled_tags = ? WHERE video_id = ?",
                         (json.dumps(sorted(disabled)), video_id))
    finally:
        conn.close()
    return JSONResponse({"ok": True})


@route("/api/videos/{video_id}/labels", methods=["POST"])
async def api_set_labels(request: Request) -> Response:
    return JSONResponse({"error": "Save personal tags with the video score."}, status_code=403)


_creator_removals: dict[str, dict] = {}


async def _remove_creator(job_id: str, video_id: str, platform: str, creator: str) -> None:
    job = _creator_removals[job_id]
    try:
        tool = "youtube_unsubscribe" if platform == "youtube" else "douyin_unfollow_creator"
        try:
            result = await call_tool(tool, video_id=video_id)
        except ToolUnavailable as exc:
            result = {"error": str(exc)}

        deleted = await asyncio.to_thread(common.block_creator, platform, creator, video_id)
        job.update(status="done", live_unfollowed=bool(result.get("ok")),
                   live_error=result.get("error"), videos_deleted=deleted)
        _log.info("Creator removal finished on %s (live_confirmed=%s)", platform, job["live_unfollowed"])
    except Exception:
        _log.exception("Creator removal failed on %s", platform)
        job.update(status="failed", error="Could not complete the removal. Check your platform account before retrying.")
    finally:
        asyncio.get_running_loop().call_later(600, _creator_removals.pop, job_id, None)


def _video_row(query, video_id):
    with closing(_db()) as conn:
        return conn.execute(query, (video_id,)).fetchone()


@route("/api/videos/{video_id}/unfollow_creator", methods=["POST"])
async def api_unfollow_creator(request: Request) -> Response:
    """Queue account-level removal followed by the local purge."""
    video_id = request.path_params["video_id"]
    row = await asyncio.to_thread(_video_row, "SELECT platform, creator_id FROM videos WHERE id=?", video_id)
    if not row:
        return JSONResponse({"error": "Unknown video"}, status_code=404)
    platform, creator = row
    key = (platform, creator, None if creator else video_id)

    for job_id, job in _creator_removals.items():
        if job["status"] == "pending" and job["creator"] == key:
            return JSONResponse({"job_id": job_id}, status_code=202)

    job_id = uuid.uuid4().hex
    _creator_removals[job_id] = {"status": "pending", "creator": key}
    return JSONResponse(
        {"job_id": job_id}, status_code=202,
        background=BackgroundTask(_remove_creator, job_id, video_id, platform, creator),
    )


@route("/api/creator_removals/{job_id}", methods=["GET"])
async def api_creator_removal_status(request: Request) -> Response:
    job = _creator_removals.get(request.path_params["job_id"])
    if job is None:
        return JSONResponse({"error": "Removal status is unavailable."}, status_code=404)
    return JSONResponse({key: value for key, value in job.items() if key != "creator"},
                        headers={"Cache-Control": "no-store"})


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
    return await asyncio.to_thread(_set_unlisted, platform, name, unlisted)


def _set_unlisted(platform, name, unlisted):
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
def api_creators(request: Request) -> Response:
    platform_param = request.query_params.get("platform")
    conn = _db()
    # Counts of videos still needing review come from one grouped pass, joined to
    # creators. This used to be a correlated COUNT(*) per creator, i.e. a
    # full videos scan for each of them (~155 ms at 193 creators x 2.5k
    # videos, measured 2026-10-10) — and the UI reloads this list after
    # every watched toggle.
    query = (
        "SELECT c.name, c.platform, c.avatar_url, c.unread_count, c.unlisted, "
        "COALESCE(u.n, 0) AS unwatched_synced "
        "FROM creators c LEFT JOIN ("
        "SELECT user, platform, COUNT(*) AS n FROM videos "
        "WHERE (watched = 0 OR interest_score IS NULL) AND playback_skipped = 0 "
        "GROUP BY user, platform"
        ") u ON u.user = c.name AND u.platform = c.platform"
    )
    params: list = []
    if platform_param:
        query += " WHERE c.platform = ?"
        params.append(platform_param)
    # Unlisted creators sort after listed ones (c.unlisted ASC: 0s first),
    # sorting by the number of videos needing review and then by name.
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
    row = await asyncio.to_thread(_video_row, "SELECT play_url FROM videos WHERE id=?", video_id)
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
    sync_state.sync_jobs.run(lambda: _perform_sync(label_prefix, runtime.SYNC_LIMIT),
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
                sync_state.sync_update(platform, running=True, queued=False,
                    started_at=datetime.datetime.now(datetime.timezone.utc).isoformat(), error='')
                resp = client.post(f"{_BASE_URL}{path}?limit={limit}")
                resp.raise_for_status()
                result = resp.json()
                sync_state.sync_update(platform, running=False,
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
                sync_state.sync_update(label.lower(), running=False, ok=False, new=None, fetched=None, total_in_db=None,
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
        next_run = sync_state.next_sync_time(now)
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


def _local_comment_request(request):
    """Use the shared host key only for direct, same-origin requests from this machine."""
    headers = request.headers
    host = headers.get("host", "").lower()
    if not request.client or request.client.host not in ("127.0.0.1", "::1"):
        return False
    if host not in {f"{name}:{runtime.PORT}" for name in ("localhost", "127.0.0.1", "[::1]")}:
        return False
    if any(name.startswith("x-forwarded-") or name in ("forwarded", "x-real-ip", "via") for name in headers):
        return False
    if headers.get("x-myfollows-comments") != "1" or headers.get("sec-fetch-site", "same-origin") != "same-origin":
        return False
    origin = headers.get("origin")
    return (request.method == "GET" and origin is None) or origin == f"http://{host}"


def _comment_key(request):
    if _local_comment_request(request):
        return common.posting_key()
    key = request.headers.get("X-Comment-Key")
    return key if common.comment_access(key) else None


@route("/api/videos/{video_id}/comments", methods=["GET", "POST"])
async def video_comments(request: Request) -> Response:
    vid = request.path_params["video_id"]
    posting = request.method == "POST"
    args = {}
    if posting:
        key = await asyncio.to_thread(_comment_key, request)
        if not key:
            return JSONResponse({"error": "Check your posting key."}, status_code=403)
        body = await request.json()
        text = body.get("text") if isinstance(body, dict) else None
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 500:
            return JSONResponse({"error": "Enter 1–500 characters."}, status_code=400)
        args = {"text": text.strip(), "key": key}
    video = await asyncio.to_thread(_video_row, "SELECT platform,title FROM videos WHERE id=?", vid)
    if not video:
        return JSONResponse({"error": "Unknown video."}, status_code=404)
    platform, title = video
    result = await call_tool("video_comments", platform=platform, video_id=vid, **args)
    if not posting:
        result["requires_key"] = not _local_comment_request(request)
    if posting and result.get("posted"):
        await asyncio.to_thread(comments.remember, vid, platform, title, result["posted"])
    return JSONResponse(result, status_code=502 if "error" in result else 200)


@route("/api/replies", methods=["GET", "POST"])
async def reply_inbox(request: Request) -> Response:
    if not await asyncio.to_thread(_comment_key, request):
        return JSONResponse({"error": "Enter your posting key."}, status_code=403)
    if request.method == "POST":
        ids = (await request.json()).get("seen")
        if not isinstance(ids, list) or len(ids) > 100 or not all(type(i) is int for i in ids):
            return JSONResponse({"error": "Invalid reply list."}, status_code=400)
        await asyncio.to_thread(_mark_seen, ids)
    return JSONResponse(await asyncio.to_thread(comments.inbox), headers={"Cache-Control": "no-store"})


def _mark_seen(ids):
    with closing(_db()) as conn, conn:
        conn.executemany("UPDATE comment_replies SET seen=1 WHERE rowid=?", [(i,) for i in ids])


@route("/api/videos/{video_id}/summary", methods=["GET"])
def api_summary(request: Request) -> Response:
    return JSONResponse(summaries.get_summary(request.path_params["video_id"]))


@route("/api/videos/{video_id}/summary/retry", methods=["POST"])
def retry_summary(request: Request) -> Response:
    if not runtime.SUMMARY_ENABLED:
        return JSONResponse({"error": "AI summaries are disabled."}, status_code=409)
    conn = _db()
    try:
        with conn:
            result = conn.execute("""
                UPDATE video_summaries SET status='pending', attempts=0, retry_at=0
                WHERE video_id=? AND status IN ('failed','unavailable','classified')
            """, (request.path_params["video_id"],))
        return JSONResponse({"queued": bool(result.rowcount)}, status_code=202 if result.rowcount else 409)
    finally:
        conn.close()


@route("/api/summaries/status", methods=["GET"])
async def summary_status(request: Request) -> Response:
    data = await asyncio.to_thread(summaries.dashboard)
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


@route("/api/summaries/backfill", methods=["POST"])
def api_summary_backfill(request: Request) -> Response:
    if not runtime.SUMMARY_ENABLED:
        return JSONResponse({"error": "AI summaries are disabled."}, status_code=409)
    return JSONResponse({"queued": summaries.queue_backfill()}, status_code=202)


@route("/health", methods=["GET"])
async def health(request: Request) -> Response:
    return JSONResponse({"status": "ok"})


app = Starlette(routes=routes, exception_handlers={ToolUnavailable: tool_error})


if __name__ == "__main__":
    runtime.configure_logging()
    common.initialize_database()
    common.posting_key()
    threading.Thread(target=comments.worker, args=(call_tool,), daemon=True, name="replies").start()
    _log.info("Application started")
    threading.Thread(target=_scheduled_sync_loop, daemon=True).start()
    if runtime.SUMMARY_ENABLED:
        summaries.close_legacy_retries()
        threading.Thread(target=summaries.run_worker, args=(call_tool,), daemon=True,
                         name="myfollows-summary").start()
    uvicorn.run(app, host="0.0.0.0", port=runtime.PORT)
