import {
  pomoBar,
  pomoClockEl,
  pomoGoalEl,
  pomoPhaseEl,
  pomoPresetBtn,
  pomoResetBtn,
  pomoToggleBtn,
  speedTimerEl,
} from './dom.js';
import { recordChatEnded, recordGameResult } from './local_stats.js';
import { addNotice, append, hideTyping, setPaired, setStatus } from './log.js';

let speedInterval = null;
let speedEndsAt = 0;
let triviaInterval = null;
let pomoInterval = null;
let pomoEndsAt = 0;
let pomoState = null;
let activeWyrCard = null;
let activeTriviaCard = null;
let activeSpeedVoteCard = null;
let activeTwentyQCard = null;
let activeTwoTruthsCard = null;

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

function stopPomodoroUI() {
  clearInterval(pomoInterval);
  pomoInterval = null;
  pomoEndsAt = 0;
  pomoState = null;
  if (pomoBar) pomoBar.hidden = true;
}

export function clearActivities() {
  stopSpeedTimer();
  stopTriviaTimer();
  stopPomodoroUI();
  activeWyrCard = null;
  activeTriviaCard = null;
  activeSpeedVoteCard = null;
  activeTwentyQCard = null;
  activeTwoTruthsCard = null;
}

export function initPomodoroControls(send) {
  pomoToggleBtn?.addEventListener('click', () => {
    const action = pomoState?.running ? 'pause' : 'start';
    send({ type: 'activity', mode: 'pomodoro', action });
  });
  pomoPresetBtn?.addEventListener('click', () => {
    const nextPreset = pomoState?.preset === '50/10' ? '25/5' : '50/10';
    send({
      type: 'activity',
      mode: 'pomodoro',
      action: 'set_preset',
      payload: { preset: nextPreset },
    });
  });
  pomoResetBtn?.addEventListener('click', () => {
    send({ type: 'activity', mode: 'pomodoro', action: 'reset' });
  });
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
    ['twenty_q', '20 Questions', 'Yes / No guessing'],
    ['two_truths', 'Two Truths & a Lie', 'Spot the lie'],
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

// ---- 20 Questions ------------------------------------------------------

function renderTwentyQSetup(payload, send) {
  const card = document.createElement('section');
  card.className = 'activity-card';

  const head = document.createElement('div');
  head.className = 'activity-card-head';
  const titleLabel = document.createElement('span');
  titleLabel.textContent = '20 Questions';
  const badge = document.createElement('span');
  badge.className = 'activity-badge';
  badge.textContent = `Round ${Number(payload.round) || 1}`;
  head.append(titleLabel, badge);

  if (payload.role !== 'thinker') {
    const heading = document.createElement('h3');
    heading.textContent = 'Stranger is thinking of something secret…';
    const note = document.createElement('p');
    note.className = 'activity-note';
    note.textContent = 'You will get 20 yes/no questions once they lock it in.';
    card.append(head, heading, note);
    append(card);
    activeTwentyQCard = { card, note };
    return;
  }

  const heading = document.createElement('h3');
  heading.textContent = 'Pick a secret word or thing';

  const form = document.createElement('form');
  form.className = 'activity-form';

  const secretInput = document.createElement('input');
  secretInput.type = 'text';
  secretInput.maxLength = 60;
  secretInput.required = true;
  secretInput.className = 'activity-input';
  secretInput.placeholder = 'e.g. Mount Everest, Pizza, Sherlock Holmes';
  secretInput.setAttribute('aria-label', 'Secret word');

  const categorySelect = document.createElement('select');
  categorySelect.className = 'activity-input';
  categorySelect.setAttribute('aria-label', 'Category');
  for (const [val, label] of [
    ['thing', 'Category: Thing'],
    ['person', 'Category: Person'],
    ['place', 'Category: Place'],
    ['food', 'Category: Food'],
    ['movie', 'Category: Movie / Show'],
  ]) {
    const opt = document.createElement('option');
    opt.value = val;
    opt.textContent = label;
    categorySelect.appendChild(opt);
  }

  const actions = document.createElement('div');
  actions.className = 'activity-card-actions';
  const startBtn = document.createElement('button');
  startBtn.type = 'submit';
  startBtn.className = 'btn solid quiet';
  startBtn.textContent = 'Lock secret';
  actions.appendChild(startBtn);

  form.addEventListener('submit', (event) => {
    event.preventDefault();
    const secret = secretInput.value.trim();
    if (!secret) return;
    send({
      type: 'activity',
      mode: 'twenty_q',
      action: 'set_secret',
      payload: { secret, category: categorySelect.value },
    });
  });

  form.append(secretInput, categorySelect, actions);
  card.append(head, heading, form);
  append(card);
  activeTwentyQCard = { card };
}

function renderTwentyQPlaying(payload, send) {
  const card = document.createElement('section');
  card.className = 'activity-card';

  const head = document.createElement('div');
  head.className = 'activity-card-head';
  const titleLabel = document.createElement('span');
  titleLabel.textContent = `20 Questions · ${String(payload.category || 'thing')}`;
  const badge = document.createElement('span');
  badge.className = 'activity-badge';
  badge.textContent = `${Number(payload.questions_left) || 20} left`;
  head.append(titleLabel, badge);

  const heading = document.createElement('h3');
  heading.textContent = payload.role === 'thinker'
    ? `Your secret: ${String(payload.secret || '')}`
    : 'Ask yes/no questions in chat to guess the secret!';

  const note = document.createElement('p');
  note.className = 'activity-note';
  note.textContent = payload.role === 'thinker'
    ? 'Tap a button below each time stranger asks a question.'
    : 'Waiting for your first question…';

  const actions = document.createElement('div');
  actions.className = 'activity-card-actions';

  const controlButtons = [];
  if (payload.role === 'thinker') {
    for (const [ans, label, solid] of [
      ['yes', 'Yes', false],
      ['no', 'No', false],
      ['sometimes', 'Sometimes', false],
      ['correct', 'You got it!', true],
    ]) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'btn quiet' + (solid ? ' solid' : '');
      btn.textContent = label;
      btn.addEventListener('click', () => {
        send({ type: 'activity', mode: 'twenty_q', action: 'reply', payload: { answer: ans } });
      });
      controlButtons.push(btn);
      actions.appendChild(btn);
    }
  } else {
    const giveUpBtn = document.createElement('button');
    giveUpBtn.type = 'button';
    giveUpBtn.className = 'btn quiet';
    giveUpBtn.textContent = 'Reveal answer';
    giveUpBtn.addEventListener('click', () => {
      send({ type: 'activity', mode: 'twenty_q', action: 'give_up' });
    });
    controlButtons.push(giveUpBtn);
    actions.appendChild(giveUpBtn);
  }

  const swapBtn = document.createElement('button');
  swapBtn.type = 'button';
  swapBtn.className = 'btn solid quiet';
  swapBtn.textContent = 'Swap roles & play again';
  swapBtn.hidden = true;
  swapBtn.addEventListener('click', () => {
    send({ type: 'activity', mode: 'twenty_q', action: 'next_round' });
  });
  actions.appendChild(swapBtn);

  card.append(head, heading, note, actions);
  append(card);
  activeTwentyQCard = { badge, note, controlButtons, swapBtn };
}

function handleTwentyQEvent(event, payload, send) {
  if (event === 'setup') {
    renderTwentyQSetup(payload, send);
  } else if (event === 'playing') {
    renderTwentyQPlaying(payload, send);
  } else if (event === 'answer' && activeTwentyQCard) {
    if (activeTwentyQCard.badge) {
      activeTwentyQCard.badge.textContent = `${Number(payload.questions_left) || 0} left`;
    }
    if (activeTwentyQCard.note) {
      const label = String(payload.answer || '').toUpperCase();
      activeTwentyQCard.note.textContent = `Q${Number(payload.questions_asked) || 1}: ${label}`;
    }
  } else if (event === 'finished') {
    recordGameResult(Boolean(payload.won));
    if (activeTwentyQCard) {
      (activeTwentyQCard.controlButtons || []).forEach((btn) => { btn.disabled = true; });
      if (activeTwentyQCard.swapBtn) activeTwentyQCard.swapBtn.hidden = false;
      if (activeTwentyQCard.note) {
        activeTwentyQCard.note.textContent = payload.guessed
          ? `Guessed in ${Number(payload.questions_asked) || 0} questions! Secret: ${payload.secret}`
          : `Round over — the secret was: ${payload.secret}`;
      }
    } else {
      addNotice(`20 Questions over — secret was: ${payload.secret}`);
    }
  }
}

// ---- Two Truths & a Lie ------------------------------------------------

function renderTwoTruthsSetup(payload, send) {
  const card = document.createElement('section');
  card.className = 'activity-card';

  const head = document.createElement('div');
  head.className = 'activity-card-head';
  const titleLabel = document.createElement('span');
  titleLabel.textContent = 'Two Truths & a Lie';
  const badge = document.createElement('span');
  badge.className = 'activity-badge';
  badge.textContent = `Round ${Number(payload.round) || 1}`;
  head.append(titleLabel, badge);

  if (payload.role !== 'author') {
    const heading = document.createElement('h3');
    heading.textContent = 'Stranger is writing two truths and a lie…';
    const note = document.createElement('p');
    note.className = 'activity-note';
    note.textContent = 'Get ready to spot the lie!';
    card.append(head, heading, note);
    append(card);
    activeTwoTruthsCard = { card };
    return;
  }

  const heading = document.createElement('h3');
  heading.textContent = 'Write 3 short statements (and mark which one is the lie)';

  const form = document.createElement('form');
  form.className = 'activity-form';

  const inputs = [];
  for (let i = 0; i < 3; i += 1) {
    const inp = document.createElement('input');
    inp.type = 'text';
    inp.maxLength = 140;
    inp.required = true;
    inp.className = 'activity-input';
    inp.placeholder = `Statement ${i + 1}`;
    inp.setAttribute('aria-label', `Statement ${i + 1}`);
    inputs.push(inp);
    form.appendChild(inp);
  }

  const lieSelect = document.createElement('select');
  lieSelect.className = 'activity-input';
  lieSelect.setAttribute('aria-label', 'Which statement is the lie?');
  for (let i = 0; i < 3; i += 1) {
    const opt = document.createElement('option');
    opt.value = String(i);
    opt.textContent = `Lie is Statement ${i + 1}`;
    lieSelect.appendChild(opt);
  }
  form.appendChild(lieSelect);

  const actions = document.createElement('div');
  actions.className = 'activity-card-actions';
  const submitBtn = document.createElement('button');
  submitBtn.type = 'submit';
  submitBtn.className = 'btn solid quiet';
  submitBtn.textContent = 'Send (shuffled)';
  actions.appendChild(submitBtn);
  form.appendChild(actions);

  form.addEventListener('submit', (event) => {
    event.preventDefault();
    const statements = inputs.map((el) => el.value.trim());
    if (statements.some((s) => !s)) return;
    send({
      type: 'activity',
      mode: 'two_truths',
      action: 'submit',
      payload: { statements, lie_index: Number(lieSelect.value) },
    });
  });

  card.append(head, heading, form);
  append(card);
  activeTwoTruthsCard = { card };
}

function renderTwoTruthsGuessing(payload, send) {
  const card = document.createElement('section');
  card.className = 'activity-card';

  const head = document.createElement('div');
  head.className = 'activity-card-head';
  const titleLabel = document.createElement('span');
  titleLabel.textContent = 'Two Truths & a Lie';
  const badge = document.createElement('span');
  badge.className = 'activity-badge';
  badge.textContent = payload.role === 'guesser' ? 'Spot the lie' : 'Waiting…';
  head.append(titleLabel, badge);

  const optionsWrap = document.createElement('div');
  optionsWrap.className = 'activity-options';
  const buttons = [];
  const statements = Array.isArray(payload.statements) ? payload.statements : [];
  statements.forEach((text, idx) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'activity-choice';
    btn.disabled = payload.role !== 'guesser';

    const span = document.createElement('span');
    span.textContent = `${idx + 1}. ${String(text)}`;
    const tag = document.createElement('span');
    tag.className = 'activity-choice-tag';
    if (payload.role === 'author' && idx === payload.lie_index) {
      tag.textContent = 'Your lie';
    }
    btn.append(span, tag);

    if (payload.role === 'guesser') {
      btn.addEventListener('click', () => {
        buttons.forEach((other) => { other.disabled = true; });
        btn.classList.add('selected');
        send({ type: 'activity', mode: 'two_truths', action: 'guess', payload: { index: idx } });
      });
    }
    buttons.push(btn);
    optionsWrap.appendChild(btn);
  });

  const note = document.createElement('p');
  note.className = 'activity-note';
  note.textContent = payload.role === 'guesser'
    ? 'Tap the statement you think is the lie.'
    : 'Statements shuffled! Waiting for stranger to guess…';

  const actions = document.createElement('div');
  actions.className = 'activity-card-actions';
  actions.hidden = true;
  const swapBtn = document.createElement('button');
  swapBtn.type = 'button';
  swapBtn.className = 'btn solid quiet';
  swapBtn.textContent = 'Swap roles & play again';
  swapBtn.addEventListener('click', () => {
    send({ type: 'activity', mode: 'two_truths', action: 'next_round' });
  });
  actions.appendChild(swapBtn);

  card.append(head, optionsWrap, note, actions);
  append(card);
  activeTwoTruthsCard = { buttons, note, actions, badge };
}

function handleTwoTruthsEvent(event, payload, send) {
  if (event === 'setup') {
    renderTwoTruthsSetup(payload, send);
  } else if (event === 'guessing') {
    renderTwoTruthsGuessing(payload, send);
  } else if (event === 'reveal') {
    recordGameResult(Boolean(payload.won));
    if (activeTwoTruthsCard && activeTwoTruthsCard.buttons) {
      activeTwoTruthsCard.badge.textContent = payload.guesser_correct ? 'Caught!' : 'Fooled!';
      activeTwoTruthsCard.buttons.forEach((btn, idx) => {
        btn.disabled = true;
        btn.classList.toggle('correct', idx === payload.lie_index);
        const tags = [];
        if (idx === payload.lie_index) tags.push('LIE');
        if (idx === payload.guess_index) tags.push('Picked');
        const tagEl = btn.querySelector('.activity-choice-tag');
        if (tagEl) tagEl.textContent = tags.join(' · ');
      });
      activeTwoTruthsCard.note.textContent = payload.guesser_correct
        ? 'The lie was spotted!'
        : 'The lie slipped past!';
      activeTwoTruthsCard.actions.hidden = false;
    }
  }
}

// ---- Study Buddy Pomodoro ----------------------------------------------

function renderPomodoro(payload) {
  if (!pomoBar) return;
  clearInterval(pomoInterval);
  pomoInterval = null;

  pomoState = payload;
  pomoBar.hidden = false;
  const phaseLabel = payload.phase === 'break'
    ? `BREAK #${Number(payload.cycle) || 1}`
    : `FOCUS #${Number(payload.cycle) || 1}`;
  if (pomoPhaseEl) pomoPhaseEl.textContent = phaseLabel;
  if (pomoPresetBtn) pomoPresetBtn.textContent = String(payload.preset || '25/5');
  if (pomoToggleBtn) pomoToggleBtn.textContent = payload.running ? 'Pause' : 'Start';
  if (pomoGoalEl) {
    pomoGoalEl.textContent = payload.goal ? `· ${payload.goal}` : '';
  }

  const remaining = Math.max(0, Number(payload.remaining_sec) || 0);
  if (pomoClockEl) pomoClockEl.textContent = formatClock(remaining);

  if (payload.running && remaining > 0) {
    pomoEndsAt = Date.now() + remaining * 1000;
    pomoInterval = setInterval(() => {
      const left = Math.max(0, (pomoEndsAt - Date.now()) / 1000);
      if (pomoClockEl) pomoClockEl.textContent = formatClock(left);
      if (left <= 0) {
        clearInterval(pomoInterval);
        pomoInterval = null;
      }
    }, 250);
  }

  if (payload.notice) {
    addNotice(payload.notice);
  }
}

// ---- Language Practice (EN <-> NE) -------------------------------------

const TOPIC_LABELS = {
  all: 'All',
  everyday: 'Everyday',
  food: 'Food',
  travel: 'Travel',
  work_study: 'Work & Study',
  small_talk: 'Small Talk',
};

function renderLanguageCard(payload, send) {
  const card = document.createElement('section');
  card.className = 'activity-card';

  const head = document.createElement('div');
  head.className = 'activity-card-head';
  const titleLabel = document.createElement('span');
  titleLabel.textContent = 'Language Practice · EN ↔ NE';
  const badge = document.createElement('span');
  badge.className = 'activity-badge';
  badge.textContent = TOPIC_LABELS[payload.topic] || String(payload.topic || '');
  head.append(titleLabel, badge);

  const heading = document.createElement('h3');
  heading.textContent = String(payload.scenario || '');

  const lines = document.createElement('div');
  lines.className = 'lang-lines';
  for (const [k, v] of [
    ['EN', payload.en],
    ['NE (Roman)', payload.ne_roman],
    ['नेपाली', payload.ne_devanagari],
  ]) {
    const row = document.createElement('div');
    row.className = 'lang-line';
    const label = document.createElement('strong');
    label.textContent = `${k}: `;
    const text = document.createElement('span');
    text.textContent = String(v || '');
    row.append(label, text);
    lines.appendChild(row);
  }

  const tip = document.createElement('p');
  tip.className = 'activity-note';
  tip.textContent = payload.tip ? `Tip: ${payload.tip}` : '';

  const topicsBar = document.createElement('div');
  topicsBar.className = 'lang-topics';
  const topics = Array.isArray(payload.topics) ? payload.topics : Object.keys(TOPIC_LABELS);
  for (const t of topics) {
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.className = 'lang-topic-chip' + (t === payload.selected_topic ? ' selected' : '');
    chip.textContent = TOPIC_LABELS[t] || t;
    chip.addEventListener('click', () => {
      send({
        type: 'activity',
        mode: 'language_practice',
        action: 'set_topic',
        payload: { topic: t },
      });
    });
    topicsBar.appendChild(chip);
  }

  const actions = document.createElement('div');
  actions.className = 'activity-card-actions';
  const nextBtn = document.createElement('button');
  nextBtn.type = 'button';
  nextBtn.className = 'btn solid quiet';
  nextBtn.textContent = 'Next card';
  nextBtn.addEventListener('click', () => {
    send({
      type: 'activity',
      mode: 'language_practice',
      action: 'next',
      payload: { topic: payload.selected_topic || 'all' },
    });
  });
  actions.appendChild(nextBtn);

  card.append(head, heading, lines, tip, topicsBar, actions);
  append(card);
}

export function handleActivityFrame(frame, send) {
  const payload = frame.payload && typeof frame.payload === 'object' ? frame.payload : {};
  if (frame.mode === 'wyr') {
    handleWyrEvent(frame.event, payload, send);
  } else if (frame.mode === 'trivia') {
    handleTriviaEvent(frame.event, payload, send);
  } else if (frame.mode === 'speed_chat') {
    handleSpeedChatEvent(frame.event, payload, send);
  } else if (frame.mode === 'twenty_q') {
    handleTwentyQEvent(frame.event, payload, send);
  } else if (frame.mode === 'two_truths') {
    handleTwoTruthsEvent(frame.event, payload, send);
  } else if (frame.mode === 'pomodoro') {
    renderPomodoro(payload);
  } else if (frame.mode === 'language_practice' && frame.event === 'card') {
    renderLanguageCard(payload, send);
  }
}
