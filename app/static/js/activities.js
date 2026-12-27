import { speedTimerEl } from './dom.js';
import { recordChatEnded, recordGameResult } from './local_stats.js';
import { addNotice, append, hideTyping, setPaired, setStatus } from './log.js';

let speedInterval = null;
let speedEndsAt = 0;
let triviaInterval = null;
let activeWyrCard = null;
let activeTriviaCard = null;
let activeSpeedVoteCard = null;

function formatClock(totalSeconds) {
  const safe = Math.max(0, Math.ceil(totalSeconds));
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
}

export function stopSpeedTimer() {
  clearInterval(speedInterval);
  speedInterval = null;
  speedEndsAt = 0;
  if (speedTimerEl) {
    speedTimerEl.hidden = true;
    speedTimerEl.classList.remove('warning');
    speedTimerEl.textContent = '';
  }
}

function stopTriviaTimer() {
  clearInterval(triviaInterval);
  triviaInterval = null;
}

export function clearActivities() {
  stopSpeedTimer();
  stopTriviaTimer();
  activeWyrCard = null;
  activeTriviaCard = null;
  activeSpeedVoteCard = null;
}

function startSpeedCountdown(seconds) {
  stopSpeedTimer();
  if (!speedTimerEl) return;

  speedEndsAt = Date.now() + Math.max(1, Number(seconds) || 180) * 1000;
  const render = () => {
    const remaining = (speedEndsAt - Date.now()) / 1000;
    speedTimerEl.textContent = formatClock(remaining);
    speedTimerEl.classList.toggle('warning', remaining <= 30);
    if (remaining <= 0) {
      clearInterval(speedInterval);
      speedInterval = null;
    }
  };
  speedTimerEl.hidden = false;
  render();
  speedInterval = setInterval(render, 250);
}

export function addGameLauncherCard(send) {
  const card = document.createElement('section');
  card.className = 'activity-card';
  card.setAttribute('aria-label', 'Game launcher');

  const head = document.createElement('div');
  head.className = 'activity-card-head';
  const label = document.createElement('span');
  label.textContent = 'Play a game';
  head.appendChild(label);

  const title = document.createElement('h3');
  title.textContent = 'Pick a game to break the ice';

  const options = document.createElement('div');
  options.className = 'activity-options';

  const games = [
    ['wyr', 'Would You Rather', 'Secret A/B vote'],
    ['trivia', 'Quick Trivia', '5 rounds · 15s'],
  ];
  for (const [mode, name, tag] of games) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'activity-choice';

    const text = document.createElement('span');
    text.textContent = name;
    const tagEl = document.createElement('span');
    tagEl.className = 'activity-choice-tag';
    tagEl.textContent = tag;

    btn.append(text, tagEl);
    btn.addEventListener('click', () => {
      send({ type: 'activity', mode, action: 'start' });
    });
    options.appendChild(btn);
  }

  card.append(head, title, options);
  append(card);
}

// ---- Would You Rather --------------------------------------------------

function renderWyrPrompt(payload, send) {
  const card = document.createElement('section');
  card.className = 'activity-card';
  card.dataset.promptId = String(payload.prompt_id || '');

  const head = document.createElement('div');
  head.className = 'activity-card-head';
  const titleLabel = document.createElement('span');
  titleLabel.textContent = 'Would You Rather';
  const badge = document.createElement('span');
  badge.className = 'activity-badge';
  badge.textContent = `Round ${Number(payload.round) || 1}`;
  head.append(titleLabel, badge);

  const options = document.createElement('div');
  options.className = 'activity-options';

  const buttons = {};
  for (const [choice, key] of [['a', 'option_a'], ['b', 'option_b']]) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'activity-choice';
    btn.dataset.choice = choice;

    const text = document.createElement('span');
    text.textContent = `${choice.toUpperCase()}. ${String(payload[key] || '')}`;
    const tag = document.createElement('span');
    tag.className = 'activity-choice-tag';

    btn.append(text, tag);
    btn.addEventListener('click', () => {
      if (btn.disabled) return;
      for (const other of Object.values(buttons)) other.disabled = true;
      btn.classList.add('selected');
      send({
        type: 'activity',
        mode: 'wyr',
        action: 'vote',
        payload: { choice, prompt_id: payload.prompt_id },
      });
    });
    buttons[choice] = btn;
    options.appendChild(btn);
  }

  const note = document.createElement('p');
  note.className = 'activity-note';
  note.textContent = 'Pick one secretly — choices reveal together.';

  const actions = document.createElement('div');
  actions.className = 'activity-card-actions';
  actions.hidden = true;

  const nextBtn = document.createElement('button');
  nextBtn.type = 'button';
  nextBtn.className = 'btn quiet';
  nextBtn.textContent = 'Next prompt';
  nextBtn.addEventListener('click', () => {
    send({ type: 'activity', mode: 'wyr', action: 'next' });
  });
  actions.appendChild(nextBtn);

  card.append(head, options, note, actions);
  append(card);
  activeWyrCard = { promptId: payload.prompt_id, buttons, note, actions };
}

function handleWyrEvent(event, payload, send) {
  if (event === 'prompt') {
    renderWyrPrompt(payload, send);
    return;
  }
  if (!activeWyrCard || activeWyrCard.promptId !== payload.prompt_id) return;

  if (event === 'voted') {
    activeWyrCard.note.textContent = 'Locked in. Waiting for stranger…';
  } else if (event === 'partner_voted') {
    activeWyrCard.note.textContent = 'Stranger picked — your turn!';
  } else if (event === 'reveal') {
    for (const [choice, btn] of Object.entries(activeWyrCard.buttons)) {
      btn.disabled = true;
      btn.classList.toggle('selected', choice === payload.your_choice);
      const tags = [];
      if (choice === payload.your_choice) tags.push('You');
      if (choice === payload.partner_choice) tags.push('Stranger');
      const tagEl = btn.querySelector('.activity-choice-tag');
      if (tagEl) tagEl.textContent = tags.join(' + ');
    }
    activeWyrCard.note.textContent = payload.matched
      ? 'Match! You both picked the same option.'
      : 'Split! You picked differently.';
    activeWyrCard.actions.hidden = false;
  }
}

// ---- Quick Trivia ------------------------------------------------------

function renderTriviaQuestion(payload, send) {
  stopTriviaTimer();
  const card = document.createElement('section');
  card.className = 'activity-card';
  card.dataset.questionId = String(payload.question_id || '');

  const head = document.createElement('div');
  head.className = 'activity-card-head';
  const titleLabel = document.createElement('span');
  titleLabel.textContent = `Trivia · ${String(payload.category || 'General')}`;
  const badge = document.createElement('span');
  badge.className = 'activity-badge';
  let remaining = Math.max(1, Number(payload.timeout_sec) || 15);
  const roundLabel = `Q${Number(payload.round) || 1}/${Number(payload.total_rounds) || 5}`;
  badge.textContent = `${roundLabel} · ${remaining}s`;
  head.append(titleLabel, badge);

  const heading = document.createElement('h3');
  heading.textContent = String(payload.question || '');

  const optionsWrap = document.createElement('div');
  optionsWrap.className = 'activity-options';

  const buttons = [];
  const rawOptions = Array.isArray(payload.options) ? payload.options : [];
  rawOptions.forEach((optText, idx) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'activity-choice';

    const label = document.createElement('span');
    label.textContent = String(optText);
    const tag = document.createElement('span');
    tag.className = 'activity-choice-tag';

    btn.append(label, tag);
    btn.addEventListener('click', () => {
      if (btn.disabled) return;
      for (const other of buttons) other.disabled = true;
      btn.classList.add('selected');
      send({
        type: 'activity',
        mode: 'trivia',
        action: 'answer',
        payload: { choice: idx, question_id: payload.question_id },
      });
    });
    buttons.push(btn);
    optionsWrap.appendChild(btn);
  });

  const note = document.createElement('p');
  note.className = 'activity-note';
  note.textContent = 'Pick the right answer before the timer hits 0.';

  const scoreEl = document.createElement('div');
  scoreEl.className = 'activity-score';
  scoreEl.hidden = true;

  const actions = document.createElement('div');
  actions.className = 'activity-card-actions';
  actions.hidden = true;

  const replayBtn = document.createElement('button');
  replayBtn.type = 'button';
  replayBtn.className = 'btn quiet';
  replayBtn.textContent = 'Play trivia again';
  replayBtn.addEventListener('click', () => {
    send({ type: 'activity', mode: 'trivia', action: 'start' });
  });
  actions.appendChild(replayBtn);

  card.append(head, heading, optionsWrap, note, scoreEl, actions);
  append(card);

  const endsAt = Date.now() + remaining * 1000;
  triviaInterval = setInterval(() => {
    const left = Math.max(0, Math.ceil((endsAt - Date.now()) / 1000));
    badge.textContent = `${roundLabel} · ${left}s`;
    if (left <= 0) stopTriviaTimer();
  }, 250);

  activeTriviaCard = {
    questionId: payload.question_id,
    badge,
    roundLabel,
    buttons,
    note,
    scoreEl,
    actions,
  };
}

function handleTriviaEvent(event, payload, send) {
  if (event === 'question') {
    renderTriviaQuestion(payload, send);
    return;
  }
  if (!activeTriviaCard || activeTriviaCard.questionId !== payload.question_id) return;

  if (event === 'answered') {
    activeTriviaCard.note.textContent = 'Answer locked in. Waiting for stranger…';
  } else if (event === 'partner_answered') {
    activeTriviaCard.note.textContent = 'Stranger answered — pick yours!';
  } else if (event === 'round_result') {
    stopTriviaTimer();
    activeTriviaCard.badge.textContent = `${activeTriviaCard.roundLabel} · Done`;
    activeTriviaCard.buttons.forEach((btn, idx) => {
      btn.disabled = true;
      btn.classList.toggle('selected', idx === payload.your_choice);
      btn.classList.toggle('correct', idx === payload.correct_index);
      const tags = [];
      if (idx === payload.correct_index) tags.push('✓');
      if (idx === payload.your_choice) tags.push('You');
      if (idx === payload.partner_choice) tags.push('Stranger');
      const tagEl = btn.querySelector('.activity-choice-tag');
      if (tagEl) tagEl.textContent = tags.join(' ');
    });

    const myScore = Number(payload.your_score) || 0;
    const theirScore = Number(payload.partner_score) || 0;
    if (payload.finished) {
      recordGameResult(payload.winner === 'you');
      const summary = payload.winner === 'you'
        ? 'You won!'
        : payload.winner === 'stranger'
          ? 'Stranger won!'
          : "It's a tie!";
      activeTriviaCard.note.textContent = `Final result: ${summary}`;
      activeTriviaCard.actions.hidden = false;
    } else {
      activeTriviaCard.note.textContent = payload.your_choice === payload.correct_index
        ? 'Correct! Next question coming up…'
        : 'Next question coming up…';
    }
    activeTriviaCard.scoreEl.textContent = `Score — You ${myScore} · Stranger ${theirScore}`;
    activeTriviaCard.scoreEl.hidden = false;
  }
}

// ---- Speed Chat --------------------------------------------------------

function renderSpeedVoteCard(payload, send) {
  const card = document.createElement('section');
  card.className = 'activity-card';
  card.setAttribute('aria-label', 'Speed Chat decision');

  const head = document.createElement('div');
  head.className = 'activity-card-head';
  const titleLabel = document.createElement('span');
  titleLabel.textContent = 'Speed Chat · Time is up';
  const badge = document.createElement('span');
  badge.className = 'activity-badge';
  badge.textContent = `${Number(payload.timeout_sec) || 20}s to choose`;
  head.append(titleLabel, badge);

  const heading = document.createElement('h3');
  heading.textContent = 'Keep chatting with this stranger?';

  const note = document.createElement('p');
  note.className = 'activity-note';
  note.textContent = 'Your choice is private. Chat continues only if both tap Keep chatting.';

  const actions = document.createElement('div');
  actions.className = 'activity-card-actions';

  const nextChoiceBtn = document.createElement('button');
  nextChoiceBtn.type = 'button';
  nextChoiceBtn.className = 'btn';
  nextChoiceBtn.textContent = 'Next stranger';

  const keepChoiceBtn = document.createElement('button');
  keepChoiceBtn.type = 'button';
  keepChoiceBtn.className = 'btn solid';
  keepChoiceBtn.textContent = 'Keep chatting';

  const submitVote = (choice) => {
    keepChoiceBtn.disabled = true;
    nextChoiceBtn.disabled = true;
    send({ type: 'activity', mode: 'speed_chat', action: 'vote', payload: { choice } });
  };

  keepChoiceBtn.addEventListener('click', () => submitVote('keep'));
  nextChoiceBtn.addEventListener('click', () => submitVote('next'));

  actions.append(nextChoiceBtn, keepChoiceBtn);
  card.append(head, heading, note, actions);
  append(card);
  activeSpeedVoteCard = { note, keepChoiceBtn, nextChoiceBtn };
}

function handleSpeedChatEvent(event, payload, send) {
  if (event === 'started') {
    startSpeedCountdown(payload.remaining_sec ?? payload.duration_sec ?? 180);
    addNotice('Speed Chat started — 3 minutes on the clock!');
  } else if (event === 'warning') {
    if (speedTimerEl) speedTimerEl.classList.add('warning');
    addNotice(`${Number(payload.remaining_sec) || 30} seconds left in Speed Chat.`);
  } else if (event === 'vote_open') {
    stopSpeedTimer();
    renderSpeedVoteCard(payload, send);
  } else if (event === 'vote_recorded') {
    if (activeSpeedVoteCard) {
      activeSpeedVoteCard.note.textContent = 'You chose Keep chatting. Waiting for stranger…';
    }
  } else if (event === 'partner_voted') {
    if (activeSpeedVoteCard) {
      activeSpeedVoteCard.note.textContent = 'Stranger has made their choice — your turn.';
    }
  } else if (event === 'extended') {
    stopSpeedTimer();
    if (activeSpeedVoteCard) {
      activeSpeedVoteCard.keepChoiceBtn.disabled = true;
      activeSpeedVoteCard.nextChoiceBtn.disabled = true;
      activeSpeedVoteCard.note.textContent = 'Both of you chose Keep chatting!';
    }
    addNotice(payload.text || 'You both chose to keep chatting! The timer has been removed.');
  } else if (event === 'ended') {
    recordChatEnded();
    stopSpeedTimer();
    if (activeSpeedVoteCard) {
      activeSpeedVoteCard.keepChoiceBtn.disabled = true;
      activeSpeedVoteCard.nextChoiceBtn.disabled = true;
    }
    hideTyping();
    setPaired(false);
    setStatus('Speed Chat ended. Press Next to find someone new.', 'left');
    addNotice(payload.text || 'Speed Chat ended. Press Next to meet someone new.');
  }
}

export function handleActivityFrame(frame, send) {
  const payload = frame.payload && typeof frame.payload === 'object' ? frame.payload : {};
  if (frame.mode === 'wyr') {
    handleWyrEvent(frame.event, payload, send);
  } else if (frame.mode === 'trivia') {
    handleTriviaEvent(frame.event, payload, send);
  } else if (frame.mode === 'speed_chat') {
    handleSpeedChatEvent(frame.event, payload, send);
  }
}
