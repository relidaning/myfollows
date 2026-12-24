"""Shared config, SQLite store, and upsert helpers used by both server.py
(Douyin) and youtube.py. Split out to avoid a circular import between the
two platform modules — server.py wires MCP tools/routes for both, so it
must import youtube.py, which in turn needs the DB helpers here.
"""

from contextlib import closing
import datetime
import json
import os
from pathlib import Path
import sqlite3
import secrets
import threading
from typing import Optional

import runtime

DB_PATH = runtime.configured_db_path()

_VIDEO_COLUMNS = [
    "id", "platform", "url", "title", "user", "published_at", "content",
    "thumbnail_url", "play_url", "watched", "fetched_at",
    "interest_score", "labels", "starred", "watch_later", "creator_id",
]


def summary_frame_times(duration_seconds: float) -> tuple[float, ...]:
    """Sample more of longer videos within a fixed frame budget."""
    if duration_seconds < 5 * 60:
        fractions = (0.12, 0.42, 0.72, 0.90)
        return tuple(duration_seconds * fraction for fraction in fractions)

    count = 6 if duration_seconds < 15 * 60 else 8
    start = 0.12 * duration_seconds
    step = 0.78 * duration_seconds / (count - 1)
    return tuple(start + index * step for index in range(count))


_schema_lock = threading.Lock()
_initialized_path = None


def initialize_database():
    """Serialize startup migrations across threads and both service processes."""
    global _initialized_path
    with _schema_lock:
        if _initialized_path == DB_PATH and DB_PATH.exists():
            return
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(DB_PATH, timeout=30)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            _ensure_schema(conn)
        _initialized_path = DB_PATH


def _db() -> sqlite3.Connection:
    # Scripts and imported ASGI apps can bypass the service entrypoints.
    if _initialized_path != DB_PATH or not DB_PATH.exists():
        initialize_database()
    return sqlite3.connect(DB_PATH)


def posting_key():
    """The web and media containers share the same private DB directory."""
    path = DB_PATH.parent / "comment-key"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as stream:
                stream.write(secrets.token_urlsafe(24) + "\n")
        except FileExistsError:
            pass
    return path.read_text().strip()


def comment_access(key):
    expected = posting_key()
    return bool(expected and key and secrets.compare_digest(expected.encode(), key.encode()))


def get_browser_session(platform: str) -> Optional[dict]:
    with closing(_db()) as conn:
        row = conn.execute(
            "SELECT state FROM browser_sessions WHERE platform = ?", (platform,)
        ).fetchone()
    return json.loads(row[0]) if row else None


def has_browser_session(platform: str) -> bool:
    with closing(_db()) as conn:
        return conn.execute(
            "SELECT 1 FROM browser_sessions WHERE platform = ?", (platform,)
        ).fetchone() is not None


def save_browser_session(platform: str, state: dict) -> None:
    with closing(_db()) as conn, conn:
        os.chmod(DB_PATH, 0o600)
        conn.execute(
            """INSERT INTO browser_sessions (platform, state) VALUES (?, ?)
               ON CONFLICT(platform) DO UPDATE SET state = excluded.state""",
            (platform, json.dumps(state)),
        )


def migrate_browser_sessions() -> list[str]:
    """Import legacy snapshots with the app stopped, then remove verified copies."""
    pending = []
    for platform, filename in (
        ("douyin", "storage_state.json"),
        ("youtube", "youtube_storage_state.json"),
    ):
        path = DB_PATH.parent / filename
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(state, dict) or not all(
                isinstance(state.get(key), list) for key in ("cookies", "origins")
            ):
                raise ValueError
        except FileNotFoundError:
            continue
        except ValueError:
            raise ValueError(f"Invalid browser storage state in {filename}") from None
        pending.append((platform, path, state))

    if not pending:
        return []

    with closing(_db()) as conn, conn:
        os.chmod(DB_PATH, 0o600)
        for platform, path, state in pending:
            conn.execute(
                "INSERT OR IGNORE INTO browser_sessions (platform, state) VALUES (?, ?)",
                (platform, json.dumps(state)),
            )
            stored, = conn.execute(
                "SELECT state FROM browser_sessions WHERE platform = ?", (platform,)
            ).fetchone()
            if json.loads(stored) != state:
                raise ValueError(f"Saved {platform} session differs from {path.name}")

    for _, path, _ in pending:
        path.unlink(missing_ok=True)
    return [platform for platform, _, _ in pending]


def _ensure_tag_preferences(conn):
    if not any(row[1] == "disabled_tags" for row in conn.execute("PRAGMA table_info(video_summaries)")):
        conn.execute("ALTER TABLE video_summaries ADD COLUMN disabled_tags TEXT NOT NULL DEFAULT '[]'")
        conn.execute("DROP VIEW IF EXISTS recommendation_feedback")
    conn.execute("""
        CREATE VIEW IF NOT EXISTS active_summary_tags AS
        SELECT video_id, status, source,
               CASE WHEN disabled_tags = '[]' THEN tags ELSE (
                   SELECT json_group_array(t.value) FROM json_each(s.tags) t
                   WHERE t.value NOT IN (SELECT value FROM json_each(s.disabled_tags))
               ) END AS tags
        FROM video_summaries s
    """)


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS browser_sessions (
            platform TEXT NOT NULL PRIMARY KEY CHECK (platform IN ('douyin', 'youtube')),
            state TEXT NOT NULL
        )
    """)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS videos (
            id TEXT PRIMARY KEY,
            platform TEXT NOT NULL DEFAULT 'douyin',
            url TEXT,
            title TEXT,
            user TEXT,
            published_at TEXT,
            content TEXT,
            thumbnail_url TEXT,
            play_url TEXT,
            watched INTEGER NOT NULL DEFAULT 0,
            fetched_at TEXT,
            interest_score INTEGER,
            labels TEXT,
            starred INTEGER NOT NULL DEFAULT 0,
            watch_later INTEGER NOT NULL DEFAULT 0,
            playback_skipped INTEGER NOT NULL DEFAULT 0,
            play_count INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS creators (
            name TEXT NOT NULL,
            platform TEXT NOT NULL DEFAULT 'douyin',
            avatar_url TEXT,
            unread_count INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT,
            unlisted INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (platform, name)
        )
        """
    )
    # Retain existing name-based blocks for compatibility with earlier databases.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS removal_blocks (
            platform TEXT, kind TEXT, target TEXT, PRIMARY KEY(platform, kind, target)
        )
    """)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS blocked_creators (
            name TEXT NOT NULL,
            platform TEXT NOT NULL,
            blocked_at TEXT,
            PRIMARY KEY (platform, name)
        )
        """
    )
    # CREATE TABLE IF NOT EXISTS doesn't add columns/change the PK of a table
    # created by an earlier schema version — migrate in place instead of
    # dropping data.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS video_summaries (
            video_id TEXT PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'pending',
            retry_at INTEGER NOT NULL DEFAULT 0,
            attempts INTEGER NOT NULL DEFAULT 0,
            source TEXT,
            summary TEXT,
            tags TEXT,
            model TEXT
        )
    """)
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS enqueue_video_summary AFTER INSERT ON videos
        BEGIN INSERT OR IGNORE INTO video_summaries(video_id) VALUES (NEW.id); END
    """)
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS delete_video_summary AFTER DELETE ON videos
        BEGIN DELETE FROM video_summaries WHERE video_id = OLD.id; END
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS video_summary_queue ON video_summaries(status, retry_at)
    """)
    # The insert trigger covers new videos. Seed legacy rows once at startup
    # so idle polling can start from the indexed queue.
    conn.execute("""
        INSERT INTO video_summaries(video_id, status)
        SELECT id, 'backfill' FROM videos v
        WHERE NOT EXISTS (SELECT 1 FROM video_summaries s WHERE s.video_id=v.id)
    """)
    _ensure_tag_preferences(conn)
    video_cols = {row[1] for row in conn.execute("PRAGMA table_info(videos)")}
    if "creator_id" not in video_cols:
        conn.execute("ALTER TABLE videos ADD COLUMN creator_id TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS videos_owner ON videos(platform,creator_id)")
    if "play_url" not in video_cols:
        conn.execute("ALTER TABLE videos ADD COLUMN play_url TEXT")
    if "platform" not in video_cols:
        conn.execute("ALTER TABLE videos ADD COLUMN platform TEXT NOT NULL DEFAULT 'douyin'")
    if "interest_score" not in video_cols:
        conn.execute("ALTER TABLE videos ADD COLUMN interest_score INTEGER")
    if "labels" not in video_cols:
        conn.execute("ALTER TABLE videos ADD COLUMN labels TEXT")
    if "starred" not in video_cols:
        conn.execute("ALTER TABLE videos ADD COLUMN starred INTEGER NOT NULL DEFAULT 0")
    if "watch_later" not in video_cols:
        conn.execute("ALTER TABLE videos ADD COLUMN watch_later INTEGER NOT NULL DEFAULT 0")

    if "playback_skipped" not in video_cols:
        conn.execute("ALTER TABLE videos ADD COLUMN playback_skipped INTEGER NOT NULL DEFAULT 0")
    if "play_count" not in video_cols:
        conn.execute("ALTER TABLE videos ADD COLUMN play_count INTEGER NOT NULL DEFAULT 0")
        conn.execute("DROP VIEW IF EXISTS recommendation_feedback")
    conn.execute("""
        CREATE VIEW IF NOT EXISTS recommendation_feedback AS
        SELECT v.id AS video_id, v.platform, v.user AS creator, v.interest_score,
               COALESCE(s.tags, '[]') AS tags, v.play_count
        FROM videos AS v
        LEFT JOIN active_summary_tags AS s ON s.video_id = v.id AND s.status = 'ready'
        WHERE v.playback_skipped = 0 AND v.interest_score IS NOT NULL
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS video_interactions (
            id INTEGER PRIMARY KEY,
            video_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            value INTEGER,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            feed_type TEXT,
            position INTEGER,
            recommendation_version TEXT
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS playback_history ON video_interactions(video_id, created_at)
        WHERE event_type = 'play_start'
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS comment_threads (
            id INTEGER PRIMARY KEY, video_id TEXT NOT NULL, platform TEXT NOT NULL,
            title TEXT, parent TEXT NOT NULL, body TEXT NOT NULL, next_check INTEGER NOT NULL,
            failed INTEGER NOT NULL DEFAULT 0, UNIQUE(platform,video_id,parent)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS comment_replies (
            thread INTEGER NOT NULL, remote_id TEXT NOT NULL, author TEXT, body TEXT NOT NULL,
            seen INTEGER NOT NULL DEFAULT 0, UNIQUE(thread,remote_id)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS feed_chronological
        ON videos(COALESCE(published_at, '') DESC, id DESC) WHERE playback_skipped = 0
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS videos_user ON videos(user)")
    conn.execute("""
        CREATE INDEX IF NOT EXISTS videos_labels ON videos(labels)
        WHERE labels IS NOT NULL AND labels != ''
    """)
    creator_info = list(conn.execute("PRAGMA table_info(creators)"))
    creator_cols = {row[1] for row in creator_info}
    key_columns = {row[1] for row in creator_info if row[5]}
    if key_columns != {"platform", "name"}:
        # Legacy tables used name alone, even in some builds with a platform column.
        conn.execute(
            """
            CREATE TABLE creators_new (
                name TEXT NOT NULL,
                platform TEXT NOT NULL DEFAULT 'douyin',
                avatar_url TEXT,
                unread_count INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT,
                unlisted INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (platform, name)
            )
            """
        )
        platform = "platform" if "platform" in creator_cols else "'douyin'"
        unlisted = "unlisted" if "unlisted" in creator_cols else "0"
        conn.execute(
            "INSERT INTO creators_new (name, platform, avatar_url, unread_count, updated_at, unlisted) "
            f"SELECT name, {platform}, avatar_url, unread_count, updated_at, {unlisted} FROM creators"
        )
        conn.execute("DROP TABLE creators")
        conn.execute("ALTER TABLE creators_new RENAME TO creators")
    elif "unlisted" not in creator_cols:
        conn.execute("ALTER TABLE creators ADD COLUMN unlisted INTEGER NOT NULL DEFAULT 0")


def upsert_videos(videos: list[dict], platform: str) -> tuple[int, int]:
    """Insert new videos; for ones already in the DB, backfill play_url/
    thumbnail_url if they were empty (covers rows synced before those fields
    existed) without touching watched state. Returns (new_count, total).

    Videos from a blocked creator (see block_creator) are silently dropped
    here rather than in the caller, so both platforms' sync paths get this
    for free."""
    conn = _db()
    # Serialize the blocklist check with writes from the web service.
    conn.execute("BEGIN IMMEDIATE")
    blocked = {
        row[0] for row in conn.execute("SELECT name FROM blocked_creators WHERE platform = ?", (platform,))
    }
    if blocked:
        videos = [v for v in videos if v["user"] not in blocked]
    targets = set(conn.execute("SELECT kind,target FROM removal_blocks WHERE platform=?", (platform,)))
    videos = [v for v in videos if ("video", v["id"]) not in targets
              and ("creator", v.get("creator_id")) not in targets]
    if not videos:
        total = conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0]
        conn.close()
        return 0, total

    ids = [v["id"] for v in videos]
    placeholders = ",".join("?" * len(ids))
    existing_ids = {
        row[0] for row in conn.execute(f"SELECT id FROM videos WHERE id IN ({placeholders})", ids)
    }

    now = datetime.datetime.now().isoformat(timespec="seconds")
    for v in videos:
        conn.execute(
            "INSERT INTO videos "
            "(id, platform, url, title, user, published_at, content, thumbnail_url, play_url, watched, fetched_at, creator_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET "
            "creator_id = COALESCE(NULLIF(excluded.creator_id, ''), creator_id), "
            "play_url = COALESCE(NULLIF(excluded.play_url, ''), play_url), "
            "thumbnail_url = COALESCE(NULLIF(excluded.thumbnail_url, ''), thumbnail_url)",
            (
                v["id"], platform, v["url"], v["title"], v["user"], v["published_at"],
                v["content"], v.get("thumbnail_url", ""), v.get("play_url", ""), now, v.get("creator_id") or None,
            ),
        )
    conn.commit()
    new_count = len(ids) - len(existing_ids)
    total = conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0]
    conn.close()
    return new_count, total


def upsert_creators(creators: list[dict], platform: str) -> None:
    """Upserts scraped/subscribed creators — skips anyone blocked (see
    block_creator) so a sync can't re-add a row we deliberately deleted."""
    if not creators:
        return
    conn = _db()
    # Serialize the blocklist check with writes from the web service.
    conn.execute("BEGIN IMMEDIATE")
    blocked = {
        row[0] for row in conn.execute("SELECT name FROM blocked_creators WHERE platform = ?", (platform,))
    }
    now = datetime.datetime.now().isoformat(timespec="seconds")
    for c in creators:
        if c["name"] in blocked:
            continue
        conn.execute(
            "INSERT INTO creators (name, platform, avatar_url, unread_count, updated_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(platform, name) DO UPDATE SET avatar_url=excluded.avatar_url, "
            "unread_count=excluded.unread_count, updated_at=excluded.updated_at",
            (c["name"], platform, c.get("avatar_url", ""), c.get("unread_count", 0), now),
        )
    conn.commit()
    conn.close()


def block_creator(platform, creator_id, video_id):
    """Keep ambiguous legacy rows, even if their display names match."""
    with closing(_db()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if creator_id:
            conn.execute("INSERT OR IGNORE INTO removal_blocks VALUES (?, 'creator', ?)",
                         (platform, creator_id))
            rows = conn.execute("SELECT id FROM videos WHERE platform=? AND creator_id=?",
                                (platform, creator_id))
            ids = [row[0] for row in rows]
        else:
            ids = [video_id]
        # A later scrape may be missing the channel ID.
        conn.executemany("INSERT OR IGNORE INTO removal_blocks VALUES (?, 'video', ?)",
                         [(platform, vid) for vid in ids])
        conn.executemany("DELETE FROM videos WHERE platform=? AND id=?",
                         [(platform, vid) for vid in ids])
        return len(ids)
