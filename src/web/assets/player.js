const playerOverlay = document.getElementById('playerOverlay');
const playerVideo = document.getElementById('playerVideo');
const playerFrame = document.getElementById('playerFrame');
const playerFallback = document.getElementById('playerFallback');
const playerDouyinStatus = document.getElementById('playerDouyinStatus');
const playerExternalLink = document.getElementById('playerExternalLink');
const playerYoutubeLink = document.getElementById('playerYoutubeLink');
const playerTitle = document.getElementById('playerTitle');
const playerChannelRow = document.getElementById('playerChannelRow');
const playerPlatformBadge = document.getElementById('playerPlatformBadge');
const playerChannelName = document.getElementById('playerChannelName');
const playerSourceLink = document.getElementById('playerSourceLink');
const playerYtNotice = document.getElementById('playerYtNotice');
const playerDate = document.getElementById('playerDate');
const playerUnfollowBtn = document.getElementById('playerUnfollowBtn');
const playerUnfollowDialog = document.getElementById('playerUnfollowDialog');
const playerUnfollowConfirm = document.getElementById('playerUnfollowConfirm');
const creatorRemovalNotice = document.getElementById('creatorRemovalNotice');
const pendingCreatorRemovals = new Set();
let creatorRemovalNoticeTimer;
const speedBadge = document.getElementById('speedBadge');
const playerStars = document.getElementById('playerStars');
const playerSummaryTags = document.getElementById('playerSummaryTags');
const playerAiControls = document.getElementById('playerAiControls');
const playerAiToggle = document.getElementById('playerAiToggle');
const playerAiPanel = document.getElementById('playerAiPanel');

function showPlayerAiPanel(open) {
  playerAiPanel.hidden = !open;
  playerAiToggle.setAttribute('aria-expanded', String(open));
  if (open) playerAiPanel.scrollTop = 0;
}

playerAiToggle.addEventListener('click', () => showPlayerAiPanel(playerAiPanel.hidden));
playerOverlay.addEventListener('click', event => {
  if (!playerAiControls.contains(event.target)) showPlayerAiPanel(false);
});
const personalTags = document.getElementById('playerPersonalTags');
personalTags.addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.isComposing) {
    e.preventDefault();
    e.stopPropagation();
    if (!e.repeat) submitPlayerRating();
  }
});
const playerRatingTags = document.getElementById('playerRatingTags');
const playerStarToggle = document.getElementById('playerStarToggle');
const playerWatchLaterToggle = document.getElementById('playerWatchLaterToggle');
const playerSubmitBtn = document.getElementById('playerSubmitBtn');
const playerRatingStatus = document.getElementById('playerRatingStatus');
const playerSheetToggle = document.getElementById('playerSheetToggle');
const playerRailBadge = document.getElementById('playerRailBadge');
const playerSheet = document.getElementById('playerSheet');
const playerSheetBackdrop = document.getElementById('playerSheetBackdrop');
const playerSheetClose = document.getElementById('playerSheetClose');

// The centered rating dialog (rating, tags and channel actions) — hidden by
// default, opened via the rail's tag icon, same idea as TikTok tucking
// comments behind one icon instead of showing them inline under the video.
function openSheet() {
  playerSheetToggle.setAttribute('aria-expanded', 'true');
  playerSheet.classList.add('show'); playerSheetBackdrop.classList.add('show');
  playerRatingStatus.textContent = '';
  requestAnimationFrame(() => requestAnimationFrame(() => {
    if (playerSheet.classList.contains('show') && !playerSheet.contains(document.activeElement)) {
      (playerStars.querySelector('[aria-pressed="true"]') || playerStars.firstElementChild)?.focus();
    }
  }));
}
function closeSheet() { if (playerUnfollowDialog.open) playerUnfollowDialog.close(); playerSheetToggle.setAttribute('aria-expanded', 'false'); playerSheet.classList.remove('show'); playerSheetBackdrop.classList.remove('show'); }
playerSheetToggle.addEventListener('click', openSheet);
playerSheetClose.addEventListener('click', closeSheet);
playerSheetBackdrop.addEventListener('click', closeSheet);
// Visibility transitions can temporarily reject focus. Restore focus
// once the sheet has appeared, without moving it away from an edited field.
playerSheet.addEventListener('transitionend', () => {
  if (playerSheet.classList.contains('show') && !playerSheet.contains(document.activeElement)) {
    (playerStars.querySelector('[aria-pressed="true"]') || playerStars.firstElementChild)?.focus();
  }
});


let activeUser = '';
let channelSettingsOrigin = null;
let currentPlatform = null;
let currentVideo = null;
let creatorsByName = {}; // populated by loadCreators(); {name: {platform, unlisted, ...}} — used by the channel header's Unlist button, which needs a creator's platform even though the grid only filters by name
let ytPlaying = true;
let ytVolume = 100;
let ytFallbackTimer = null;
let playbackRecoveryAttempted = false;
let douyinRefresh = null;
let douyinRetryTimer;
const DOUYIN_REFRESH_TIMEOUT_MS = 32000;
const DOUYIN_RETRY_TIMEOUT_MS = 15000;
let playbackGeneration = 0;
let playbackCycleStarted = false;
// Cross-origin message silence cannot distinguish a playing video from a
// blocked embed. A timeout may offer help, but must never hide/reload media.
const YT_LOAD_TIMEOUT_MS = 9000;

function armYtFallbackTimer() {
  clearTimeout(ytFallbackTimer);
  playerYtNotice.textContent = '';
  const generation = playbackGeneration;
  ytFallbackTimer = setTimeout(() => {
    if (generation !== playbackGeneration || currentPlatform !== 'youtube' || !currentVideo) return;
    playerYtNotice.textContent = ' · If playback is stuck, tap the creator name to open the source video.';
  }, YT_LOAD_TIMEOUT_MS);
}
playerFrame.addEventListener('load', () => {
  if (currentPlatform !== 'youtube') return;
  playerFrame.contentWindow.postMessage(JSON.stringify({event: 'listening', id: 'myfollows'}), 'https://www.youtube.com');
  for (const event of ['onStateChange', 'onError', 'onAutoplayBlocked']) {
    playerFrame.contentWindow.postMessage(JSON.stringify({event: 'command', func: 'addEventListener', args: [event]}), 'https://www.youtube.com');
  }
});
const DEFAULT_PLAYBACK_RATE = 1;

function fmtDate(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

// Full date + relative age, for the player dialog — the grid's fmtDate
// (month/day only) is compact enough for a card, but judging timeliness
// benefits from both the exact date and an at-a-glance "how old is this".
function fmtDateWithAge(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  const full = d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
  const days = Math.floor((Date.now() - d.getTime()) / 86400000);
  let age;
  if (days <= 0) age = 'today';
  else if (days === 1) age = '1 day ago';
  else if (days < 30) age = `${days} days ago`;
  else if (days < 365) age = `${Math.floor(days / 30)} mo ago`;
  else age = `${Math.floor(days / 365)} yr ago`;
  return `${full} · ${age}`;
}

function escapeHtml(s) {
  const d = document.createElement('div');
  d.textContent = s || '';
  return d.innerHTML.replaceAll('"', '&quot;');
}

const themeColor = document.querySelector('meta[name="theme-color"]');
const feedThemeColor = themeColor.content;
const playerThemeColor = getComputedStyle(document.documentElement).getPropertyValue('--player-bg').trim();

function setPlayerVisible(visible) {
  playerOverlay.classList.toggle('show', visible);
  document.documentElement.classList.toggle('player-open', visible);
  themeColor.content = visible ? playerThemeColor : feedThemeColor;
}

let playerVideos = [];
async function loadPlayerSummary(videoId, generation) {
  showPlayerAiPanel(false);
  playerAiControls.hidden = true;
  playerSummaryTags.hidden = false;
  playerSummaryTags.replaceChildren();
  playerRatingTags.replaceChildren();
  try {
    const response = await fetch(`/api/videos/${encodeURIComponent(videoId)}/summary`);
    if (!response.ok) return;
    const result = await response.json();
    if (generation !== playbackGeneration || currentVideo?.id !== videoId) return;
    const summary = result.summary || {
      pending: 'Queued for summarization.',
      backfill: 'Queued for summarization when sync is idle.',
      classified: 'Tags from the title only. No full summary is available.',
      failed: 'Summarization failed.',
      unavailable: 'No video frames were available to summarize.',
    }[result.status];
    if (!summary) return;
    document.getElementById('playerSummaryText').textContent = summary + (result.will_retry ?
      (result.retry_at > Date.now()/1000 ? ' Retry after ' + new Date(result.retry_at*1000).toLocaleString() : ' Queued for idle retry.') : '');
    if (['failed', 'unavailable', 'classified'].includes(result.status)) {
      const retry = document.createElement('button');
      retry.textContent = 'Retry AI summary';
      retry.onclick = async () => {
        retry.disabled = true;
        try {
          const res = await fetch(`/api/videos/${encodeURIComponent(videoId)}/summary/retry`, {method: 'POST'});
          if (!res.ok) throw Error();
          if (generation === playbackGeneration) {
            document.getElementById('playerSummaryText').textContent = 'Queued. Reopen this video later to see the result.';
            retry.remove();
          }
        } catch {
          retry.textContent = 'Could not queue. Try again';
          retry.disabled = false;
        }
      };
      playerSummaryTags.appendChild(retry);
    }
    const source = document.getElementById('playerSummarySource');
    source.hidden = !(result.summary && result.source);
    source.textContent = source.hidden ? '' : `Based on ${result.source}`;
    if (['ready','classified'].includes(result.status) && result.tags?.length) {
      const help = document.createElement('p');
      help.className = 'rating-key-help';
      const instructions = 'AI tags · Tap to disable or restore for this video. Changes save immediately.';
      help.textContent = instructions;
      playerRatingTags.append(help);
      for (const tag of result.tags) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'ai-tag';
        button.textContent = tag;
        button.addEventListener('click', () => filterByAiLabel(tag));
        playerSummaryTags.appendChild(button);

        const badge = document.createElement('button');
        badge.type = 'button';
        badge.className = 'ai-tag';
        badge.textContent = tag;
        function setEnabled(enabled) {
          badge.setAttribute('aria-pressed', String(enabled));
          button.hidden = !enabled;
          playerSummaryTags.hidden = !playerSummaryTags.querySelector('button:not([hidden])');
        }
        setEnabled(!result.disabled_tags?.includes(tag));
        badge.addEventListener('click', async () => {
          if (badge.disabled) return;
          const enabled = badge.getAttribute('aria-pressed') !== 'true';
          badge.disabled = true;
          try {
            const saved = await fetch(`/api/videos/${encodeURIComponent(videoId)}/ai-tag`, {
              method: 'POST', headers: {'Content-Type': 'application/json'},
              body: JSON.stringify({tag, enabled}),
            });
            if (!saved.ok) throw new Error();
            if (playerRatingTags.contains(badge)) {
              setEnabled(enabled);
              help.textContent = instructions;
            }
          } catch {
            help.textContent = 'Could not save this tag. Tap it to retry.';
          } finally {
            badge.disabled = false;
          }
        });
        playerRatingTags.appendChild(badge);
      }
    }
    playerAiControls.hidden = false;
  } catch {}
}

function openPlayer(v) {
  if (!playerOverlay.classList.contains('show')) playerVideos = (v.exposure?.feed === 'history' ? historyVideos : currentVideos).slice();
  playbackGeneration++;
  playbackCycleStarted = false;
  douyinRefresh?.abort();
  douyinRefresh = null;
  clearTimeout(douyinRetryTimer);
  closeSheet();
  playbackRecoveryAttempted = false;
  playerVideo.controls = true;
  playerYtNotice.textContent = '';
  playerDouyinStatus.textContent = '';
  playerFallbackMsg.textContent = 'This video could not be played. Retry or open it on the source platform.';
  lockBodyScroll();
  playerTitle.textContent = v.title || '(untitled)';
  playerPlatformBadge.className = `platform-badge ${v.platform}`;
  playerPlatformBadge.textContent = v.platform === 'youtube' ? 'YT' : 'DY';
  playerChannelName.textContent = `@${v.user || 'unknown'}`;
  playerDate.textContent = fmtDateWithAge(v.published_at);
  playerSourceLink.href = v.url;
  playerExternalLink.href = v.platform === 'youtube'
    ? `https://www.youtube.com/watch?v=${encodeURIComponent(v.id)}` : 'https://www.youtube.com/';
  playerExternalLink.hidden = v.platform !== 'youtube';
  playerYoutubeLink.hidden = v.platform !== 'youtube';
  playerYoutubeLink.href = playerExternalLink.href;
  playerRefreshBtn.hidden = false;
  playerSourceLink.setAttribute('aria-label', `Open this video on ${v.platform === 'youtube' ? 'YouTube' : 'Douyin'}`);
  playerSourceLink.title = v.platform === 'youtube' ? 'Open video on YouTube' : 'Open video on Douyin';
  updatePlayerUnfollowButton(v);
  setPlayerVisible(true);
  currentPlatform = v.platform;
  document.getElementById('playerCard').classList.toggle('youtube', v.platform === 'youtube');
  currentVideo = v;
  personalTags.value = (v.labels || []).join(', ');
  loadPlayerSummary(v.id, playbackGeneration);
  playerRefreshBtn.disabled = false;
  playerSkipBtn.disabled = false;
  playerSkipStatus.hidden = true;
  clearTimeout(ytFallbackTimer); // stop any pending "blocked" check armed for
    // whatever was playing before — otherwise it could fire later and show
    // the YouTube fallback message over an unrelated (possibly Douyin) video
  playerRefreshBtn.textContent = 'Retry';

  if (v.platform === 'youtube') {
    // YouTube videos play via the official embed iframe — no CDN proxying
    // needed (unlike Douyin's play_url, which 403s without a Referer).
    // enablejsapi=1 + origin let us drive play/pause via postMessage (see
    // togglePause) while the parent page has keyboard focus.
    ytPlaying = true;
    ytVolume = 100;
    playerVideo.pause();
    playerVideo.removeAttribute('src');
    playerVideo.classList.add('hidden');
    playerFallback.classList.remove('show');
    playerFrame.classList.remove('hidden');
    playerFrame.classList.remove('playable');
    playerFrame.src = `https://www.youtube.com/embed/${v.id}?autoplay=1&playsinline=1&fs=0&controls=1&enablejsapi=1&origin=${encodeURIComponent(location.origin)}`;
    armYtFallbackTimer();
  } else {
    playerFrame.classList.add('hidden');
    playerFrame.src = 'about:blank';
    playerVideo.classList.remove('hidden');
    playerFallback.classList.remove('show');
    playerVideo.style.removeProperty('--douyin-aspect');
    playerVideo.src = `/api/play/${v.id}`;
    playerVideo.playbackRate = DEFAULT_PLAYBACK_RATE;
  }

  preloadComments(v.id);
  renderPlayerMark(v);
  positionPlayerChrome();
}


function positionPlayerChrome() {
  if (!playerOverlay.classList.contains('show')) return;
  const media = currentPlatform === 'youtube' ? playerFrame : playerVideo;
  const bounds = media.getBoundingClientRect();
  const host = document.getElementById('playerMediaWrap').getBoundingClientRect();
  const style = document.getElementById('playerMediaWrap').style;
  const left = Math.max(0, bounds.left - host.left);
  const right = Math.max(0, host.right - bounds.right);
  style.setProperty('--media-left', `${left}px`);
  style.setProperty('--media-inset', `${right}px`);
  style.setProperty('--media-bottom', `${bounds.height ? Math.max(0, host.bottom - bounds.bottom) : 0}px`);
  style.setProperty('--ai-panel-height', `${Math.max(64, (bounds.height || host.height) - 104)}px`);
  style.setProperty('--media-right', `${Math.max(12, right + 12)}px`);
  if (currentPlatform === 'youtube' && bounds.height) {
    style.setProperty('--toggle-width', Math.max(0, Math.min(bounds.width * .65, bounds.width - 136)) + 'px');
    style.setProperty('--toggle-height', Math.max(0, Math.min(bounds.height * .6, bounds.height - 112)) + 'px');
    const controlsSpace = Math.min(110, bounds.height / 2);
    const buttonSize = Math.min(46, (bounds.height - controlsSpace - 12) / 3);
    const railHeight = 3 * buttonSize + 8;
    const railTop = Math.max(0, Math.min(
      (bounds.height - railHeight) / 2, bounds.height - controlsSpace - railHeight,
    ));
    style.setProperty('--youtube-rail-button-size', `${buttonSize}px`);
    style.setProperty('--youtube-rail-top', `${bounds.top - host.top + railTop}px`);
  }
  const rail = document.getElementById('playerRail');
  const railHeight = rail.getBoundingClientRect().height;
  const railCenter = Math.max(railHeight / 2, Math.min(host.height * .54, bounds.bottom - host.top - railHeight / 2 - 100));
  style.setProperty('--rail-center', `${railCenter}px`);
  const captionStyle = document.getElementById('playerCard').style;
  // On short frames the minimum touch size can push the rail into the bottom row.
  const railBounds = rail.getBoundingClientRect();
  const clearance = railBounds.bottom > bounds.bottom - 100 ? bounds.right - railBounds.left : 0;
  style.setProperty('--comment-clearance', Math.max(0, clearance) + 'px');
  captionStyle.setProperty('--video-left', `${bounds.width ? left : 0}px`);
  captionStyle.setProperty('--video-width', `${bounds.width || host.width}px`);
}
const playerLayoutObserver = new ResizeObserver(positionPlayerChrome);
playerLayoutObserver.observe(playerVideo);
playerLayoutObserver.observe(playerFrame);
playerLayoutObserver.observe(document.getElementById('playerMediaWrap'));
window.addEventListener('resize', positionPlayerChrome);

const SCORE_DESCRIPTIONS = ['Bad', 'Not interested', 'Fine', 'Great', 'Excellent'];

let playerSaveQueue = Promise.resolve();
function queuePlayerSave(v, labels) {
  const id = v.id, score = v.interest_score ?? null;
  const saving = playerSaveQueue.catch(() => {}).then(() => setScore(v, score, labels));
  playerSaveQueue = saving;
  saving.catch(() => {
    if (currentVideo?.id === id) playerRatingStatus.textContent = 'Could not save. Press Enter to retry.';
  });
  return saving;
}

function addPersonalFilter(tag) {
  const option = new Option('My tags: ' + tag, tag);
  option.dataset.personal = '';
  labelFilter.add(option);
  return option;
}

function filterByAiLabel(label) {
  labelFilter.querySelector('[data-ai-label]')?.remove();
  const option = document.createElement('option');
  option.dataset.aiLabel = label;
  option.textContent = `AI: ${label}`;
  labelFilter.appendChild(option);
  option.selected = true;
  closePlayer();
  loadVideos();
}

let submittingRating = false;
async function submitPlayerRating() {
  if (!currentVideo || submittingRating) return;
  if (!currentVideo.interest_score) {
    playerRatingStatus.textContent = 'Choose a score.';
    return;
  }
  const video = currentVideo, generation = playbackGeneration;
  submittingRating = true; playerSubmitBtn.disabled = true;
  playerRatingStatus.textContent = 'Saving…';
  try {
    const tags = [...new Set(personalTags.value.split(/[,，]/).map(t => t.trim()).filter(Boolean))];
    const changed = JSON.stringify(tags) !== JSON.stringify(video.labels || []);
    personalTags.readOnly = true;
    await queuePlayerSave(video, changed ? tags : undefined);
    if (changed) {
      video.labels = tags;
      const known = new Set(Array.from(labelFilter.options, option => option.value));
      for (const tag of tags) if (!known.has(tag)) addPersonalFilter(tag);
    }
    if (generation !== playbackGeneration) return;
    closeSheet();
    await goToVideo(1);
  } catch {
    if (generation === playbackGeneration) playerRatingStatus.textContent = 'Could not save. Press Enter to retry.';
  } finally {
    personalTags.readOnly = false;
    submittingRating = false; playerSubmitBtn.disabled = false;
  }
}
playerSubmitBtn.addEventListener('click', submitPlayerRating);

function renderPlayerMark(v) {
  const focusedScore = playerStars.contains(document.activeElement) ? document.activeElement.dataset.score : null;
  // Rail icons are icon-only (no label text — there's no room in a 46px
  // circle), with the active/inactive state carried by the filled vs.
  // outline glyph plus the .active background color set in CSS.
  playerStarToggle.setAttribute('aria-pressed', String(!!v.starred));
  playerStarToggle.title = v.starred ? 'Starred — tap to unstar' : 'Star for later review';
  playerStarToggle.classList.toggle('active', !!v.starred);

  playerWatchLaterToggle.title = v.watch_later ? 'Queued for watch later — tap to remove' : 'Queue this (long) video to watch later';
  playerWatchLaterToggle.classList.toggle('active', !!v.watch_later);
  playerWatchLaterToggle.setAttribute('aria-pressed', String(!!v.watch_later));

  playerRailBadge.textContent = v.interest_score ?? '';
  playerRailBadge.classList.toggle('show', !!v.interest_score);

  playerStars.innerHTML = [1,2,3,4,5].map(n =>
    `<button class="star${v.interest_score >= n ? ' filled' : ''}" data-score="${n}" aria-pressed="${v.interest_score === n}" aria-label="${n} ${n === 1 ? 'star' : 'stars'}: ${SCORE_DESCRIPTIONS[n - 1]}"><span aria-hidden="true">${v.interest_score >= n ? '★' : '☆'}</span></button>`
  ).join('');
  document.getElementById('playerScoreDescription').textContent =
    SCORE_DESCRIPTIONS[v.interest_score - 1] || 'Choose a score (1–5)';
  playerStars.querySelectorAll('.star').forEach(starBtn => {
    starBtn.addEventListener('click', () => {
      const n = parseInt(starBtn.dataset.score, 10);
      v.interest_score = v.interest_score === n ? null : n; // clicking the active score clears it
      queuePlayerSave(v);
      renderPlayerMark(v);
    });
  });

  if (focusedScore) playerStars.querySelector(`[data-score="${focusedScore}"]`)?.focus();
}

playerVideo.addEventListener('loadedmetadata', () => {
  // Size the video and its loading placeholder from the same aspect ratio.
  if (playerVideo.videoWidth && playerVideo.videoHeight) {
    playerVideo.style.setProperty('--douyin-aspect', playerVideo.videoWidth / playerVideo.videoHeight);
  }
});

const VOLUME_STEP = 10; // percentage points, 0-100 scale (matches YouTube's IFrame API)
let speedBadgeTimer = null;

function nudgeVolume(delta) {
  let volumePct;
  if (currentPlatform === 'youtube') {
    // Same optimistic-tracking approach as ytPlaying — the iframe's actual
    // <video> is never reachable from our document (cross-origin), so this
    // can't read the real current volume back, only drive it one-way via
    // postMessage.
    ytVolume = Math.round(Math.min(100, Math.max(0, ytVolume + delta)));
    ytCommand('setVolume', [ytVolume]);
    volumePct = ytVolume;
  } else {
    const next = Math.round((playerVideo.volume * 100 + delta));
    playerVideo.volume = Math.min(100, Math.max(0, next)) / 100;
    volumePct = Math.round(playerVideo.volume * 100);
  }
  showBadge(`🔊 ${volumePct}%`);
}

const SEEK_STEP_SEC = 5;

function nudgeSeek(deltaSeconds) {
  if (!isFinite(playerVideo.duration)) return;
  playerVideo.currentTime = Math.min(playerVideo.duration, Math.max(0, playerVideo.currentTime + deltaSeconds));
  showBadge((deltaSeconds > 0 ? '+' : '') + deltaSeconds + 's');
}

function showBadge(text) {
  speedBadge.textContent = text;
  speedBadge.classList.add('show');
  clearTimeout(speedBadgeTimer);
  speedBadgeTimer = setTimeout(() => speedBadge.classList.remove('show'), 800);
}

function markPlayingVideoWatched() {
  const v = currentVideo;
  if (!v) return;
  if (!playbackCycleStarted && v.exposure) sendInteractions([{...v.exposure, type: 'play_start'}]);
  playbackCycleStarted = true;
  if (v.watched) return;
  v.watched = true;
  toggleWatched(v, true).catch(() => { v.watched = false; });
}
function repeatCompletedPlayback() {
  if (!currentVideo || !playbackCycleStarted) return;
  playbackCycleStarted = false;
  fetch(`/api/videos/${encodeURIComponent(currentVideo.id)}/play_completed`, {
    method: 'POST', keepalive: true,
  }).catch(() => {});
  if (playerSheet.classList.contains('show')) return;
  if (currentPlatform === 'youtube') {
    ytCommand('seekTo', [0, true]);
    ytCommand('playVideo');
  } else {
    playerVideo.currentTime = 0;
    playerVideo.play().catch(() => {});
  }
}

function promptPlaybackRating() {
  if (!currentVideo) return;
  if (currentPlatform === 'youtube') {
    ytCommand('pauseVideo');
    ytPlaying = false;
  } else {
    playerVideo.pause();
  }
  openSheet();
}
playerVideo.addEventListener('ended', () => {
  if (currentPlatform === 'douyin') repeatCompletedPlayback();
});

playerVideo.addEventListener('loadeddata', () => {
  clearTimeout(douyinRetryTimer);
  if (currentPlatform === 'douyin') playerDouyinStatus.textContent = '';
});
playerVideo.addEventListener('playing', () => {
  if (currentPlatform === 'douyin') markPlayingVideoWatched();
});

function resetDouyinPlayback() {
  playbackCycleStarted = false;
  clearTimeout(douyinRetryTimer);
  playerVideo.removeAttribute('src');
  playerVideo.load();
}

function showDouyinPlaybackFailure(message) {
  resetDouyinPlayback();
  playerVideo.classList.add('hidden');
  playerDouyinStatus.textContent = '';
  playerFallbackMsg.textContent = message;
  playerRefreshBtn.hidden = true;
  playerFallback.classList.add('show');
}

async function recoverDouyinPlayback() {
  if (!currentVideo || currentPlatform !== 'douyin' || douyinRefresh) return;
  const generation = playbackGeneration;
  const id = encodeURIComponent(currentVideo.id);
  const controller = new AbortController();
  douyinRefresh = controller;
  const timeout = setTimeout(() => controller.abort(), DOUYIN_REFRESH_TIMEOUT_MS);
  playbackRecoveryAttempted = true;
  resetDouyinPlayback();
  playerDouyinStatus.textContent = 'Refreshing the video link…';
  try {
    const res = await fetch(`/api/videos/${id}/refresh_play_url`, {
      method: 'POST', signal: controller.signal,
    });
    const data = await res.json();
    if (generation !== playbackGeneration) return;
    if (!res.ok || !data.ok) throw new Error(data.error || 'Douyin did not return a playable link.');
    playerDouyinStatus.textContent = 'Loading video…';
    playerVideo.src = `/api/play/${id}?retry=${Date.now()}`;
    playerVideo.playbackRate = DEFAULT_PLAYBACK_RATE;
    douyinRetryTimer = setTimeout(() => {
      if (generation === playbackGeneration) {
        showDouyinPlaybackFailure('The refreshed video did not load. Reopen the video to try again.');
      }
    }, DOUYIN_RETRY_TIMEOUT_MS);
  } catch (error) {
    if (generation !== playbackGeneration) return;
    showDouyinPlaybackFailure(controller.signal.aborted
      ? 'Refreshing the link timed out. Reopen the video to try again.'
      : `Could not refresh the link: ${error.message}`);
  } finally {
    clearTimeout(timeout);
    if (douyinRefresh === controller) douyinRefresh = null;
  }
}

playerVideo.addEventListener('error', () => {
  if (currentPlatform !== 'douyin' || !currentVideo || douyinRefresh || !playerVideo.getAttribute('src')) return;
  if (!playbackRecoveryAttempted) { recoverDouyinPlayback(); return; }
  showDouyinPlaybackFailure('The refreshed link did not play. Reopen the video to try again.');
});

const playerRefreshBtn = document.getElementById('playerRefreshBtn');
const playerFallbackMsg = document.getElementById('playerFallbackMsg');

// Valid player messages clear the optional loading hint. Only an explicit
// player error may replace the iframe with the error UI.
window.addEventListener('message', (event) => {
  if (event.origin !== 'https://www.youtube.com' || event.source !== playerFrame.contentWindow || currentPlatform !== 'youtube') return;
  let data;
  try { data = typeof event.data === 'string' ? JSON.parse(event.data) : event.data; } catch { return; }
  if (!data || !['onReady', 'onStateChange', 'infoDelivery', 'initialDelivery', 'onError', 'onAutoplayBlocked'].includes(data.event)) return;
  clearTimeout(ytFallbackTimer);
  playerYtNotice.textContent = '';
  if (data.event === 'onAutoplayBlocked') {
    ytPlaying = false;
    playerYtNotice.textContent = ' · Tap Play in the YouTube player to start.';
  }
  if (data.event === 'onError') {
    playbackCycleStarted = false;
    playerFrame.classList.add('hidden');
    const code = Number(data.info);
    const embeddingBlocked = code === 101 || code === 150;
    playerRefreshBtn.hidden = embeddingBlocked;
    const reasons = {
      2: 'YouTube rejected the video ID.',
      5: 'YouTube could not play this video in this browser.',
      100: 'This video is unavailable or private.',
      101: 'The owner does not allow this video to play in embedded players.',
      150: 'The owner does not allow this video to play in embedded players.',
      153: 'YouTube could not verify this embedded player. The browser may be withholding the site referrer.'
    };
    playerFallbackMsg.textContent = `YouTube error ${Number.isFinite(code) ? code : 'unknown'}: ${reasons[code] || 'YouTube could not play this embed.'} Open in YouTube to watch and rate later, or skip this video.`;
    playerFallback.classList.add('show');
  }
  const state = data.event === 'onStateChange' ? data.info : data.info?.playerState;
  if (state === 0) {
    ytPlaying = false;
    repeatCompletedPlayback();
  }
  if (state === 1 || state === 2) {
    ytPlaying = state === 1;
    playerFrame.classList.add('playable');
  } else if (state === 0 || data.event === 'onAutoplayBlocked' || data.event === 'onError') {
    playerFrame.classList.remove('playable');
  }
  if (state === 1) {
    playerFrame.classList.remove('hidden');
    playerFallback.classList.remove('show');
    markPlayingVideoWatched();
  }
});

playerRefreshBtn.addEventListener('click', () => {
  if (!currentVideo || currentPlatform !== 'youtube') return;
  playbackCycleStarted = false;
  playerFallback.classList.remove('show');
  playerFrame.classList.remove('hidden');
  playerFrame.classList.remove('playable');
  playerFrame.src = `https://www.youtube.com/embed/${currentVideo.id}?autoplay=1&playsinline=1&fs=0&controls=1&enablejsapi=1&origin=${encodeURIComponent(location.origin)}`;
  armYtFallbackTimer();
});

const playerSkipBtn = document.getElementById('playerSkipBtn');
const playerSkipStatus = document.getElementById('playerSkipStatus');
const skippedVideoIds = new Set();

playerSkipBtn.addEventListener('click', async () => {
  if (!currentVideo || !playerFallback.classList.contains('show') || playerSkipBtn.disabled) return;
  const generation = playbackGeneration;
  const id = currentVideo.id;
  playerSkipBtn.disabled = true;
  playerSkipStatus.hidden = true;
  try {
    const response = await fetch(`/api/videos/${encodeURIComponent(id)}/skip_playback`, {
      method: 'POST', signal: AbortSignal.timeout(10000),
    });
    if (!response.ok) throw new Error('Could not save the skip.');
    skippedVideoIds.add(id);
    currentVideos = currentVideos.filter(video => video.id !== id);
    grid.querySelector(`.card[data-id="${CSS.escape(id)}"]`)?.remove();
    refreshGridChrome();
    loadCreators();
    if (generation === playbackGeneration) {
      await goToVideo(1, {skipRating: true});
      if (generation === playbackGeneration) closePlayer();
    }
    playerVideos = playerVideos.filter(video => video.id !== id);
  } catch {
    if (generation === playbackGeneration) {
      playerSkipStatus.textContent = 'Could not save the skip. Try again.';
      playerSkipStatus.hidden = false;
    }
  } finally {
    if (generation === playbackGeneration) playerSkipBtn.disabled = false;
  }
});

function closePlayer() {
  commentRequest?.controller.abort();
  commentRequest = null;
  playbackGeneration++;
  douyinRefresh?.abort();
  douyinRefresh = null;
  clearTimeout(douyinRetryTimer);
  if (currentVideo?.exposure?.feed === 'history') loadHistory();
  playerVideos = [];
  currentVideo = null;
  currentPlatform = null;
  playerYtNotice.textContent = '';
  // Release focus before the hidden Home button can capture Space on a quick reopen.
  if (playerOverlay.contains(document.activeElement)) document.activeElement.blur();
  setPlayerVisible(false);
  if (feedMode === 'for_you') loadVideos();
  showPlayerAiPanel(false);
  closeSheet(); // reset for next open — otherwise the sheet could reopen already-expanded on an unrelated video
  unlockBodyScroll();
  clearTimeout(ytFallbackTimer);
  playerVideo.pause();
  playerVideo.removeAttribute('src');
  playerVideo.load();
  playerFrame.src = 'about:blank';
}

function returnToFeed() {
  if (playerOverlay.classList.contains('show')) closePlayer();
  if (activeUser) selectCreator('');
  else if (isSettingsRoute()) closeTools();
  else window.scrollTo(0, 0);
}

document.getElementById('playerHome').addEventListener('click', returnToFeed);

// The creator name links directly to the source video.

// Advancing to the next video requires a score.
let navLocked = false; // debounces both wheel (fires repeatedly per gesture) and touch swipes
async function goToVideo(delta, {skipRating = false} = {}) {
  if (!currentVideo || (navLocked && !skipRating)) return;
  const idx = playerVideos.findIndex(v => v.id === currentVideo.id);
  if (idx === -1) return;
  if (delta > 0 && !skipRating && !currentVideo.interest_score) {
    showBadge('Rate this video to continue ↑');
    promptPlaybackRating();
    return;
  }
  const nextIdx = idx + delta;
  if (nextIdx < 0) return;
  navLocked = true;
  if (nextIdx >= playerVideos.length && feedHasMore && currentVideo.exposure?.feed !== 'history') {
    const generation = playbackGeneration;
    await loadMoreVideos();
    if (generation !== playbackGeneration) { navLocked = false; return; }
  }
  if (nextIdx >= playerVideos.length) { navLocked = false; return; }
  openPlayer(playerVideos[nextIdx]);
  setTimeout(() => { navLocked = false; }, 400);
}

playerOverlay.addEventListener('wheel', (e) => {
  if (!playerOverlay.classList.contains('show') || navLocked) return;
  if (Math.abs(e.deltaY) < 20) return;
  e.preventDefault();
  goToVideo(e.deltaY > 0 ? 1 : -1);
}, { passive: false });

// Scrolling the caption or AI panel must stay on the current video.
for (const region of [document.getElementById('playerInfoOverlay'), playerAiControls]) {
  for (const event of ['wheel', 'touchstart', 'touchend', 'touchcancel']) {
    region.addEventListener(event, e => e.stopPropagation(), { passive: true });
  }
}

const SWIPE_THRESHOLD_PX = 60;
const SWIPE_LEFT_EDGE_PX = 32;

// Keep normal scrolling and media controls until a clear swipe is detected.
function bindSwipe(element, onSwipe, canStart, allowLeftward = false) {
  function horizontalDirection(x) {
    if (x <= SWIPE_LEFT_EDGE_PX) return 1;
    return allowLeftward ? -1 : 0;
  }

  let start = null;
  element.addEventListener('touchstart', event => {
    start = event.touches.length === 1 && canStart(event) ? event.touches[0] : null;
    // Safari can claim a history gesture before the first move.
    if (start && event.cancelable &&
        (start.clientX < 20 || (allowLeftward && start.clientX >= document.documentElement.clientWidth - 20))) {
      event.preventDefault();
    }
  }, {passive: false});
  element.addEventListener('touchmove', event => {
    if (event.touches.length !== 1) start = null;
    if (!start || !event.cancelable) return;
    const touch = event.touches[0];
    const dx = (touch.clientX - start.clientX) * horizontalDirection(start.clientX);
    const dy = Math.abs(touch.clientY - start.clientY);
    if (dx > 12 && dx > dy * 1.25) event.preventDefault();
  }, {passive: false});
  element.addEventListener('touchend', event => {
    const origin = start;
    start = null;
    if (!origin || event.touches.length) return;
    const touch = [...event.changedTouches].find(touch => touch.identifier === origin.identifier);
    if (!touch) return;
    const dx = touch.clientX - origin.clientX;
    const dy = touch.clientY - origin.clientY;
    const horizontal = Math.abs(dx) > Math.abs(dy) * 1.25;
    if (horizontal && dx * horizontalDirection(origin.clientX) <= 0) return;
    if (!horizontal && Math.abs(dy) <= Math.abs(dx) * 1.25) return;
    const distance = horizontal ? dx : dy;
    if (Math.abs(distance) < SWIPE_THRESHOLD_PX) return;
    if (onSwipe(horizontal, distance) && event.cancelable) event.preventDefault();
  }, {passive: false});
  element.addEventListener('touchcancel', () => { start = null; }, {passive: true});
}

for (const surface of document.querySelectorAll('#feedHeader, .layout, #headerControls')) {
  bindSwipe(surface, horizontal => {
    if (!horizontal) return false;
    if (isSettingsRoute()) closeTools();
    else if (activeUser) returnFromChannel();
    else openFeedMenu();
    return true;
  }, event => event.touches[0].clientX <= SWIPE_LEFT_EDGE_PX &&
    !event.target.closest('input, textarea, select, [contenteditable], .settings-nav'));
}

bindSwipe(playerOverlay, (horizontal, distance) => {
  if (horizontal) {
    returnToFeed();
  } else {
    if (navLocked) return false;
    goToVideo(distance < 0 ? 1 : -1);
  }
  return true;
}, event => {
  // Leave the native timeline available for scrubbing.
  return event.target !== playerVideo ||
    event.touches[0].clientY < playerVideo.getBoundingClientRect().bottom - 48;
}, true);

function ytCommand(func, args = []) {
  playerFrame.contentWindow.postMessage(
    JSON.stringify({ event: 'command', func, args }), 'https://www.youtube.com'
  );
}

// setPlaybackRate has to wait for the embedded YouTube page itself to load
// (not just openPlayer() setting playerFrame.src) — sent any earlier, the
// postMessage lands before YouTube's own listener is attached and is
// silently dropped, same as setVolume/play/pauseVideo above.
playerFrame.addEventListener('load', () => {
  if (currentPlatform === 'youtube') ytCommand('setPlaybackRate', [DEFAULT_PLAYBACK_RATE]);
});

// An embedded player receives its own pointer events. Only claim the center
// after playback starts so the initial YouTube play prompt remains usable.
document.getElementById('youtubeToggle').addEventListener('click', togglePause);
playerVideo.addEventListener('click', event => {
  if (currentPlatform !== 'douyin' || event.defaultPrevented || event.button !== 0) return;
  // Browsers retarget native control clicks to the video element.
  if (playerVideo.controls && event.clientY >= playerVideo.getBoundingClientRect().bottom - 48) return;
  event.preventDefault();
  togglePause();
}, {capture: true});

// Native video controls handle Space internally before it reaches the
// document's bubble listener. Intercept it here to avoid toggling twice.
playerVideo.addEventListener('keydown', e => {
  if (playerSheet.classList.contains('show')) return;
  if (e.key !== ' ' && e.code !== 'Space') return;
  e.preventDefault(); e.stopPropagation();
  if (!e.repeat) togglePause();
}, {capture: true});

function revealPlaybackControls() {
  if (!currentVideo) return;
  if (currentPlatform === 'youtube') {
    ytCommand('pauseVideo');
    ytPlaying = false;
  } else {
    playerVideo.controls = true;
    playerVideo.pause();
  }
  showBadge('Paused · use the video timeline');
}

function togglePause() {
  if (currentPlatform === 'youtube') {
    // YouTube handles keys inside its iframe. Forward playback commands
    // when the shortcut is used from the parent page.
    ytCommand(ytPlaying ? 'pauseVideo' : 'playVideo');
    ytPlaying = !ytPlaying;
    showBadge(ytPlaying ? '▶' : '❚❚');
    return;
  }
  if (playerVideo.paused) { playerVideo.play(); showBadge('▶'); }
  else { playerVideo.pause(); showBadge('❚❚'); }
}

function toggleVideoFocus() {
  playerOverlay.classList.toggle('video-focus');
  requestAnimationFrame(positionPlayerChrome);
}

// Grid-level shortcuts (only active while the player is closed): vim-style
// count prefix + command, e.g. "5" then "m" marks the first 5 visible
// videos watched. Bare "m" (no digits) means "1".
let keyCountBuffer = '';
let keyCountTimer = null;
function resetKeyCountBuffer() { keyCountBuffer = ''; }

function playFirstVideo() {
  if (currentVideos.length === 0) return;
  openPlayer(currentVideos[0]);
}

function markFirstNWatched(n) {
  const targets = currentVideos.slice(0, n).filter(v => !v.watched);
  if (targets.length === 0) return;
  targets.forEach(v => {
    v.watched = true;
    toggleWatched(v, true);
  });
  syncStatus.textContent = `Marked ${targets.length} watched`;
}

// "<N>i" (N = 1-5) scores the first visible video N — unlike "<N>m" (count
// prefix = how many videos), here the digit IS the score of a single video.
// Bare "i" with no digit buffered is a no-op: there's no sensible default score.
function scoreFirstVideo(score) {
  if (currentVideos.length === 0 || score < 1 || score > 5) return;
  const v = currentVideos[0];
  v.interest_score = score;
  queuePlayerSave(v);
  syncStatus.textContent = `Scored "${v.title.slice(0, 30)}…" ${score}★`;
}

document.addEventListener('keydown', window.myfollowsKeydown = (e) => {
  if (e.target?.closest?.('#discussion, #playerUnfollowDialog, #feedMenu')) return;
  if ((e.key === ' ' || e.code === 'Space') &&
      e.target?.closest?.('#commentsButton, #feedModes button, #feedHeader button, #creatorPagination button, #playerHome, #playerFallback button, #playerAiToggle')) return;
  if ((e.key === ' ' || e.code === 'Space') &&
      (e.ctrlKey || e.altKey || e.metaKey || e.shiftKey)) return;
  if (e.key === 'Escape') {
    // One level at a time: closes the rating sheet first if it's open,
    // so Escape doesn't skip past it straight to closing the whole player.
    if (playerSheet.classList.contains('show')) { closeSheet(); return; }
    if (!playerAiPanel.hidden) { showPlayerAiPanel(false); playerAiToggle.focus(); return; }
    if (currentVideo?.exposure?.feed === 'history') { closePlayer(); return; }
    closePlayer(); closeSidebar(); closeTools(); return;
  }
  if (isSettingsRoute() && !playerOverlay.classList.contains('show')) return;
  if (playerAiPanel.contains(e.target)) return;
  if (playerRatingTags.contains(e.target) && [' ', 'Enter'].includes(e.key)) return;

  const activeElement = document.activeElement;
  if (activeElement &&
      (['INPUT', 'TEXTAREA', 'SELECT'].includes(activeElement.tagName) || activeElement.isContentEditable)) return;

  if (playerOverlay.classList.contains('show') && playerSheet.classList.contains('show')) {
    if (e.key === ' ' || e.code === 'Space') {
      e.preventDefault();
      if (!e.repeat && playerSheet.contains(document.activeElement)) document.activeElement.click();
      return;
    }
    if (e.key === 'Enter') { e.preventDefault(); if (!e.repeat) submitPlayerRating(); return; }
  }

  if (playerOverlay.classList.contains('show')) {
    if (e.key >= '1' && e.key <= '5') {
      e.preventDefault();
      if (!e.repeat && currentVideo) {
        currentVideo.interest_score = Number(e.key);
        queuePlayerSave(currentVideo);
        renderPlayerMark(currentVideo);
      }
    }
    else if (e.key === 'ArrowUp') { e.preventDefault(); nudgeVolume(VOLUME_STEP); }
    else if (e.key === 'ArrowDown') { e.preventDefault(); if (!e.repeat) goToVideo(1); }
    else if (e.key === 'ArrowRight') { e.preventDefault(); nudgeSeek(SEEK_STEP_SEC); }
    else if (e.key === 'ArrowLeft') { e.preventDefault(); nudgeSeek(-SEEK_STEP_SEC); }
    else if (e.key === ' ' || e.code === 'Space') { e.preventDefault(); if (!e.repeat) togglePause(); }
    else if (e.key === 'p' || e.key === 'P') { e.preventDefault(); if (!e.repeat) revealPlaybackControls(); }
    else if (e.key === 'f' || e.key === 'F') { e.preventDefault(); toggleVideoFocus(); }
    return;
  }

  const activeTag = (document.activeElement && document.activeElement.tagName) || '';
  if (activeTag === 'INPUT' || activeTag === 'TEXTAREA' || activeTag === 'SELECT') return;

  if (e.key >= '0' && e.key <= '9') {
    keyCountBuffer += e.key;
    clearTimeout(keyCountTimer);
    keyCountTimer = setTimeout(resetKeyCountBuffer, 1500);
    return;
  }

  if (e.key === ' ' || e.code === 'Space') {
    e.preventDefault();
    playFirstVideo();
    resetKeyCountBuffer();
  } else if (e.key === 'm' || e.key === 'M') {
    e.preventDefault();
    markFirstNWatched(keyCountBuffer ? parseInt(keyCountBuffer, 10) : 1);
    resetKeyCountBuffer();
  } else if (e.key === 's' && !e.ctrlKey && !e.metaKey && !e.altKey) {
    resetKeyCountBuffer();
    openFeedMenu();
  } else if ((e.key === 'i' || e.key === 'I') && keyCountBuffer) {
    e.preventDefault();
    scoreFirstVideo(parseInt(keyCountBuffer, 10));
    resetKeyCountBuffer();
  } else {
    resetKeyCountBuffer();
  }
});
