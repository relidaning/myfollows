"""Offline tests for the Playwright version shipped in the media image."""
import asyncio
import base64
from playwright.async_api import async_playwright
from video_frames import capture_frames


async def check_frames(page):
    await page.set_content("""<meta http-equiv="Content-Security-Policy"
        content="require-trusted-types-for 'script'">
        <div id="movie_player"><video width="200" height="120"></video></div>""")
    await page.evaluate("""() => {
        const video = document.querySelector('video');
        let time = 0;
        Object.defineProperties(video, {
          videoWidth: {value:200}, readyState: {value:4}, duration: {value:100},
          currentTime: {get:()=>time, set:t=>{
            time=t; setTimeout(()=>video.dispatchEvent(new Event('seeked')), 10);
          }}
        });
        document.querySelector('#movie_player').getVideoData=()=>({video_id:'expected'});
    }""")
    images = await capture_frames(page, 'video', youtube_id='expected')
    assert len(images) == 4 and all(base64.b64decode(i).startswith(bytes([255,216])) for i in images)


async def check_comments(page):
    import discussion
    video_id = 'abcdefghijk'
    page.set_default_timeout(3000)

    async def serve(route):
        url = route.request.url
        if 'youtube.com/watch' in url:
            await route.fulfill(content_type='text/html', body="""
                <ytd-comments id="comments" style="display:block">
                <button id="simplebox-placeholder">Type</button>
                <ytd-commentbox>
                <div id="contenteditable-root" contenteditable="true"></div>
                <div id="submit-button"><button onclick="publish()">Post</button></div>
                </ytd-commentbox>
                <ytd-comment-thread-renderer><ytd-comment-view-model>
                  <div id="published-time-text"><a href="?lc=original">Today</a></div>
                  <div id="author-text">Someone</div><div id="content-text">First</div>
                </ytd-comment-view-model>
                <ytd-comment-replies-renderer>
                  <button id="more-replies" hidden>Old control</button>
                  <button onclick="expandReplies(this)">1 reply</button>
                </ytd-comment-replies-renderer>
                </ytd-comment-thread-renderer>
                </ytd-comments><script>
                function expandReplies(button) {
                    const reply = document.querySelector('ytd-comment-view-model').cloneNode(true);
                    reply.querySelector('a').href='?lc=original.reply';
                    reply.querySelector('#content-text').textContent='A response';
                    button.replaceWith(reply);
                }
                function publish() {
                    const thread=document.querySelector('ytd-comment-thread-renderer').cloneNode(true);
                    thread.querySelector('a').href='?lc=posted';
                    thread.querySelector('#content-text').textContent=document.querySelector('#contenteditable-root').innerText;
                    document.querySelector('ytd-comments').prepend(thread);
                }
                </script>""")
        elif '/video/' in url:
            await route.fulfill(content_type='text/html', body="""
                <div contenteditable="true" data-e2e="comment-input" style="height:40px"></div>
                <script>
                fetch('/comment/list/?aweme_id=123456789');
                document.addEventListener('keydown', e=>{
                    if(e.key==='Enter') fetch('/comment/publish/',{method:'POST'});
                });
                </script>""")
        elif '/comment/list/' in url:
            await route.fulfill(json={"status_code":0,"comments":[{"cid":"abc","text":"First"}]})
        elif '/comment/publish/' in url:
            await route.fulfill(json={"status_code":0,"comment":{"cid":"xyz","text":"Hello","aweme_id":"123456789"}})
        else:
            await route.abort()

    await page.route("**/*", serve)
    for handler, vid in [(discussion.youtube_comments,video_id),(discussion.douyin_comments,"123456789")]:
        result = await handler(page,vid,"","")
        assert result["comments"][0]["text"] == "First"
        result = await handler(page,vid,"Hello","")
        assert result["posted"]["text"] == "Hello"
    result = await discussion.youtube_comments(page, video_id, "", "original")
    assert result["comments"][0]["id"] == "original.reply"


async def check_evidence(page):
    from unittest.mock import AsyncMock, Mock, patch
    import youtube
    import video_frames
    from playwright.async_api import Error

    async def serve(route):
        if '/api/timedtext' in route.request.url:
            await route.fulfill(json={'events':[{'segs':[{'utf8':'spoken words'}]}]})
        else:
            await route.fulfill(content_type='text/html', body='<p>fixture</p>',
                headers={'Content-Security-Policy':"require-trusted-types-for 'script'"})

    await page.route("**/*", serve)
    await page.goto('https://www.youtube.com/watch?v=abcdefghijk')
    await page.evaluate("""() => {
      window.ytInitialPlayerResponse={
        videoDetails:{videoId:'abcdefghijk', shortDescription:'Demo description'},
        captions:{playerCaptionsTracklistRenderer:{captionTracks:[
          {baseUrl:'https://www.youtube.com/api/timedtext?v=abcdefghijk'}
        ]}}
      };
    }""")
    data = await youtube._watch_text(page, 'abcdefghijk')
    assert data['captions'] == 'spoken words'
    await page.evaluate('delete window.ytInitialPlayerResponse.captions')
    assert await youtube._watch_text(page, 'abcdefghijk') == {'description':'Demo description'}

    # Simulate a renderer closing during a later frame and on the initial page.
    frame = Mock()
    frame.as_element.return_value = frame
    frame.evaluate = AsyncMock(return_value=120)
    stub = Mock(evaluate_handle=AsyncMock(return_value=frame))
    with patch.object(video_frames, '_sample', AsyncMock(side_effect=['jpeg', Error("Target closed")])):
        assert await capture_frames(stub, 'video') == ['jpeg']
    ctx = Mock()
    ctx.new_page = AsyncMock(return_value=Mock(is_closed=Mock(return_value=False),
                             goto=AsyncMock(return_value=Mock(ok=True)),close=AsyncMock()))
    with patch.object(youtube, '_get_headless_context', AsyncMock(return_value=ctx)), \
         patch.object(youtube, 'capture_frames', AsyncMock(side_effect=[Error("Target closed"), ['sample']])):
        assert await youtube.video_frames('abcdefghijk') == {'images':['sample']}
        assert ctx.new_page.await_count == 2


async def main():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        await check_frames(await browser.new_page())
        await check_evidence(await browser.new_page())
        await check_comments(await browser.new_page())
        await browser.close()
        print("Media browser checks passed")


asyncio.run(main())
