"""Local single-user ranking. Inputs are newest first, including for ties."""
from collections import Counter
from functools import lru_cache
import heapq
import json
import re

WEIGHT = {1: -1, 2: -.5, 3: 0, 4: .5, 5: 1}
WORDS = re.compile(r'[a-z0-9]{3,}|[\u3400-\u9fff]+')


@lru_cache(maxsize=4096)
def features(title, labels, tags):
    terms = set()
    for word in WORDS.findall((title or '').casefold()[:400]):
        if word.isascii():
            terms.add(word)
        else:
            terms.update(word[i:i+2] for i in range(len(word)-1))
    categories = set(filter(None, (labels or '').split(',')))
    topics = {tag.casefold() for tag in json.loads(tags or '[]') if isinstance(tag, str)}
    return frozenset(terms), frozenset(categories), frozenset(topics)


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
    # All videos from one creator share a penalty. Compete only the best
    # remaining video per creator, breaking ties by newest-first position.
    groups = {}
    for index, (score, _, author, _) in enumerate(pool):
        groups.setdefault(author, []).append((-score, index))
    for group in groups.values():
        heapq.heapify(group)
    heap = [(*group[0], 0) for group in groups.values()]
    heapq.heapify(heap)
    seen = Counter()
    selected = set()
    picks = []
    discovery = first_remaining = 0
    while len(picks) < min(limit, len(pool)):
        explore = len(picks) % 10 == 9
        if explore:
            while discovery < len(pool) and seen[pool[discovery][2]]:
                discovery += 1
            while first_remaining in selected:
                first_remaining += 1
            index = discovery if discovery < len(pool) else first_remaining
        else:
            _, index, applied = heapq.heappop(heap)
            if applied != seen[pool[index][2]]:
                continue
        _, vid, author, reason = pool[index]
        selected.add(index)
        seen[author] += 1
        group = groups[author]
        # Discovery can select a video below the head. Its old heap entry
        # must be invalidated even when the head itself did not change.
        while group and group[0][1] in selected:
            heapq.heappop(group)
        if group:
            negative_score, head = group[0]
            heapq.heappush(heap, (negative_score + .09 * seen[author], head, seen[author]))
        picks.append((vid, 'Explore' if explore else reason))
    return picks


def select_picks(conn, query, params, limit):
    history = conn.execute("""
        SELECT f.platform, f.creator, v.title, v.labels, s.tags, s.source, f.interest_score
        FROM recommendation_feedback f JOIN videos v ON v.id = f.video_id
        LEFT JOIN active_summary_tags s ON s.video_id=f.video_id AND s.status IN ('ready','classified')
        WHERE f.interest_score BETWEEN 1 AND 5
    """).fetchall()
    if not history:
        latest = conn.execute(f"""
            SELECT id FROM ({query})
            ORDER BY COALESCE(published_at, '') DESC, id DESC LIMIT ?
        """, [*params, limit])
        return [(vid, 'Latest') for vid, in latest]
    candidates = conn.execute(f"""
        SELECT c.id, c.platform, c.user, c.title, c.labels, s.tags, s.source
        FROM ({query}) c LEFT JOIN active_summary_tags s
        ON s.video_id = c.id AND s.status IN ('ready','classified')
        ORDER BY COALESCE(c.published_at, '') DESC, c.id DESC
    """, params)
    return rank(history, candidates, limit)
