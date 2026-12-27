const POLL_MS = 20000;
const grid = document.getElementById('events-grid');
const statusEl = document.getElementById('events-status');

const timeFmt = new Intl.DateTimeFormat(undefined, {
  weekday: 'short',
  hour: 'numeric',
  minute: '2-digit',
});

function formatDuration(totalSeconds) {
  const safe = Math.max(60, Number(totalSeconds) || 0);
  const days = Math.floor(safe / 86400);
  const hours = Math.floor((safe % 86400) / 3600);
  const mins = Math.floor((safe % 3600) / 60);
  if (days > 0) return `${days}d ${hours}h`;
  if (hours > 0) return `${hours}h ${mins}m`;
  return `${Math.max(1, mins)}m`;
}

function formatLocalWindow(isoStart) {
  const date = new Date(isoStart);
  if (Number.isNaN(date.getTime())) return '';
  return timeFmt.format(date);
}

function buildEventCard(event) {
  const isLive = event.status === 'live';
  const card = document.createElement('article');
  card.className = 'event-card' + (isLive ? ' live' : '');

  const top = document.createElement('div');
  top.className = 'event-card-top';

  const badge = document.createElement('span');
  badge.className = 'event-badge';
  badge.textContent = isLive
    ? `Live · ${formatDuration(event.remaining_seconds)} left`
    : `In ${formatDuration(event.starts_in_seconds)}`;

  const count = document.createElement('span');
  count.className = 'event-count';
  const active = Number(event.active) || 0;
  const waiting = Number(event.waiting) || 0;
  if (active > 0) {
    count.textContent = waiting > 0
      ? `${active} in room · ${waiting} waiting`
      : `${active} active`;
  } else {
    count.textContent = isLive ? 'Be first in queue' : 'Scheduled';
  }
  top.append(badge, count);

  const title = document.createElement('h3');
  title.textContent = String(event.title || '');

  const desc = document.createElement('p');
  desc.textContent = String(event.description || '');

  const meta = document.createElement('div');
  meta.className = 'event-meta';
  const localWhen = formatLocalWindow(event.starts_at);
  meta.textContent = isLive
    ? `Started ${localWhen} (local time)`
    : `Next: ${localWhen} (your local time)`;

  const cta = document.createElement('a');
  cta.className = 'btn event-cta' + (isLive ? ' solid' : '');
  cta.href = '/chat?event=' + encodeURIComponent(String(event.id || ''));
  cta.textContent = isLive ? 'Join Event Now' : 'Join Early';

  card.append(top, title, desc, meta, cta);
  return card;
}

async function pullEvents() {
  if (!grid || !statusEl) return;
  try {
    const response = await fetch('/api/events', { cache: 'no-store' });
    if (!response.ok) throw new Error('Failed to load events');
    const data = await response.json();
    const live = Array.isArray(data.live) ? data.live : [];
    const upcoming = Array.isArray(data.upcoming) ? data.upcoming : [];
    const combined = [...live, ...upcoming].slice(0, 6);

    grid.textContent = '';
    for (const item of combined) {
      grid.appendChild(buildEventCard(item));
    }

    if (live.length > 0) {
      statusEl.textContent = `${live.length} live now · ${upcoming.length} upcoming`;
    } else if (upcoming.length > 0) {
      statusEl.textContent = `Next event in ${formatDuration(upcoming[0].starts_in_seconds)}`;
    } else {
      statusEl.textContent = 'Check back soon for upcoming events.';
    }
  } catch {
    statusEl.textContent = 'Schedule temporarily unavailable.';
  }
}

if (grid && statusEl) {
  pullEvents();
  const timer = setInterval(() => {
    if (!document.hidden) pullEvents();
  }, POLL_MS);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) pullEvents();
  });
  window.addEventListener('pagehide', () => clearInterval(timer));
}
