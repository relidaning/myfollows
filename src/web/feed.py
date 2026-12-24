"""Feed filters, cursor pagination and recommendation selection."""
import base64
import binascii
import json
import logging
import time

from common import _VIDEO_COLUMNS
import recommendations

_log = logging.getLogger(__name__)
_HAS_SUMMARY_SQL = (
    "EXISTS (SELECT 1 FROM video_summaries AS s "
    "WHERE s.video_id = v.id AND s.status = 'ready' AND s.summary <> '')"
)


class InvalidPagination(ValueError):
    pass


def list_videos(conn, params_in, recommended=False):
    page_limit = params_in.get('limit')
    cursor = params_in.get('cursor')
    search = params_in.get('q', '').strip().casefold()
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
        raise InvalidPagination("Invalid pagination: limit must be 1–200 and cursor must come from the previous page.") from None
    watched_param = params_in.get("watched")
    user_param = params_in.get("user")
    platform_param = params_in.get("platform")
    label_param = params_in.get("label")
    starred_param = params_in.get("starred")
    watch_later_param = params_in.get("watch_later")
    show_unlisted = params_in.get("show_unlisted") == "true"

    # LEFT JOIN creators to know whether this video's creator is unlisted —
    # unlisted is a creator-level flag (see /api/creators/unlist), not a
    # videos column, so it isn't in _VIDEO_COLUMNS.
    history = not recommended and params_in.get("history") == "true"
    extra = ", plays.last_played" if history else ""
    query = (
        f"SELECT {', '.join('v.' + c for c in _VIDEO_COLUMNS)}, "
        f"COALESCE(cr.unlisted, 0), {_HAS_SUMMARY_SQL}{extra} "
        "FROM videos v LEFT JOIN creators cr ON cr.platform = v.platform AND cr.name = v.user"
    )
    sort_key = "COALESCE(v.published_at, '')"
    if history:
        query += """ JOIN (
            SELECT video_id, MAX(created_at) AS last_played
            FROM video_interactions WHERE event_type = 'play_start' GROUP BY video_id
        ) AS plays ON plays.video_id = v.id"""
        sort_key = "plays.last_played"
    conditions = ["v.playback_skipped = 0"]
    params: list = []
    if watched_param is not None:
        conditions.append("v.watched = ?")
        params.append(1 if watched_param == "true" else 0)
    if params_in.get("needs_review") == "true":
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
    if params_in.get("has_summary") == "true":
        conditions.append(_HAS_SUMMARY_SQL)
    if label_param:
        # labels is a comma-joined string (e.g. "ai_tech,programming") — match
        # label_param as one of the comma-separated entries, not a substring
        # of a different label name.
        conditions.append("instr(',' || v.labels || ',', ?) > 0")
        params.append(f",{label_param},")
    ai_label = params_in.get('ai_label', '').strip().casefold()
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
        conditions.append(f"({sort_key}, v.id) < (?, ?)")
        params.extend(position)
    if conditions:
        query += " WHERE " + " AND ".join(conditions)
    conn.create_function('CASEFOLD', 1, lambda value: (value or '').casefold(), deterministic=True)
    reasons = {}
    if recommended:
        started = time.monotonic()
        page_limit = page_limit or 50
        conn.execute("BEGIN")
        reasons = dict(recommendations.select_picks(conn, query, params, page_limit))
        placeholders = ','.join('?' for _ in reasons)
        by_id = {row[0]: row for row in conn.execute(
            query + f" AND v.id IN ({placeholders})", [*params, *reasons])}
        rows = [by_id[vid] for vid in reasons]
        _log.info("For You picks=%d elapsed_ms=%.1f", len(rows), (time.monotonic()-started)*1000)
    else:
        query += f" ORDER BY {sort_key} DESC, v.id DESC"
        if page_limit is not None:
            query += ' LIMIT ?'
            params.append(page_limit + 1)
        rows = conn.execute(query, params).fetchall()
    has_more = page_limit is not None and len(rows) > page_limit
    if page_limit is not None:
        rows = rows[:page_limit]
    metadata = {}
    if not position or params_in.get("metadata") != "false":
        metadata["users"] = [row[0] for row in conn.execute("SELECT DISTINCT user FROM videos ORDER BY user")]
        groups = conn.execute("SELECT DISTINCT labels FROM videos WHERE labels IS NOT NULL AND labels != ''")
        metadata["label_categories"] = sorted({tag for group, in groups for tag in group.split(",") if tag})

    columns = _VIDEO_COLUMNS + ["unlisted", "has_summary"]
    if history:
        columns.append("last_played")
    videos = [dict(zip(columns, row)) for row in rows]
    for v in videos:
        if recommended:
            v["reason"] = reasons[v["id"]]
        v["watched"] = bool(v["watched"])
        v["starred"] = bool(v["starred"])
        v["watch_later"] = bool(v["watch_later"])
        v["unlisted"] = bool(v["unlisted"])
        v["has_summary"] = bool(v["has_summary"])
        v["labels"] = v["labels"].split(",") if v["labels"] else []

    payload = {"videos": videos, **metadata}
    if page_limit is not None:
        next_cursor = None
        if has_more and videos:
            last = videos[-1]
            next_cursor = base64.urlsafe_b64encode(json.dumps([last['last_played' if history else 'published_at'] or '', last['id']]).encode()).decode().rstrip('=')
        payload.update(has_more=has_more, next_cursor=next_cursor)
    return payload
