import {
  activitiesButton,
  activitiesCancelBtn,
  activitiesDialog,
  exitBtn,
  form,
  input,
  nextBtn,
  rematchButton,
  replyCancel,
  reportBtn,
  reportCancelBtn,
  reportCategory,
  reportDialog,
  reportForm,
  reportSubmitBtn,
} from './dom.js';
import { clearActivities, initPomodoroControls } from './activities.js';
import { recordSentMessage } from './local_stats.js';
import { closePickers } from './reactions.js';
import { armNext, clearReply, markFailed, resetNext } from './log.js';
import { addMessage } from './messages.js';
import { connect, exitChat, onVisibilityChange, send } from './socket.js';
import { initPreferences } from './preferences.js';
import { startStatsPolling, pullStats } from './stats.js';
import { state } from './state.js';
import { cancelViewportFrame, initViewport } from './viewport.js';

const TYPING_SEND_MS = 2000;
const SLASH_ACTIVITIES = {
  '/wyr': ['wyr', 'start'],
  '/trivia': ['trivia', 'start'],
  '/speed': ['speed_chat', 'start'],
  '/20q': ['twenty_q', 'start'],
  '/2t1l': ['two_truths', 'start'],
  '/pomo': ['pomodoro', 'open'],
  '/prompt': ['language_practice', 'next'],
};

initViewport();
initPomodoroControls(send);

document.addEventListener('pointerdown', (event) => {
  closePickers(event.target.closest('.message-row'));
});

document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') closePickers();
});

document.addEventListener('visibilitychange', onVisibilityChange);

nextBtn.addEventListener('click', () => {
  if (!(state.ws && state.ws.readyState === WebSocket.OPEN)) {
    connect();
    return;
  }

  if (state.paired && !nextBtn.classList.contains('danger')) {
    armNext();
    return;
  }

  resetNext();
  send({ type: 'next' });
});

exitBtn.addEventListener('click', exitChat);

if (rematchButton) {
  rematchButton.addEventListener('click', () => {
    if (state.paired) {
      send({ type: 'rematch', action: 'request' });
    }
  });
}

reportBtn.addEventListener('click', () => {
  if (state.paired) reportDialog.showModal();
});

if (activitiesButton && activitiesDialog) {
  activitiesButton.addEventListener('click', () => {
    if (state.paired) activitiesDialog.showModal();
  });
  activitiesCancelBtn?.addEventListener('click', () => activitiesDialog.close());
  activitiesDialog.querySelectorAll('[data-activity-mode]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const mode = btn.dataset.activityMode;
      const action = btn.dataset.activityAction || 'start';
      activitiesDialog.close();
      if (state.paired && mode) {
        send({ type: 'activity', mode, action });
      }
    });
  });
}

reportCancelBtn.addEventListener('click', () => reportDialog.close());

reportForm.addEventListener('submit', (event) => {
  event.preventDefault();
  if (!state.paired) return;
  if (send({ type: 'report', category: reportCategory.value })) {
    reportSubmitBtn.disabled = true;
  }
});

form.addEventListener('submit', (e) => {
  e.preventDefault();

  const text = input.value.trim();
  if (!text) return;

  input.value = '';
  state.lastTypingSent = 0;

  if (text === '/next') {
    send({ type: 'next' });
    return;
  }

  if (text === '/exit') {
    exitChat();
    return;
  }

  if (Object.hasOwn(SLASH_ACTIVITIES, text)) {
    if (state.paired) {
      const [mode, action] = SLASH_ACTIVITIES[text];
      send({ type: 'activity', mode, action });
    }
    return;
  }

  if (!state.paired) return;

  const id = ++state.msgId;
  const messageKeyId = state.messageKey + '-' + id;
  const replyTo = state.replyTarget;

  const sent = send({
    type: 'msg',
    text,
    id,
    message_id: messageKeyId,
    ...(replyTo ? { reply_to: replyTo } : {}),
  });
  addMessage(text, true, messageKeyId, replyTo, id, send);
  if (sent) recordSentMessage();
  if (!sent) markFailed(id);

  clearReply();
  input.focus({ preventScroll: true });
});

replyCancel.addEventListener('click', clearReply);

input.addEventListener('input', () => {
  if (!state.paired || !input.value.trim()) return;

  const now = Date.now();

  if (now - state.lastTypingSent >= TYPING_SEND_MS) {
    state.lastTypingSent = now;
    send({ type: 'typing' });
  }
});

pullStats();
const statsTimer = startStatsPolling();
initPreferences({
  onStart: () => {
    state.hasStarted = true;
    connect();
  },
  onSave: (preferences) => {
    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      send({ type: 'prefs', ...preferences });
    }
  },
});

window.addEventListener('pagehide', () => {
  clearInterval(statsTimer);
  clearTimeout(state.hideTimer);
  clearTimeout(state.confirmTimer);
  clearTimeout(state.heartbeatTimer);
  clearActivities();
  cancelViewportFrame();
});
