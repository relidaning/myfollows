"""Offline full-stack smoke test with a temporary database and intercepted browser requests."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from playwright.sync_api import sync_playwright
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/web"))
import server


def main():
    with TemporaryDirectory() as folder, sync_playwright() as playwright:
        server.common.DB_PATH = Path(folder) / "videos.db"
        db = server.common._db()
        db.executemany("INSERT INTO videos(id,title,user,platform,interest_score) VALUES (?,?,?,'youtube',?)",
                       [('a', 'Past', 'Liked', 5), ('b', 'Pick', 'Liked', None), ('c', 'New', 'Other', None)])
        db.commit()
        client = TestClient(server.app)
        browser = playwright.chromium.launch(executable_path=os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE"))
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.set_default_timeout(5000)

        def serve(route):
            req = route.request
            path = req.url.removeprefix("http://myfollows.test")
            if path == "/" or path.startswith(("/api/videos", "/api/interactions")):
                res = client.request(req.method, path, content=req.post_data)
                route.fulfill(status=res.status_code, body=res.content, content_type=res.headers['content-type'])
            else:
                route.fulfill(json={"creators": [], "logged_in": True})

        page.route("**/*", serve)
        page.goto("http://myfollows.test/")
        page.locator(".card").first.wait_for()
        assert page.locator(".card").first.get_attribute("data-id") == "c"
        with page.expect_response(lambda res: res.url.endswith('/interactions') and
                                  res.request.post_data_json['events'][0]['feed'] == 'for_you'):
            page.get_by_role("button", name="For You").click()
        page.get_by_text("Creator you like").wait_for()
        assert page.locator(".card").first.get_attribute("data-id") == "b"
        page.evaluate("setScore(currentVideos[0], 4)")
        page.locator('[data-id="b"]').wait_for(state="detached")
        assert db.execute("SELECT event_type, value FROM video_interactions WHERE video_id='b' "
                          "AND recommendation_version='local-v1' AND position=1 ORDER BY id").fetchall() == [
                              ("impression", None), ("rating", 4)]
        assert client.post('/api/videos/b/score', json={'score': None}).is_success
        assert client.post('/api/videos/b/play_completed').is_success
        assert client.post('/api/videos/b/skip_playback').is_success
        assert client.post('/api/interactions', json={'events': [{}]}).status_code == 400
        assert [v['id'] for v in client.get('/api/videos/recommended').json()['videos']] == ['c']
        assert client.post('/api/interactions', json={'events': [
            {'type': 'play_start', 'feed': 'latest', 'id': 'a', 'position': 1}
        ]}).is_success
        page.evaluate('openSettings()')
        page.get_by_role('link', name='History', exact=True).click()
        page.locator('#historyList button', has_text='Past').click()
        page.locator('#playerOverlay.show').wait_for()
        assert page.evaluate('playerVideos.map(v => v.id)') == ['a']
        with page.expect_response(lambda res: res.url.endswith('/interactions') and
                                  res.request.post_data_json['events'][0]['feed'] == 'history') as replay:
            page.evaluate('markPlayingVideoWatched()')
        assert replay.value.ok
        page.keyboard.press('Escape')
        page.locator('#historyList button').wait_for()
        assert page.locator('#historyList button').count() == 1
        db.close()
        browser.close()
        print('For You ranking, impressions, rating history and skip passed')


if __name__ == '__main__':
    main()
