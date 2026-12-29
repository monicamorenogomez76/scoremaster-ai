import React, { useEffect, useImperativeHandle, useLayoutEffect, useRef, useState } from 'react';
import { forgetMusicalAnalysis, musicalAnalysisOf, pageLanes } from '../musicalAnalysis.js';
import { createFullScoreRenderer } from './full-score-renderer.js';
import { filterMusicXmlPassage, measureBounds } from './musicxml-passage.js';
import { keepMeasures, keptMeasures, MEASURE_CHOICES } from './measures-per-line.js';
import { attachPanZoom } from './pan-zoom.js';
import { nextFrame, openSheetMusicDisplay, toggleFullscreen } from './notation.js';
import { preparePlayback } from './playback.js';
import { Icon, TransportBar } from './TransportBar.jsx';
import { useTransport } from './useTransport.js';
import { currentLanguage, t } from '../i18n.js';
import { saveEdits } from '../noteCorrections.js';
import { displayInstrumentName } from '../labels.js';

const readyMessage = part => part ? t('{part} · pulsa Reproducir para escuchar su parte.', { part: displayInstrumentName(part) })
  : t('Todas las voces · pulsa Reproducir para cargar los sonidos.');
// A part reviewed alone sounds alone through the whole work, pickup measure included.
const wholePart = part => ({ instrument: part, firstMeasure: 0, lastMeasure: 999999 });

// Whole score with all voices, page navigation, zoom and ensemble playback; with workId, the map of the work can be drawn
// above the measures (2026-11-20); with parts, one of them can be reviewed alone through the whole work (2026-12-29).
export function FullScoreViewer({ ref, session, workId, parts = [], onSaved }) {
  const section = useRef(null), container = useRef(null), renderer = useRef(null);
  const [view, setView] = useState({ visible: false, status: '', busy: false, page: '', canPrevious: false, canNext: false, zoomLabel: 'Auto', loaded: false, editing: false, edits: 0 });
  const [saving, setSaving] = useState(false);
  const [saveMessage, setSaveMessage] = useState({ text: '', error: false });
  const saveRef = useRef(null);
  const [measures, setMeasures] = useState(() => keptMeasures());
  // The part reviewed alone, as the analysis names it; '' shows all the voices.
  const [part, setPart] = useState('');
  const transport = useTransport({
    prepare: onStatus => preparePlayback(session.getFile(), part ? wholePart(part) : null, onStatus),
    onPosition: (measure, playing) => renderer.current?.follow(measure, playing),
    stoppedMessage: t('Detenido.'),
  });

  useLayoutEffect(() => {
    renderer.current = createFullScoreRenderer({ container: container.current, session, filter: filterMusicXmlPassage,
      bounds: measureBounds, createDisplay: openSheetMusicDisplay, onChange: setView, nextFrame, measures: keptMeasures(),
      onSave: () => saveRef.current?.(),
      onDuration: edit => saveRef.current?.([edit]) });
    const observer = new ResizeObserver(() => renderer.current.fit());
    observer.observe(container.current);
    const detachPanZoom = attachPanZoom(container.current, (factor, point) => renderer.current.zoomAt(factor, point));
    return () => { observer.disconnect(); detachPanZoom(); };
  }, [session]);

  // The analysis behind the map is asked for as soon as the work opens (2026-11-26), and drawn when the director shows it.
  const [showAnalysis, setShowAnalysis] = useState(false);
  const [analysisStatus, setAnalysisStatus] = useState('');
  const language = currentLanguage();
  useEffect(() => { if (workId) musicalAnalysisOf(workId).catch(() => {}); }, [workId, language]);
  useEffect(() => {
    if (!showAnalysis || !workId) { renderer.current.setOverlay(null); setAnalysisStatus(''); return; }
    let current = true;
    setAnalysisStatus(t('Cargando el análisis…'));
    musicalAnalysisOf(workId).then(analysis => {
      if (!current) return;
      renderer.current.setOverlay(cells => pageLanes(analysis, cells), t('Mapa de la obra en estos compases'));
      setAnalysisStatus(t('Sobre la partitura, el mapa de la obra en estos compases: sección, tonalidad, frase, tema, cadencias y dinámica.'));
    }).catch(failure => { if (current) setAnalysisStatus(failure.message); });
    return () => { current = false; };
  }, [showAnalysis, workId, language]);

  const stop = () => { transport.reset(); renderer.current.hideMarker(); };

  // Another work opens with all its voices; the same work, saved or recalculated, keeps the part.
  const choosePart = name => {
    const chosen = name || '';
    setPart(chosen);
    renderer.current.hideMarker();
    transport.reset(readyMessage(chosen));
    renderer.current.setPart(chosen || null, chosen && displayInstrumentName(chosen));
  };
  useEffect(() => { setPart(''); renderer.current.setPart(null); }, [workId]);

  // The changes made on the score are saved together; the work then opens again with them (2026-11-23).
  // A figure comes as extra: it is saved at once with the changes waiting.
  const save = async (extra = []) => {
    const edits = [...renderer.current.getEdits(), ...extra];
    if (!edits.length || saving || !workId) return;
    setSaving(true); setSaveMessage({ text: '', error: false });
    try {
      await saveEdits(workId, edits);
      forgetMusicalAnalysis(workId);
      renderer.current.saved();
      setSaveMessage({ text: edits.length === 1 ? t('1 cambio guardado. La obra se ha vuelto a analizar.')
        : t('{count} cambios guardados. La obra se ha vuelto a analizar.', { count: edits.length }), error: false });
      await onSaved?.();
    } catch (failure) { setSaveMessage({ text: failure.message, error: true }); }
    finally { setSaving(false); }
  };
  saveRef.current = save;
  // Unsaved changes are not lost by closing the page without a warning.
  useEffect(() => {
    if (!view.edits) return;
    const warn = event => { event.preventDefault(); event.returnValue = ''; };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [view.edits]);
  const toggleEditing = () => { setSaveMessage({ text: '', error: false }); renderer.current.setEditing(!view.editing); };
  useImperativeHandle(ref, () => ({
    load() { transport.reset(readyMessage(part)); return renderer.current.load(); },
    clear() { transport.reset(); renderer.current.clear(); },
    stop,
    // From another tab: the part of an instrument, to review it whole.
    showPart(name) {
      choosePart(name);
      requestAnimationFrame(() => section.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }));
    },
  }));

  const chooseMeasures = event => {
    const count = Number(event.target.value) || null;
    setMeasures(count); keepMeasures(count);
    renderer.current.setMeasures(count);
  };
  const [target, setTarget] = useState('');
  const goToMeasure = event => {
    event.preventDefault();
    renderer.current.goTo(target.trim() === '' ? NaN : Number(target));
  };
  // The score is drawn again for the width it gets, also when the whole screen is left with Escape.
  const [isFullscreen, setIsFullscreen] = useState(false);
  useEffect(() => {
    let whole = false;
    const change = () => {
      const now = document.fullscreenElement === section.current;
      if (now === whole) return;
      whole = now;
      setIsFullscreen(now);
      renderer.current.renderPage();
    };
    document.addEventListener('fullscreenchange', change);
    return () => document.removeEventListener('fullscreenchange', change);
  }, []);
  const fullscreen = async () => {
    try { await toggleFullscreen(section.current); }
    catch { renderer.current.setStatus(t('La pantalla completa no está disponible en este navegador.')); }
  };
  const tool = (id, label, onClick, content, disabled) =>
    <button id={id} className="score-tool" type="button" aria-label={label} title={label} onClick={onClick} disabled={disabled}>{content}</button>;

  return <section id="embedded-score" ref={section} hidden={!view.visible} className="embedded-score" aria-label={t('Partitura completa y reproductor')}>
    <h2>{t('Partitura completa')}</h2>
    <TransportBar prefix="ensemble" label={t('Reproducción de todas las voces')} volumeLabel={t('Volumen de reproducción')}
      seekLabel={t('Posición de reproducción')} fullscreenId="score-fullscreen" transport={transport}
      playDisabled={!view.loaded} stopDisabled={!view.loaded} onStop={stop} onFullscreen={fullscreen} isFullscreen={isFullscreen} />
    <p id="ensemble-status" className="loading-status" role="status" aria-live="polite" aria-busy={transport.loading}>{transport.status}</p>
    <p id="full-score-status" className="loading-status" role="status" aria-live="polite" aria-busy={view.busy}>{view.status}</p>
    {view.uneven && <div id="score-uneven" className="score-uneven" role="note">
      <p><strong>{t('Las partes no tienen los mismos compases: de {least} a {most}.', { least: view.uneven.least, most: view.uneven.most })}</strong> {t('Suenan desincronizadas y los resultados pueden no ser fiables. Pasa cuando un PDF trae particellas sin guion y el lector pierde o añade compases.')}</p>
      <details><summary>{t('Compases de cada parte')}</summary>
        <ul>{view.uneven.parts.map((part, at) => <li key={at}>{t('{part}: {count} compases', { part: part.name, count: part.measures })}</li>)}</ul>
      </details>
    </div>}
    <div className="score-toolbar" aria-label={t('Navegación de la partitura completa')}>
      {parts.length > 1 && <label className="score-measures score-part" htmlFor="score-part">{t('Parte')}
        <select id="score-part" value={part} disabled={!view.loaded} onChange={event => choosePart(event.target.value)}>
          <option value="">{t('Todas las voces')}</option>
          {parts.map(name => <option key={name} value={name}>{displayInstrumentName(name)}</option>)}
        </select></label>}
      {tool('score-prev', t('Página anterior'), () => renderer.current.previous(), <Icon path="m15 4-8 8 8 8 2-2-6-6 6-6z" />, !view.canPrevious)}
      <span id="score-page" className="score-page-label">{view.page}</span>
      {tool('score-next', t('Página siguiente'), () => renderer.current.next(), <Icon path="m9 4 8 8-8 8-2-2 6-6-6-6z" />, !view.canNext)}
      {tool('score-zoom-out', t('Reducir zoom'), () => renderer.current.zoomOut(), '−')}
      {tool('score-fit', t('Ajustar al ancho'), () => renderer.current.resetZoom(), <Icon path="M5 2h14v20H5zm2 2v16h10V4zM9 7h6v2H9zm0 4h6v2H9z" />)}
      <output id="score-zoom-label">{view.zoomLabel}</output>
      {tool('score-zoom-in', t('Ampliar zoom'), () => renderer.current.zoomIn(), '+')}
      <label className="score-measures" htmlFor="score-measures">{t('Compases por pentagrama')}
        <select id="score-measures" value={measures ?? ''} onChange={chooseMeasures}>
          <option value="">{t('Automático')}</option>
          {MEASURE_CHOICES.map(count => <option key={count} value={count}>{count}</option>)}
        </select></label>
      <form className="score-measures" onSubmit={goToMeasure} noValidate>
        <label htmlFor="score-go-to">{t('Ir al compás')}</label>
        <input id="score-go-to" type="number" inputMode="numeric" step="1" value={target} disabled={!view.loaded}
          aria-describedby="full-score-status" onChange={event => setTarget(event.target.value)} />
        <button className="secondary-action" type="submit" disabled={!view.loaded}>{t('Ir')}</button>
      </form>
      {workId && <button id="score-analysis-toggle" className="secondary-action score-analysis-toggle" type="button" aria-pressed={showAnalysis}
        onClick={() => setShowAnalysis(shown => !shown)}>{showAnalysis ? t('Ocultar el mapa') : t('Ver el mapa de la obra')}</button>}
      {workId && <button id="score-edit-toggle" className="secondary-action score-edit-toggle" type="button" aria-pressed={view.editing}
        disabled={!view.loaded} onClick={toggleEditing}>{view.editing ? t('Terminar de editar') : t('Editar notas')}</button>}
    </div>
    {view.editing && <div className="score-editing-bar">
      <p id="score-edit-help" className="score-edit-help">{t('Haz clic en una nota o muévete con ← →; Alt+↑ ↓ cambia de pentagrama. ↑ ↓ sube o baja un grado, con Mayús medio tono y con Cmd o Ctrl una octava. A–G da el nombre de la nota; + − = ponen sostenido, bemol o becuadro; Supr la deja en silencio. 3 a 7 cambian la figura (semicorchea, corchea, negra, blanca, redonda) y el punto pone o quita el puntillo: se guarda al momento. Cmd o Ctrl+S guarda.')}</p>
      <div className="score-edit-actions">
        <span className="score-edit-count">{view.edits === 1 ? t('1 cambio sin guardar') : t('{count} cambios sin guardar', { count: view.edits })}</span>
        <button className="primary-action" type="button" disabled={!view.edits || saving} onClick={() => save()}>{saving ? t('Guardando…') : t('Guardar cambios')}</button>
        <button className="secondary-action" type="button" disabled={!view.edits || saving} onClick={() => renderer.current.discardEdits()}>{t('Descartar')}</button>
      </div>
    </div>}
    {saveMessage.text && <p className={saveMessage.error ? 'score-compare-error' : 'loading-status'} role={saveMessage.error ? 'alert' : 'status'}>{saveMessage.text}</p>}
    {analysisStatus && <p id="score-analysis-status" className="loading-status" role="status" aria-live="polite">{analysisStatus}</p>}
    <p id="score-move-help" className="score-move-help">{t('Para ampliar, Cmd o Ctrl y la rueda del ratón (o pellizca en el panel táctil). Para moverte por la partitura, arrástrala con el ratón.')}</p>
    {/* It may scroll sideways (beside a PDF, or zoomed in): the keyboard has to reach it. */}
    <div id="full-score-rendering" ref={container} tabIndex={0} role="region" aria-label={t('Partitura completa')}
      aria-describedby={view.editing ? 'score-edit-help' : 'score-move-help'} className={view.editing ? 'score-editing' : undefined} />
  </section>;
}
