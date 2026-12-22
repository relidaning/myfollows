"""Exercise UI, routes, persistent inbox and single-video retry without real accounts."""
import asyncio
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from concurrent.futures import ThreadPoolExecutor

from playwright.sync_api import sync_playwright
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src/web'))
import server


def main():
    with TemporaryDirectory() as folder, sync_playwright() as pw:
        server.common.DB_PATH = Path(folder) / "videos.db"
        db = server.common._db()
        db.execute("INSERT INTO videos(id,title,user,platform) VALUES('abcdefghijk','Title','Author','youtube')")
        db.execute("UPDATE video_summaries SET status='failed', attempts=1 WHERE video_id='abcdefghijk'")
        db.commit()
        origin = f'http://localhost:{server.runtime.PORT}'
        client = TestClient(server.app, base_url=origin, client=('127.0.0.1', 50000))
        writes = []
        reads = []

        async def fake(name, **kwargs):
            assert name == 'video_comments'
            if kwargs.get('parent'):
                return {'comments': [{'id':'response','author':'Creator','text':'Thanks!'}]}
            if kwargs.get('text'):
                assert kwargs['key'] == key
                writes.append(kwargs['text'])
                return {'posted': {'id':'message','author':'Me','text':kwargs['text']}}
            reads.append(kwargs['video_id'])
            return {'comments': [{'id':'other','author':'Viewer','text':'<b>Nice</b>'}]}

        server.call_tool = fake
        assert client.post('/api/videos/abcdefghijk/comments',json={'text':'x'}).status_code == 403
        assert not writes
        key = (Path(folder)/'comment-key').read_text().strip()
        local = {'X-MyFollows-Comments': '1', 'Origin':origin, 'Sec-Fetch-Site':'same-origin'}
        remote = TestClient(server.app, base_url=origin, client=('192.0.2.4', 50000))
        assert remote.get('/api/replies', headers=local).status_code == 403
        assert remote.get('/api/replies', headers={'X-Comment-Key':key}).status_code == 200
        for change in [{'Origin':'https://other.test'}, {'Host':'other.test'},
                       {'X-Forwarded-For':'192.0.2.4'}, {'Sec-Fetch-Site':'cross-site'},
                       {'X-MyFollows-Comments':''}]:
            assert client.post('/api/videos/abcdefghijk/comments', headers={**local,**change},
                               json={'text':'x'}).status_code == 403
        assert not writes
        browser = pw.chromium.launch(executable_path=os.getenv('PLAYWRIGHT_CHROMIUM_EXECUTABLE'))
        page = browser.new_page(viewport={'width':390,'height':844})
        page.set_default_timeout(5000)

        def serve(route):
            req = route.request
            path = req.url.removeprefix(origin)
            if path == '/' or path.startswith(('/api/videos', '/api/replies', '/api/interactions')):
                assert 'x-comment-key' not in req.headers
                headers = {name: value for name, value in req.all_headers().items()
                           if name in ('x-myfollows-comments', 'origin', 'sec-fetch-site', 'content-type')}
                res = client.request(req.method, path, content=req.post_data, headers=headers)
                assert key.encode() not in res.content
                route.fulfill(status=res.status_code, body=res.content, content_type=res.headers['content-type'])
            else:
                route.fulfill(json={'creators':[],'logged_in':True})

        page.route('**/*', serve)
        page.goto(origin + '/')
        with page.expect_response('**/abcdefghijk/comments'):
            page.locator('.thumb-btn').first.click()
        assert reads == ['abcdefghijk']
        assert not page.locator('#discussion').is_visible()
        for width, height in [(390,844), (667,320), (1440,900)]:
            page.set_viewport_size({'width':width, 'height':height})
            page.evaluate("positionPlayerChrome()")
            comments = page.get_by_role('button', name='Comments', exact=True)
            comments.click(trial=True)
            bubble = comments.bounding_box()
            ai = page.locator('#playerAiToggle').bounding_box()
            rail = page.locator('#playerRail').bounding_box()
            assert bubble['x'] > ai['x'] and abs(bubble['y'] - ai['y']) < 1
            assert bubble['width'] == ai['width'] == 44
            assert bubble['x'] + bubble['width'] <= rail['x'] or bubble['y'] >= rail['y'] + rail['height']
        page.set_viewport_size({'width':390, 'height':844})
        page.locator('#playerAiToggle').click()
        page.get_by_text('Retry AI summary').click()
        page.get_by_text('Queued. Reopen', exact=False).wait_for()
        assert client.post('/api/videos/abcdefghijk/summary/retry').status_code == 409
        page.evaluate('''() => {
            window.pauseCalls = 0;
            const command = ytCommand;
            ytCommand = (name, args) => {
                if (name === 'pauseVideo') pauseCalls++;
                command(name, args);
            };
        }''')
        assert page.locator('#commentBadge').text_content() == '1'
        page.locator('#commentsButton').click()
        page.get_by_text('<b>Nice</b>').wait_for()
        assert page.evaluate('pauseCalls === 0 && ytPlaying')
        for width, height in [(1440,900), (667,320), (390,844)]:
            page.set_viewport_size({'width':width, 'height':height})
            media = page.locator('#playerFrame').bounding_box()
            panel = page.locator('#discussion').bounding_box()
            assert media['width'] > 0 and media['height'] > 0
            if width > height:
                assert media['x'] + media['width'] <= panel['x'] + 1
            else:
                assert media['y'] + media['height'] <= panel['y'] + 1
        assert reads == ['abcdefghijk']
        assert page.locator('#commentKey').is_hidden()
        assert page.locator('#commentKey').input_value() == ''
        page.locator('#commentDraft').press_sequentially('Hello world')
        page.once('dialog',lambda dialog: dialog.dismiss())
        page.locator('#commentSend').click()
        assert not writes
        page.once('dialog',lambda dialog: dialog.accept())
        page.locator('#commentSend').click()
        page.get_by_text('Posted.', exact=False).wait_for()
        assert writes == ['Hello world']
        assert page.locator('#commentBadge').text_content() == '2'
        page.locator('#discussionClose').click()
        page.locator('#commentsButton').click()
        page.get_by_text('Hello world', exact=True).wait_for()
        assert reads == ['abcdefghijk']
        page.locator('#discussionClose').click()
        page.locator('#playerHome').click()
        for _ in range(2):
            db.execute('UPDATE comment_threads SET next_check=0')
            db.commit()
            # Run outside the sync Playwright event loop.
            with ThreadPoolExecutor() as pool:
                pool.submit(asyncio.run, server.comments.check_one(fake)).result()
        assert db.execute('SELECT count(*) FROM comment_replies').fetchone()[0] == 1
        page.locator('#repliesButton').click()
        page.get_by_text('Thanks!').wait_for()
        page.locator('#inboxSeen').click()
        page.locator('#inboxSeen').wait_for(state='hidden')
        assert db.execute('SELECT seen FROM comment_replies').fetchone()[0] == 1
        page.locator('#discussionClose').click()
        # Hold reads open across navigation, including a transport that ignores cancellation.
        page.evaluate("""() => {
          const original = window.fetch;
          window.pendingReads = [];
          window.fetch = (url, options) => String(url).endsWith('/comments')
            ? new Promise(resolve => pendingReads.push({signal:options.signal,
                finish:text=>resolve(Response.json({comments:[{author:'Viewer',text}]}))}))
            : original(url, options);
          const video = {platform:'youtube',user:'Channel',title:'Test'};
          openPlayer({...video,id:'first'});
          openPlayer({...video,id:'second'});
        }""")
        page.locator('#commentsButton').click()
        assert page.locator('#commentsButton').get_attribute('aria-busy') == 'true'
        assert page.evaluate('pendingReads.length === 2 && pendingReads[0].signal.aborted')
        page.evaluate("pendingReads[1].finish('Current video')")
        page.get_by_text('Current video', exact=True).wait_for()
        page.evaluate("pendingReads[0].finish('Stale video')")
        assert page.locator('#discussionItems').inner_text().endswith('Current video')
        page.locator('#discussionClose').click()
        page.evaluate("closePlayer()")
        assert page.evaluate('pendingReads[1].signal.aborted')
        page.evaluate("""async () => {
          openPlayer({platform:'douyin', id:'third', user:'Author',title:'Demo'});
          const canvas = document.createElement('canvas');
          canvas.getContext('2d').fillRect(0,0,100,100);
          playerVideo.muted=true;
          playerVideo.srcObject=canvas.captureStream();
          await playerVideo.play();
          pendingReads[2].finish(null);
        }""")
        page.locator('#commentsButton[data-state=ready]').wait_for()
        page.evaluate("""() => {
          window.fetch = async () => Response.json({}, {status:503});
          preloadComments('third');
        }""")
        page.locator('#commentsButton[data-state=error]').wait_for()
        assert page.locator('#commentBadge').text_content() == '!'
        page.evaluate("window.fetch = async () => Response.json({comments:[]})")
        page.locator('#commentsButton').click()
        page.get_by_text('No comments visible.').wait_for()
        assert page.locator('#commentBadge').text_content() == '0'
        assert page.evaluate('!playerVideo.paused')
        page.locator('#discussionClose').click()
        page.evaluate('playerVideo.pause()')
        page.locator('#commentsButton').click()
        page.get_by_text('No comments visible.').wait_for()
        assert page.evaluate('playerVideo.paused')
        browser.close()
        db.close()
        print('Comment confirmation, inbox, deduplication and summary retry passed')


if __name__ == '__main__':
    main()
