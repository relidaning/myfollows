const discussion = document.getElementById('discussion');
const discussionItems = document.getElementById('discussionItems');
const discussionStatus = document.getElementById('discussionStatus');
const discussionLink = document.getElementById('discussionLink');
const discussionTitle = document.getElementById('discussionTitle');
const commentDraft = document.getElementById('commentDraft');
const commentSend = document.getElementById('commentSend');
const commentKey = document.getElementById('commentKey');
const inboxSeen = document.getElementById('inboxSeen');
const inboxRefresh = document.getElementById('inboxRefresh');
const repliesButton = document.getElementById('repliesButton');
let discussionVideo = null, discussionGeneration = 0, posting = false, displayedReplies = [];
let inboxKey = '';
let inboxUnlocked = false;
const commentUnlock = document.getElementById('commentUnlock');

function commentHeaders(key) {
  const headers = {'Content-Type':'application/json', 'X-MyFollows-Comments':'1'};
  if (key) headers['X-Comment-Key'] = key;
  return headers;
}

function requireCommentKey() {
  inboxKey = '';
  inboxUnlocked = false;
  commentUnlock.hidden = false;
  discussionStatus.textContent = 'Enter the posting key to unlock this device.';
  commentKey.focus();
}

function rememberCommentAccess(key) {
  inboxUnlocked = true;
  inboxKey = key;
  commentKey.value = '';
  commentUnlock.hidden = true;
}
const drafts = new Map();

function originalLink(platform, id, parent) {
  if (platform === 'youtube') return 'https://www.youtube.com/watch?v=' + encodeURIComponent(id) +
    (parent ? '&lc=' + encodeURIComponent(parent) : '');
  return 'https://www.douyin.com/video/' + encodeURIComponent(id);
}

function renderComment(item, reply = false) {
  const article = document.createElement('article');
  const author = document.createElement('strong');
  author.textContent = item.author || 'Viewer';
  const body = document.createElement('p');
  body.textContent = reply ? item.body : item.text;
  article.append(author, body);
  if (reply) {
    const link = document.createElement('a');
    link.href = originalLink(item.platform, item.video_id, item.parent);
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.textContent = (item.title || 'Original video') + ' · Your comment “' + item.original + '”';
    article.appendChild(link);
    if (!item.seen) author.prepend('New · ');
  }
  return article;
}

async function refreshInbox(seen = null, background = false) {
  const key = inboxKey || (background ? '' : commentKey.value.trim());
  const generation = discussionGeneration;
  try {
    const response = await fetch('/api/replies', {
      method: seen ? 'POST' : 'GET',
      headers: commentHeaders(key),
      body: seen ? JSON.stringify({seen}) : undefined
    });
    if (response.status === 403) {
      if (!background && generation === discussionGeneration) requireCommentKey();
      else inboxUnlocked = false;
      return;
    }
    if (!response.ok) throw Error();
    const data = await response.json();
    if (!background && generation === discussionGeneration) rememberCommentAccess(key);
    const unread = data.items.filter(item => !item.seen);
    repliesButton.textContent = unread.length ? 'Replies (' + unread.length + ')' : 'Replies';
    if (generation !== discussionGeneration || discussionVideo || !discussion.open) return;
    displayedReplies = unread.map(item => item.number);
    inboxSeen.hidden = !displayedReplies.length;
    discussionStatus.textContent = data.tracked + ' tracked comments · ' + unread.length + ' new replies' +
      (data.errors ? ' · ' + data.errors + ' threads awaiting verification' : '');
    discussionItems.replaceChildren(...data.items.map(item => renderComment(item, true)));
  } catch {
    if (!background && generation === discussionGeneration) discussionStatus.textContent = 'Check the posting key and connection.';
  }
}

// One request per open video. The dialog shares the pending or completed result.
const commentsButton = document.getElementById('commentsButton');
function showCommentStatus(state, count) {
  const loading = state === 'loading';
  const error = state === 'error';
  const label = loading ? 'Loading comments…' : error ? 'Comments unavailable. Tap to retry.' :
    count === 1 ? '1 comment loaded' : count + ' comments loaded';
  commentsButton.dataset.state = state;
  commentsButton.title = label;
  commentsButton.setAttribute('aria-busy', String(loading));
  document.getElementById('commentFetchStatus').textContent = label;
  document.getElementById('commentBadge').textContent = loading ? '' : error ? '!' : String(count);
}

let commentRequest = null;
function preloadComments(id) {
  commentRequest?.controller.abort();
  showCommentStatus('loading');
  const controller = new AbortController();
  const result = fetch('/api/videos/' + encodeURIComponent(id) + '/comments', {
    signal: controller.signal, priority: 'low', cache: 'no-store', headers: {'X-MyFollows-Comments':'1'}
  }).then(async response => {
    if (!response.ok) return null;
    const data = await response.json();
    if (commentRequest?.controller === controller) commentRequest.requiresKey = !!data.requires_key;
    return Array.isArray(data.comments) ? data.comments : null;
  }).catch(() => null);
  result.then(items => {
    if (commentRequest?.controller !== controller) return;
    showCommentStatus(items ? 'ready' : 'error', items?.length);
  });
  commentRequest = {id, controller, result};
  return commentRequest;
}

async function openDiscussion(video) {
  if (discussion.open) return;
  const generation = ++discussionGeneration;
  discussionVideo = video;
  discussionItems.replaceChildren();
  discussionTitle.textContent = video ? 'Comments' : 'Replies';
  discussionLink.hidden = !video;
  document.getElementById('composer').hidden = !video;
  inboxRefresh.hidden = !!video;
  inboxSeen.hidden = true;
  commentKey.value = '';
  commentUnlock.hidden = true;
  discussionStatus.textContent = 'Loading…';
  discussion.classList.toggle('video-discussion', !!video);
  discussion.showModal();
  discussion.scrollTop = 0;
  if (!video) return refreshInbox();
  discussionLink.href = originalLink(video.platform, video.id);
  discussionLink.textContent = video.title || 'Open original video';
  commentDraft.value = drafts.get(video.id) || '';
  commentSend.textContent = 'Post publicly on ' + (video.platform === 'youtube' ? 'YouTube' : 'Douyin');
  commentSend.disabled = true;
  const request = commentRequest?.id === video.id && commentsButton.dataset.state !== 'error'
    ? commentRequest : preloadComments(video.id);
  const items = await request.result;
  if (generation !== discussionGeneration || request !== commentRequest) return;
  if (!items) {
    commentRequest = null;
    discussionStatus.textContent = 'Comments unavailable. Reopen to retry or open the original video above.';
    return;
  }
  commentUnlock.hidden = !request.requiresKey || !!inboxKey;
  discussionItems.replaceChildren(...items.map(item => renderComment(item)));
  discussionStatus.textContent = items.length ? 'Comments from the original video' : 'No comments visible.';
  commentSend.disabled = false;
}

commentSend.onclick = async () => {
  if (posting || !discussionVideo) return;
  const text = commentDraft.value.trim(), key = inboxKey || commentKey.value.trim();
  if (!text) { discussionStatus.textContent = 'Enter a comment.'; return; }
  if (!commentUnlock.hidden && !key) return requireCommentKey();
  const video = discussionVideo;
  if (!confirm(commentSend.textContent + ' using the signed-in account?\n\n' + text)) return;
  posting = true;
  commentSend.disabled = commentDraft.disabled = true;
  discussionStatus.textContent = 'Posting…';
  try {
    const response = await fetch('/api/videos/' + encodeURIComponent(video.id) + '/comments', {
      method:'POST', headers:commentHeaders(key), body:JSON.stringify({text})
    });
    const result = await response.json();
    if (response.status === 403) {
      requireCommentKey();
      commentSend.disabled = false;
      return;
    }
    if (!response.ok || !result.posted) throw Error();
    rememberCommentAccess(key);
    commentDraft.value = '';
    if (commentRequest?.id === video.id) {
      const items = await commentRequest.result;
      if (items) showCommentStatus('ready', items.unshift(result.posted));
    }
    discussionItems.prepend(renderComment(result.posted));
    discussionStatus.textContent = 'Posted. New responses will appear in Replies.';
    commentSend.disabled = false;
  } catch {
    discussionStatus.textContent = 'Posting unconfirmed. Check the original video before sending again.';
  } finally {
    posting = commentDraft.disabled = false;
  }
};
discussion.addEventListener('cancel', event => { if (posting) event.preventDefault(); });
discussion.addEventListener('close', () => {
  ++discussionGeneration;
  if (discussionVideo) {
    if (commentDraft.value) drafts.set(discussionVideo.id, commentDraft.value);
    else drafts.delete(discussionVideo.id);
  }
  commentKey.value = '';
  discussionVideo = null;
});
document.getElementById('discussionClose').onclick = () => { if (!posting) discussion.close(); };
commentsButton.onclick = () => openDiscussion(currentVideo);
repliesButton.onclick = () => openDiscussion(null);
inboxRefresh.onclick = () => refreshInbox();
inboxSeen.onclick = () => refreshInbox(displayedReplies);
setInterval(() => { if (inboxUnlocked && !document.hidden) refreshInbox(null, true); }, 60000);
