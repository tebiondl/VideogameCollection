export interface CopyChoice<T> {
  key: string;
  origin: 'existing' | 'new';
  copy: T;
}

export interface DuplicateCopySelection {
  copies: string | null;
  old_copies: string | null;
}

/** Keep existing identities and details when the draft contains the same copy. */
export function duplicateCopyChoices<T extends { id?: string; steam_appid?: number | null }>(existing: T[], incoming: T[], matchSteamApps = true): CopyChoice<T>[] {
  const choices: CopyChoice<T>[] = existing.map((copy, index) => ({ key: `existing:${index}`, origin: 'existing', copy }));
  const ids = new Set(existing.map(copy => copy.id).filter(Boolean));
  const apps = new Set(existing.map(copy => copy.steam_appid).filter(Boolean));
  incoming.forEach((copy, index) => {
    if ((copy.id && ids.has(copy.id)) || (matchSteamApps && copy.steam_appid && apps.has(copy.steam_appid))) return;
    choices.push({ key: `new:${index}`, origin: 'new', copy });
    if (copy.id) ids.add(copy.id);
    if (copy.steam_appid) apps.add(copy.steam_appid);
  });
  return choices;
}

export function selectedCopies<T>(choices: CopyChoice<T>[], selected: ReadonlySet<string>): string | null {
  const copies = choices.filter(choice => selected.has(choice.key)).map(choice => choice.copy);
  return copies.length ? JSON.stringify(copies) : null;
}
