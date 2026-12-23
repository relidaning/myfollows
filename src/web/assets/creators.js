const PLAY_ICON = `<svg viewBox="0 0 24 24" fill="white"><path d="M8 5v14l11-7z"/></svg>`;

function card(v) {
  const el = document.createElement('div');
  el.className = 'card' + (v.watched ? ' watched' : '');
  el.dataset.id = v.id;
  el.innerHTML = `
    <button class="thumb-btn">
      <img loading="lazy" alt="">
      <span class="play-hint">${PLAY_ICON}</span>
    </button>
    <div class="meta">
      ${v.reason ? `<div class="pick-reason">${escapeHtml(v.reason)}</div>` : ''}
      <div class="title">${escapeHtml(v.title || '(untitled)')}</div>
      <div class="row">
        <span class="user" data-user="${escapeHtml(v.user)}">
          <span class="platform-badge ${v.platform}">${v.platform === 'youtube' ? 'YT' : 'DY'}</span>
          @${escapeHtml(v.user)}
        </span>
        <span class="date">${fmtDate(v.published_at)}</span>
      </div>
    </div>
  `;
  if (v.thumbnail_url) el.querySelector('.thumb-btn img').src = v.thumbnail_url;
  el.querySelector('.thumb-btn').addEventListener('click', () => openPlayer(v));
  el.querySelector('.user').addEventListener('click', () => selectCreator(v.user));
  return el;
}

async function setScore(video, score, labels) {
  const response = await fetch(`/api/videos/${encodeURIComponent(video.id)}/score`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ score, labels, exposure: video.exposure }),
  });
  if (!response.ok) throw new Error('Could not save score');
  if (feedMode === 'for_you' && !playerOverlay.classList.contains('show')) loadVideos();
  if (video.watched) {
    if (feedMode === 'latest' && unwatchedOnly.checked) loadVideos();
    loadCreators();
  }
}

async function setStarred(id, starred) {
  await fetch(`/api/videos/${id}/starred`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ starred }),
  });
}

async function setWatchLater(id, watch_later) {
  await fetch(`/api/videos/${id}/watch_later`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ watch_later }),
  });
}

// Purely a local DB flag — unlike unfollow/unsubscribe, this never touches
// the real Douyin/YouTube account, so no confirm() dialog and no "Working…"
// state needed. Hides (or reveals) this creator's videos from the default
// feed view while leaving the actual follow/subscription untouched.
async function toggleUnlisted(platform, name, unlisted) {
  await fetch('/api/creators/unlist', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ platform, name, unlisted }),
  });
  syncStatus.textContent = `${unlisted ? 'Unlisted' : 'Relisted'} ${name}`;
  loadCreators();
  loadVideos();
}

// Wired once (unlike the score buttons, which are rebuilt via innerHTML
// on every renderPlayerMark call) since playerStarToggle is a static element.
playerStarToggle.addEventListener('click', () => {
  if (!currentVideo) return;
  currentVideo.starred = !currentVideo.starred;
  setStarred(currentVideo.id, currentVideo.starred);
  renderPlayerMark(currentVideo);
});

playerWatchLaterToggle.addEventListener('click', () => {
  if (!currentVideo) return;
  currentVideo.watch_later = !currentVideo.watch_later;
  setWatchLater(currentVideo.id, currentVideo.watch_later);
  renderPlayerMark(currentVideo);
});

function creatorRemovalKey(video) {
  return JSON.stringify([video.platform, video.creator_id, video.creator_id ? null : video.id]);
}

function updatePlayerUnfollowButton(video) {
  playerUnfollowBtn.disabled = pendingCreatorRemovals.has(creatorRemovalKey(video));
  playerUnfollowBtn.textContent = playerUnfollowBtn.disabled ? 'Working…'
    : video.platform === 'youtube' ? 'Unsubscribe channel' : 'Unfollow channel';
}

function showCreatorRemovalNotice(message, pending = false) {
  clearTimeout(creatorRemovalNoticeTimer);
  creatorRemovalNotice.textContent = message;
  if (!pending) creatorRemovalNoticeTimer = setTimeout(() => { creatorRemovalNotice.textContent = ''; }, 10000);
}

async function waitForCreatorRemoval(jobId) {
  for (;;) {
    await new Promise(resolve => setTimeout(resolve, 1500));
    const response = await fetch(`/api/creator_removals/${encodeURIComponent(jobId)}`, {
      signal: AbortSignal.timeout(10000),
    });
    if (!response.ok) throw new Error('Could not check removal status.');
    const result = await response.json();
    if (result.status !== 'pending') return result;
  }
}

playerUnfollowBtn.addEventListener('click', () => {
  if (!currentVideo || playerUnfollowDialog.open) return;
  const youtube = currentVideo.platform === 'youtube';
  const channel = currentVideo.user || 'this channel';
  document.getElementById('playerUnfollowTitle').textContent =
    youtube ? `Unsubscribe from ${channel}?` : `Unfollow ${channel}?`;
  document.getElementById('playerUnfollowDetails').textContent =
    `MyFollows will try to ${youtube ? 'unsubscribe on YouTube' : 'unfollow on Douyin'}. ${currentVideo.creator_id ? 'Videos with this channel ID' : 'Only this video (channel ID unavailable)'} will be removed locally even if the platform change fails.`;
  playerUnfollowConfirm.textContent = youtube ? 'Unsubscribe' : 'Unfollow';
  playerUnfollowDialog.showModal();
});

playerUnfollowDialog.querySelector('form').addEventListener('submit', async event => {
  if (event.submitter !== playerUnfollowConfirm) return;
  event.preventDefault();
  if (!currentVideo || playerUnfollowBtn.disabled) return;
  const v = currentVideo;
  const generation = playbackGeneration;
  const key = creatorRemovalKey(v);
  const channel = v.user || 'this channel';
  const youtube = v.platform === 'youtube';
  const platform = youtube ? 'YouTube' : 'Douyin';
  pendingCreatorRemovals.add(key);
  playerUnfollowDialog.close();
  updatePlayerUnfollowButton(v);
  playerRatingStatus.textContent = '';
  try {
    const response = await fetch(`/api/videos/${encodeURIComponent(v.id)}/unfollow_creator`, {
      method: 'POST', signal: AbortSignal.timeout(10000),
    });
    const {job_id: jobId, error} = await response.json();
    if (!response.ok || !jobId) {
      const message = error || 'Could not start the removal.';
      if (generation === playbackGeneration) playerRatingStatus.textContent = message;
      else showCreatorRemovalNotice(message);
      return;
    }

    if (generation === playbackGeneration) closePlayer();
    showCreatorRemovalNotice(`${youtube ? 'Unsubscribing from' : 'Unfollowing'} ${channel}…`, true);
    const result = await waitForCreatorRemoval(jobId);
    if (result.status !== 'done') {
      showCreatorRemovalNotice(result.error || `Could not remove ${channel}.`);
      return;
    }

    playerVideos = playerVideos.filter(video => video === currentVideo || creatorRemovalKey(video) !== key);
    loadVideos();
    loadCreators();
    showCreatorRemovalNotice(result.live_unfollowed
      ? `${youtube ? 'Unsubscribed from' : 'Unfollowed'} ${channel}.`
      : `Removed ${result.videos_deleted} video(s) locally. The change on ${platform} could not be confirmed.`);
  } catch {
    showCreatorRemovalNotice(`Could not confirm the removal of ${channel}. Check ${platform} before trying again.`);
  } finally {
    pendingCreatorRemovals.delete(key);
    if (currentVideo && creatorRemovalKey(currentVideo) === key) updatePlayerUnfollowButton(currentVideo);
  }
});

function updateCardInPlace(id, watched) {
  const cardEl = grid.querySelector(`.card[data-id="${CSS.escape(id)}"]`);
  if (!cardEl) return;

  cardEl.classList.toggle('watched', watched);
}

function refreshGridChrome() {
  updateFeedFooter();
  if (feedHasMore && currentVideos.length === 0) { loadMoreVideos(); return; }
  const count = grid.children.length;
  countLabel.textContent = count ? ` · ${count}${feedHasMore ? ' loaded' : ''}` : '';
  if (count === 0) {
    empty.style.display = 'block';
    emptyMsg.textContent = summaryOnly.checked ? 'No videos with AI summaries match your filters.'
      : unwatchedOnly.checked
      ? "You're caught up. Try syncing, or turn off \"Unwatched or unrated\" in settings."
      : 'No videos match this filter.';
  }
}

async function toggleWatched(video, watched) {
  const response = await fetch(`/api/videos/${encodeURIComponent(video.id)}/watched`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ watched }),
  });
  if (!response.ok) throw new Error("Could not save watched state");
  updateCardInPlace(video.id, watched);
  if (unwatchedOnly.checked && video.interest_score) loadVideos();
  loadCreators();
}

function selectCreator(user) {
  if (user && isSettingsRoute()) {
    channelSettingsOrigin = {hash: location.hash, scrollY: window.scrollY};
  } else if (!user) {
    channelSettingsOrigin = null;
  }
  activeUser = user;
  renderCreatorActiveState();
  renderChannelHeader();
  loadVideos();
  closeSidebar(); // selecting a creator returns to their filtered feed
}

function returnFromChannel() {
  const origin = channelSettingsOrigin;
  selectCreator('');
  if (origin) {
    history.replaceState(null, '', location.pathname + location.search + origin.hash);
    syncSettingsPage();
    window.scrollTo(0, origin.scrollY);
  }
}

// Shown above the grid only when a specific creator is selected (not "All
// creators") — a second, more discoverable place for the same Unlist action
// as the sidebar row's hover button and the player dialog's toggle.
function renderChannelHeader() {
  const c = activeUser ? creatorsByName[activeUser] : null;
  if (!c) {
    channelHeader.classList.add('hidden');
    return;
  }
  channelHeader.classList.remove('hidden');
  channelHeaderName.textContent = c.name;
  channelUnlistBtn.textContent = c.unlisted ? 'Relist' : 'Unlist';
  channelUnlistBtn.classList.toggle('active', !!c.unlisted);
}

channelUnlistBtn.addEventListener('click', async () => {
  const c = activeUser ? creatorsByName[activeUser] : null;
  if (!c) return;
  await toggleUnlisted(c.platform, c.name, !c.unlisted);
  renderChannelHeader();
});

function renderCreatorActiveState() {
  creatorList.querySelectorAll('.creator-row').forEach(row => {
    row.classList.toggle('active', row.dataset.user === activeUser);
  });
}

const CREATORS_PER_PAGE = 20;
const creatorSearch = document.getElementById('creatorSearch');
const creatorSearchStatus = document.getElementById('creatorSearchStatus');
const creatorPagination = document.getElementById('creatorPagination');
const creatorPageStatus = document.getElementById('creatorPageStatus');
const creatorPreviousPage = document.getElementById('creatorPreviousPage');
const creatorNextPage = document.getElementById('creatorNextPage');
let creatorPage = 1;
let creatorRequest = 0;
let lastCreators = [];

// Rebuilds the sidebar from the last /api/creators response, filtered by
// the search box's text — split out from loadCreators so search input
// doesn't need a server round trip on every keystroke (see applySearch).
function renderCreatorList() {
  creatorList.innerHTML = '';

  const allRow = document.createElement('button');
  allRow.type = 'button';
  allRow.className = 'creator-row all';
  allRow.dataset.user = '';
  allRow.innerHTML = `<span class="cname">All creators</span>`;
  allRow.addEventListener('click', () => selectCreator(''));
  creatorList.appendChild(allRow);

  const q = creatorSearch.value.trim().toLowerCase();
  let creators = showUnlisted.checked ? lastCreators : lastCreators.filter(c => !c.unlisted);
  if (q) creators = creators.filter(c => c.name.toLowerCase().includes(q));

  creatorSearchStatus.textContent = creators.length ? `${creators.length} ${creators.length === 1 ? 'creator' : 'creators'}` : 'No creators match. Try another search or adjust the platform filter.';
  const pageCount = Math.max(1, Math.ceil(creators.length / CREATORS_PER_PAGE));
  creatorPage = Math.min(creatorPage, pageCount);
  creatorPagination.hidden = pageCount === 1;
  creatorPageStatus.textContent = `Page ${creatorPage} of ${pageCount}`;
  creatorPreviousPage.disabled = creatorPage === 1;
  creatorNextPage.disabled = creatorPage === pageCount;

  const start = (creatorPage - 1) * CREATORS_PER_PAGE;
  creators.slice(start, start + CREATORS_PER_PAGE).forEach(c => {
    const row = document.createElement('div');
    row.className = 'creator-row' + (c.unlisted ? ' unlisted' : '');
    row.dataset.user = c.name;
    const badge = c.unwatched_synced > 0 ? c.unwatched_synced : '';
    row.innerHTML = `
      <img src="${c.avatar_url}" loading="lazy" alt="" onerror="this.style.visibility='hidden'">
      <button class="cname creator-select" type="button">${escapeHtml(c.name)}</button>
      <span class="cbadge">${badge}</span>
      <button class="cunlist" title="${c.unlisted ? 'Relist — show their videos in your feed again' : 'Unlist — hide their videos from your feed without unfollowing'}">${c.unlisted ? 'Relist' : 'Unlist'}</button>
    `;
    row.addEventListener('click', () => selectCreator(c.name));
    row.querySelector('.cunlist').addEventListener('click', (e) => {
      e.stopPropagation();
      toggleUnlisted(c.platform, c.name, !c.unlisted);
    });
    creatorList.appendChild(row);
  });
  renderCreatorActiveState();
  renderChannelHeader();
}

creatorSearch.addEventListener('input', () => {
  creatorPage = 1;
  renderCreatorList();
});
creatorPreviousPage.addEventListener('click', () => {
  creatorPage--;
  renderCreatorList();
});
creatorNextPage.addEventListener('click', () => {
  creatorPage++;
  renderCreatorList();
});

async function loadCreators() {
  const request = ++creatorRequest;
  const params = new URLSearchParams();
  if (platformFilter.value) params.set('platform', platformFilter.value);
  const res = await fetch('/api/creators?' + params.toString());
  if (!res.ok) return;
  const data = await res.json();
  if (request !== creatorRequest) return;
  lastCreators = data.creators;
  creatorsByName = Object.fromEntries(lastCreators.map(c => [c.name, c]));
  renderCreatorList();
}

let currentVideos = [];

// Fetch only the current batch, with a cursor stable across watched removals.
