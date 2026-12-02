import React, { useEffect, useState } from 'react';
import { addMusician, listMusicians, musicianChoices, musicianLabel, removeMusician } from './bands.js';
import { t } from './i18n.js';

const emptyDraft = instrument => ({ email: '', instrument, part_number: '' });

// The musicians of a band with an account of their own (2026-12-02): the director invites each one by the email of their
// account, with their instrument and part number; they then see the passages of their part.
export function BandMusicians({ band, catalog }) {
  const choices = musicianChoices(band.profile, catalog);
  const [musicians, setMusicians] = useState(null);
  const [draft, setDraft] = useState(() => emptyDraft(choices[0]?.[0] || ''));
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const set = (field, value) => setDraft(current => ({ ...current, [field]: value }));

  useEffect(() => {
    setMusicians(null);
    listMusicians(band.id).then(found => { setMusicians(found); setError(''); }).catch(failure => setError(failure.message));
  }, [band.id]);
  useEffect(() => {
    if (!choices.some(([key]) => key === draft.instrument)) set('instrument', choices[0]?.[0] || '');
  }, [band.id, choices.length]);

  const invite = async event => {
    event.preventDefault();
    setSaving(true); setError('');
    try {
      const added = await addMusician(band.id, draft);
      setMusicians(current => [...(current || []), added]);
      setDraft(emptyDraft(draft.instrument));
    } catch (failure) { setError(failure.message); } finally { setSaving(false); }
  };
  const remove = async musician => {
    try { await removeMusician(band.id, musician.id); setMusicians(current => current.filter(item => item.id !== musician.id)); }
    catch (failure) { setError(failure.message); }
  };

  return <section id="band-musicians" className="band-musicians" aria-labelledby="band-musicians-title">
    <h3 id="band-musicians-title">{t('Músicos con cuenta')}</h3>
    <p className="result-supporting">{t('Cada músico entra con su cuenta y ve los pasajes de su parte en las obras de los próximos conciertos. Recibe un aviso por correo al añadirlo.')}</p>
    {musicians === null && !error && <p className="result-supporting" role="status">{t('Cargando músicos…')}</p>}
    {musicians && musicians.length === 0 && <p className="result-supporting">{t('Todavía no has añadido músicos.')}</p>}
    {musicians && musicians.length > 0 && <ul className="band-musician-list">
      {musicians.map(musician => <li key={musician.id} className="band-musician">
        <span>{musician.email}</span>
        <span className="result-supporting">{musicianLabel(musician, catalog)}</span>
        <button type="button" className="secondary-action" onClick={() => remove(musician)}
          aria-label={t('Quitar a {email} de la banda', { email: musician.email })}>{t('Quitar')}</button>
      </li>)}
    </ul>}
    {choices.length === 0
      ? <p className="result-supporting">{t('Indica en la plantilla los músicos de cada instrumento para poder añadirlos.')}</p>
      : <form className="editor-grid" onSubmit={invite} aria-label={t('Añadir un músico')}>
        <label htmlFor="musician-email">{t('Email de su cuenta')}
          <input id="musician-email" type="email" required maxLength={254} autoComplete="off" value={draft.email}
            onChange={event => set('email', event.target.value)} />
        </label>
        <label htmlFor="musician-instrument">{t('Instrumento')}
          <select id="musician-instrument" value={draft.instrument} onChange={event => set('instrument', event.target.value)}>
            {choices.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select>
        </label>
        <label htmlFor="musician-part">{t('Atril (opcional)')}
          <input id="musician-part" type="number" min="1" max="12" value={draft.part_number}
            onChange={event => set('part_number', event.target.value)} />
        </label>
        <div className="editor-actions">
          <button type="submit" className="primary-action" disabled={saving}>{saving ? t('Añadiendo…') : t('Añadir músico')}</button>
        </div>
      </form>}
    {error && <p className="result-supporting" role="alert">{error}</p>}
  </section>;
}
