"""Compare top-five ratings on fixed random splits without writing to the app DB."""
from contextlib import closing
from pathlib import Path
import random
import sqlite3
from statistics import mean
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/web"))
import recommendations
import runtime


def evaluate(rows):
    scores = {row[0]: row[-1] for row in rows}
    print(f"{len(scores)} eligible ratings. Mean stars for the first five held-out items")
    print("Scope      Latest  For You   Splits")
    for platform in ("all", "youtube", "douyin"):
        latest, personalized = [], []
        for seed in range(100):
            test = set(random.Random(seed).sample(list(scores), len(scores) // 5))
            history = [row[1:] for row in rows if row[0] not in test]
            candidates = [row[:-1] for row in rows if row[0] in test and platform in ("all", row[1])]
            if len(candidates) < 5:
                continue
            latest.append(mean(scores[row[0]] for row in candidates[:5]))
            picks = recommendations.rank(history, candidates, 5)
            personalized.append(mean(scores[key] for key, _ in picks))
        if latest:
            print(f"{platform:8} {mean(latest):8.3f} {mean(personalized):8.3f} {len(latest):7}")
        else:
            print(f"{platform:8} Insufficient ratings")


if __name__ == '__main__':
    uri = runtime.configured_db_path().resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        evaluate(db.execute("""
            SELECT v.id, v.platform, v.user, v.title, v.labels, s.tags, s.source, f.interest_score
            FROM videos v JOIN recommendation_feedback f ON f.video_id = v.id
            LEFT JOIN active_summary_tags s ON s.video_id=v.id AND s.status IN ('ready','classified')
            WHERE f.interest_score BETWEEN 1 AND 5
            ORDER BY COALESCE(v.published_at, '') DESC, v.id DESC
        """).fetchall())
