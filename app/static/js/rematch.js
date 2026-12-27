import { rematchButton } from './dom.js';
import { addNotice, append } from './log.js';
import { saveRematchCode } from './local_stats.js';

let activeOfferCard = null;

export function clearRematchUI() {
  activeOfferCard = null;
  if (rematchButton) {
    rematchButton.textContent = 'Keep in touch';
  }
}

async function copyShareLink(url, button) {
  let ok = false;
  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(url);
      ok = true;
    } catch {
      ok = false;
    }
  }
  if (!ok) {
    const area = document.createElement('textarea');
    area.value = url;
    area.setAttribute('readonly', '');
    area.className = 'sr-copy-buffer';
    document.body.appendChild(area);
    try {
      area.select();
      ok = document.execCommand('copy');
    } catch {
      ok = false;
    }
    area.remove();
  }
  const previous = button.textContent;
  button.textContent = ok ? 'Copied!' : 'Copy failed';
  setTimeout(() => {
    button.textContent = previous;
  }, 1400);
}

function renderOfferCard(send) {
  if (activeOfferCard) return;
  const card = document.createElement('section');
  card.className = 'activity-card';
  card.setAttribute('aria-label', 'Rematch invite offer');

  const head = document.createElement('div');
  head.className = 'activity-card-head';
  const label = document.createElement('span');
  label.textContent = 'Keep in touch';
  head.appendChild(label);

  const heading = document.createElement('h3');
  heading.textContent = 'Stranger wants to create a one-time rematch code';

  const note = document.createElement('p');
  note.className = 'activity-note';
  note.textContent = 'No account required. Both of you can use the code once within 24 hours.';

  const actions = document.createElement('div');
  actions.className = 'activity-card-actions';

  const dismissBtn = document.createElement('button');
  dismissBtn.type = 'button';
  dismissBtn.className = 'btn quiet';
  dismissBtn.textContent = 'Not now';

  const acceptBtn = document.createElement('button');
  acceptBtn.type = 'button';
  acceptBtn.className = 'btn solid quiet';
  acceptBtn.textContent = 'Create code';

  dismissBtn.addEventListener('click', () => {
    dismissBtn.disabled = true;
    acceptBtn.disabled = true;
    note.textContent = 'Dismissed.';
    activeOfferCard = null;
    send({ type: 'rematch', action: 'decline' });
  });

  acceptBtn.addEventListener('click', () => {
    dismissBtn.disabled = true;
    acceptBtn.disabled = true;
    send({ type: 'rematch', action: 'accept' });
  });

  actions.append(dismissBtn, acceptBtn);
  card.append(head, heading, note, actions);
  append(card);
  activeOfferCard = card;
}

function renderCreatedCard(code, expiresIn) {
  activeOfferCard = null;
  saveRematchCode(code, expiresIn);

  const shareUrl = `${location.origin}/chat?room=${encodeURIComponent(code)}`;
  const card = document.createElement('section');
  card.className = 'activity-card';
  card.setAttribute('aria-label', 'Rematch code created');

  const head = document.createElement('div');
  head.className = 'activity-card-head';
  const label = document.createElement('span');
  label.textContent = 'Rematch code ready';
  const badge = document.createElement('span');
  badge.className = 'activity-badge';
  badge.textContent = '24h · 1-time';
  head.append(label, badge);

  const codeDisplay = document.createElement('div');
  codeDisplay.className = 'rematch-code-display';
  codeDisplay.textContent = code;

  const note = document.createElement('p');
  note.className = 'activity-note';
  note.textContent = 'Save this code or link. Open it anytime in the next 24 hours to reconnect.';

  const actions = document.createElement('div');
  actions.className = 'activity-card-actions';

  const copyCodeBtn = document.createElement('button');
  copyCodeBtn.type = 'button';
  copyCodeBtn.className = 'btn quiet';
  copyCodeBtn.textContent = 'Copy code';
  copyCodeBtn.addEventListener('click', () => copyShareLink(code, copyCodeBtn));

  const copyLinkBtn = document.createElement('button');
  copyLinkBtn.type = 'button';
  copyLinkBtn.className = 'btn solid quiet';
  copyLinkBtn.textContent = 'Copy link';
  copyLinkBtn.addEventListener('click', () => copyShareLink(shareUrl, copyLinkBtn));

  actions.append(copyCodeBtn, copyLinkBtn);
  card.append(head, codeDisplay, note, actions);
  append(card);

  if (rematchButton) {
    rematchButton.textContent = 'Code ready';
  }
}

export function handleRematchFrame(frame, send) {
  if (frame.event === 'requested') {
    if (rematchButton) rematchButton.textContent = 'Invited…';
    addNotice('Rematch invite sent. Waiting for stranger to accept.');
  } else if (frame.event === 'offered') {
    renderOfferCard(send);
  } else if (frame.event === 'created' && typeof frame.code === 'string') {
    renderCreatedCard(frame.code, frame.expires_in);
  } else if (frame.event === 'error') {
    addNotice(frame.text || 'That rematch code is invalid or expired.');
  }
}
