"""Capture a bounded visual sample from a video the browser can play."""
import base64

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from common import summary_frame_times


async def capture_frames(page, selector):
    try:
        handle = await page.wait_for_function(
            """selector => Array.from(document.querySelectorAll(selector)).find(video => {
                const bounds = video.getBoundingClientRect();
                return bounds.width > 0 && bounds.height > 0 && video.videoWidth > 0 &&
                       video.readyState >= 2 && Number.isFinite(video.duration) && video.duration > 0;
            })""",
            arg=selector, timeout=8000,
        )
    except PlaywrightTimeoutError:
        return []

    video = handle.as_element()
    duration = await video.evaluate("video => { video.pause(); return video.duration; }")
    frames = []
    for timestamp in summary_frame_times(duration):
        seeked = await video.evaluate("""(video, time) => new Promise(resolve => {
            if (Math.abs(video.currentTime - time) < 0.05 && !video.seeking) {
                resolve(true);
                return;
            }
            const finish = success => {
                clearTimeout(timeout);
                video.removeEventListener('seeked', onSeeked);
                resolve(success);
            };
            const onSeeked = () => finish(video.readyState >= 2);
            const timeout = setTimeout(() => finish(false), 2500);
            video.addEventListener('seeked', onSeeked);
            video.currentTime = time;
        })""", timestamp)
        if not seeked:
            continue
        try:
            image = await video.screenshot(type="jpeg", quality=65, timeout=3000)
        except PlaywrightTimeoutError:
            continue
        frames.append(base64.b64encode(image).decode("ascii"))
    return frames
