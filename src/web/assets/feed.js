const FEED_BATCH_SIZE = 50;
let feedMode = 'latest';
const modeButtons = document.querySelectorAll('#feedModes [data-feed]');
modeButtons.forEach(button => button.addEventListener('click', () => {
  feedMode = button.dataset.feed;
  modeButtons.forEach(b => b.setAttribute('aria-pressed', String(b === button)));
  window.scrollTo(0, 0);
  loadVideos();
}));

function sendInteractions(events) {
  if (!events.length) return;
  fetch('/api/interactions', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({events}), keepalive: true
  }).then(response => {
    if (!response.ok) console.warn('Interaction recording failed', response.status);
  }).catch(() => console.warn('Interaction recording unavailable'));
}

const impressions = new IntersectionObserver(entries => {
  const events = [];
  for (const {target, intersectionRatio} of entries) {
    if (intersectionRatio < .5 || !target.isConnected || document.hidden ||
        playerOverlay.classList.contains('show')) continue;
    impressions.unobserve(target);
    events.push({...target.exposure, type: 'impression'});
  }
  sendInteractions(events);
}, {threshold: .5});
let feedGeneration = 0;
let feedCursor = null;
let feedHasMore = false;
let feedLoading = false;
let feedParams = '';
let feedController = null;
let feedRequestPromise = null;
let feedError = false;
const feedSentinel = document.getElementById('feedSentinel');
const feedMoreBtn = document.getElementById('feedMoreBtn');
const feedStatus = document.getElementById('feedStatus');
const feedObserver = new IntersectionObserver(entries => {
  if (entries.some(entry => entry.isIntersecting) && !feedError && !feedLoading &&
      !isSettingsRoute() && !playerOverlay.classList.contains('show')) loadMoreVideos();
}, {rootMargin: '400px'});
feedMoreBtn.addEventListener('click', () => loadMoreVideos());

function updateFeedFooter() {
  feedMoreBtn.hidden = !feedHasMore || feedLoading;
  feedMoreBtn.textContent = feedError ? 'Retry loading videos' : 'Load more';
  feedStatus.textContent = feedLoading ? 'Loading videos…' : feedError
    ? 'Could not load videos. Try again.' : !feedHasMore && currentVideos.length ? 'You’ve reached the end.' : '';
  feedObserver.unobserve(feedSentinel);
  if (feedHasMore && !feedLoading && !feedError) feedObserver.observe(feedSentinel);
  countLabel.textContent = currentVideos.length ? ` · ${currentVideos.length}${feedHasMore ? ' loaded' : ''}` : '';
}

function makeFeedParams() {
  const params = new URLSearchParams();
  params.set('limit', String(FEED_BATCH_SIZE));
  if (unwatchedOnly.checked) params.set('needs_review', 'true');
  if (showUnlisted.checked) params.set('show_unlisted', 'true');
  if (activeUser) params.set('user', activeUser);
  if (platformFilter.value) params.set('platform', platformFilter.value);
  const aiLabel = labelFilter.selectedOptions[0]?.dataset.aiLabel;
  if (aiLabel) params.set('ai_label', aiLabel);
  else if (labelFilter.value) params.set('label', labelFilter.value);
  if (starredOnly.checked) params.set('starred', 'true');
  if (watchLaterOnly.checked) params.set('watch_later', 'true');
  if (summaryOnly.checked) params.set('has_summary', 'true');
  if (searchBox.value.trim()) params.set('q', searchBox.value.trim());
  return params.toString();
}

async function loadMoreVideos() {
  if (feedLoading) return feedRequestPromise;
  if (!feedHasMore) return false;
  const generation = feedGeneration;
  const params = new URLSearchParams(feedParams);
  if (feedCursor) {
    params.set('cursor', feedCursor);
    params.set('metadata', 'false');
  }
  const controller = feedController = new AbortController();
  feedLoading = true;
  feedError = false;
  updateFeedFooter();
  feedRequestPromise = (async () => {
    try {
      const url = (feedMode === 'for_you' ? '/api/videos/recommended?' : '/api/videos?') + params.toString();
      const res = await fetch(url, {signal: controller.signal});
      if (!res.ok) throw new Error('Could not load videos');
      const data = await res.json();
      if (generation !== feedGeneration) return false;
      if (!Array.isArray(data.videos)) throw new Error('Invalid video response');
      if (data.label_categories) {
        const selected = labelFilter.selectedOptions[0];
        labelFilter.querySelectorAll('[data-personal]').forEach(option => option.remove());
        for (const tag of data.label_categories) {
          const option = addPersonalFilter(tag);
          if (selected?.hasAttribute('data-personal') && selected.value === tag) option.selected = true;
        }
      }
      const more = !!data.has_more;
      if (more && (!data.next_cursor || data.next_cursor === feedCursor)) throw new Error('Invalid video cursor');
      const seen = new Set(currentVideos.map(v => v.id));
      const page = data.videos.filter(v => {
        if (seen.has(v.id) || skippedVideoIds.has(v.id)) return false;
        seen.add(v.id); return true;
      });
      currentVideos.push(...page);
      const fragment = document.createDocumentFragment();
      page.forEach((v, index) => {
        const element = card(v);
        v.exposure = {id: v.id, feed: feedMode, position: currentVideos.length - page.length + index + 1};
        element.exposure = v.exposure;
        fragment.appendChild(element);
        impressions.observe(element);
      });
      grid.appendChild(fragment);
      if (playerOverlay.classList.contains('show') && currentVideo?.exposure?.feed !== 'history') {
        const queued = new Set(playerVideos.map(v => v.id));
        playerVideos.push(...page.filter(v => !queued.has(v.id)));
      }
      feedCursor = data.next_cursor || null;
      feedHasMore = more;
      empty.style.display = currentVideos.length || more ? 'none' : 'block';
      emptyMsg.textContent = searchBox.value.trim() ? 'No videos match your search.' :
        summaryOnly.checked ? 'No videos with AI summaries match your filters.' :
        unwatchedOnly.checked ? 'You’re caught up. Try syncing or change your feed settings.' : 'No videos match this filter.';
      return true;
    } catch (error) {
      if (generation !== feedGeneration || error.name === 'AbortError') return false;
      feedError = true;
      empty.style.display = 'none';
      return false;
    } finally {
      if (generation === feedGeneration) {
        feedLoading = false;
        feedRequestPromise = null;
        updateFeedFooter();
      }
    }
  })();
  return feedRequestPromise;
}

function applySearch() {
  loadVideos();
  renderCreatorList();
}
function loadVideos() {
  const nextParams = makeFeedParams();
  const changed = nextParams !== feedParams;
  if (changed && !isSettingsRoute() && !playerOverlay.classList.contains('show')) window.scrollTo(0, 0);
  feedGeneration++;
  feedController?.abort();
  feedLoading = false;
  feedRequestPromise = null;
  feedCursor = null;
  feedHasMore = true;
  feedError = false;
  feedParams = nextParams;
  currentVideos = [];
  impressions.disconnect();
  grid.replaceChildren();
  empty.style.display = 'none';
  return loadMoreVideos();
}

const historyList = document.getElementById('historyList');
const historyMore = document.getElementById('historyMore');
const historyStatus = document.getElementById('historyStatus');
let historyVideos = [];
let historyCursor = null;
let historyRequest;
historyMore.addEventListener('click', () => loadHistory(historyCursor));

async function loadHistory(cursor = null) {
  historyRequest?.abort();
  const request = historyRequest = new AbortController();
  const params = new URLSearchParams({history: 'true', show_unlisted: 'true', limit: '20'});
  if (cursor) params.set('cursor', cursor);
  else {
    historyVideos = [];
    historyList.replaceChildren();
    historyList.scrollTop = 0;
  }
  historyMore.hidden = true;
  historyStatus.textContent = 'Loading history…';
  try {
    const response = await fetch('/api/videos?' + params, {signal: request.signal});
    if (!response.ok) throw new Error('History unavailable');
    const data = await response.json();
    if (request.signal.aborted) return;
    for (const video of data.videos) {
      historyVideos.push(video);
      video.exposure = {id: video.id, feed: 'history', position: historyVideos.length};
      const row = document.createElement('button');
      row.type = 'button';
      row.innerHTML = '<img loading="lazy" alt=""><span><strong></strong><small></small></span>';
      if (video.thumbnail_url) row.querySelector('img').src = video.thumbnail_url;
      row.querySelector('strong').textContent = video.title || '(untitled)';
      row.querySelector('small').textContent = [video.platform === 'youtube' ? 'YouTube' : 'Douyin',
        video.user, new Date(video.last_played).toLocaleString()].join(' · ');
      row.addEventListener('click', () => openPlayer(video));
      historyList.append(row);
    }
    historyStatus.textContent = historyVideos.length ? '' : 'No videos played yet.';
    historyCursor = data.next_cursor;
    historyMore.textContent = 'Load more';
    historyMore.hidden = !historyCursor;
  } catch (error) {
    if (request.signal.aborted) return;
    historyStatus.textContent = 'Could not load history.';
    historyCursor = cursor;
    historyMore.textContent = 'Retry';
    historyMore.hidden = false;
  }
}
