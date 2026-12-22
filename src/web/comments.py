"""Persistent inbox for confirmed top-level posts, shared by this single-user app."""
import asyncio
from contextlib import closing
import logging
import sqlite3
import time

import common

_log = logging.getLogger(__name__)


def inbox():
    with closing(common._db()) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("""
            SELECT r.rowid AS number,r.author,r.body,r.seen,t.body AS original,
                   t.platform,t.video_id,t.parent,t.title
            FROM comment_replies r JOIN comment_threads t ON t.id=r.thread
            ORDER BY r.seen, r.rowid DESC LIMIT 100
        """)
        items = [dict(r) for r in rows]
        tracked, errors = db.execute("SELECT count(*),sum(failed) FROM comment_threads").fetchone()
        return {"items": items, "tracked": tracked, "errors": errors or 0}


def remember(video_id, platform, title, posted):
    with closing(common._db()) as db, db:
        db.execute("""
            INSERT OR IGNORE INTO comment_threads(video_id,platform,title,parent,body,next_check)
            VALUES (?,?,?,?,?,?)
        """, (video_id, platform, title, posted["id"], posted["text"], int(time.time()) + 60))


async def check_one(call_tool):
    now = int(time.time())
    with closing(common._db()) as db, db:
        row = db.execute("""
            SELECT id,platform,video_id,parent FROM comment_threads
            WHERE next_check<=? ORDER BY next_check LIMIT 1
        """, (now,)).fetchone()
        if not row:
            return
        thread, platform, video_id, parent = row
        db.execute("UPDATE comment_threads SET next_check=?,failed=1 WHERE id=?", (now + 900, thread))
    result = await call_tool("video_comments", platform=platform, video_id=video_id, parent=parent)
    if "comments" not in result:
        _log.warning("Reply check unavailable platform=%s", platform)
        return
    with closing(common._db()) as db, db:
        changed = db.executemany("""
            INSERT OR IGNORE INTO comment_replies(thread,remote_id,author,body)
            VALUES (?,?,?,?)
        """, [(thread, r["id"], r.get("author") or "", r["text"])
              for r in result["comments"] if r.get("id") and r["id"] != parent])
        db.execute("UPDATE comment_threads SET failed=0 WHERE id=?", (thread,))
        _log.info("Reply check platform=%s new=%d", platform, changed.rowcount)


def worker(call_tool):
    while True:
        time.sleep(60)
        try:
            asyncio.run(check_one(call_tool))
        except Exception as exc:
            _log.warning("Reply poll failed (%s)", type(exc).__name__)
