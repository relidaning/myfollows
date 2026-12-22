"""Capture a bounded visual sample from a video the browser can play."""
import asyncio
import base64

from playwright.async_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeoutError

from common import summary_frame_times


async def capture_frames(page, selector, *, youtube_id=None):
    # Playwright 1.47 wait_for_function internally evaluates a string, which
    # YouTube's Trusted Types policy rejects. Poll a fixed function directly.
    deadline = asyncio.get_running_loop().time() + 20
    while True:
        try:
            handle = await page.evaluate_handle("""([selector, id]) => {
                const player = document.querySelector('#movie_player');
                if (id && player?.getVideoData?.()?.video_id !== id) return null;
                return Array.from(document.querySelectorAll(selector)).find(video => {
                    const bounds = video.getBoundingClientRect();
                    return bounds.width > 0 && bounds.height > 0 && video.videoWidth > 0 &&
                           video.readyState >= 2 && Number.isFinite(video.duration) && video.duration > 0;
                });
            }""", [selector, youtube_id])
            video = handle.as_element()
            if video is not None:
                break
            await handle.dispose()
        except PlaywrightError as exc:
            if "Execution context was destroyed" not in str(exc):
                raise
        if asyncio.get_running_loop().time() >= deadline:
            return []
        await asyncio.sleep(.25)

    duration = await video.evaluate("video => { video.pause(); return video.duration; }")
    frames = []
    for timestamp in summary_frame_times(duration):
        try:
            image = await _sample(video, timestamp, youtube_id)
        except PlaywrightError:
            # A later navigation or renderer exit must not discard good samples.
            if frames:
                break
            raise
        if image:
            frames.append(image)
    return frames


async def _sample(video, timestamp, youtube_id):
    seeked = await video.evaluate("""(video, time) => new Promise(resolve => {
        if (Math.abs(video.currentTime - time) < 0.05 && !video.seeking) {
            resolve(true);
            return;
        }
        const finish = success => {
            clearTimeout(timeout);
            video.removeEventListener('seeked', onSeeked);
            video.removeEventListener('loadeddata', onSeeked);
            video.removeEventListener('canplay', onSeeked);
            resolve(success);
        };
        const onSeeked = () => {
            if (!video.seeking && video.readyState >= 2 &&
                Math.abs(video.currentTime - time) < 1) finish(true);
        };
        const timeout = setTimeout(() => finish(false), 7000);
        video.addEventListener('seeked', onSeeked);
        video.addEventListener('loadeddata', onSeeked);
        video.addEventListener('canplay', onSeeked);
        video.currentTime = time;
    })""", timestamp)
    if not seeked:
        return None
    # Prefer a decoded frame. This avoids capturing controls and removes
    # the dependency on a live compositor during an element screenshot.
    result = await video.evaluate("""(video, id) => {
        const player = video.closest('#movie_player:not(.ad-showing)');
        if (!video.isConnected || (id && player?.getVideoData?.()?.video_id !== id)) return null;
        const size = Math.max(video.videoWidth, video.videoHeight);
        if (!size || video.readyState < 2) return null;
        try {
            const canvas = document.createElement('canvas');
            const scale = Math.min(1, 640 / size);
            canvas.width = Math.max(1, Math.round(video.videoWidth * scale));
            canvas.height = Math.max(1, Math.round(video.videoHeight * scale));
            canvas.getContext('2d').drawImage(video, 0, 0, canvas.width, canvas.height);
            return canvas.toDataURL('image/jpeg', .7).split(',')[1];
        } catch { return ''; }
    }""", youtube_id)
    if result != '':
        return result
    try:
        image = await video.screenshot(type="jpeg", quality=65, timeout=3000)
    except PlaywrightTimeoutError:
        return None
    return base64.b64encode(image).decode("ascii")
