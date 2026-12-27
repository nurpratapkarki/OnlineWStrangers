import {
  activitiesButton,
  activitiesDialog,
  dot,
  exitBtn,
  input,
  log,
  nextBtn,
  rematchButton,
  reportBtn,
  reportDialog,
  replyAuthorEl,
  replyTextEl,
  replyingEl,
  reportSubmitBtn,
  sendBtn,
  statusEl,
} from './dom.js';
import { state } from './state.js';

const CONFIRM_MS = 3000;
const TYPING_HIDE_MS = 3000;
const BASE_TITLE = 'OnlineWStrangers';
const TIPS = [
  'Say hi. There is a real person on the other side.',
  'You can hit Next any time, no hard feelings.',
  'Keep it kind. Strangers remember tone, not names.',
  'Do not share anything you would not shout in a cafe.',
  'You can reply to a specific message by swiping right on it.',
  'You can react to a message by tapping the ☺ button.',
  'You can copy a message by tapping the ⧉ button.',
  'Be respectful. Harassment will get you blocked.',
];

export function setStatus(text, stateName) {
  statusEl.textContent = text;
  dot.dataset.state = stateName;
}

export function isNearBottom() {
  return log.scrollHeight - log.scrollTop - log.clientHeight < 100;
}

export function scrollDown(smooth = true) {
  log.scrollTo({
    top: log.scrollHeight,
    behavior: smooth && !window.matchMedia('(prefers-reduced-motion: reduce)').matches
      ? 'smooth'
      : 'auto',
  });
}

export function append(el) {
  if (state.typingEl) {
    log.insertBefore(el, state.typingEl);
  } else {
    log.appendChild(el);
  }

  scrollDown();
  return el;
}

export function addNotice(text) {
  const el = document.createElement('div');
  el.className = 'notice';
  el.textContent = text;
  append(el);
}

export function addMatchSummary(interests, quality) {
  const labels = {
    great: 'Great match',
    good: 'Good match',
    random: 'Random match',
  };
  const safeInterests = Array.isArray(interests)
    ? interests.filter((interest) => typeof interest === 'string').slice(0, 5)
    : [];
  let interestText = 'No shared interests.';

  if (safeInterests.length === 1) {
    interestText = `You both like ${safeInterests[0]}.`;
  } else if (safeInterests.length === 2) {
    interestText = `You both like ${safeInterests[0]} and ${safeInterests[1]}.`;
  } else if (safeInterests.length > 2) {
    interestText = `You both like ${safeInterests.slice(0, -1).join(', ')}, and ${safeInterests[safeInterests.length - 1]}.`;
  }

  const el = document.createElement('div');
  el.className = 'match-summary';
  el.setAttribute('aria-label', 'Match details');

  const qualityLabel = document.createElement('strong');
  qualityLabel.className = 'match-quality';
  qualityLabel.textContent = labels[quality] || labels.random;

  const interestsLabel = document.createElement('span');
  interestsLabel.textContent = interestText;
  el.append(qualityLabel, interestsLabel);
  append(el);
}

export function addWaitingCard() {
  const el = document.createElement('div');
  el.className = 'waiting-card';

  const radar = document.createElement('div');
  radar.className = 'radar';

  for (let i = 0; i < 3; i++) {
    radar.appendChild(document.createElement('i'));
  }

  const heading = document.createElement('h2');
  heading.textContent = 'Looking for someone to talk to';

  const paragraph = document.createElement('p');
  paragraph.textContent = TIPS[Math.floor(Math.random() * TIPS.length)];

  el.append(radar, heading, paragraph);
  append(el);
}

export function clearReply() {
  state.replyTarget = null;
  replyingEl.hidden = true;
  replyAuthorEl.textContent = '';
  replyTextEl.textContent = '';
}

export function clearLog() {
  log.textContent = '';
  state.typingEl = null;
  state.messageNodes.clear();
  state.messageTexts.clear();
  state.messageReactions.clear();
  clearReply();
  clearTimeout(state.hideTimer);
}

export function showTyping() {
  if (!state.typingEl) {
    state.typingEl = document.createElement('div');
    state.typingEl.className = 'bubble typing';
    state.typingEl.setAttribute('aria-label', 'Stranger is typing');

    for (let i = 0; i < 3; i++) {
      state.typingEl.appendChild(document.createElement('i'));
    }
  }

  log.appendChild(state.typingEl);
  scrollDown();

  clearTimeout(state.hideTimer);
  state.hideTimer = setTimeout(hideTyping, TYPING_HIDE_MS);
}

export function hideTyping() {
  clearTimeout(state.hideTimer);

  if (state.typingEl) {
    state.typingEl.remove();
    state.typingEl = null;
  }
}

export function markFailed(id) {
  if (!Number.isInteger(id)) return;

  const el = log.querySelector(
    '.bubble.mine[data-id="' + id + '"]',
  );

  if (el) {
    el.classList.add('failed');
    el.closest('.message-row').classList.add('failed');
  }
}

export function resetNext() {
  clearTimeout(state.confirmTimer);
  nextBtn.classList.remove('danger');
  nextBtn.textContent = 'Next';
}

export function armNext() {
  nextBtn.classList.add('danger');
  nextBtn.textContent = 'Sure?';
  state.confirmTimer = setTimeout(resetNext, CONFIRM_MS);
}

export function setPaired(value) {
  resetNext();

  state.paired = value;
  reportBtn.disabled = !value;
  if (activitiesButton) activitiesButton.disabled = !value;
  if (rematchButton) {
    rematchButton.disabled = !value;
    if (!value) rematchButton.textContent = 'Keep in touch';
  }
  if (!value) {
    reportSubmitBtn.disabled = false;
    if (reportDialog.open) reportDialog.close();
    if (activitiesDialog && activitiesDialog.open) activitiesDialog.close();
  }
  if (!value) clearReply();
  input.disabled = !value;
  sendBtn.disabled = !value;

  input.placeholder = value
    ? 'Type a message…'
    : 'Waiting for a stranger…';

  if (value && !window.matchMedia('(pointer: coarse)').matches) {
    input.focus();
  }
}

export function bumpUnread() {
  if (!document.hidden) return;

  state.unread += 1;
  document.title = '(' + state.unread + ') ' + BASE_TITLE;
}
