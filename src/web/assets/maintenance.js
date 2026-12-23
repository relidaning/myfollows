// The server owns the work; leaving/reloading this page does not cancel it.
async function runSync() {
  syncBtn.disabled = true;
  syncBtn.textContent = 'Starting…';
  syncStatus.textContent = 'Starting background sync…';
  try {
    const res = await fetch('/api/sync/start', {method: 'POST'});
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Could not start sync.');
    syncStatus.textContent = data.status === 'already_running'
      ? 'A sync is already running. You can keep browsing.'
      : 'Sync started in the background. You can keep browsing.';
  } catch (error) {
    syncStatus.textContent = `${error.message} Check the status below before retrying.`;
  } finally {
    syncBtn.disabled = false;
    syncBtn.textContent = 'Sync';
    pollSyncStatus();
  }
}

async function runBackfill() {
  backfillBtn.disabled = true;
  const originalLabel = backfillBtn.textContent;
  backfillBtn.textContent = 'Fixing…';
  showBusy('Fetching playable links for old videos…');
  try {
    const res = await fetch('/api/backfill?limit=50', { method: 'POST' });
    const data = await res.json();
    if (data.error) {
      syncStatus.textContent = data.error;
    } else {
      syncStatus.textContent = `Fixed ${data.updated} (${data.remaining} left)`;
      loadVideos();
    }
  } catch (e) {
    syncStatus.textContent = 'Backfill failed — is the container running?';
  }
  hideBusy();
  backfillBtn.textContent = originalLabel;
  backfillBtn.disabled = false;
}

// Login polling. Each poll is scheduled only after the previous one has
// answered (/api/status waits on the server's sync/login lock, so a fixed
// setInterval stacked requests behind it), and nothing polls while the tab
// is hidden — it resumes with an immediate poll when the tab is shown again.
const LOGIN_POLL_MS = 2500;
// A failed /api/login/start (captcha wall, stale selector) costs a full
// Douyin page load in a fresh context, and repeating it back-to-back only
// feeds Douyin's risk control — so automatic retries back off, doubling
// from 15 s up to 10 min. "Retry now" skips the wait.
const LOGIN_RETRY_MIN_MS = 15000;
const LOGIN_RETRY_MAX_MS = 600000;
let pollTimer = null;
let loginPolling = false;
let loginStarting = false;
let loginRetryMs = 0;
let loginRetryAt = 0;

function scheduleLoginPoll(delay = LOGIN_POLL_MS) {
  clearTimeout(pollTimer);
  pollTimer = null;
  if (!loginPolling || document.hidden) return;
  pollTimer = setTimeout(async () => {
    pollTimer = null;
    try { await checkLogin(); } catch (e) { /* server unreachable — keep polling */ }
    scheduleLoginPoll();
  }, delay);
}

async function checkLogin() {
  const res = await fetch('/api/status');
  const data = await res.json();
  if (data.logged_in) {
    loginOverlay.classList.remove('show');
    // init() already loaded the grid/sidebar; only reload when we got here
    // by polling through a login (loginPolling set), i.e. the session changed.
    if (loginPolling) {
      loginPolling = false;
      loadVideos();
      loadCreators();
    }
    return true;
  }
  loginOverlay.classList.add('show');
  if (data.in_progress) {
    loginRetryBtn.hidden = true;
    qrWrap.innerHTML = `<img src="/api/login/qr.png?ts=${Date.now()}" alt="QR code">`;
  } else if (Date.now() >= loginRetryAt) {
    await startLogin();
  }
  return false;
}

async function startLogin() {
  if (loginStarting) return;
  loginStarting = true;
  loginRetryBtn.hidden = true;
  qrWrap.innerHTML = '<span class="placeholder">Loading QR…</span>';
  let data;
  try {
    const res = await fetch('/api/login/start', { method: 'POST' });
    data = await res.json();
  } catch (e) {
    data = { error: 'Could not reach the server to start the Douyin login' };
  }
  loginStarting = false;
  if (data.status === 'qr_ready') {
    loginRetryMs = 0;
    loginRetryAt = 0;
    qrWrap.innerHTML = `<img src="/api/login/qr.png?ts=${Date.now()}" alt="QR code">`;
    return;
  }
  loginRetryMs = Math.min(loginRetryMs ? loginRetryMs * 2 : LOGIN_RETRY_MIN_MS, LOGIN_RETRY_MAX_MS);
  loginRetryAt = Date.now() + loginRetryMs;
  const wait = loginRetryMs < 60000 ? `${loginRetryMs / 1000} s` : `${Math.round(loginRetryMs / 60000)} min`;
  const msg = data.message || data.error || 'Could not start the Douyin login';
  qrWrap.innerHTML = `<span class="placeholder">${escapeHtml(msg)}</span>`;
  loginRetryBtn.textContent = `Retry now (automatic retry in ${wait})`;
  loginRetryBtn.hidden = false;
}

// An abandoned YouTube login window never reports success, so stop asking
// after 10 minutes instead of polling for as long as the tab stays open.
const YT_LOGIN_POLL_MAX_MS = 600000;
let ytPollTimer = null;
let ytPolling = false;
let ytPollDeadline = 0;

function stopYoutubeLoginPoll() {
  ytPolling = false;
  clearTimeout(ytPollTimer);
  ytPollTimer = null;
}

function scheduleYoutubeLoginPoll(delay = LOGIN_POLL_MS) {
  clearTimeout(ytPollTimer);
  ytPollTimer = null;
  if (!ytPolling || document.hidden) return;
  ytPollTimer = setTimeout(async () => {
    ytPollTimer = null;
    try { await pollYoutubeLogin(); } catch (e) { /* server unreachable — keep polling */ }
    scheduleYoutubeLoginPoll();
  }, delay);
}

async function pollYoutubeLogin() {
  // Read the deadline before the request: the one poll a re-shown tab makes
  // after a long time hidden must still be able to report success.
  const expired = Date.now() >= ytPollDeadline;
  const res = await fetch('/api/youtube/status');
  const data = await res.json();
  if (data.logged_in) {
    stopYoutubeLoginPoll();
    syncStatus.textContent = 'Logged in to YouTube';
  } else if (expired && ytPolling) {
    stopYoutubeLoginPoll();
    syncStatus.textContent = 'Stopped waiting for the YouTube login — click Re-login to try again.';
  }
}

async function startYoutubeLogin() {
  try {
    const res = await fetch('/api/youtube/login/start', { method: 'POST' });
    const data = await res.json();
    if (data.status === 'window_opened') {
      syncStatus.textContent = 'A Chromium window just opened on your desktop — sign in there, this updates automatically once you\'re done.';
      ytPolling = true;
      ytPollDeadline = Date.now() + YT_LOGIN_POLL_MAX_MS;
      scheduleYoutubeLoginPoll();
    } else {
      syncStatus.textContent = data.error || data.message || 'Could not start YouTube login';
    }
  } catch (e) {
    syncStatus.textContent = 'Could not reach the server to start YouTube login';
  }
}

document.addEventListener('visibilitychange', () => {
  scheduleLoginPoll(0);
  scheduleYoutubeLoginPoll(0);
});

// One button drives both platforms' login flows at once: Douyin's QR
// overlay (always the automatic behavior when logged out — see
// checkLogin/startLogin) and YouTube's headed-Chromium popup, so the user
// doesn't have to know which one is actually stale before clicking.
async function runRelogin() {
  reloginBtn.disabled = true;
  loginOverlay.classList.add('show');
  loginPolling = true;
  scheduleLoginPoll();
  startLogin();
  await startYoutubeLogin();
  reloginBtn.disabled = false;
}

unwatchedOnly.addEventListener('change', loadVideos);
summaryOnly.addEventListener('change', () => {
  try {
    localStorage.setItem(summaryOnlyStorageKey, String(summaryOnly.checked));
  } catch {
    // Apply the filter even if the browser cannot save it.
  }
  loadVideos();
});
showUnlisted.addEventListener('change', () => {
  creatorPage = 1;
  loadVideos();
  renderCreatorList();
});
starredOnly.addEventListener('change', loadVideos);
watchLaterOnly.addEventListener('change', loadVideos);
platformFilter.addEventListener('change', () => {
  creatorPage = 1;
  loadVideos();
  loadCreators();
});
labelFilter.addEventListener('change', loadVideos);
syncBtn.addEventListener('click', runSync);
backfillBtn.addEventListener('click', runBackfill);
const summaryBackfillBtn = document.getElementById('summaryBackfillBtn');
const summaryBackfillStatus = document.getElementById('summaryBackfillStatus');
const chart = document.getElementById('summaryChart');
let selectedHour = null;
let summaryTimer;
let readingSummary = false;
function summaryText(id, text) { document.getElementById(id).textContent = text; }
function hourLabel(time) {
  return new Date(time * 1000).toLocaleTimeString([], {hour:'2-digit', minute:'2-digit'});
}
const idleOnly = document.getElementById('idleOnly');
let recentHours = [];
idleOnly.addEventListener('change', () => { if (recentHours.length) drawAttempts(recentHours); });
function drawAttempts(records) {
  const hours = idleOnly.checked ? records.map(h => ({...h, ...h.idle})) : records;
  const total = h => h.ready + h.classified + h.unsuccessful;
  const max = Math.max(1, ...hours.map(total));
  const current = hours.find(h => h.start === selectedHour) || hours.at(-1);
  function highlight(hour) {
    for (const button of chart.children) button.setAttribute('aria-pressed', String(button.dataset.time === String(hour.start)));
    summaryText('summaryHour', [hourLabel(hour.start), 'Total ' + total(hour), 'Idle ' + hour.backfill,
      'Summarized ' + hour.ready, 'Tags only ' + hour.classified, 'Unsuccessful ' + hour.unsuccessful].join(' · '));
  }
  hours.forEach((h, i) => {
    const button = chart.children[i] || chart.appendChild(document.createElement('button'));
    button.title = hourLabel(h.start) + ' · Total ' + total(h) + ' · Idle ' + h.backfill;
    button.type = 'button';
    button.dataset.time = h.start;
    button.setAttribute('aria-label', hourLabel(h.start) + ', ' + total(h) + ' attempts, ' + h.backfill + ' idle');
    button.onclick = () => {
      selectedHour = h === hours.at(-1) ? null : h.start;
      highlight(h);
    };
    button.replaceChildren(...[h.ready, h.classified, h.unsuccessful].map(count => {
      const part = document.createElement('i');
      part.style.height = count * 100 / max + '%';
      if (!count) part.style.minHeight = '0';
      return part;
    }));
  });
  highlight(current);
}
function renderSummaries(data) {
  const active = data.active;
  summaryText('summaryState', data.state);
  summaryText('summaryActivity', active ?
    [active.backfill ? 'Idle backfill' : 'New or requested', active.platform === 'youtube' ? 'YouTube' : 'Douyin', 'Attempt ' + active.attempt, active.elapsed + 's', active.title].join(' · ') :
    'Updated ' + new Date().toLocaleTimeString());
  const coverage = document.getElementById('summaryCoverage');
  const sources = document.getElementById('summarySources');
  coverage.replaceChildren();
  sources.replaceChildren();
  let stopped = 0, classified = 0;
  for (const [id, name] of [['youtube','YouTube'],['douyin','Douyin']]) {
    const stats = data.platforms[id];
    if (!stats) continue;
    stopped += stats.exhausted;
    classified += stats.classified;
    const progress = document.createElement('progress');
    progress.max = stats.total;
    progress.value = stats.ready;
    progress.setAttribute('aria-label', name + ' summary coverage');
    coverage.append(name + ' · ' + stats.ready + ' / ' + stats.total + ' summarized · ' +
      (100 * stats.ready / stats.total).toFixed(1) + '%', progress);
    const row = document.createElement('p');
    row.textContent = name + ' · ' + stats.queued + ' queued (' + stats.rated_left +
      ' rated left including retries) · ' + stats.delayed + ' waiting · ' + stats.exhausted +
      ' stopped. ' + Object.entries(stats.sources).map(([key,n]) => key + ' ' + n).join(' · ');
    sources.append(row);
  }
  summaryText('jobsQueued', data.queued);
  summaryText('jobsDelayed', data.delayed);
  summaryText('jobsStopped', stopped);
  recentHours = data.hours;
  drawAttempts(recentHours);
  const sum = key => data.hours.reduce((n,h) => n+h[key],0);
  summaryText('summaryMetrics', data.attempts ?
    'All attempts ' + data.attempts + ' · ' + sum('backfill') + ' during idle time · ' +
    Math.round(sum('ready') * 100 / data.attempts) + '% summarized · ' + data.mean_seconds.toFixed(1) + 's avg' :
    'No completed attempts logged in this window.');
  const seconds = data.estimate_seconds;
  summaryText('summaryEstimate', seconds && data.enabled ? 'Estimated processing time for one pass · ' +
    (seconds >= 3600 ? (seconds / 3600).toFixed(1) + ' h' : Math.ceil(seconds / 60) + ' min') : '');
  const last = data.last;
  summaryText('summaryLast', (last ? ['Last attempt', new Date(last.time*1000).toLocaleString(), last.platform === 'youtube' ? 'YouTube' : 'Douyin',
    last.status, last.source, last.error].filter(Boolean).join(' · ') : '') + (data.incomplete ? ' · Log coverage incomplete' : ''));
  summaryText('summaryRetry', data.next_retry ? 'Next retry eligible ' + new Date(data.next_retry*1000).toLocaleString() : '');
  summaryBackfillBtn.disabled = !data.enabled || !(stopped + classified);
  summaryBackfillBtn.title = 'Restart stopped and title-only jobs. Existing summaries are preserved.';
}
async function pollSummaries() {
  clearTimeout(summaryTimer);
  if (readingSummary || !isSettingsRoute() || document.hidden) return;
  readingSummary = true;
  try {
    const res = await fetch('/api/summaries/status', {cache:'no-store', signal:AbortSignal.timeout(8000)});
    if (!res.ok) throw Error();
    const data = await res.json();
    if (!Array.isArray(data.hours) || !data.hours.length) throw Error();
    renderSummaries(data);
  } catch {
    summaryText('summaryState','Worker status unavailable · retrying');
  } finally {
    readingSummary = false;
    if (isSettingsRoute() && !document.hidden) summaryTimer = setTimeout(pollSummaries, 5000);
  }
}
document.addEventListener('visibilitychange', pollSummaries);
pollSummaries();

summaryBackfillBtn.addEventListener('click', async () => {
  summaryBackfillBtn.disabled = true;
  summaryBackfillStatus.textContent = 'Queuing summaries…';
  try {
    const response = await fetch('/api/summaries/backfill', {method: 'POST'});
    const result = await response.json();
    if (!response.ok) {
      summaryBackfillStatus.textContent = result.error || 'Could not queue summaries.';
      return;
    }
    summaryBackfillStatus.textContent = result.queued
      ? `Queued ${result.queued} for summarization when sync is idle.`
      : 'No additional videos to queue.';
  } catch {
    summaryBackfillStatus.textContent = 'Could not reach MyFollows to queue summaries.';
  } finally {
    summaryBackfillBtn.disabled = false;
    pollSummaries();
  }
});
reloginBtn.addEventListener('click', runRelogin);
loginRetryBtn.addEventListener('click', startLogin);
// Debounce server-side feed search while typing, especially on phones.
let searchTimer = null;
searchBox.addEventListener('input', () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(applySearch, 150);
});

let lastSyncSnapshot = '';
let syncPollTimer = null;
let syncStatusRequest = false;
function renderSyncStatus(data) {
  const states = data.platforms || {};
  const job = data.job || {};
  const running = job.running || Object.values(states).some(state => state.running || state.queued);
  syncBtn.disabled = !!running;
  syncBtn.textContent = running ? 'Syncing…' : 'Sync';
  const details = document.getElementById('syncPlatformStatus');
  details.replaceChildren();
  for (const [platform, name] of [['douyin', 'Douyin'], ['youtube', 'YouTube']]) {
    const state = states[platform] || {};
    const row = document.createElement('p');
    let status = 'Not synced since the server started.';
    if (state.running) status = 'Syncing in the background…';
    else if (state.queued) status = 'Waiting for the other platform…';
    else if (state.completed_at) {
      const time = new Date(state.completed_at).toLocaleString();
      status = Number.isFinite(state.new) && Number.isFinite(state.fetched)
        ? `${state.new} new videos added; ${state.fetched} videos fetched. Last finished: ${time}.`
        : `Counts unavailable. Last finished: ${time}.`;
      if (!state.ok) status += ` Incomplete: ${state.error || 'Please retry.'}`;
    }
    row.textContent = `${name}: ${status}`;
    details.appendChild(row);
  }
  const latest = Object.values(states).filter(state => Number.isFinite(state.total_in_db))
    .sort((a, b) => (b.completed_at || '').localeCompare(a.completed_at || ''))[0];
  document.getElementById('syncLibraryTotal').textContent = latest
    ? `Library: ${latest.total_in_db} videos across both platforms at the last update.` : '';
  if (job.error) syncStatus.textContent = job.error;
  else if (!running && job.completed_at) syncStatus.textContent = 'Background sync finished. See each platform’s result below.';
  return !!running;
}
async function pollSyncStatus() {
  clearTimeout(syncPollTimer);
  if (syncStatusRequest) return;
  syncStatusRequest = true;
  let running = false;
  try {
    if (!document.hidden) {
      const res = await fetch('/api/sync/status');
      if (!res.ok) throw new Error('status unavailable');
      const data = await res.json();
      running = renderSyncStatus(data);
      const snapshot = JSON.stringify(data.platforms);
      if (snapshot !== lastSyncSnapshot) {
        if (lastSyncSnapshot && !running) { loadVideos(); loadCreators(); }
        lastSyncSnapshot = snapshot;
      }
    }
  } catch {
    syncStatus.textContent = 'Sync status is unavailable. Your cached feed is still available; reconnect to check progress.';
  } finally {
    syncStatusRequest = false;
    syncPollTimer = setTimeout(pollSyncStatus, running ? 2500 : 15000);
  }
}
document.addEventListener('visibilitychange', () => { if (!document.hidden) pollSyncStatus(); });
pollSyncStatus();

(async function init() {
  // loadVideos/loadCreators are plain local-DB reads, but /api/status waits
  // on the same lock a sync holds for its whole run (60-90s at boot) — don't
  // gate the first render on it.
  loadVideos();
  loadCreators();
  const loggedIn = await checkLogin();
  if (!loggedIn) {
    loginPolling = true;
    scheduleLoginPoll();
  }
})();
