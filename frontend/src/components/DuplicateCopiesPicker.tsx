import { useMemo, useState } from 'react';
import { duplicateCopyChoices, selectedCopies } from '../lib/duplicateCopies';
import type { CopyChoice, DuplicateCopySelection } from '../lib/duplicateCopies';
import { parseCopies, parseOldCopies } from '../lib/ownedCopies';
import type { OldCopy, OwnedCopy } from '../lib/ownedCopies';

export interface DuplicateCopyDraft {
  copies?: string | null;
  old_copies?: string | null;
}

export function DuplicateCopiesPicker({ existing, incoming, isSaving, onBack, onConfirm }: {
  existing: DuplicateCopyDraft & { name: string };
  incoming: DuplicateCopyDraft;
  isSaving: boolean;
  onBack: () => void;
  onConfirm: (selection: DuplicateCopySelection) => void;
}) {
  const choices = useMemo(() => duplicateCopyChoices(parseCopies(existing.copies), parseCopies(incoming.copies)), [existing.copies, incoming.copies]);
  const oldChoices = useMemo(() => duplicateCopyChoices(parseOldCopies(existing.old_copies), parseOldCopies(incoming.old_copies), false), [existing.old_copies, incoming.old_copies]);
  const [selected, setSelected] = useState(() => new Set(choices.map(choice => choice.key)));
  const [selectedOld, setSelectedOld] = useState(() => new Set(oldChoices.map(choice => choice.key)));

  function copyOption(choice: CopyChoice<OwnedCopy | OldCopy>, historical: boolean) {
    const copy = choice.copy;
    const checked = (historical ? selectedOld : selected).has(choice.key);
    const platform = 'console' in copy ? copy.console : copy.platform;
    const details = [copy.source || (copy.steam_appid ? 'Steam' : null), copy.format, copy.region,
      copy.steam_appid ? `App ${copy.steam_appid}` : null,
      copy.playtime_hours != null ? `${copy.playtime_hours} h` : null,
      'price' in copy && copy.price != null ? `${copy.price} ${copy.currency || 'EUR'}` : null,
    ].filter(Boolean).join(' · ');
    return <label className={`duplicate-copy-option${checked ? ' selected' : ''}`} key={choice.key}>
      <input type="checkbox" checked={checked} disabled={isSaving} onChange={event => {
        const keep = event.target.checked;
        (historical ? setSelectedOld : setSelected)(current => {
          const next = new Set(current);
          if (keep) next.add(choice.key); else next.delete(choice.key);
          return next;
        });
      }} />
      <span><strong>{copy.name || platform || 'Copy'}</strong>
        <small>{[copy.name ? platform : null, details].filter(Boolean).join(' · ')}</small>
        {'physical_item' in copy && copy.physical_item && <small>Shared with {copy.physical_item.games.map(game => game.name).join(', ')}</small>}
        <small className="text-secondary">{choice.origin === 'existing' ? 'Already in your collection' : 'From the new game'}</small>
      </span>
    </label>;
  }

  return <>
    <p className="text-secondary">Updating <strong>{existing.name}</strong>. All copies are selected by default. Uncheck only the copies you want to remove. Selected copies keep their details and Steam links.</p>
    <fieldset className="duplicate-copy-list" disabled={isSaving}>
      <legend>Owned copies</legend>
      {choices.map(choice => copyOption(choice, false))}
      {choices.length === 0 && <p className="text-secondary">Neither game has owned copies.</p>}
    </fieldset>
    {oldChoices.length > 0 && <fieldset className="duplicate-copy-list" disabled={isSaving}>
      <legend>Old copies</legend>
      {oldChoices.map(choice => copyOption(choice, true))}
    </fieldset>}
    {choices.length > 0 && selected.size === 0 && <p role="status" className="text-error">No owned copies selected. Updating will remove all existing owned copies from this game.</p>}
    {choices.some(choice => choice.origin === 'existing' && choice.copy.steam_appid && !selected.has(choice.key)) && <p role="status" className="text-error">Unchecked Steam copies will be removed. Steam sync will not add them again unless you restore them.</p>}
    <div className="modal-actions">
      <button type="button" className="btn btn-ghost" disabled={isSaving} onClick={onBack}>Back</button>
      <button type="button" className="btn btn-primary" disabled={isSaving} onClick={() => onConfirm({
        copies: selectedCopies(choices, selected), old_copies: selectedCopies(oldChoices, selectedOld),
      })}>{isSaving ? 'Updating…' : 'Update game'}</button>
    </div>
  </>;
}
