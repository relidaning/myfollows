"""Exercise the real list route against an isolated synthetic SQLite database."""
import ast
import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import unittest
import sys

ROOT = Path(__file__).resolve().parents[1]


sys.path.insert(0, str(ROOT / 'src/web'))
import recommendations
import feed


class TestConnection(sqlite3.Connection):
    def close(self):
        pass  # Route owns close; keep this one in-memory fixture for subsequent pages.


class RatingTests(unittest.TestCase):
    def test_creator_preference_around_fine(self):
        history = [("youtube", str(n), "", "", None, None, n) for n in range(1, 6)]
        candidates = [(n, "youtube", str(n), "", "", None, None) for n in range(1, 7)]
        picks = recommendations.rank(history, candidates, 6)
        self.assertEqual([vid for vid, _ in picks], [5, 4, 3, 6, 2, 1])
        self.assertEqual(picks[2][1], "Explore")


    def test_discovery_and_repeated_creators(self):
        history = [('youtube', 'A', '', '', None, None, 5)]
        videos = [(i, 'youtube', 'A' if i < 30 else 'B', '', '', None, None) for i in range(40)]
        picks = recommendations.rank(history, videos, 40)
        self.assertEqual(len(set(vid for vid, _ in picks)), 40)
        self.assertTrue(all(picks[i][1] == 'Explore' for i in (9, 19, 29, 39)))


class FeedPaginationTests(unittest.TestCase):
    def setUp(self):
        tree = ast.parse((ROOT / 'src/web/common.py').read_text())
        self.columns = ast.literal_eval(next(n.value for n in tree.body if isinstance(n, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == '_VIDEO_COLUMNS' for t in n.targets)))
        self.conn = sqlite3.connect(':memory:', factory=TestConnection, check_same_thread=False)
        definitions = [f'{c} INTEGER' if c in ('watched', 'starred', 'watch_later', 'interest_score') else f'{c} TEXT'
                       for c in self.columns]
        self.conn.execute('CREATE TABLE videos (' + ','.join(definitions) +
                          ', playback_skipped INTEGER NOT NULL DEFAULT 0)')
        self.conn.execute('CREATE TABLE video_summaries (video_id TEXT PRIMARY KEY, status TEXT, tags TEXT, summary TEXT, source TEXT)')
        helper = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_ensure_tag_preferences')
        schema = {}
        exec(compile(ast.Module(body=[helper], type_ignores=[]), '<schema>', 'exec'), schema)
        schema['_ensure_tag_preferences'](self.conn)
        self.conn.execute('CREATE TABLE creators (platform TEXT, name TEXT, unlisted INTEGER)')
        for i in range(123):
            self.conn.execute('INSERT INTO videos (id, platform, title, user, published_at, watched, starred, watch_later, labels) '
                              'VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)',
                              (f'{i:03}', 'youtube' if i % 2 else 'douyin', 'Straße %_ video' if i == 0 else f'Video {i}',
                               'Alpha' if i % 3 else 'Beta', None if i < 3 else '2026-11-16T12:00:00',
                               i % 2, i % 2, 'ai_tech' if i % 2 else 'english'))
        self.conn.execute("CREATE TABLE video_interactions(video_id,event_type,value,feed_type,position,recommendation_version,created_at TEXT)")
        self.conn.execute("CREATE VIEW recommendation_feedback AS SELECT id video_id, platform, user creator, interest_score, '[]' tags FROM videos WHERE interest_score IS NOT NULL AND playback_skipped=0")
        tree = ast.parse((ROOT / 'src/web/server.py').read_text())
        routes = [n for n in tree.body if isinstance(n, (ast.AsyncFunctionDef, ast.FunctionDef))
                  and n.name in {'_set_ai_tag', '_skip_video', '_record_events', '_list_videos', '_save_feedback', 'api_interactions', 'api_videos', 'api_recommended', 'api_set_labels', 'api_set_score', 'api_ai_tag', 'api_skip_playback'}]
        for route in routes:
            route.decorator_list = []
        scope = dict(asyncio=asyncio, feed=feed, closing=closing, Request=object, Response=object, json=json,
                     _db=lambda: self.conn, _json_gz=lambda request, payload: payload,
                     JSONResponse=lambda payload, status_code=200: SimpleNamespace(payload=payload, status_code=status_code))
        exec(compile(ast.Module(body=routes, type_ignores=[]), '<feed-test>', 'exec'), scope)
        self.scope = scope
        self.route = scope['api_videos']
        self.recommended_route = scope['api_recommended']
        self.label_route = scope['api_set_labels']
        self.skip_route = scope['api_skip_playback']

    def tearDown(self):
        sqlite3.Connection.close(self.conn)

    def page(self, **params):
        return asyncio.run(self.route(SimpleNamespace(query_params=params)))

    def test_history_uses_latest_play_per_video_across_pages(self):
        self.conn.executemany("INSERT INTO video_interactions(video_id,event_type,created_at) VALUES (?,?,?)",
                              [('001','play_start','2025'), ('002','play_start','2026'),
                               ('001','play_start','2027'), ('003','impression','2028')])
        first = self.page(history='true', limit='1')
        self.assertEqual(first['videos'][0]['id'], '001')
        self.assertEqual(first['videos'][0]['last_played'], '2027')
        rest = self.page(history='true', limit='10', cursor=first['next_cursor'])
        self.assertEqual([v['id'] for v in rest['videos']], ['002'])

    def test_playback_skip_hides_video_from_feed_and_search(self):
        result = asyncio.run(self.skip_route(SimpleNamespace(path_params={'video_id': '122'})))
        self.assertTrue(result.payload['ok'])
        self.assertEqual([v['id'] for v in self.page(limit='1')['videos']], ['121'])
        self.assertEqual(self.page(q='Video 122')['videos'], [])

    def test_review_feed_keeps_watched_videos_until_rated(self):
        self.conn.execute("UPDATE videos SET watched=1 WHERE id='122'")
        self.conn.execute("UPDATE videos SET interest_score=4 WHERE id='121'")
        self.assertEqual([v['id'] for v in self.page(limit='2', needs_review='true')['videos']],
                         ['122', '121'])
        self.conn.execute("UPDATE videos SET interest_score=4 WHERE id='122'")
        self.assertEqual([v['id'] for v in self.page(limit='1', needs_review='true')['videos']], ['121'])
        self.conn.execute("UPDATE videos SET interest_score=NULL WHERE id='122'")
        self.assertEqual([v['id'] for v in self.page(limit='1', needs_review='true')['videos']], ['122'])

    def test_summary_marker_requires_ready_text(self):
        self.conn.executemany(
            'INSERT INTO video_summaries (video_id, status, summary) VALUES (?, ?, ?)',
            [('000', 'ready', 'A saved summary'), ('001', 'ready', 'Another summary'),
             ('002', 'ready', ''), ('004', 'pending', 'Draft')],
        )
        markers = {video['id']: video['has_summary'] for video in self.page()['videos']}
        self.assertIs(markers['000'], True)
        for video_id in ('002', '004', '006'):
            self.assertIs(markers[video_id], False)
        first = self.page(limit='1', has_summary='true')
        self.assertEqual([video['id'] for video in first['videos']], ['001'])
        self.assertTrue(first['has_more'])
        second = self.page(limit='1', has_summary='true', cursor=first['next_cursor'])
        self.assertEqual([video['id'] for video in second['videos']], ['000'])
        self.assertFalse(second['has_more'])
        combined = self.page(limit='1', has_summary='true', platform='douyin', q='STRASSE')
        self.assertEqual([video['id'] for video in combined['videos']], ['000'])

    def test_optional_cursor_metadata(self):
        first = self.page(limit='1', metadata='false')
        self.assertIn('users', first)
        second = self.page(limit='1', cursor=first['next_cursor'], metadata='false')
        self.assertNotIn('label_categories', second)
        self.assertNotIn('users', second)
        self.assertIn('users', self.page(limit='1', cursor=first['next_cursor']))

    def test_picks(self):
        def picks(**params):
            self.conn.commit()
            return self.scope['_list_videos'](SimpleNamespace(query_params=params), True)
        self.assertEqual(picks(limit='1')['videos'][0]['id'], '122')
        for vid in ('003', '009', '015'):
            self.scope['_save_feedback'](vid, 'interest_score', 5, 'rating')
        self.conn.execute("UPDATE videos SET watched=1 WHERE id='117'")
        self.conn.execute("UPDATE videos SET playback_skipped=1 WHERE id='111'")
        page = picks(platform='youtube', limit='5')
        self.assertFalse(page['has_more'])
        self.assertEqual(page['videos'][0]['id'], '105')
        self.assertEqual(page['videos'][0]['reason'], 'Creator you like')
        self.assertEqual(len(set(v['id'] for v in page['videos'])), 5)
        self.assertEqual(picks(q='missing')['videos'], [])
        self.assertEqual(self.conn.execute('SELECT count(*) FROM video_interactions').fetchone()[0], 3)

    def test_personal_tags_with_rating(self):
        def save(**fields):
            async def body():
                return dict(score=4, **fields)
            request = SimpleNamespace(path_params={'video_id': '000'}, json=body)
            return asyncio.run(self.scope['api_set_score'](request)).status_code

        self.assertEqual(save(labels=[' deep learning ', 'deep learning', '', '100%']), 200)
        self.assertEqual(save(), 200)
        self.assertEqual(save(labels=['invalid,tag']), 400)
        videos = self.page(label='100%')['videos']
        self.assertEqual(videos[0]['labels'], ['deep learning', '100%'])
        self.assertEqual(videos[0]['interest_score'], 4)
        self.assertEqual(save(labels=[]), 200)
        self.assertEqual(self.page(label='100%')['videos'], [])

    def test_standalone_tag_writes_are_disabled(self):
        self.assertEqual(asyncio.run(self.label_route(None)).status_code, 403)
        self.assertEqual(self.conn.execute("SELECT labels FROM videos WHERE id='000'").fetchone()[0], 'english')

    def test_batches_ties_null_dates_and_end(self):
        pages = []
        params = {'limit': '50'}
        while True:
            page = self.page(**params)
            pages.append(page['videos'])
            if not page['has_more']:
                self.assertIsNone(page['next_cursor'])
                break
            params['cursor'] = page['next_cursor']
        self.assertEqual([len(p) for p in pages], [50, 50, 23])
        ids = [v['id'] for page in pages for v in page]
        self.assertEqual(len(set(ids)), 123)
        self.assertEqual(ids, [f'{i:03}' for i in reversed(range(123))])
        self.assertEqual(len(self.page()['videos']), 123)  # Legacy clients retain their contract.

    def test_watched_changes_and_new_insert_do_not_shift_cursor(self):
        first = self.page(limit='50', watched='false')
        self.conn.executemany('UPDATE videos SET watched=1 WHERE id=?', [(v['id'],) for v in first['videos']])
        self.conn.execute("INSERT INTO videos (id, published_at, watched) VALUES ('new', '2026-11-17', 0)")
        second = self.page(limit='50', watched='false', cursor=first['next_cursor'])
        self.assertEqual(len(second['videos']), 50)
        self.assertEqual(second['videos'][0]['id'], '072')
        self.assertFalse(set(v['id'] for v in first['videos']) & set(v['id'] for v in second['videos']))

    def test_search_reaches_unloaded_rows_and_is_literal_unicode(self):
        self.assertNotIn('000', [v['id'] for v in self.page(limit='50')['videos']])
        self.assertEqual([v['id'] for v in self.page(limit='50', q='STRASSE')['videos']], ['000'])
        self.assertEqual([v['id'] for v in self.page(limit='50', q='%_')['videos']], ['000'])

    def test_title_only_tags_are_searchable(self):
        self.conn.execute("INSERT INTO video_summaries(video_id,status,tags) VALUES (?,?,?)",
                          ('000', 'classified', json.dumps(['LoRA'])))
        self.assertEqual([v['id'] for v in self.page(q='lora')['videos']], ['000'])
        self.assertFalse(self.page(q='lora')['videos'][0]['has_summary'])

    def test_search_matches_suggested_tags(self):
        self.conn.execute("INSERT INTO video_summaries (video_id, status, tags) VALUES (?, ?, ?)",
                          ('000', 'ready', json.dumps(['LoRA'])))
        self.assertEqual([v['id'] for v in self.page(limit='50', q='lora')['videos']], ['000'])
        self.assertEqual([v['id'] for v in self.page(limit='50', ai_label='lora')['videos']], ['000'])
        self.assertEqual(self.page(limit='50', ai_label='lor')['videos'], [])

    def test_disable_and_restore_ai_tag(self):
        self.conn.executemany("INSERT INTO video_summaries (video_id, status, tags) VALUES (?, 'ready', ?)",
                              [(vid, json.dumps(['LoRA', 'ML'])) for vid in ('000', '001')])
        self.conn.commit()

        def toggle(enabled, tag='LoRA'):
            async def body():
                return dict(tag=tag, enabled=enabled)
            request = SimpleNamespace(path_params={'video_id': '000'}, json=body)
            return asyncio.run(self.scope['api_ai_tag'](request)).status_code

        self.assertEqual(toggle(False, 'unknown'), 404)
        self.assertEqual(toggle(False), 200)
        self.assertEqual(toggle(False), 200)
        for filters in [dict(q='lora'), dict(ai_label='lora')]:
            self.assertEqual([v['id'] for v in self.page(**filters)['videos']], ['001'])
        self.assertEqual(len(self.page(ai_label='ml')['videos']), 2)
        self.assertEqual(toggle(True), 200)
        self.assertEqual(len(self.page(ai_label='lora')['videos']), 2)

    def test_disabled_tags_excluded_from_both_sides_of_ranking(self):
        self.conn.execute("UPDATE videos SET interest_score=5 WHERE id='000'")
        self.conn.executemany("INSERT INTO video_summaries(video_id,status,tags) VALUES (?, 'ready', ?)",
                              [(vid, '["LoRA"]') for vid in ('000', '001')])
        def reason():
            return recommendations.select_picks(self.conn, "SELECT * FROM videos WHERE id='001'", [], 1)[0][1]
        self.assertEqual(reason(), 'Related tags')
        for vid in ('000', '001'):
            self.conn.execute("UPDATE video_summaries SET disabled_tags=tags WHERE video_id=?", (vid,))
            self.assertEqual(reason(), 'Explore')
            self.conn.execute("UPDATE video_summaries SET disabled_tags='[]'")
            self.assertEqual(reason(), 'Related tags')

    def test_filters_and_hidden_creators(self):
        params = dict(limit='50', platform='youtube', user='Alpha', label='ai_tech', starred='true', watch_later='true')
        rows = self.page(**params)['videos']
        self.assertTrue(rows)
        self.assertTrue(all(v['platform'] == 'youtube' and v['user'] == 'Alpha' and v['starred'] and v['watch_later'] for v in rows))
        self.conn.execute("INSERT INTO creators VALUES ('youtube', 'Alpha', 1)")
        self.assertEqual(self.page(**params)['videos'], [])
        self.assertEqual(len(self.page(**params, show_unlisted='true')['videos']), len(rows))

    def test_invalid_pagination_rejected(self):
        for params in ({'limit': '0'}, {'limit': '201'}, {'limit': 'bad'}, {'limit': '50', 'cursor': 'invalid'}, {'cursor': 'abc'}):
            with self.subTest(params=params):
                self.assertEqual(self.page(**params).status_code, 400)


if __name__ == '__main__':
    unittest.main()
