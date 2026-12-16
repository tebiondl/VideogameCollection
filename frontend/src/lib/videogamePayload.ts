export interface EditableCollectionGame {
  name: string;
  description?: string | null;
  comments?: string | null;
  image_url?: string | null;
  status?: string;
  stopped_date?: string | null;
  start_year?: number | null;
  playtime_hours?: number | null;
  playtime_mode?: string | null;
  mark?: number | null;
  hype?: number | null;
  completion_date?: string | null;
  publication_year?: number | null;
  release_date?: string | null;
  igdb_id?: number | null;
  completion_percentage?: number | null;
  tags?: string | null;
  dlcs?: string | null;
  is_dlc?: boolean;
  parent_game_name?: string | null;
  parent_game_id?: number | null;
  copies?: string | null;
  old_copies?: string | null;
  hidden?: boolean;
  reviewed?: boolean;
  play_next?: boolean;
  version?: number | null;
}

export function collectionGameUpdatePayload(game: EditableCollectionGame) {
  return {
    name: game.name,
    description: game.description || null,
    comments: game.comments || null,
    image_url: game.image_url || null,
    status: game.status || 'Not Started',
    // Left out when unknown so the server keeps the logged date.
    ...(game.stopped_date !== undefined ? { stopped_date: game.stopped_date || null } : {}),
    ...(game.start_year !== undefined ? { start_year: game.start_year } : {}),
    playtime_hours: game.playtime_hours !== undefined ? game.playtime_hours : null,
    playtime_mode: game.playtime_mode || 'user',
    mark: game.mark || null,
    hype: game.hype || null,
    completion_date: game.completion_date || null,
    publication_year: game.publication_year || null,
    release_date: game.release_date || null,
    igdb_id: game.igdb_id || null,
    completion_percentage: game.completion_percentage ?? null,
    tags: game.tags || null,
    dlcs: game.dlcs || null,
    is_dlc: !!game.is_dlc,
    parent_game_name: game.parent_game_name || null,
    parent_game_id: game.parent_game_id || null,
    copies: game.copies || null,
    old_copies: game.old_copies || null,
    hidden: !!game.hidden,
    reviewed: !!game.reviewed,
    play_next: !!game.play_next,
    version: game.version ?? null,
  };
}
