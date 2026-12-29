import React, { useEffect, useState } from 'react';
import { View } from './View.jsx';
import { loadCatalog, musicianLabel } from './bands.js';
import { t } from './i18n.js';
import { loadMyConcerts, markPassage, nextStatus, partItem, passageItem } from './musician.js';
import { musicianPercussionNotes } from './percussion.js';
import { rehearsalDateText } from './rehearsals.js';
import { withMovementsOf } from './measureNumbers.js';

// «Lo tengo» and «me cuesta» on a passage: pressed shows the mark; pressing it again removes it.
function PassageMark({ concert, work, passage, label }) {
  const [status, setStatus] = useState(passage.status || null);
  const [error, setError] = useState('');
  const mark = async pressed => {
    const wanted = nextStatus(status, pressed);
    try { await markPassage(concert.concert_id, work.work_id, passage, wanted); setStatus(wanted); setError(''); }
    catch (failure) { setError(failure.message); }
  };
  return <div className="passage-mark" role="group" aria-label={t('Cómo llevas {passage}', { passage: label })}>
    <button type="button" className="secondary-action" aria-pressed={status === 'ready'} onClick={() => mark('ready')}>{t('Lo tengo')}</button>
    <button type="button" className="secondary-action" aria-pressed={status === 'hard'} onClick={() => mark('hard')}>{t('Me cuesta')}</button>
    {error && <span className="result-supporting" role="alert">{error}</span>}
  </div>;
}

// A work of the programme: the musician's critical passages, each opened at its measures and marked, and their whole part.
function MusicianWork({ concert, work, onOpen }) {
  // Its measures with its own movements, «II, c. 12», as the director sees them (2026-12-29).
  return withMovementsOf(work.movements, () => <li className="works-item">
    <div className="works-copy">
      <h3 className="works-title">{work.title}</h3>
      {musicianPercussionNotes(work.percussion).map(note => <p key={note} className="result-supporting">{note}</p>)}
      {work.percussion?.free ? null : work.parts.length === 0
        ? <p className="result-supporting">{t('Tu instrumento no tiene parte en esta obra, o todavía no se ha analizado.')}</p>
        : work.passages.length === 0
          ? <p className="result-supporting">{t('Tu parte no tiene pasajes críticos.')}</p>
          : <ul className="musician-passages">{work.passages.map(passage => <li key={passage.part + passage.measure_range} className="musician-passage">
            <button type="button" className="secondary-action" onClick={() => onOpen(concert.concert_id, passageItem(work, passage))}>
              {t('{part} · compases {range}', { part: passage.part, range: passage.measure_range })}
            </button>
            <PassageMark concert={concert} work={work} passage={passage}
              label={t('{part} · compases {range}', { part: passage.part, range: passage.measure_range })} />
          </li>)}</ul>}
    </div>
    {work.parts.length > 0 && <div className="works-actions">
      <button type="button" className="primary-action" onClick={() => onOpen(concert.concert_id, partItem(work), true)}>
        {t('Ver toda mi parte')}
      </button>
    </div>}
  </li>);
}

// The musician of a band (2026-12-02): the coming concerts of their bands, with their passages and part in each work.
export function MusicianView({ active, hidden, onOpenPassage }) {
  const [concerts, setConcerts] = useState(null);
  const [catalog, setCatalog] = useState([]);
  const [error, setError] = useState('');
  const visible = !hidden && active === 'parts';
  useEffect(() => {
    if (!visible) return;
    loadMyConcerts().then(found => { setConcerts(found); setError(''); }).catch(failure => setError(failure.message));
    loadCatalog().then(setCatalog).catch(() => {});
  }, [visible]);
  return <View name="parts" active={active} eyebrow={t('Músico')} title={t('Mi parte')}
    description={t('Los pasajes críticos de tu parte en las obras de los próximos conciertos de tus bandas, con la partitura y el audio.')}>
    {error && <p className="result-supporting" role="alert">{error}</p>}
    {concerts === null && !error && <p className="result-supporting" role="status">{t('Cargando tus conciertos…')}</p>}
    {concerts && concerts.length === 0 && <p className="result-supporting">{t('Tus bandas no tienen conciertos próximos con obras.')}</p>}
    {(concerts || []).map(concert => <section key={concert.concert_id} className="rehearsal-list" aria-labelledby={'musician-concert-' + concert.concert_id}>
      <h2 id={'musician-concert-' + concert.concert_id} className="panel-title">{concert.title}</h2>
      <p className="result-supporting">{[rehearsalDateText(concert), concert.place, concert.band, musicianLabel(concert, catalog)].filter(Boolean).join(' · ')}</p>
      {concert.works.length === 0
        ? <p className="result-supporting">{t('El programa todavía no tiene obras.')}</p>
        : <ul className="works-list">{concert.works.map(work => <MusicianWork key={work.work_id} concert={concert} work={work} onOpen={onOpenPassage} />)}</ul>}
    </section>)}
  </View>;
}
