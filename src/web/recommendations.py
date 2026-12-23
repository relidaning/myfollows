"""Local single-user ranking. Inputs are newest first, including for ties."""
from collections import Counter
import json
import re

WEIGHT = {1: -1, 2: -.5, 3: 0, 4: .5, 5: 1}
WORDS = re.compile(r'[a-z0-9]{3,}|[\u3400-\u9fff]+')


def features(title, labels, tags):
    terms = set()
    for word in WORDS.findall((title or '').casefold()[:400]):
        if word.isascii():
            terms.add(word)
        else:
            terms.update(word[i:i+2] for i in range(len(word)-1))
    categories = set(filter(None, (labels or '').split(',')))
    topics = {tag.casefold() for tag in json.loads(tags or '[]') if isinstance(tag, str)}
    return terms, categories, topics


def tag_confidence(source):
    return {'title': .25, 'description': .6, 'captions': .9}.get(source, 1)


def rank(history, candidates, limit):
    """Shrink sparse estimates toward the neutral three-star score. Missing features add zero."""
    if not history:
        return [(row[0], 'Latest') for row in candidates[:limit]]
    total, count = Counter(), Counter()
    for platform, creator, title, labels, tags, source, rating in history:
        keys = features(title, labels, tags) + ({(platform, creator)},)
        for group, values in enumerate(keys):
            for key in values:
                total[group, key] += WEIGHT[rating] * (tag_confidence(source) if group == 2 else 1)
                count[group, key] += 1

    def signal(group, values):
        matches = [(group, key) for key in sorted(values) if (group, key) in count
                   and (group != 0 or count[group, key] < len(history) * .5)]
        return sum(total[k] / (count[k] + 4) for k in matches) / max(1, len(matches))

    reasons = ('Similar titles', 'Related category', 'Related tags', 'Creator you like')
    pool = []
    for index, (vid, platform, creator, title, labels, tags, source) in enumerate(candidates):
        author = (platform, creator)
        groups = features(title, labels, tags) + ({author},)
        parts = [w * signal(i, values) for i, (values, w) in
                 enumerate(zip(groups, (.35, .2, .1 * tag_confidence(source), .35)))]
        reason = reasons[parts.index(max(parts))] if max(parts) > 0 else 'Explore'
        score = sum(parts) + .06 / (1 + index / 100)
        pool.append((score, vid, author, reason))

    # Penalize repeated creators and reserve every tenth slot for discovery.
    seen = Counter()
    picks = []
    while pool and len(picks) < limit:
        explore = len(picks) % 10 == 9
        if explore:
            index = next((i for i, item in enumerate(pool) if not seen[item[2]]), 0)
        else:
            index = max(range(len(pool)), key=lambda i: pool[i][0] - .09 * seen[pool[i][2]])
        _, vid, author, reason = pool.pop(index)
        seen[author] += 1
        picks.append((vid, 'Explore' if explore else reason))
    return picks


def select_picks(conn, query, params, limit):
    history = conn.execute("""
        SELECT f.platform, f.creator, v.title, v.labels, s.tags, s.source, f.interest_score
        FROM recommendation_feedback f JOIN videos v ON v.id = f.video_id
        LEFT JOIN active_summary_tags s ON s.video_id=f.video_id AND s.status IN ('ready','classified')
        WHERE f.interest_score BETWEEN 1 AND 5
    """).fetchall()
    candidates = conn.execute(f"""
        SELECT c.id, c.platform, c.user, c.title, c.labels, s.tags, s.source
        FROM ({query}) c LEFT JOIN active_summary_tags s
        ON s.video_id = c.id AND s.status IN ('ready','classified')
        ORDER BY COALESCE(c.published_at, '') DESC, c.id DESC
    """, params).fetchall()
    return rank(history, candidates, limit)
