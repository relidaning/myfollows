"""Offline native-controls, layout and pause/resume checks; requires Playwright Chromium."""
import json
import os
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def main():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE"))
        page = browser.new_page(viewport={"width": 1440, "height": 900})

        refresh_requests = []
        play_requests = []
        skip_requests = []
        completion_requests = []

        def serve(route):
            if route.request.url == "http://myfollows.test/":
                route.fulfill(content_type="text/html", body=(ROOT / "src/web/ui.html").read_text())
            elif route.request.url.startswith("https://www.youtube.com/embed/"):
                route.fulfill(content_type="text/html", body="""
                    <button style="position:absolute; top:12px; left:12px"
                            onclick="this.textContent='Copied'">Share</button>
                    <button style="position:absolute; bottom:6px; right:12px"
                            onclick="document.getElementById('options').hidden=false">Settings</button>
                    <button id="options" hidden style="position:absolute; bottom:85px; right:12px"
                            onclick="this.textContent='Selected'">Quality</button>
                    <input aria-label="Timeline" type="range" value="0"
                           style="position:absolute; bottom:32px; left:10%; width:80%">
                """)
            elif route.request.url.endswith("/skip_playback"):
                skip_requests.append(route.request.url)
                route.fulfill(json={"ok": True})
            elif route.request.url.endswith("/play_completed"):
                completion_requests.append(route.request.url)
                route.fulfill(json={"ok": True})
            elif "/api/play/" in route.request.url:
                play_requests.append(route.request.url)
                route.fulfill(status=403, body="Forbidden")
            elif route.request.url.endswith("/refresh_play_url"):
                refresh_requests.append(route)
            else:
                route.fulfill(content_type="application/json", body=json.dumps({
                    "videos": [], "creators": [], "logged_in": True, "label_categories": ["example"],
                }))

        page.route("**/*", serve)
        page.goto("http://myfollows.test/")
        page.evaluate("""() => {
            window.fullscreenRequests = 0;
            document.documentElement.requestFullscreen = () => { fullscreenRequests++; return Promise.resolve(); };
            window.commands = [];
            window.playbackRates = [];
            ytCommand = (command, args) => {
                if (command === 'setPlaybackRate') playbackRates.push(args[0]);
                commands.push(command);
            };
            openPlayer({id:'example',platform:'youtube',title:'Example',labels:[]});
        }""")
        assert page.evaluate("fullscreenRequests") == 0
        page.wait_for_function("playbackRates.at(-1) === 1")
        initial = page.locator("#playerFrame").bounding_box()
        page.keyboard.press("f")
        assert page.locator("#playerInfoOverlay").is_hidden()
        expanded = page.locator("#playerFrame").bounding_box()
        assert expanded["width"] >= initial["width"]
        assert expanded["height"] >= initial["height"]
        assert page.evaluate("fullscreenRequests") == 0
        assert page.evaluate("document.fullscreenElement") is None
        page.keyboard.press("f")
        assert page.locator("#playerInfoOverlay").is_visible()

        def state(event, info=None):
            page.evaluate("""({event, info}) => window.dispatchEvent(new MessageEvent('message', {
                origin:'https://www.youtube.com', source:playerFrame.contentWindow,
                data:JSON.stringify({event,info})
            }))""", {"event": event, "info": info})

        # P pauses the video; Space resumes from the parent page.
        assert page.locator("#playerProgressTrack").count() == 0
        assert page.locator("#playerSeek").count() == 0
        page.keyboard.press("p")
        assert page.evaluate("commands.at(-1)") == "pauseVideo"
        state("onStateChange", 2)
        page.locator("#playerFullscreen").focus()
        page.keyboard.press("Space")
        assert page.evaluate("commands.at(-1)") == "playVideo"
        count = page.evaluate("commands.length")
        page.locator("#playerFullscreen").dispatch_event("keydown", {"key": " ", "code": "Space", "repeat": True})
        assert page.evaluate("commands.length") == count
        state("onStateChange", 1)
        page.keyboard.press("Space")
        assert page.evaluate("commands.at(-1)") == "pauseVideo"
        state("onAutoplayBlocked")
        page.keyboard.press("Space")
        assert page.evaluate("commands.at(-1)") == "playVideo"
        with page.expect_request("**/play_completed"):
            state("onStateChange", 0)
        state("infoDelivery", {"playerState": 0})
        assert completion_requests == ["http://myfollows.test/api/videos/example/play_completed"]
        assert page.evaluate("commands.slice(-2)") == ["seekTo", "playVideo"]
        assert page.locator("#playerSheet").is_hidden()
        page.evaluate("playerVideos = [currentVideo]")
        page.locator("#playerFullscreen").hover()
        page.mouse.wheel(0, 120)
        page.locator("#playerSheet").wait_for(state="visible")
        page.keyboard.press("Escape")

        # Exercise real native-video pause/play with a synthetic canvas stream.
        page.evaluate("""async () => {
            currentPlatform = 'douyin';
            playerFrame.classList.add('hidden'); playerVideo.classList.remove('hidden');
            const canvas = document.createElement('canvas');
            canvas.width=320; canvas.height=180;
            canvas.getContext('2d').fillRect(0,0,320,180);
            playerVideo.muted=true; playerVideo.srcObject=canvas.captureStream();
            await playerVideo.play(); playerVideo.pause();
        }""")
        page.keyboard.press("p")
        assert page.evaluate("playerVideo.controls")
        page.locator("#playerVideo").focus()
        assert page.evaluate("playerVideo.paused")
        page.keyboard.press("Space")
        page.wait_for_function("!playerVideo.paused")
        page.keyboard.press("Space")
        page.wait_for_function("playerVideo.paused")
        for width, height in [(1440,900), (390,844), (844,390)]:
            page.set_viewport_size({"width":width,"height":height})
            page.evaluate("() => openPlayer({id:'example',platform:'youtube',title:'Example',labels:[]})")
            page.wait_for_function("""() => {
                const media=playerFrame.getBoundingClientRect();
                const text=playerTitle.getBoundingClientRect();
                return Math.abs(media.left-text.left)<1;
            }""")
            media=page.locator("#playerFrame").bounding_box()
            timeline = page.frame_locator("#playerFrame").get_by_role("slider", name="Timeline")
            track = timeline.bounding_box()
            y = track["y"] + track["height"] / 2
            page.mouse.move(track["x"] + 8, y)
            page.mouse.down()
            page.mouse.move(track["x"] + track["width"] / 2, y, steps=5)
            page.mouse.up()
            assert 40 <= int(timeline.input_value()) <= 60
            native = page.frame_locator("#playerFrame")
            native.get_by_role("button", name="Share").click()
            assert native.get_by_role("button", name="Copied").is_visible()
            native.get_by_role("button", name="Settings").click()
            native.get_by_role("button", name="Quality").click()
            assert native.get_by_role("button", name="Selected").is_visible()
            for control in ("#playerClose", "#playerFullscreen"):
                button = page.locator(control)
                button.click(trial=True)
                bounds = button.bounding_box()
                assert bounds["y"] + bounds["height"] <= media["y"] + 1
            previous_bottom = 0
            for control in ("#playerStarToggle", "#playerWatchLaterToggle", "#playerSheetToggle"):
                button = page.locator(control)
                button.click(trial=True)
                bounds = button.bounding_box()
                assert abs(bounds["x"] + bounds["width"] - media["x"] - media["width"]) <= 1
                assert bounds["x"] >= media["x"] - 1
                assert bounds["y"] >= media["y"] - 1
                assert bounds["y"] + bounds["height"] <= media["y"] + media["height"] + 1
                assert bounds["y"] >= previous_bottom
                previous_bottom = bounds["y"] + bounds["height"]
            caption=page.locator("#playerInfoOverlay").bounding_box()
            assert caption["y"] >= media["y"]+media["height"]-1
            assert page.locator("#playerInfoOverlay").evaluate(
                "(e) => getComputedStyle(e).backgroundColor") == "rgba(0, 0, 0, 0)"
        page.evaluate("""() => {
            closePlayer();
            currentVideos = [
                {id:'blocked',platform:'youtube',title:'Blocked video'},
                {id:'following',platform:'youtube',title:'Following video'}
            ];
            grid.replaceChildren(...currentVideos.map(card));
            openPlayer(currentVideos[0]);
        }""")
        state("onError", 150)
        skip = page.get_by_role("button", name="Skip", exact=True)
        skip.focus()
        page.keyboard.press("Space")
        page.wait_for_function("currentVideo.id === 'following'")
        assert skip_requests == ["http://myfollows.test/api/videos/blocked/skip_playback"]
        assert page.locator("#playerSheet").is_hidden()
        assert page.locator('.card[data-id="blocked"]').count() == 0
        assert page.locator('.card[data-id="following"]').count() == 1
        assert page.evaluate("playerVideos.map(video => video.id)") == ["following"]

        page.set_viewport_size({"width": 390, "height": 844})
        page.evaluate("""() => {
            playerVideo.srcObject = null;
            openPlayer({id:'douyin-test',platform:'douyin',title:'Douyin video'});
        }""")
        page.get_by_role("status").filter(has_text="Refreshing the video link").wait_for()
        assert page.locator("#playerVideo").evaluate("(video) => video.playbackRate") == 1
        assert len(refresh_requests) == 1
        assert page.locator("#playerVideo").is_visible()
        assert page.locator("#playerFallback").is_hidden()
        assert page.locator("#playerInfoOverlay").is_visible()
        for control in ("#playerClose", "#playerStarToggle", "#playerWatchLaterToggle", "#playerSheetToggle"):
            button = page.locator(control)
            button.click(trial=True)
            bounds = button.bounding_box()
            assert 0 <= bounds["y"] and bounds["y"] + bounds["height"] <= 844
        refresh_requests[0].fulfill(json={"ok": True})
        page.wait_for_function("playerFallbackMsg.textContent.includes('refreshed link')")
        assert len([url for url in play_requests if '/douyin-test?retry=' in url]) == 1
        assert len(refresh_requests) == 1
        assert page.locator("#playerFallback").is_visible()
        skip.click()
        page.locator("#playerOverlay").wait_for(state="hidden")
        assert skip_requests[-1] == "http://myfollows.test/api/videos/douyin-test/skip_playback"
        print("Playback browser: P controls, Space resume, no extra timeline, and left-aligned plain captions passed")
        browser.close()


if __name__ == "__main__":
    main()
