import { preferencesButton, preferencesDialog } from './dom.js';
import { renderLocalStatsStrip } from './local_stats.js';
import { state } from './state.js';

const STORAGE_KEY = 'match_preferences';
const DEFAULT_PREFERENCES = { interests: [], mood: 'any', language: 'any', event_id: null };
const MAX_INTERESTS = 5;

const MOOD_LABELS = {
  any: 'Any mood',
  casual: 'Casual',
  vent: 'I want to vent',
  speed_chat: 'Speed chat (3 min)',
  language_practice: 'Language practice',
  study_buddy: 'Study buddy',
  play_a_game: 'Play a game',
};

const LANGUAGE_LABELS = {
  any: 'Any language',
  nepali: 'Nepali',
  english: 'English',
};

let matchingOptions = null;
let currentPreferences = { ...DEFAULT_PREFERENCES };
let pendingRoomCode = null;
let browserStorageAvailable = true;

export function consumePendingRoomCode() {
  const code = pendingRoomCode;
  pendingRoomCode = null;
  return code;
}

function isStringList(value) {
  return Array.isArray(value) && value.every((item) => typeof item === 'string');
}

function normalizePreferences(value) {
  if (!value || typeof value !== 'object' || !matchingOptions) {
    return { ...DEFAULT_PREFERENCES };
  }

  const allowedInterests = new Set(matchingOptions.interests);
  const interests = [];
  if (Array.isArray(value.interests)) {
    for (const interest of value.interests) {
      if (typeof interest === 'string' &&
          allowedInterests.has(interest) &&
          !interests.includes(interest)) {
        interests.push(interest);
        if (interests.length === MAX_INTERESTS) break;
      }
    }
  }

  return {
    interests,
    mood: matchingOptions.moods.includes(value.mood) ? value.mood : 'any',
    language: matchingOptions.languages.includes(value.language) ? value.language : 'any',
    event_id: typeof value.event_id === 'string' && value.event_id ? value.event_id : null,
  };
}

function loadSavedPreferences() {
  try {
    const saved = localStorage.getItem(STORAGE_KEY);
    return saved
      ? { ...normalizePreferences(JSON.parse(saved)), event_id: null }
      : { ...DEFAULT_PREFERENCES };
  } catch {
    browserStorageAvailable = false;
    return { ...DEFAULT_PREFERENCES };
  }
}

export function getPreferences() {
  const payload = {
    interests: [...currentPreferences.interests],
    mood: currentPreferences.mood,
    language: currentPreferences.language,
  };
  if (currentPreferences.event_id) {
    payload.event_id = currentPreferences.event_id;
  }
  return payload;
}

async function resolveRequestedEvent() {
  const eventId = new URLSearchParams(window.location.search).get('event');
  if (!eventId) return null;
  try {
    const response = await fetch('/api/events', { cache: 'no-store' });
    if (!response.ok) return null;
    const payload = await response.json();
    const all = [
      ...(Array.isArray(payload.live) ? payload.live : []),
      ...(Array.isArray(payload.upcoming) ? payload.upcoming : []),
    ];
    return all.find((item) => item && item.id === eventId) || null;
  } catch {
    return null;
  }
}

export async function initPreferences({ onStart, onSave }) {
  const form = document.getElementById('preferences-form');
  const interestOptions = document.getElementById('interest-options');
  const interestCount = document.getElementById('interest-count');
  const moodSelect = document.getElementById('mood-select');
  const languageSelect = document.getElementById('language-select');
  const hint = document.getElementById('preferences-hint');
  const error = document.getElementById('preferences-error');
  const storageNote = document.getElementById('preferences-storage-note');
  const localStatsEl = document.getElementById('preferences-local-stats');
  const rematchCodeInput = document.getElementById('rematch-code-input');
  const rematchJoinBtn = document.getElementById('rematch-join-button');
  const cancel = document.getElementById('preferences-cancel');
  const submit = document.getElementById('preferences-submit');
  let draftPreferences = { ...DEFAULT_PREFERENCES };
  let interestButtons = [];

  function showPreferences() {
    draftPreferences = normalizePreferences(currentPreferences);
    for (const button of interestButtons) {
      button.setAttribute(
        'aria-pressed',
        String(draftPreferences.interests.includes(button.dataset.interest)),
      );
    }
    interestCount.textContent = `${draftPreferences.interests.length} of ${MAX_INTERESTS} selected`;
    moodSelect.value = draftPreferences.mood;
    languageSelect.value = draftPreferences.language;
    cancel.hidden = !state.hasStarted;
    submit.textContent = state.hasStarted ? 'Save preferences' : 'Start chatting';
    hint.textContent = state.paired
      ? 'Changes will be used the next time you search.'
      : state.ws?.readyState === WebSocket.OPEN
        ? 'Changes apply to your current search.'
        : 'Your choices are saved in this browser and used for your next search.';
    error.hidden = true;
    renderLocalStatsStrip(localStatsEl, { allowReset: true });
    preferencesDialog.showModal();
  }

  function updateDraftInterests() {
    draftPreferences.interests = interestButtons
      .filter((button) => button.getAttribute('aria-pressed') === 'true')
      .map((button) => button.dataset.interest);
    interestCount.textContent = `${draftPreferences.interests.length} of ${MAX_INTERESTS} selected`;
  }

  preferencesButton.addEventListener('click', showPreferences);
  cancel.addEventListener('click', () => preferencesDialog.close());
  preferencesDialog.addEventListener('cancel', (event) => {
    if (!state.hasStarted) event.preventDefault();
  });

  try {
    const response = await fetch('/api/matching-options', { cache: 'no-store' });
    if (!response.ok) throw new Error('Matching options request failed');
    const payload = await response.json();
    if (
      !payload ||
      !isStringList(payload.interests) ||
      !isStringList(payload.moods) ||
      !isStringList(payload.languages) ||
      !payload.moods.includes('any') ||
      !payload.languages.includes('any')
    ) {
      throw new Error('Matching options response was invalid');
    }

    matchingOptions = payload;
    currentPreferences = loadSavedPreferences();
    if (!browserStorageAvailable) {
      storageNote.textContent = 'Browser storage is unavailable; preferences will last only for this page.';
      storageNote.hidden = false;
    }

    interestButtons = matchingOptions.interests.map((interest) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'interest-chip';
      button.dataset.interest = interest;
      button.textContent = interest;
      button.setAttribute('aria-pressed', 'false');
      button.addEventListener('click', () => {
        const selected = button.getAttribute('aria-pressed') === 'true';
        if (!selected && draftPreferences.interests.length >= MAX_INTERESTS) {
          error.textContent = 'Choose up to five interests.';
          error.hidden = false;
          return;
        }
        error.hidden = true;
        button.setAttribute('aria-pressed', String(!selected));
        updateDraftInterests();
      });
      interestOptions.appendChild(button);
      return button;
    });

    for (const [select, values, labels] of [
      [moodSelect, matchingOptions.moods, MOOD_LABELS],
      [languageSelect, matchingOptions.languages, LANGUAGE_LABELS],
    ]) {
      for (const value of values) {
        const option = document.createElement('option');
        option.value = value;
        option.textContent = labels[value] || value;
        select.appendChild(option);
      }
    }
    moodSelect.disabled = false;
    languageSelect.disabled = false;

    moodSelect.addEventListener('change', () => {
      draftPreferences.mood = moodSelect.value;
    });
    languageSelect.addEventListener('change', () => {
      draftPreferences.language = languageSelect.value;
    });

    const requestedRoom = new URLSearchParams(window.location.search).get('room');
    const requestedEvent = requestedRoom ? null : await resolveRequestedEvent();
    submit.disabled = false;

    if (rematchJoinBtn && rematchCodeInput) {
      rematchJoinBtn.addEventListener('click', () => {
        const code = rematchCodeInput.value.trim();
        if (!code) {
          error.textContent = 'Enter a rematch code like XXXX-XXXX.';
          error.hidden = false;
          return;
        }
        error.hidden = true;
        preferencesDialog.close();
        if (!state.hasStarted) {
          pendingRoomCode = code;
          preferencesButton.hidden = false;
          onStart();
        } else if (state.ws && state.ws.readyState === WebSocket.OPEN) {
          state.ws.send(JSON.stringify({ type: 'rematch', action: 'join', code }));
        } else {
          pendingRoomCode = code;
          onStart();
        }
      });
    }

    if (requestedRoom && requestedRoom.trim()) {
      pendingRoomCode = requestedRoom.trim();
      preferencesButton.hidden = false;
      onStart();
    } else if (requestedEvent) {
      currentPreferences = {
        ...normalizePreferences(requestedEvent.preset),
        event_id: requestedEvent.id,
      };
      storageNote.textContent = `Event Night: ${requestedEvent.title} — matching with event attendees first.`;
      storageNote.hidden = false;
      preferencesButton.hidden = false;
      onStart();
    } else {
      showPreferences();
    }

    form.addEventListener('submit', (event) => {
      event.preventDefault();
      const preferences = {
        ...normalizePreferences({
          ...draftPreferences,
          mood: moodSelect.value,
          language: languageSelect.value,
        }),
        event_id: null,
      };
      currentPreferences = preferences;

      try {
        const { interests, mood, language } = preferences;
        localStorage.setItem(STORAGE_KEY, JSON.stringify({ interests, mood, language }));
        browserStorageAvailable = true;
        storageNote.hidden = true;
      } catch {
        browserStorageAvailable = false;
        storageNote.textContent = 'Browser storage is unavailable; preferences will last only for this page.';
        storageNote.hidden = false;
      }

      preferencesDialog.close();
      if (!state.hasStarted) {
        preferencesButton.hidden = false;
        onStart();
      } else {
        onSave(getPreferences());
      }
    });
  } catch {
    error.textContent = 'Could not load matching choices. Refresh the page and try again.';
    error.hidden = false;
    preferencesDialog.showModal();
  }
}
