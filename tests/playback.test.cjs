const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const html = ['ui.html', 'assets/player.js', 'assets/creators.js'].map(name => fs.readFileSync(path.join(__dirname, '../src/web', name), 'utf8')).join('\n');
const source = html.slice(html.indexOf('function resetDouyinPlayback('), html.indexOf("playerVideo.addEventListener('error'"));
function element() {
  const classes = new Set();
  return {classList: {add: x => classes.add(x), remove: x => classes.delete(x)}, classes};
}
function context(fetch) {
  const ctx = {fetch, currentVideo: {id: 'first'}, currentPlatform: 'douyin', playbackGeneration: 1,
    playerVideo: element(), playerDouyinStatus: {}, playerFallback: element(),
    playerFallbackMsg: {}, playerRefreshBtn: {},
    playbackRecoveryAttempted: false, DEFAULT_PLAYBACK_RATE: 1,
    douyinRefresh: null, douyinRetryTimer: null, AbortController,
    DOUYIN_REFRESH_TIMEOUT_MS: 32000, DOUYIN_RETRY_TIMEOUT_MS: 15000,
    clearTimeout() {}, setTimeout(fn, delay) {ctx.timers.set(delay, fn); return delay;},
    timers: new Map()};
  ctx.playerVideo.removeAttribute = () => {delete ctx.playerVideo.src;};
  ctx.playerVideo.load = () => {};
  vm.createContext(ctx);
  vm.runInContext(source, ctx);
  return ctx;
}
(async () => {
  const success = context(async () => ({ok: true, json: async () => ({ok: true})}));
  await success.recoverDouyinPlayback();
  assert.match(success.playerVideo.src, /first\?retry=/);
  assert.equal(success.playerVideo.playbackRate, 1);
  assert.equal(success.douyinRefresh, null);
  assert.equal(success.playbackRecoveryAttempted, true);
  success.timers.get(15000)();
  assert.match(success.playerFallbackMsg.textContent, /refreshed video did not load/);
  assert.equal(success.playerFallback.classes.has('show'), true);

  const hanging = context((url, {signal}) => new Promise((resolve, reject) => {
    signal.addEventListener('abort', () => reject(signal.reason), {once: true});
  }));
  const refresh = hanging.recoverDouyinPlayback();
  assert.match(hanging.playerDouyinStatus.textContent, /Refreshing/);
  hanging.timers.get(32000)();
  await refresh;
  assert.match(hanging.playerFallbackMsg.textContent, /timed out/);
  assert.equal(hanging.douyinRefresh, null);

  let resolve;
  const stale = context(() => new Promise(r => {resolve = r;}));
  const pending = stale.recoverDouyinPlayback();
  stale.playbackGeneration++;
  stale.currentVideo = {id: 'second'};
  stale.playerVideo.src = 'second';
  resolve({ok: true, json: async () => ({ok: true})});
  await pending;
  assert.equal(stale.playerVideo.src, 'second');

  const failed = context(async () => {throw new Error('offline');});
  await failed.recoverDouyinPlayback();
  assert.match(failed.playerFallbackMsg.textContent, /offline/);
  assert.equal(failed.douyinRefresh, null);

  const markSource = html.slice(html.indexOf('function markPlayingVideoWatched()'), html.indexOf('function promptPlaybackRating()'));
  let calls = 0;
  const watched = {currentVideo: {id: 'v', watched: false}, playbackCycleStarted: false,
    toggleWatched: async () => {calls++;}};
  vm.createContext(watched); vm.runInContext(markSource, watched);
  watched.markPlayingVideoWatched(); watched.markPlayingVideoWatched();
  assert.equal(calls, 1);
  // Reproduce the reported failure: a video can play without sending messages.
  // Advancing the watchdog must leave the media untouched.
  const timerSource = html.slice(html.indexOf('function armYtFallbackTimer()'), html.indexOf("playerFrame.addEventListener('load'"));
  let watchdog;
  const timer = {clearTimeout() {}, setTimeout(fn) {watchdog = fn; return 1;},
    ytFallbackTimer: null, playerYtNotice: {textContent: ''}, playbackGeneration: 1,
    currentPlatform: 'youtube', currentVideo: {id: 'playing'}, YT_LOAD_TIMEOUT_MS: 9000,
    playerFrame: element(), playerFallback: element()};
  vm.createContext(timer); vm.runInContext(timerSource, timer);
  timer.armYtFallbackTimer(); watchdog();
  assert.equal(timer.playerFrame.classes.has('hidden'), false);
  assert.equal(timer.playerFallback.classes.has('show'), false);
  assert.match(timer.playerYtNotice.textContent, /creator name/);
  timer.armYtFallbackTimer(); timer.playbackGeneration++; watchdog();
  assert.equal(timer.playerYtNotice.textContent, '');

  // Explicit YouTube errors still surface; unrelated frames cannot affect playback.
  const messageSource = html.slice(html.indexOf("window.addEventListener('message',"), html.indexOf("playerRefreshBtn.addEventListener('click'"));
  let messageHandler;
  timer.window = {addEventListener(name, callback) {messageHandler = callback;}};
  timer.playerFrame.contentWindow = {};
  timer.playerFallbackMsg = {};
  timer.playerRefreshBtn = {};
  timer.markPlayingVideoWatched = () => {timer.playbackCycleStarted = true;};
  vm.runInContext(messageSource, timer);
  messageHandler({origin: 'https://www.youtube.com', source: {}, data: JSON.stringify({event: 'onError', info: 150})});
  assert.equal(timer.playerFrame.classes.has('hidden'), false);
  messageHandler({origin: 'https://www.youtube.com', source: timer.playerFrame.contentWindow,
    data: JSON.stringify({event: 'onError', info: 150})});
  assert.equal(timer.playerFrame.classes.has('hidden'), true);
  assert.equal(timer.playerFallback.classes.has('show'), true);
  assert.match(timer.playerFallbackMsg.textContent, /150.*owner does not allow/);
  assert.equal(timer.playerRefreshBtn.hidden, true);
  messageHandler({origin: 'https://www.youtube.com', source: timer.playerFrame.contentWindow,
    data: JSON.stringify({event: 'onError', info: 101})});
  assert.equal(timer.playerRefreshBtn.hidden, true);
  assert.match(timer.playerFallbackMsg.textContent, /skip this video/);
  messageHandler({origin: 'https://www.youtube.com', source: timer.playerFrame.contentWindow,
    data: JSON.stringify({event: 'onError', info: 153})});
  assert.match(timer.playerFallbackMsg.textContent, /153.*referrer/);
  assert.equal(timer.playerRefreshBtn.hidden, false);
  timer.playerFrame.classList.remove('hidden');
  timer.playerFallback.classList.remove('show');
  messageHandler({origin: 'https://www.youtube.com', source: timer.playerFrame.contentWindow,
    data: JSON.stringify({event: 'onAutoplayBlocked'})});
  assert.equal(timer.playerFrame.classes.has('hidden'), false);
  assert.equal(timer.playerFallback.classes.has('show'), false);
  assert.match(timer.playerYtNotice.textContent, /Tap Play/);
  assert.match(html, /referrerpolicy="strict-origin-when-cross-origin"/);
  assert.equal((html.match(/autoplay=1&playsinline=1/g) || []).length, 2);
  let sheetOpens = 0, pauses = 0, navigations = 0;
  let playRequests = 0, nativeReplays = 0;
  const handlers = {};
  const controls = {currentVideo: {id: 'v'}, currentPlatform: 'douyin',
    playbackCycleStarted: true, playerSheet: element(),
    fetch(url, options) {
      assert.equal(url, '/api/videos/v/play_completed');
      assert.equal(options.method, 'POST');
      playRequests++;
      return Promise.resolve();
    },
    playerVideo: {pause() {pauses++;}, play() {nativeReplays++; return Promise.resolve();},
      addEventListener(name, fn) {handlers[name] = fn;}},
    openSheet() {sheetOpens++;}, ytCommand(command) {assert.equal(command, 'pauseVideo');}};
  controls.playerSheet.classList.contains = name => controls.playerSheet.classes.has(name);
  vm.createContext(controls);
  vm.runInContext(html.slice(html.indexOf('function repeatCompletedPlayback()'), html.indexOf("playerVideo.addEventListener('playing'")), controls);
  handlers.ended();
  handlers.ended();
  assert.equal(sheetOpens, 0);
  assert.equal(pauses, 0);
  assert.equal(nativeReplays, 1);
  assert.equal(playRequests, 1);
  assert.equal(controls.playerVideo.currentTime, 0);
  controls.currentPlatform = 'youtube';
  controls.promptPlaybackRating();
  assert.equal(controls.ytPlaying, false);
  assert.equal(sheetOpens, 1);
  controls.currentVideo = null;
  controls.promptPlaybackRating();
  assert.equal(sheetOpens, 1);

  let keyHandler;
  const keyboard = {window: {}, document: {activeElement: {tagName: 'BODY'}, addEventListener(name, fn) {keyHandler = fn;}},
    playerOverlay: {classList: {contains: () => true}},
    playerSheet: {classList: {contains: () => false}},
    playerAiPanel: {contains: () => false},
    playerRatingTags: {contains: () => false},
    goToVideo(delta) {assert.equal(delta, 1); navigations++;}};
  vm.createContext(keyboard);
  vm.runInContext(html.slice(html.indexOf("document.addEventListener('keydown',"), html.indexOf('const PLAY_ICON')), keyboard);
  const down = {key: 'ArrowDown', preventDefault() {}};
  keyHandler(down);
  assert.equal(navigations, 1);
  keyHandler({...down, repeat: true});
  assert.equal(navigations, 1);
  for (const tagName of ['INPUT', 'TEXTAREA', 'SELECT']) {
    keyboard.document.activeElement = {tagName};
    keyHandler(down);
  }
  keyboard.document.activeElement = {isContentEditable: true};
  keyHandler(down);
  assert.equal(navigations, 1);
  assert.doesNotMatch(html, /playsinline loop|&loop=1/);
  assert.doesNotMatch(html, /id="playerProgressTrack"|id="playerSeek"/);
  assert.equal((html.match(/fs=0&controls=1&enablejsapi=1/g) || []).length, 2);
  console.log('Playback: recovery, stale responses, watched state, non-disruptive timeout, and explicit YouTube errors passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
