import { fetchWithAuth } from './api';
import type { StatsGame } from './videogameStats';

interface StatsUpdate {
  games?: StatsGame[];
  rankingIds?: number[];
}

async function load<T>(url: string, signal: AbortSignal): Promise<T> {
  const response = await fetchWithAuth(url, { signal, cache: 'no-store' });
  if (!response.ok) throw new Error(`Could not load ${url}`);
  return response.json();
}

/** Revalidate on entry and when returning from edits made in another tab. */
export function watchVideogameStats(update: (data: StatsUpdate) => void) {
  let pending: AbortController | undefined;

  async function refresh() {
    if (document.hidden || pending) return;
    const request = new AbortController();
    pending = request;
    const [collection, ranking] = await Promise.allSettled([
      load<StatsGame[]>('/videogames/', request.signal),
      load<{ game_ids: number[] }>('/ranking', request.signal),
    ]);
    if (request.signal.aborted) return;
    pending = undefined;
    update({
      games: collection.status === 'fulfilled' ? collection.value : undefined,
      rankingIds: ranking.status === 'fulfilled' ? ranking.value.game_ids : undefined,
    });
  }

  function onVisibilityChange() {
    if (document.hidden) {
      pending?.abort();
      pending = undefined;
    } else {
      void refresh();
    }
  }

  void refresh();
  document.addEventListener('visibilitychange', onVisibilityChange);
  window.addEventListener('focus', refresh);
  window.addEventListener('online', refresh);
  return () => {
    pending?.abort();
    document.removeEventListener('visibilitychange', onVisibilityChange);
    window.removeEventListener('focus', refresh);
    window.removeEventListener('online', refresh);
  };
}
