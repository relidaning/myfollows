"""Exercise the real summary queue, fallback sources, cooldowns and chart offline."""
import datetime
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from unittest.mock import AsyncMock, Mock

from playwright.sync_api import sync_playwright
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src/web'))
import server
import summaries as jobs


def check_queue():
    db = jobs.common._db()
    for index, video in enumerate(['rated', 'watched', 'older', 'newer', 'stopped', 'delayed', 'saved']):
        db.execute("""INSERT INTO videos(id,title,platform,published_at,interest_score,watched)
                   VALUES (?,?,'youtube',?,?,?)""",
                   (video, video, f'2026-01-0{index+1}', 4 if index == 0 else None, int(index <= 1)))
    db.execute("UPDATE video_summaries SET status='failed',attempts=1")
    db.execute("UPDATE video_summaries SET attempts=3 WHERE video_id='stopped'")
    db.execute("UPDATE video_summaries SET retry_at=4102444800 WHERE video_id='delayed'")
    db.execute("UPDATE video_summaries SET summary='Preserved',status='ready' WHERE video_id='saved'")
    db.commit()
    db.execute("INSERT INTO videos(id,title,platform) VALUES ('new','Fresh','youtube')")
    db.commit()
    assert jobs.next_video() == ('new','youtube')
    jobs.process(Mock(), jobs.next_video(), AsyncMock(return_value={}))
    assert 295 < jobs.get_summary('new')['retry_at'] - jobs.time.time() <= 300
    assert jobs.next_video() is None
    db.execute("DELETE FROM videos WHERE id='new'")
    db.commit()
    jobs._worker = threading.current_thread()
    status = jobs.dashboard()
    assert (status['queued'], status['delayed'], status['platforms']['youtube']['exhausted']) == (4,1,1)
    with jobs.sync_activity():
        assert jobs.dashboard()['state'] == 'Waiting for feed sync'
        assert not jobs.backfill_idle()

    client = Mock()
    client.post.return_value.json.return_value = {'message':{'content':json.dumps({'summary':'Test','tags':['Sample']})}}
    evidence = {'images':['image'], 'captions':'Transcript', 'description':'Description'}

    async def tool(name, **kwargs):
        assert jobs.dashboard()['active']['stage'] == 'Fetching video'
        return evidence

    for vid, source in [('rated','video frames'),('newer','captions'),('older','description')]:
        video = jobs.next_backfill()
        assert video[0] == vid
        jobs.process(client, video, tool, backfill=True)
        assert jobs.get_summary(vid)['source'] == source
        evidence.pop('images' if source=='video frames' else source)
    video = jobs.next_backfill()
    assert video[0] == 'watched'
    jobs.process(client, video, tool, backfill=True)
    result = jobs.get_summary('watched')
    assert result['will_retry'] and 1795 < result['retry_at'] - jobs.time.time() <= 1800
    assert jobs.next_backfill() is None
    db.execute("UPDATE video_summaries SET retry_at=0 WHERE video_id='watched'")
    db.commit()
    jobs.process(client, jobs.next_backfill(), tool, backfill=True)
    result = jobs.get_summary('watched')
    assert result['status'] == 'classified' and not result['summary'] and result['tags'] == ['Sample']
    assert jobs.next_backfill() is None
    assert jobs.queue_backfill() == 2
    assert jobs.get_summary('saved')['summary'] == 'Preserved'
    assert jobs.get_summary('delayed')['attempts'] == 1
    # Interrupted backfill should resume without clearing the attempt budget.
    db.execute("UPDATE video_summaries SET status='backfill',attempts=2 WHERE video_id='stopped'")
    db.commit()
    jobs.close_legacy_retries()
    assert jobs.get_summary('stopped')['attempts'] == 2
    assert jobs.get_summary('stopped')['will_retry']
    # Simulate a final processing error with no usable evidence or title.
    db.execute("UPDATE videos SET title='' WHERE id='stopped'")
    db.commit()
    failed = jobs.next_backfill()
    assert failed[0] == 'stopped'
    jobs.process(client, failed, tool, backfill=True)
    assert not jobs.get_summary('stopped')['will_retry']
    assert jobs.dashboard()['platforms']['youtube']['exhausted'] == 1
    db.close()


def check_chart():
    now = datetime.datetime.now(datetime.timezone.utc)
    for index, status in enumerate(['failed','classified','ready','ready','ready']):
        timestamp = now - datetime.timedelta(hours=min(index,3))
        path = jobs.runtime.LOG_DIR / f'{timestamp:%Y-%m-%d}.log'
        op = {'platform':'youtube','status':status,'duration_seconds':12,'backfill':index < 3}
        with path.open('a') as out:
            print(json.dumps({'timestamp':timestamp.isoformat(),'event':'summary_operation '+json.dumps(op)}),file=out)
    client = TestClient(server.app)
    snapshot = client.get('/api/summaries/status').json()
    assert snapshot['attempts'] == 5 and snapshot['mean_seconds'] == 12
    assert sum(h['backfill'] for h in snapshot['hours']) == 3
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv('PLAYWRIGHT_CHROMIUM_EXECUTABLE'))
        page = browser.new_page()
        page.set_default_timeout(5000)

        def serve(route):
            path = route.request.url.removeprefix('http://myfollows.test')
            if path in ('/', '/api/summaries/status'):
                response = client.get(path)
                route.fulfill(body=response.content,content_type=response.headers['content-type'])
            else:
                route.fulfill(json={'videos':[], 'creators':[], 'logged_in':True})

        page.route('**/*',serve)
        page.goto('http://myfollows.test/#settings-summaries')
        page.locator('#summaryChart button').last.wait_for()
        assert page.locator('#summaryChart button').count() == 24
        assert '3 during idle time' in page.locator('#summaryMetrics').inner_text()
        page.locator('#summaryChart button').nth(22).click()
        assert 'Tags only 1' in page.locator('#summaryHour').inner_text()
        assert page.locator('#summaryChart button').nth(22).locator('i').nth(1).bounding_box()['height'] > 0
        assert page.locator('#summaryChart button').nth(22).evaluate(
            '(b) => Math.abs(b.getBoundingClientRect().bottom - b.children[1].getBoundingClientRect().bottom) < 1')
        page.locator('#idleOnly').check()
        assert '0 attempts' in page.locator('#summaryChart button').nth(20).get_attribute('aria-label')
        for width in (390,1280):
            page.set_viewport_size({'width':width,'height':900})
            monitor = page.locator('#summaryMonitor')
            assert monitor.evaluate('(el)=>el.scrollWidth<=el.clientWidth')
            if os.getenv('MF_CHART_PREVIEW'):
                monitor.screenshot(path=f'/tmp/mf-chart-{width}.png')
        browser.close()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as folder:
        jobs.common.DB_PATH = Path(folder)/'videos.db'
        jobs.runtime.LOG_DIR = Path(folder)
        check_queue()
        check_chart()
        print('Priority, retry limits, fallbacks, status API and desktop/mobile chart passed')
