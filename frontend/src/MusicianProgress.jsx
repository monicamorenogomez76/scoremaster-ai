import React, { useEffect, useState } from 'react';
import { loadCatalog, musicianLabel } from './bands.js';
import { t } from './i18n.js';
import { loadBandProgress } from './musician.js';

const statusText = status => (status === 'ready' ? t('lo tiene') : t('le cuesta'));

// How the musicians of the director's bands are doing with the passages of the coming concerts (2026-12-02), by
// instrument and part number. Nothing is shown until a musician marks a passage.
export function MusicianProgress({ visible }) {
  const [works, setWorks] = useState([]);
  const [catalog, setCatalog] = useState([]);
  const [error, setError] = useState('');
  useEffect(() => {
    if (!visible) return;
    loadBandProgress().then(found => { setWorks(found); setError(''); }).catch(failure => setError(failure.message));
    loadCatalog().then(setCatalog).catch(() => {});
  }, [visible]);
  if (!works.length && !error) return null;
  return <section className="rehearsal-list" aria-labelledby="musician-progress-title">
    <h2 id="musician-progress-title" className="panel-title">{t('Cómo llevan sus pasajes los músicos')}</h2>
    {error && <p className="result-supporting" role="alert">{error}</p>}
    <ul className="works-list">{works.map(work => <li key={work.work_id} className="works-item">
      <div className="works-copy">
        <h3 className="works-title">{work.title}</h3>
        <ul className="musician-passages">{work.passages.map(passage => <li key={passage.part + passage.measure_range}>
          <strong>{t('{part} · compases {range}', { part: passage.part, range: passage.measure_range })}</strong>
          {' · ' + t('{ready} lo tienen, a {hard} les cuesta', { ready: passage.ready, hard: passage.hard })}
          <span className="result-supporting">{' (' + passage.musicians.map(item => musicianLabel(item, catalog) + ': '
            + statusText(item.status)).join('; ') + ')'}</span>
        </li>)}</ul>
      </div>
    </li>)}</ul>
  </section>;
}
