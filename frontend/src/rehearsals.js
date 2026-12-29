// Saved rehearsals of the signed-in user: several works per rehearsal and an agenda of blocks,
// each naming the work rehearsed in it (decided 2026-10-05).
import { familyOfSection } from './dashboard.js';
import { apiJson } from './api.js';
import { blockScoreLabel, calendarLabel, displayInstrumentName, findingLabel, rehearsalBlockDetail, rehearsalGroupName } from './labels.js';
import { rehearsalSchedule } from './schedule.js';
import { dateLocale, t } from './i18n.js';

const send = (method, body) => ({ method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
const path = id => '/rehearsals/' + encodeURIComponent(id);

export const listRehearsals = async () => (await apiJson('/rehearsals', {}, t('No se pudieron cargar los ensayos.'))).rehearsals;
export const createRehearsal = rehearsal => apiJson('/rehearsals', send('POST', rehearsal), t('No se pudo guardar el ensayo.'));
export const updateRehearsal = (id, rehearsal) => apiJson(path(id), send('PUT', rehearsal), t('No se pudo guardar el ensayo.'));
export const deleteRehearsal = id => apiJson(path(id), { method: 'DELETE' }, t('No se pudo eliminar el ensayo.'));

// Local date as YYYY-MM-DD: "today" is the director's day, not the server's.
export function todayIso(now = new Date()) {
  return [now.getFullYear(), String(now.getMonth() + 1).padStart(2, '0'), String(now.getDate()).padStart(2, '0')].join('-');
}

const order = item => item.date + ' ' + (item.time || '');

// From today on a rehearsal is upcoming (soonest first); before today it was held (latest first).
export function splitRehearsals(rehearsals, today = todayIso()) {
  const sorted = rehearsals.slice().sort((left, right) => order(left).localeCompare(order(right)));
  return { upcoming: sorted.filter(item => item.date >= today), past: sorted.filter(item => item.date < today).reverse() };
}

export const nextRehearsal = (rehearsals, today = todayIso()) => splitRehearsals(rehearsals, today).upcoming[0] || null;

export function rehearsalDateText(rehearsal, today = todayIso()) {
  const time = rehearsal.time ? ' · ' + rehearsal.time : '';
  if (rehearsal.date === today) return t('Hoy') + time;
  const [year, month, day] = rehearsal.date.split('-').map(Number);
  return new Date(year, month - 1, day).toLocaleDateString(dateLocale(), { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' }) + time;
}

export function agendaTime(blocks, duration) {
  const assigned = blocks.reduce((total, block) => total + (Number(block.minutes) || 0), 0);
  return { assigned, remaining: Math.max(0, duration - assigned), exceeded: Math.max(0, assigned - duration) };
}

export function moveBlock(blocks, index, step) {
  const target = index + step;
  if (target < 0 || target >= blocks.length) return blocks;
  const moved = blocks.slice();
  [moved[index], moved[target]] = [moved[target], moved[index]];
  return moved;
}

export const duplicateBlock = (blocks, index) => [...blocks.slice(0, index + 1), { ...blocks[index] }, ...blocks.slice(index + 1)];

export function blockWorkText(block) {
  if (!block.work_title) return t('Toda la banda · sin obra concreta');
  const measures = block.measures ? measuresOf(block.measures) : '';
  return [block.work_title, measures].filter(Boolean).join(' · ');
}

// The app proposes the agenda of the chosen works (warm-up, then the ensemble plan of each work);
// nothing is saved until the director reviews it.
export const proposeRehearsal = (workIds, minutes) => apiJson('/rehearsals/proposal',
  send('POST', { work_ids: workIds, duration_minutes: minutes }), t('No se pudo proponer la agenda.'));

const warmupObjective = () => t('Afinación, sonido y articulación de toda la banda.');

function proposalTitle(segment) {
  if (segment.type === 'warmup') return t('Calentamiento');
  if (segment.type === 'runthrough') return t('Pasada completa');
  if (segment.type === 'tutti') return t('Tutti para juntar');
  if (segment.type === 'common') return blockScoreLabel(segment);
  return t('Seccional · {section}', { section: blockScoreLabel(segment) });
}

function proposalSections(segment) {
  if (['warmup', 'tutti', 'runthrough'].includes(segment.type)) return [t('Toda la banda')];
  if (segment.type === 'common') return (segment.groups || []).map(rehearsalGroupName);
  return [rehearsalGroupName(segment.group)];
}

// A run-through of the general rehearsal has the colour of the tutti.
const proposalGroup = segment => (segment.type === 'sectional' ? segment.group || 'other'
  : segment.type === 'runthrough' ? 'tutti' : segment.type);
const runthroughObjective = () => t('Obra completa en orden de concierto.');

// Blocks of the editor, each with its work and measures, within the API's limits.
export function proposalBlocks(proposal) {
  return proposal.blocks.map(segment => ({
    title: proposalTitle(segment), minutes: segment.minutes, group: proposalGroup(segment), parts: segment.parts || [], work_id: segment.work_id || null, work_title: segment.work_title || null,
    measures: (segment.type === 'tutti' ? (segment.measure_ranges || []).join(', ') : segment.measure_range || '').slice(0, 40),
    sections: [...new Set(proposalSections(segment))].slice(0, 20),
    objective: (segment.type === 'warmup' ? warmupObjective() : segment.type === 'runthrough' ? runthroughObjective()
      : rehearsalBlockDetail(segment)).slice(0, 500),
  }));
}

// Type of a block: it colours the agenda calendar with the colours of the rehearsal plan.
const SECTIONS = ['flutes', 'double_reeds', 'clarinets', 'saxophones', 'high_brass', 'low_voices', 'percussion', 'strings_rhythm'];

export const blockTypeOptions = () => [['warmup', t('Calentamiento · banda completa')], ['common', t('Línea o ritmo común')],
  ...SECTIONS.map(group => [group, t('Seccional · {section}', { section: rehearsalGroupName(group) })]), ['tutti', t('Tutti')], ['other', t('Otro')]];

// Words that reveal the type of a block written by hand (accents and case ignored), in Spanish or English. The
// warm-up is a whole-band category of its own (decided 2026-10-05).
const GROUP_WORDS = [
  ['warmup', ['calentamiento', 'banda completa', 'warm-up', 'warm up', 'full band']], ['tutti', ['tutti']], ['common', ['comun', 'common']],
  ['flutes', ['flauta', 'flautin', 'flute', 'piccolo']], ['double_reeds', ['doble', 'oboe', 'fagot', 'bassoon']],
  ['clarinets', ['clarinete', 'clarinet']], ['saxophones', ['saxo']],
  ['high_brass', ['metales agudos', 'trompeta', 'trompa', 'fliscorno', 'corneta', 'high brass', 'trumpet', 'horn', 'flugelhorn', 'cornet']],
  ['low_voices', ['grave', 'trombon', 'bombardino', 'tuba', 'low voices', 'euphonium']], ['percussion', ['percusion', 'percussion']],
  ['strings_rhythm', ['cuerda', 'ritmica', 'contrabajo', 'string', 'rhythm', 'double bass']],
];
const plain = text => String(text || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();

// The chosen type, or the one the title and sections reveal, so the calendar is always coloured.
export function blockGroup(block) {
  if (block.group && block.group !== 'other') return block.group;
  const sections = Array.isArray(block.sections) ? block.sections.join(' ') : block.sections;
  const text = plain(block.title + ' ' + (sections || ''));
  return (GROUP_WORDS.find(([, words]) => words.some(word => text.includes(word))) || ['other'])[0];
}

export function agendaCalendarLabel(block) {
  const group = blockGroup(block);
  if (group === 'warmup') return t('Calentam.');
  if (group === 'common') return t('Común');
  if (group === 'tutti') return /^(pasada|run-through)/.test(plain(block.title)) ? t('Pasada') : t('Tutti');
  return calendarLabel({ type: 'sectional', group: SECTIONS.includes(group) ? group : 'other' });
}

// Clock times of the agenda from the rehearsal's start; minutes typed in the editor are text.
export const agendaSchedule = (blocks, start) => rehearsalSchedule(
  blocks.map(block => ({ ...block, minutes: Number(block.minutes) || 0 })), start || undefined);

// Escenario (2026-12-29): the agenda as a timeline with one lane per family, the whole band on top. Each block keeps its
// place in time (column and span in minutes on a shared axis) and its order, so a screen reader still hears it in sequence.
const LANE_OF = { flutes: 'woodwinds', double_reeds: 'woodwinds', clarinets: 'woodwinds', saxophones: 'woodwinds',
  high_brass: 'brass', low_voices: 'brass', percussion: 'percussion', strings_rhythm: 'strings' };
const LANES = [['band', 'Toda la banda'], ['woodwinds', 'Viento madera'], ['brass', 'Viento metal'], ['percussion', 'Percusión'], ['strings', 'Cuerda']];
export function agendaLanes(blocks, start) {
  const schedule = agendaSchedule(blocks, start);
  const familyOf = block => LANE_OF[blockGroup(block)] || 'band';
  const used = new Set(schedule.map(familyOf));
  const lanes = LANES.filter(([family]) => used.has(family)).map(([family, label]) => ({ family, label: t(label) }));
  let elapsed = 0;
  const slots = schedule.map(block => {
    const slot = { ...block, lane: lanes.findIndex(lane => lane.family === familyOf(block)) + 1, column: elapsed + 1, span: Math.max(block.minutes, 1) };
    elapsed += slot.span;
    return slot;
  });
  return { lanes, slots, total: elapsed };
}

// The director's review after a rehearsal (decided 2026-10-06): one status and note per block.
export const reviewStatusOptions = [['resolved', 'Resuelto'], ['improve', 'Mejorable'], ['pending', 'Pendiente'], ['not_done', 'No se hizo']];
const statusLabel = status => t((reviewStatusOptions.find(([value]) => value === status) || [, status])[1]);

// Only a rehearsal held today or before can be reviewed.
export const canReview = (rehearsal, today = todayIso()) => rehearsal.date <= today;

export const reviewRehearsal = (id, notes, blocks) => apiJson(path(id) + '/review', send('PUT', { notes, blocks }),
  t('No se pudo guardar la revisión.'));
// today: the director's day; what was left pending for a concert already held is no longer a priority (2026-11-22).
export const listReviewPriorities = async today => (await apiJson('/rehearsals/priorities?today=' + encodeURIComponent(today), {},
  t('No se pudieron cargar las prioridades.'))).priorities;

const measuresOf = range => (!range ? '—' : t(/[-,]/.test(range) ? 'cc. {range}' : 'c. {range}', { range: range.replace(/-/g, '–') }));

// Rows of «Prioridades por sección»: what the director left pending first, then the analysis.
export function summaryPriorityRows(reviewItems, analysisItems) {
  return [
    ...reviewItems.map(item => ({ work_id: item.work_id, title: item.title, section: item.sections.map(name => t(name)).join(', ') || t('Toda la banda'),
      family: familyOfSection(item.sections[0]),
      parts: item.parts || [], range: item.measure_range || '',
      detail: item.block, measures: measuresOf(item.measure_range),
      reason: [statusLabel(item.status), item.note].filter(Boolean).join(' · '), origin: t('Revisión'), originTitle: t('Revisión del director') })),
    ...analysisItems.map(item => ({ work_id: item.work_id, title: item.title, section: t(item.family_label_es || item.family || 'Otras'),
      family: item.family || familyOfSection(item.family_label_es),
      parts: item.instrument ? [item.instrument] : [], range: item.measure_range || '',
      detail: item.instrument ? displayInstrumentName(item.instrument, item) : item.instrument_label_es, measures: measuresOf(item.measure_range),
      reason: (item.findings || []).map(findingLabel).join(' · '), origin: t('Análisis'), originTitle: t('Análisis de ScoreLint') })),
  ];
}

// The passage a block opens in the score viewer: from its first to its last measure; null opens the work.
export function passageRange(measures) {
  const bounds = String(measures || '').split(/[,\-–]/).map(value => Number(value.trim())).filter(Number.isFinite).filter(Boolean);
  if (!bounds.length) return null;
  const first = Math.min(...bounds), last = Math.max(...bounds);
  return first === last ? String(first) : first + '-' + last;
}

// The printable sheet of a rehearsal (requested 2026-10-30): saved as PDF from the browser's print dialog.
// Without a start time the blocks get no clock time rather than an invented one.
export function rehearsalSheet(rehearsal, today = todayIso()) {
  const blocks = rehearsal.blocks || [];
  const session = rehearsal.time ? rehearsalSchedule([{ minutes: rehearsal.duration_minutes }], rehearsal.time)[0] : null;
  const times = agendaSchedule(blocks, rehearsal.time);
  const works = (rehearsal.works || []).map(work => work.title).join(', ') || t('Sin obras');
  return {
    title: t('Ensayo') + ' · ' + rehearsalDateText(rehearsal, today),
    fileName: t('Ensayo') + ' ' + rehearsal.date,
    facts: [[session && session.start + '–' + session.end, t('{minutes} minutos', { minutes: rehearsal.duration_minutes })].filter(Boolean).join(' · '),
      rehearsal.place, t('Obras: {works}', { works })].filter(Boolean),
    objectives: rehearsal.objectives || '',
    rows: blocks.map((block, index) => ({
      time: rehearsal.time ? times[index].start + '–' + times[index].end : '', title: block.title, minutes: Number(block.minutes) || 0,
      work: blockWorkText(block), sections: (block.sections || []).map(name => t(name)).join(', ') || t('Toda la banda'),
      objective: block.objective || '',
      review: block.review ? [statusLabel(block.review.status), block.review.note].filter(Boolean).join(' · ') : '',
    })),
    unassigned: agendaTime(blocks, rehearsal.duration_minutes).remaining,
    notes: rehearsal.review_notes || '',
  };
}
