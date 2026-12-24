const grid = document.getElementById('grid');
const empty = document.getElementById('empty');
const emptyMsg = document.getElementById('emptyMsg');
const countLabel = document.getElementById('countLabel');
const unwatchedOnly = document.getElementById('unwatchedOnly');
const summaryOnly = document.getElementById('summaryOnly');
const summaryOnlyStorageKey = 'myfollows.summaryOnly';
try {
  summaryOnly.checked = localStorage.getItem(summaryOnlyStorageKey) === 'true';
} catch {
  // The filter still works for this page when browser storage is unavailable.
}
const showUnlisted = document.getElementById('showUnlisted');
const starredOnly = document.getElementById('starredOnly');
const watchLaterOnly = document.getElementById('watchLaterOnly');
const syncBtn = document.getElementById('syncBtn');
const backfillBtn = document.getElementById('backfillBtn');
const syncStatus = document.getElementById('syncStatus');
const loginOverlay = document.getElementById('loginOverlay');
const qrWrap = document.getElementById('qrWrap');
const loginRetryBtn = document.getElementById('loginRetryBtn');
const busyOverlay = document.getElementById('busyOverlay');
const busyText = document.getElementById('busyText');
const platformFilter = document.getElementById('platformFilter');
const labelFilter = document.getElementById('labelFilter');
const reloginBtn = document.getElementById('reloginBtn');
const searchBox = document.getElementById('searchBox');
const feedSearch = document.getElementById('feedSearch');
const channelHeader = document.getElementById('channelHeader');
const channelHeaderName = document.getElementById('channelHeaderName');
const channelUnlistBtn = document.getElementById('channelUnlistBtn');
const feedMenu = document.getElementById('feedMenu');
const feedBrand = document.getElementById('feedBrand');
const searchToggle = document.getElementById('searchToggle');
const headerControls = document.getElementById('headerControls');

// Shared by the creator drawer and the player: pins the body to its current
// scroll offset so a touch-scroll gesture that starts over a fixed overlay
// (the drawer, the player, the rating sheet) can't leak through and
// scroll the grid page underneath instead — confirmed 2026-08-07 this was
// happening with the rating sheet. Guarded by bodyScrollLocked so a
// closeSidebar()/closePlayer() call that fires when nothing was actually
// locked (e.g. selectCreator() calls closeSidebar() unconditionally, even
// on desktop where the drawer never opened) is a safe no-op rather than
// jumping the page to a stale remembered scroll position.
let bodyScrollLocked = false;
let bodyScrollY = 0;
function lockBodyScroll() {
  if (bodyScrollLocked) return;
  bodyScrollLocked = true;
  bodyScrollY = window.scrollY;
  document.body.style.top = `-${bodyScrollY}px`;
  document.body.classList.add('scroll-locked');
}
function unlockBodyScroll() {
  if (!bodyScrollLocked) return;
  bodyScrollLocked = false;
  document.body.classList.remove('scroll-locked');
  document.body.style.top = '';
  window.scrollTo(0, bodyScrollY);
}

// Settings is a normal page in the same app; browser Back returns to the feed.
function isSettingsRoute() { return location.hash.startsWith('#settings'); }
function syncSettingsPage() {
  const open = isSettingsRoute();
  if (feedMenu.open) feedMenu.close();
  if (open && !headerControls.classList.contains('open')) queueMicrotask(() => loadHistory());
  document.body.classList.toggle('settings-open', open);
  headerControls.classList.toggle('open', open);
  if (open) queueMicrotask(pollSummaries);
}
function openSettings() {
  feedMenu.close();
  location.hash = 'settings';
  syncSettingsPage();
  window.scrollTo(0, 0);
  document.getElementById('settingsTitle').focus({preventScroll: true});
}
function closeTools() {
  if (!isSettingsRoute()) return;
  history.replaceState(null, '', location.pathname + location.search);
  syncSettingsPage();
  window.scrollTo(0, 0);
  feedBrand.focus({preventScroll: true});
}
function closeSidebar() { closeTools(); }
function openFeedMenu() {
  if (!feedMenu.open && !activeUser && !isSettingsRoute()) feedMenu.showModal();
}
feedBrand.addEventListener('click', returnToFeed);
feedMenu.addEventListener('click', event => {
  if (event.target !== feedMenu) return;
  const bounds = feedMenu.getBoundingClientRect();
  if (event.clientX > bounds.right) feedMenu.close();
});
document.getElementById('menuSettings').addEventListener('click', openSettings);
document.getElementById('desktopSettings').addEventListener('click', openSettings);

function closeFeedSearch() {
  clearTimeout(searchTimer);
  searchBox.value = '';
  feedSearch.hidden = true;
  searchToggle.setAttribute('aria-expanded', 'false');
  searchToggle.focus({preventScroll: true});
  if (new URLSearchParams(feedParams).has('q')) applySearch();
}

document.getElementById('closeSearch').addEventListener('click', closeFeedSearch);
searchToggle.addEventListener('click', () => {
  if (!feedSearch.hidden) {
    closeFeedSearch();
    return;
  }
  feedSearch.hidden = false;
  searchToggle.setAttribute('aria-expanded', 'true');
  searchBox.focus();
});
document.getElementById('settingsBack').addEventListener('click', closeTools);
window.addEventListener('hashchange', syncSettingsPage);
syncSettingsPage();

function showBusy(text) {
  busyText.textContent = text;
  busyOverlay.classList.add('show');
}
function hideBusy() {
  busyOverlay.classList.remove('show');
}
const creatorList = document.getElementById('creatorList');
