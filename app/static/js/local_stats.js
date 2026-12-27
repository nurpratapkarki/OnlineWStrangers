const STATS_STORAGE_KEY = 'ows_local_stats_v1';

const EMPTY_STATS = {
  chats_completed: 0,
  games_played: 0,
  games_won: 0,
  clean_chat_streak: 0,
  longest_clean_streak: 0,
  saved_rematch_codes: [],
};

let currentChat = null;

function pruneCodes(codes) {
  if (!Array.isArray(codes)) return [];
  const now = Date.now();
  return codes
    .filter(
      (item) =>
        item &&
        typeof item.code === 'string' &&
        typeof item.expires_at === 'number' &&
        item.expires_at > now,
    )
    .slice(0, 5);
}

export function loadLocalStats() {
  try {
    const raw = localStorage.getItem(STATS_STORAGE_KEY);
    if (!raw) return { ...EMPTY_STATS, saved_rematch_codes: [] };
    const parsed = JSON.parse(raw);
    return {
      chats_completed: Math.max(0, Number(parsed.chats_completed) || 0),
      games_played: Math.max(0, Number(parsed.games_played) || 0),
      games_won: Math.max(0, Number(parsed.games_won) || 0),
      clean_chat_streak: Math.max(0, Number(parsed.clean_chat_streak) || 0),
      longest_clean_streak: Math.max(0, Number(parsed.longest_clean_streak) || 0),
      saved_rematch_codes: pruneCodes(parsed.saved_rematch_codes),
    };
  } catch {
    return { ...EMPTY_STATS, saved_rematch_codes: [] };
  }
}

function saveLocalStats(stats) {
  try {
    localStorage.setItem(STATS_STORAGE_KEY, JSON.stringify(stats));
  } catch {
    // Storage unavailable; keep operating silently.
  }
}

export function resetLocalStats() {
  const fresh = { ...EMPTY_STATS, saved_rematch_codes: [] };
  saveLocalStats(fresh);
  return fresh;
}

export function recordChatStarted() {
  currentChat = { sent: 0, received: 0, warned: false, finished: false };
}

export function recordSentMessage() {
  if (currentChat) currentChat.sent += 1;
}

export function recordReceivedMessage() {
  if (currentChat) currentChat.received += 1;
}

export function recordModerationWarning() {
  if (currentChat) currentChat.warned = true;
  const stats = loadLocalStats();
  if (stats.clean_chat_streak !== 0) {
    stats.clean_chat_streak = 0;
    saveLocalStats(stats);
  }
}

export function recordChatEnded() {
  if (!currentChat || currentChat.finished) return;
  currentChat.finished = true;
  if (currentChat.sent >= 1 && currentChat.received >= 1) {
    const stats = loadLocalStats();
    stats.chats_completed += 1;
    if (!currentChat.warned) {
      stats.clean_chat_streak += 1;
      if (stats.clean_chat_streak > stats.longest_clean_streak) {
        stats.longest_clean_streak = stats.clean_chat_streak;
      }
    } else {
      stats.clean_chat_streak = 0;
    }
    saveLocalStats(stats);
  }
  currentChat = null;
}

export function recordGameResult(won) {
  const stats = loadLocalStats();
  stats.games_played += 1;
  if (won) stats.games_won += 1;
  saveLocalStats(stats);
}

export function saveRematchCode(code, expiresInSeconds) {
  if (typeof code !== 'string' || !code) return;
  const stats = loadLocalStats();
  const expiresAt = Date.now() + Math.max(60, Number(expiresInSeconds) || 86400) * 1000;
  const filtered = stats.saved_rematch_codes.filter((item) => item.code !== code);
  filtered.unshift({ code, expires_at: expiresAt });
  stats.saved_rematch_codes = filtered.slice(0, 5);
  saveLocalStats(stats);
}

export function renderLocalStatsStrip(container, { allowReset = false } = {}) {
  if (!container) return;
  const stats = loadLocalStats();
  const hasAny = stats.chats_completed > 0 || stats.games_played > 0;
  container.textContent = '';
  if (!hasAny) {
    container.hidden = true;
    return;
  }

  const summary = document.createElement('span');
  summary.textContent =
    `${stats.chats_completed} chats · ${stats.games_won} wins · ` +
    `${stats.clean_chat_streak} clean streak`;
  container.appendChild(summary);

  if (allowReset) {
    const resetBtn = document.createElement('button');
    resetBtn.type = 'button';
    resetBtn.className = 'stats-reset-btn';
    resetBtn.textContent = 'Reset';
    resetBtn.addEventListener('click', () => {
      resetLocalStats();
      renderLocalStatsStrip(container, { allowReset });
    });
    container.appendChild(resetBtn);
  }

  container.hidden = false;
}
