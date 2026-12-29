import React, { useState } from 'react';
import { DifficultyPanel, PublishedGrades, WorkExplanation } from './DifficultyView.jsx';
import { MusicalAnalysis } from './MusicalAnalysis.jsx';
import { forgetMusicalAnalysis } from './musicalAnalysis.js';
import { OverviewPanel } from './OverviewView.jsx';
import { PdfUpload } from './PdfUpload.jsx';
import { PdfCompare } from './score/PdfCompare.jsx';
import { NoteCorrections } from './score/NoteCorrections.jsx';
import { ReadingDoubts } from './score/ReadingDoubts.jsx';
import { UploadWorkspace } from './UploadWorkspace.jsx';
import { VideoSearch } from './videos/VideoSearch.jsx';
import { View } from './View.jsx';
import { RepertoireQuestions, WorkQuestions } from './WorkQuestions.jsx';
import { WorkTitle } from './WorkTitle.jsx';
import { WorksList } from './WorksView.jsx';
import { t } from './i18n.js';
import { gradeWarning } from './library.js';

const tabs = () => [['score', t('Partitura')], ['difficulty', t('Dificultad')], ['analysis', t('Análisis')], ['questions', t('Preguntar')],
  ['recordings', t('Grabaciones')]];

// Repertoire: the list of works (and the form to add one), or the detail of the open work.
// The detail stays mounted while hidden: the score viewer keeps its renderer between tabs and modes.
export function RepertoireView({ active, user, hidden, analysis, mode, onModeChange, tab, onTabChange, upload, onOpenWork, onOpenPassage, onReviewPart, onWorkRenamed, scoreViewer, minutes }) {
  const data = analysis?.data;
  const detail = mode === 'detail' && Boolean(data);
  const busy = upload.state.busy;
  // A reader's doubt opens the correction of notes on its part and measure (2026-11-22).
  const [correcting, setCorrecting] = useState(null);
  const action = <button id="add-work" className="primary-action" type="button" onClick={() => onModeChange('add')}>{t('Añadir obra')}</button>;
  return <View name="repertoire" active={active} eyebrow={t('Biblioteca')} title={t('Repertorio')}
    description={t('Tus obras, su estado de preparación y su análisis.')} action={action}>
    <div id="upload-root" className="surface" hidden={mode !== 'add'}>
      <h2 className="panel-title">{t('Añadir obra')}</h2>
      <p className="result-supporting">{t('Formatos admitidos: MusicXML (.musicxml, .xml) y MusicXML comprimido (.mxl). Al subirla se analiza y se guarda en tu repertorio.')}</p>
      <UploadWorkspace upload={upload} />
      <PdfUpload visible={!hidden && active === 'repertoire' && mode === 'add'} minutes={minutes} onOpenWork={onOpenWork} />
    </div>

    <div hidden={detail}>
      {/* Asking the repertoire (M6, 2026-11-20), keyed by user like the list. */}
      <RepertoireQuestions key={'questions-' + (user?.email ?? 'signed-out')} onOpenWork={onOpenWork} />
      {/* Keyed by user: a new session never shows the previous user's works. */}
      <WorksList key={user?.email ?? 'signed-out'} visible={!hidden && active === 'repertoire' && !detail}
        revision={analysis?.revision ?? 0} onOpen={onOpenWork} busy={busy} />
    </div>

    <section id="work-detail" className="work-detail" hidden={!detail} aria-labelledby="work-detail-title">
      <div className="work-detail-heading">
        <div>
          {/* Keyed by work: the form of another work is never shown. */}
          <WorkTitle key={data?.work_id} data={data} onRenamed={onWorkRenamed} />
          {data?.source_format === 'pdf' && <p className="pdf-provisional" role="note">{t('Leída de PDF · grado provisional: revisa en la partitura las notas más agudas y graves, y confirma los instrumentos en Mi banda.')}</p>}
          {gradeWarning(data) && <p className="pdf-provisional" role="note">{gradeWarning(data)}</p>}
        </div>
        <button id="back-to-list" className="secondary-action" type="button" onClick={() => onModeChange('list')}>{t('Volver al repertorio')}</button>
      </div>
      <div className="work-tabs" role="tablist" aria-label={t('Secciones de la obra')}>
        {tabs().map(([name, label]) => <button key={name} id={'work-tab-' + name} type="button" role="tab"
          aria-selected={tab === name} aria-controls={'work-panel-' + name} onClick={() => onTabChange(name)}>{label}</button>)}
      </div>
      <div id="work-panel-score" role="tabpanel" aria-labelledby="work-tab-score" hidden={tab !== 'score'}>
        {data?.work_id && <ReadingDoubts workId={data.work_id} doubts={data.reading_doubts} onOpenPassage={onOpenPassage}
          onCorrect={(part, passage) => setCorrecting({ workId: data.work_id, part, passage })} />}
        {data?.work_id && <NoteCorrections key={data.work_id} workId={data.work_id} target={correcting?.workId === data.work_id ? correcting : null}
          onCorrected={() => { forgetMusicalAnalysis(data.work_id); onOpenWork(data.work_id); }} />}
        <PdfCompare workId={data?.work_id}>{scoreViewer}</PdfCompare></div>
      <div id="work-panel-difficulty" role="tabpanel" aria-labelledby="work-tab-difficulty" hidden={tab !== 'difficulty'}>
        {/* First in the tab, where it is seen without scrolling (2026-10-07: «¿dónde lo veo?»). */}
        {data && <WorkExplanation key={data.work_id} workId={data.work_id} onOpenPassage={onOpenPassage} />}
        <OverviewPanel data={data} onStart={() => onModeChange('add')}
          onOpenDifficulty={() => document.getElementById('difficulty-content')?.scrollIntoView({ behavior: 'smooth', block: 'start' })} />
        {data?.work_id && data.difficulty?.grade != null && <PublishedGrades key={data.work_id} workId={data.work_id} grade={data.difficulty.grade} />}
        {data && <DifficultyPanel key={analysis.revision} data={data} onOpenPassage={onOpenPassage} onReviewPart={onReviewPart} />}
      </div>
      <div id="work-panel-analysis" role="tabpanel" aria-labelledby="work-tab-analysis" hidden={tab !== 'analysis'}>
        {data?.work_id && <MusicalAnalysis workId={data.work_id} fromPdf={data.source_format === 'pdf'}
          visible={!hidden && active === 'repertoire' && detail && tab === 'analysis'} />}
      </div>
      <div id="work-panel-questions" role="tabpanel" aria-labelledby="work-tab-questions" hidden={tab !== 'questions'}>
        {/* Keyed by work: the answers of another work are never shown. */}
        {data?.work_id && <WorkQuestions key={data.work_id} workId={data.work_id} onOpenPassage={onOpenPassage} />}
      </div>
      <div id="work-panel-recordings" role="tabpanel" aria-labelledby="work-tab-recordings" hidden={tab !== 'recordings'}>
        {data && <div id="videos-content" className="view-content">
          <section className="result-section result-section--wide">
            <h2>{t('Grabaciones de {title}', { title: data.title || t('la obra') })}</h2>
            <VideoSearch key={analysis.fileName} title={data.title || ''} composer={data.composer || ''} fileName={analysis.fileName} />
          </section>
        </div>}
      </div>
    </section>
  </View>;
}
