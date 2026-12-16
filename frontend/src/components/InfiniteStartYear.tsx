import { useId } from 'react';

interface Props {
  value?: number | null;
  onChange: (year: number | null) => void;
}

export function InfiniteStartYear({ value, onChange }: Props) {
  const id = useId();
  const currentYear = new Date().getFullYear();
  return (
    <div className="form-group wide">
      <label className="form-label" htmlFor={id}>Start year</label>
      <select id={id} className="form-input" value={value ?? ''} aria-describedby={`${id}-hint`}
        onChange={event => onChange(event.target.value ? Number(event.target.value) : null)}>
        <option value="">Unknown (exclude from Rewind)</option>
        {Array.from({ length: currentYear - 1950 + 1 }, (_, index) => {
          const year = currentYear - index;
          return <option key={year} value={year}>{year}</option>;
        })}
      </select>
      <small id={`${id}-hint`} className="text-muted">Choose the year you first played. Only that Rewind counts this game and its lifetime hours.</small>
    </div>
  );
}
