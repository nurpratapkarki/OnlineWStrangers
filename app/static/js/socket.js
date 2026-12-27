import {
  exitBtn,
  exitLocalStatsEl,
  input,
  nextBtn,
  reportDialog,
  reportSubmitBtn,
} from './dom.js';
import {
  addMatchSummary,
  addNotice,
  addWaitingCard,
  bumpUnread,
  clearLog,
  hideTyping,
  markFailed,
  setPaired,
  setStatus,
  showTyping,
} from './log.js';
import { addMessage } from './messages.js';
import { addGameLauncherCard, clearActivities, handleActivityFrame } from './activities.js';
import {
  recordChatEnded,
  recordChatStarted,
  recordModerationWarning,
  recordReceivedMessage,
  renderLocalStatsStrip,
} from './local_stats.js';
import { clearRematchUI, handleRematchFrame } from './rematch.js';
import { getReactions, REACTION_EMOJI, renderReactions } from './reactions.js';
import { consumePendingRoomCode, getPreferences } from './preferences.js';
import { pullStats } from './stats.js';
import { state } from './state.js';

const BASE_TITLE = 'OnlineWStrangers';
const HEARTBEAT_WATCHDOG_MS = 45000;
const VISIBILITY_PROBE_TIMEOUT_MS = 10000;

function clearHeartbeatWatchdog() {
  clearTimeout(state.heartbeatTimer);
  state.heartbeatTimer = null;
}

function resetHeartbeatWatchdog(sock, timeoutMs = HEARTBEAT_WATCHDOG_MS) {
  clearHeartbeatWatchdog();
  state.heartbeatTimer = setTimeout(() => {
    if (sock !== state.ws) return;
    if (sock.readyState === WebSocket.OPEN || sock.readyState === WebSocket.CONNECTING) {
      sock.close();
    }
  }, timeoutMs);
}

function getDeviceId() {
  let id = null;
  try { id = localStorage.getItem('device_id'); } catch {}
  if (!id) {
    const m = document.cookie.match(/(?:^|; )device_id=([A-Za-z0-9_-]+)/);
    if (m) id = m[1];
  }
  if (!id) {
    // getRandomValues also works on plain http; randomUUID does not.
    const bytes = crypto.getRandomValues(new Uint8Array(24));
    id = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
  }
  try { localStorage.setItem('device_id', id); } catch {}
  document.cookie = `device_id=${id}; max-age=31536000; path=/; SameSite=Lax`;
  return id;
}

function wsUrl() {
  return (location.protocol === 'https:' ? 'wss://' : 'ws://') +
    location.host + '/ws?device=' + encodeURIComponent(getDeviceId());
}

function handleSystem(f) {
  switch (f.event) {
    case 'waiting':
      recordChatEnded();
      clearActivities();
      clearRematchUI();
      clearLog();
      setPaired(false);
      if (f.rematch) {
        setStatus('Waiting for your friend to join…', 'waiting');
        addNotice(
          f.code
            ? `Rematch room ${f.code} — waiting for your friend to join.`
            : (f.text || 'Waiting for your friend to join…'),
        );
      } else {
        setStatus('Looking for a stranger…', 'waiting');
        addWaitingCard();
      }
      break;

    case 'connected':
      clearActivities();
      clearRematchUI();
      clearLog();
      setPaired(true);
      recordChatStarted();
      setStatus(
        f.rematch ? 'Reconnected with your friend' : 'Chatting with a stranger',
        'connected',
      );
      addNotice(f.text || 'You are now connected.');
      if (!f.rematch) {
        addMatchSummary(f.shared_interests, f.match_quality);
      }
      if (f.active_mode === 'play_a_game') {
        addGameLauncherCard(send);
      }
      break;

    case 'partner_left':
      recordChatEnded();
      clearActivities();
      clearRematchUI();
      hideTyping();
      setPaired(false);
      setStatus('Stranger left. Press Next to find someone new.', 'left');
      addNotice(f.text || 'The stranger left the chat.');
      break;

    case 'rate_limited':
      markFailed(f.id);
      addNotice(f.text || 'You are sending messages too quickly.');
      break;

    case 'moderation_warning':
      if (!f.delivered) markFailed(f.id);
      recordModerationWarning();
      addNotice(f.text || 'Please keep the chat respectful.');
      break;

    case 'report_received':
      reportDialog.close();
      reportSubmitBtn.disabled = false;
      addNotice(f.text || 'Thanks. We received your report.');
      break;

    case 'report_error':
      reportSubmitBtn.disabled = false;
      addNotice(f.text || 'That report could not be submitted.');
      break;

    case 'restricted':
      if (!f.delivered) markFailed(f.id);
      recordModerationWarning();
      state.restrictionMessage = f.text || 'You are temporarily blocked from chatting.';
      break;

    default:
      addNotice(f.text || 'Something went wrong.');
  }
}

export function send(obj) {
  if (state.ws && state.ws.readyState === WebSocket.OPEN) {
    state.ws.send(JSON.stringify(obj));
    return true;
  }
  return false;
}

function handleFrame(f) {
  if (f.type === 'ping') {
    const reply = { type: 'pong' };
    if (typeof f.ts === 'number') reply.ts = f.ts;
    send(reply);
    return;
  }
  if (f.type === 'pong') return;

  if (f.type === 'msg') {
    hideTyping();
    recordReceivedMessage();
    addMessage(
      String(f.text ?? ''),
      false,
      typeof f.message_id === 'string' ? f.message_id : undefined,
      typeof f.reply_to === 'string' ? f.reply_to : undefined,
      undefined,
      send,
    );
    bumpUnread();
  } else if (f.type === 'reaction') {
    if (!state.messageNodes.has(f.message_id) || !REACTION_EMOJI.includes(f.emoji) ||
        typeof f.active !== 'boolean') return;

    const reactionState = getReactions(f.message_id);
    const actor = f.actor === 'mine' ? 'mine' : 'theirs';

    if (f.active) reactionState[actor] = f.emoji;
    else if (reactionState[actor] === f.emoji) reactionState[actor] = null;

    renderReactions(f.message_id, send);
  } else if (f.type === 'typing') {
    if (state.paired) showTyping();
  } else if (f.type === 'activity') {
    handleActivityFrame(f, send);
  } else if (f.type === 'rematch') {
    handleRematchFrame(f, send);
  } else if (f.type === 'system') {
    handleSystem(f);
  }
}

function onClosed(code) {
  recordChatEnded();
  clearHeartbeatWatchdog();
  clearActivities();
  clearRematchUI();
  renderLocalStatsStrip(exitLocalStatsEl, { allowReset: true });
  const kicked = code === 1008;
  const restricted = Boolean(state.restrictionMessage);

  hideTyping();
  setPaired(false);

  setStatus(
    state.leaving
      ? 'You left the chat'
      : restricted
        ? 'Chat restricted'
        : kicked
          ? 'Disconnected: too many messages'
          : 'Disconnected',
    state.leaving ? 'left' : 'off',
  );

  if (!state.leaving) {
    addNotice(
      restricted
        ? state.restrictionMessage
        : kicked
          ? 'You were disconnected for sending messages too fast.'
          : 'Connection lost.',
    );
  }

  state.restrictionMessage = '';
  nextBtn.textContent = 'New chat';
  nextBtn.disabled = false;
  exitBtn.disabled = true;
  input.placeholder = 'Press New chat to start';

  state.ws = null;
}

export function connect() {
  state.leaving = false;
  state.restrictionMessage = '';

  clearLog();
  setPaired(false);
  setStatus('Connecting…', 'waiting');

  nextBtn.textContent = 'Next';
  nextBtn.disabled = true;
  exitBtn.disabled = true;

  let sock;

  try {
    sock = new WebSocket(wsUrl());
  } catch {
    setStatus('Unable to connect', 'off');
    nextBtn.textContent = 'Retry';
    nextBtn.disabled = false;
    addNotice('Could not create a WebSocket connection.');
    return;
  }

  state.ws = sock;

  sock.onopen = () => {
    if (sock !== state.ws) return;
    resetHeartbeatWatchdog(sock);
    const roomCode = consumePendingRoomCode();
    sock.send(
      JSON.stringify({
        type: 'prefs',
        ...getPreferences(),
        ...(roomCode ? { room_code: roomCode } : {}),
      }),
    );
    nextBtn.disabled = false;
    exitBtn.disabled = false;
  };

  sock.onmessage = (e) => {
    if (sock !== state.ws) return;
    resetHeartbeatWatchdog(sock);

    let f;
    try {
      f = JSON.parse(e.data);
    } catch {
      return;
    }

    handleFrame(f);
  };

  sock.onerror = () => {
    if (sock === state.ws) {
      setStatus('Connection error', 'off');
    }
  };

  sock.onclose = (e) => {
    if (sock === state.ws) onClosed(e.code);
  };
}

export function exitChat() {
  state.leaving = true;
  send({ type: 'exit' });
}

export function onVisibilityChange() {
  if (!document.hidden) {
    state.unread = 0;
    document.title = BASE_TITLE;
    pullStats();
    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      send({ type: 'ping', ts: Date.now() });
      resetHeartbeatWatchdog(state.ws, VISIBILITY_PROBE_TIMEOUT_MS);
    }
  }
}
