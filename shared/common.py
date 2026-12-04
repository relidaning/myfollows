"""Shared config, SQLite store, and upsert helpers used by both server.py
(Douyin) and youtube.py. Split out to avoid a circular import between the
two platform modules — server.py wires MCP tools/routes for both, so it
must import youtube.py, which in turn needs the DB helpers here.
"""

import datetime
import os
import sqlite3
from typing import Optional

DATA_DIR = os.getenv("DATA_DIR", "/data")
DB_PATH = os.path.join(DATA_DIR, "videos.db")

DOUYIN_STORAGE_STATE_PATH = os.path.join(DATA_DIR, "storage_state.json")
YOUTUBE_STORAGE_STATE_PATH = os.path.join(DATA_DIR, "youtube_storage_state.json")
QR_IMAGE_PATH = os.path.join(DATA_DIR, "qrcode.png")

os.makedirs(DATA_DIR, exist_ok=True)

_VIDEO_COLUMNS = [
    "id", "platform", "url", "title", "user", "published_at", "content",
    "thumbnail_url", "play_url", "filtered_category", "watched", "fetched_at",
    "interest_score", "labels", "starred", "watch_later",
]

# Content filters (user preference, 2026-07-28): hide videos primarily about
# these topics from the default UI view. Keyword match on title+content,
# case-insensitive, applies across all platforms. Edit to add/remove categories.
FILTER_CATEGORIES: dict[str, list[str]] = {
    "drawing": ["绘画", "画画", "美术", "手绘", "素描", "水彩", "马克笔", "临摹", "画笔",
                "drawing tutorial", "painting tutorial", "sketch tutorial"],
    "gym": ["健身", "胸肌", "背肌", "腹肌", "深蹲", "卧推", "撸铁", "增肌", "训练动作",
            "workout", "gym "],
}


def _classify_filter(title: str, content: str) -> Optional[str]:
    text = f"{title} {content}".lower()
    for category, keywords in FILTER_CATEGORIES.items():
        for kw in keywords:
            if kw.lower() in text:
                return category
    return None


# Interest labels (user preference, 2026-07-29): unlike FILTER_CATEGORIES
# these don't hide anything — they're informational tags used to mark and
# later recommend videos. A video can match multiple categories (unlike
# _classify_filter's single-category early-return), so this returns a list.
LABEL_CATEGORIES: dict[str, list[str]] = {
    "ai_tech": ["人工智能", "大模型", "大语言模型", "chatgpt", "claude", "gpt-", "llm",
                "transformer", " ai ", "#ai", "ai泡沫", "ai agent", "科技新闻"],
    "programming": ["前端", "后端", "程序员", "算法", "leetcode", "数据结构", "编程",
                    "javascript", "python", " java", "代码", "开发工程师",
                    "postgres", "devops", "code review", "database", "software engineer"],
    "english_learning": ["英语", "雅思", "口语", "听力", "语法", "外教", "english learning",
                         "ielts", "b1 listening", "vocabulary"],
    "psychology": ["认知", "思维", "人生感悟", "心理", "情绪", "拖延", "自我提升", "本质"],
    "relationships": ["npd", "自恋型人格障碍", "有毒关系", "亲密关系", "回避型",
                      "toxic relationship", "narcissist"],
    "financial": ["股票", "财经", "经济", "债务", "投资", "基金", "通胀", "gdp",
                  "stock market", "economy", "隐性债务", "理财", "收入划分", "月入"],
    "math_science": ["数学", "数学思维", "科普", "物理", "化学", "天文学", "猜想", "math",
                     "science", "physics"],
    "explainer": ["讲解", "解读", "拆解", "原理", "是如何工作的", "how it works", "explained",
                  "深度解析", "全预览"],
    "fitness": ["hiit", "燃脂", "腹肌", "腹部训练", "核心力量", "瘦腰", "暴汗", "站立训练",
                "有氧运动"],
    "news": ["国际局势", "美军", "战争", "空袭", "反击", "military", "breaking news"],
    "relaxation": ["白噪音", "助眠", "雨声", "催眠", "解压", "white noise", "rain sounds",
                   "insomnia"],
}


def _classify_labels(title: str, content: str) -> list[str]:
    text = f"{title} {content}".lower()
    return [
        category
        for category, keywords in LABEL_CATEGORIES.items()
        if any(kw.lower() in text for kw in keywords)
    ]


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            _ensure_schema(conn)
    except Exception:
        conn.close()
        raise
    return conn


def _ensure_schema(conn: sqlite3.Connection) -> None:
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
            filtered_category TEXT,
            watched INTEGER NOT NULL DEFAULT 0,
            fetched_at TEXT,
            interest_score INTEGER,
            labels TEXT,
            starred INTEGER NOT NULL DEFAULT 0,
            watch_later INTEGER NOT NULL DEFAULT 0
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
    # Creators explicitly unfollowed through the app (see block_creator) —
    # separate from `creators`/`unlisted` because that row (and the videos
    # it owns) gets fully deleted on unfollow; this table is the only thing
    # left to remember "don't bring them back" by. upsert_creators/
    # upsert_videos consult it so a sync can't resurrect someone we've
    # unfollowed just because the real platform-side unfollow silently
    # failed (a known risk — see _unfollow_douyin_creator's docstring) and
    # they're technically still in the live follow list.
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
    video_cols = {row[1] for row in conn.execute("PRAGMA table_info(videos)")}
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
        category = _classify_filter(v.get("title", ""), v.get("content", ""))
        labels = ",".join(_classify_labels(v.get("title", ""), v.get("content", "")))
        conn.execute(
            "INSERT INTO videos "
            "(id, platform, url, title, user, published_at, content, thumbnail_url, play_url, filtered_category, watched, fetched_at, labels) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET "
            "play_url = COALESCE(NULLIF(excluded.play_url, ''), play_url), "
            "thumbnail_url = COALESCE(NULLIF(excluded.thumbnail_url, ''), thumbnail_url)",
            (
                v["id"], platform, v["url"], v["title"], v["user"], v["published_at"],
                v["content"], v.get("thumbnail_url", ""), v.get("play_url", ""), category, now, labels,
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


def block_creator(platform: str, name: str) -> int:
    """Marks a creator as unfollowed-by-the-app: records them in
    blocked_creators (so future syncs skip them even if the real platform
    unfollow failed — see the table's own docstring), then deletes their
    existing creators row and all their videos. Returns the number of
    videos deleted."""
    conn = _db()
    now = datetime.datetime.now().isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO blocked_creators (name, platform, blocked_at) VALUES (?, ?, ?) "
        "ON CONFLICT(platform, name) DO UPDATE SET blocked_at = excluded.blocked_at",
        (name, platform, now),
    )
    cur = conn.execute("DELETE FROM videos WHERE platform = ? AND user = ?", (platform, name))
    deleted = cur.rowcount
    conn.execute("DELETE FROM creators WHERE platform = ? AND name = ?", (platform, name))
    conn.commit()
    conn.close()
    return deleted
