import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { currentUser, onUnauthorized, signOut, verifyEmail, verifyTokenFrom } from './api.js';
import { addTranslations, onLanguageChange, t } from './i18n.js';
import { loadCatalog } from './bands.js';
import { AppShell } from './AppShell.jsx';
import { evaluationWorkFile } from './evaluations.js';
import { musicianWorkFile } from './musician.js';
import { saveBand } from './library.js';
import { LoginScreen } from './LoginScreen.jsx';
import { CookieNotice, PrivacyPolicy } from './Privacy.jsx';
import { initialBandDraft, readBandProfile } from './labels.js';
import { passageRange } from './rehearsals.js';
import { FullScoreViewer } from './score/FullScoreViewer.jsx';
import { filterMusicXmlPassage } from './score/musicxml-passage.js';
import { PassageDialog } from './score/PassageDialog.jsx';
import { useScoreAnalysis } from './useScoreAnalysis.js';
import { setMovements } from './measureNumbers.js';

export function App({ session }) {
  // undefined while the session is checked, null when nobody is signed in.
  const [user, setUser] = useState(undefined);
  const [view, setView] = useState('summary');
  // Repertoire: list of works, form to add one, or the detail of the open work and its tab.
  const [repertoireMode, setRepertoireMode] = useState('list');
  const [workTab, setWorkTab] = useState('score');
  // Saved rehearsal open in the editor: {} for a new one, null when closed.
  const [rehearsalEditing, setRehearsalEditing] = useState(null);
  // Rehearsal open in the director's review (from Ensayos or from the summary assistant).
  const [rehearsalReviewing, setRehearsalReviewing] = useState(null);
  // revision changes with every successful analysis so explorers restart from the top.
  const [analysis, setAnalysis] = useState(null);
  // The measures of the open work, with their movement when it has several (2026-12-29): before its views render.
  setMovements(analysis?.data?.movements);
  const [bandDraft, setBandDraft] = useState({});
  // Instruments confirmed by the user: part name → catalog identity (step 09).
  const [confirmations, setConfirmations] = useState({});
  const [minutes, setMinutes] = useState('60');
  const fullScore = useRef(null), passage = useRef(null);
  // A confirmation link opens /#verify=<token>: it confirms the email with or without a session (2026-10-30).
  const [verifyToken] = useState(() => verifyTokenFrom(window.location.hash));
  const [notice, setNotice] = useState('');
  useEffect(() => {
    if (!verifyToken) return;
    window.history.replaceState(null, '', window.location.pathname + window.location.search);
    verifyEmail(verifyToken)
      .then(() => { setNotice(t('Email confirmado.')); return currentUser(); })
      .then(found => { if (found) setUser(found); })
      .catch(failure => setNotice(failure.message));
  }, [verifyToken]);
  // A new language renders every view again in it.
  const [, setLanguage] = useState('');
  useEffect(() => onLanguageChange(setLanguage), []);
  // The English names of the catalog's instruments, which the analyses name in Spanish; the views render again with them.
  const [, setCatalogLoaded] = useState(false);
  useEffect(() => {
    if (!user) return;
    loadCatalog().then(instruments => { addTranslations(instruments); setCatalogLoaded(true); }).catch(() => {});
  }, [user?.email]);

  // Score file, notation and audio shared by the upload workflow and both viewers.
  const workspace = useMemo(() => ({
    getFile: session.getFile,
    setFile: session.setFile,
    loadSource: session.loadSource,
    async reset() { session.clear(); fullScore.current.clear(); passage.current.stop(); },
    async prepareAnalysis() { fullScore.current.clear(); passage.current.stop(); },
    showScore() { fullScore.current.load(); },
    openPassage(selection, measureRange, label) { fullScore.current.stop(); return passage.current.open(selection, measureRange, label); },
    passageLoading(label) { fullScore.current.stop(); passage.current.loading(label); },
  }), [session]);

  // Diagnostic handle used by the browser tests to load synthetic scores and passages.
  useEffect(() => {
    window.scoremasterWorkspace = {
      loadSource: workspace.loadSource,
      setFile: workspace.setFile,
      openPassage: workspace.openPassage,
      getPassage: () => passage.current.getPassage(),
      highlightPassageMeasure: measure => passage.current.highlight(measure),
      filterPassage: filterMusicXmlPassage,
      loadScore: () => fullScore.current.load(),
    };
    return () => { delete window.scoremasterWorkspace; };
  }, [workspace]);

  const navigate = useCallback(name => {
    setView(name);
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }, []);
  const upload = useScoreAnalysis(workspace, {
    minutes,
    getProfile: () => readBandProfile(analysis?.data.band_fit?.requirements, bandDraft),
    getConfirmations: () => confirmations,
    onReset: byUser => {
      setAnalysis(null); setBandDraft({}); setConfirmations({});
      if (byUser) { setRepertoireMode('add'); navigate('repertoire'); }
    },
    onAnalysis: (data, profile, shouldNavigate) => {
      setAnalysis(previous => ({ data, fileName: session.getFile()?.name || '', revision: (previous?.revision || 0) + 1 }));
      setBandDraft(initialBandDraft(data.band_fit?.requirements, profile));
      // An uploaded or reopened work opens on its score, in the repertoire.
      if (shouldNavigate) { setRepertoireMode('detail'); setWorkTab('score'); navigate('repertoire'); }
    },
  });
  const addWork = () => { setRepertoireMode('add'); navigate('repertoire'); };
  // A block of a rehearsal or a priority opens the score at its passage with its instruments (the whole
  // band when it names none), loading its work first if another one is open; without measures, its work.
  const openBlock = async ({ work_id: workId, parts, measures, label }) => {
    if (!workId) return;
    const range = passageRange(measures);
    if (!range) return upload.openWork(workId);
    const loaded = analysis?.data?.work_id === workId;
    if (!loaded) workspace.passageLoading(label);
    const data = loaded ? analysis.data : await upload.openWork(workId, { navigate: false });
    if (!data) return;
    await workspace.openPassage(parts?.length ? parts : data.parts, range, label);
  };
  // A passage of an evaluation campaign: the invited musician does not have the work in their own
  // repertoire, so it is fetched through the campaign (kept for the next passages of the same work).
  const evaluationFiles = useRef(new Map());
  const openEvaluationPassage = async (campaignId, item, wholePart = false) => {
    const key = campaignId + '/' + item.work_id;
    workspace.passageLoading(item.label);
    try {
      if (!evaluationFiles.current.has(key)) evaluationFiles.current.set(key, await evaluationWorkFile(campaignId, item.work_id));
      fullScore.current.stop();
      await passage.current.open(item.parts, item.measure_range, item.label, { file: evaluationFiles.current.get(key), wholePart });
    } catch (error) {
      evaluationFiles.current.delete(key);
      passage.current.failed(error.message);
    }
  };
  // A passage or the whole part of a musician of a band: the work is the director's, fetched through the concert.
  const musicianFiles = useRef(new Map());
  const openMusicianPassage = async (concertId, item, wholePart = false) => {
    const key = concertId + '/' + item.work_id;
    workspace.passageLoading(item.label);
    try {
      if (!musicianFiles.current.has(key)) musicianFiles.current.set(key, await musicianWorkFile(concertId, item.work_id));
      fullScore.current.stop();
      await passage.current.open(item.parts, item.measure_range, item.label, { file: musicianFiles.current.get(key), wholePart });
    } catch (error) {
      musicianFiles.current.delete(key);
      passage.current.failed(error.message);
    }
  };
  // An instrument of the difficulty tree opens its whole part on the score tab, to review and correct any measure.
  const reviewPart = name => { setWorkTab('score'); fullScore.current.showPart(name); };
  const recalculate = () => (session.getFile() ? upload.recalculate() : addWork());
  // The edited template is saved for the user's next works; this analysis already sends it.
  const updateBand = () => {
    saveBand(readBandProfile(analysis?.data.band_fit?.requirements, bandDraft)).catch(() => {});
    recalculate();
  };
  // Another band was activated: the open work is recalculated with its template.
  const bandActivated = band => {
    const requirements = analysis?.data.band_fit?.requirements;
    const draft = initialBandDraft(requirements, band.profile);
    setBandDraft(draft);
    if (session.getFile()) upload.recalculate(undefined, readBandProfile(requirements, draft));
  };
  const confirmInstruments = chosen => {
    const next = { ...confirmations, ...chosen };
    setConfirmations(next);
    return session.getFile() ? upload.recalculate(next) : addWork();
  };

  useEffect(() => {
    let current = true;
    currentUser().then(found => { if (current) setUser(found); }).catch(() => { if (current) setUser(null); });
    const stop = onUnauthorized(() => setUser(null));
    return () => { current = false; stop(); };
  }, []);
  const signedIn = Boolean(user);
  const enter = found => { setUser(found); setRepertoireMode('list'); setRehearsalEditing(null); setRehearsalReviewing(null); navigate('summary'); };
  const leave = async () => { await signOut().catch(() => {}); setUser(null); upload.reset(); };

  return <>
    <LoginScreen hidden={signedIn || user === undefined} onSignedIn={enter} notice={notice} />
    <AppShell hidden={!signedIn} user={user} notice={notice} view={view} onNavigate={navigate} onSignOut={leave}
      upload={upload} analysis={analysis} repertoireMode={repertoireMode} onRepertoireModeChange={setRepertoireMode}
      workTab={workTab} onWorkTabChange={setWorkTab} bandDraft={bandDraft}
      rehearsalEditing={rehearsalEditing} onEditRehearsal={rehearsal => { setRehearsalEditing(rehearsal); navigate('rehearsal'); }}
      onCloseRehearsal={() => setRehearsalEditing(null)}
      rehearsalReviewing={rehearsalReviewing} onReviewRehearsal={rehearsal => { setRehearsalEditing(null); setRehearsalReviewing(rehearsal); navigate('rehearsal'); }}
      onCloseReview={() => setRehearsalReviewing(null)} onUserChanged={setUser} onWorkRenamed={named => setAnalysis(previous => previous && { ...previous, data: { ...previous.data, ...named }, revision: previous.revision + 1 })} onAccountDeleted={() => { setUser(null); upload.reset(); setNotice(t('Tu cuenta y tus datos se han borrado.')); }} onBandDraftChange={setBandDraft}
      minutes={minutes} onMinutesChange={setMinutes} onRecalculate={recalculate} onUpdateBand={updateBand} onConfirmInstruments={confirmInstruments} onBandActivated={bandActivated} onOpenWork={upload.openWork} onOpenPassage={workspace.openPassage} onReviewPart={reviewPart} onOpenBlock={openBlock} onOpenEvaluationPassage={openEvaluationPassage} onOpenMusicianPassage={openMusicianPassage}
      scoreViewer={<FullScoreViewer ref={fullScore} session={session} workId={analysis?.data?.work_id} parts={analysis?.data?.parts}
        onSaved={() => analysis?.data?.work_id && upload.openWork(analysis.data.work_id, { navigate: false })} />} />
    <PassageDialog ref={passage} session={session} />
    <PrivacyPolicy />
    <CookieNotice />
  </>;
}
