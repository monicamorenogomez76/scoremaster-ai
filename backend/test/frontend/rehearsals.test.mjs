import assert from 'node:assert/strict';
import test from 'node:test';
import {
  agendaCalendarLabel, agendaLanes, agendaSchedule, blockGroup, canReview, listReviewPriorities, reviewRehearsal, reviewStatusOptions,
  passageRange, summaryPriorityRows, agendaTime, blockTypeOptions, blockWorkText, createRehearsal, deleteRehearsal, duplicateBlock, listRehearsals, moveBlock,
  nextRehearsal, proposalBlocks, proposeRehearsal, rehearsalDateText, rehearsalSheet, splitRehearsals, updateRehearsal,
} from '../../../frontend/src/rehearsals.js';

function fakeServer(routes) {
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, method: options.method || 'GET', body: options.body });
    const [status, body] = routes[(options.method || 'GET') + ' ' + url] || [404, { detail: 'El ensayo no existe.' }];
    return new Response(status === 204 ? null : JSON.stringify(body), { status });
  };
  return calls;
}

const rehearsals = [
  { id: 'a', date: '2026-10-01', time: '19:00' },
  { id: 'b', date: '2026-10-05', time: '20:00' },
  { id: 'c', date: '2026-10-12', time: '19:00' },
];

test('rehearsals from today on are upcoming; earlier ones were held, latest first', () => {
  const { upcoming, past } = splitRehearsals(rehearsals, '2026-10-05');
  assert.deepEqual(upcoming.map(item => item.id), ['b', 'c']);
  assert.deepEqual(past.map(item => item.id), ['a']);
  assert.equal(nextRehearsal(rehearsals, '2026-10-05').id, 'b');
  assert.equal(nextRehearsal(rehearsals, '2026-10-13'), null);
});

test('a rehearsal date reads as today or as a full date', () => {
  assert.equal(rehearsalDateText({ date: '2026-10-05', time: '19:00' }, '2026-10-05'), 'Hoy · 19:00');
  assert.match(rehearsalDateText({ date: '2026-10-12', time: null }, '2026-10-05'), /^lunes, 12 de octubre de 2026$/);
});

test('the agenda shows the time assigned and what is left or exceeded', () => {
  assert.deepEqual(agendaTime([{ minutes: 15 }, { minutes: 25 }], 60), { assigned: 40, remaining: 20, exceeded: 0 });
  assert.deepEqual(agendaTime([{ minutes: 45 }, { minutes: 25 }], 60), { assigned: 70, remaining: 0, exceeded: 10 });
  assert.deepEqual(agendaTime([{ minutes: '' }], 60), { assigned: 0, remaining: 60, exceeded: 0 });
});

test('blocks move up and down and can be duplicated', () => {
  const blocks = [{ title: 'A' }, { title: 'B' }, { title: 'C' }];
  assert.deepEqual(moveBlock(blocks, 2, -1).map(block => block.title), ['A', 'C', 'B']);
  assert.deepEqual(moveBlock(blocks, 0, -1).map(block => block.title), ['A', 'B', 'C']);
  assert.deepEqual(duplicateBlock(blocks, 1).map(block => block.title), ['A', 'B', 'B', 'C']);
  assert.notEqual(duplicateBlock(blocks, 1)[2], blocks[1]);
});

test('each block says which work is rehearsed in it', () => {
  assert.equal(blockWorkText({ work_title: 'Persis', measures: '35-48' }), 'Persis · cc. 35–48');
  assert.equal(blockWorkText({ work_title: 'Persis', measures: '' }), 'Persis');
  assert.equal(blockWorkText({ work_title: 'Persis', measures: '1-4, 9-16' }), 'Persis · cc. 1–4, 9–16');
  assert.equal(blockWorkText({ work_title: null }), 'Toda la banda · sin obra concreta');
});

test('rehearsals are listed, created, replaced and deleted', async () => {
  const saved = { id: 'r1', date: '2026-10-20', blocks: [] };
  const calls = fakeServer({
    'GET /rehearsals': [200, { rehearsals: [saved] }],
    'POST /rehearsals': [201, saved],
    'PUT /rehearsals/r1': [200, saved],
    'DELETE /rehearsals/r1': [204, null],
  });
  assert.deepEqual(await listRehearsals(), [saved]);
  assert.equal((await createRehearsal({ date: '2026-10-20' })).id, 'r1');
  assert.deepEqual(JSON.parse(calls[1].body), { date: '2026-10-20' });
  assert.equal((await updateRehearsal('r1', { date: '2026-10-20' })).id, 'r1');
  assert.equal(calls[2].method, 'PUT');
  await deleteRehearsal('r1');
  assert.equal(calls[3].method, 'DELETE');
  await assert.rejects(updateRehearsal('ajeno', {}), { message: 'El ensayo no existe.' });
});

test('the proposed agenda becomes editable blocks, each with its work', async () => {
  const proposal = { blocks: [
    { type: 'warmup', minutes: 9, parts: [], findings: [], work_id: null, work_title: null },
    { type: 'sectional', group: 'clarinets', parts: ['Clarinet'], measure_range: '1-4', minutes: 20, findings: ['SL002'], work_id: 'w1', work_title: 'Persis' },
    { type: 'common', kind: 'line', parts: ['Trombone', 'Euphonium'], groups: ['low'], measure_range: '9', minutes: 15, findings: [], work_id: 'w1', work_title: 'Persis' },
    { type: 'tutti', parts: ['Clarinet', 'Trombone'], measure_ranges: ['1-4', '9-16'], minutes: 16, findings: [], work_id: 'w1', work_title: 'Persis' },
  ] };
  const blocks = proposalBlocks(proposal);
  assert.deepEqual(blocks.map(block => [block.title, block.minutes, block.work_id, block.measures]), [
    ['Calentamiento', 9, null, ''],
    ['Seccional · Clarinetes', 20, 'w1', '1-4'],
    ['Línea común', 15, 'w1', '9'],
    ['Tutti para juntar', 16, 'w1', '1-4, 9-16'],
  ]);
  assert.deepEqual(blocks[1].sections, ['Clarinetes']);
  assert.deepEqual(blocks.map(block => block.parts), [[], ['Clarinet'], ['Trombone', 'Euphonium'], ['Clarinet', 'Trombone']]);
  assert.deepEqual(blocks.map(block => block.group), ['warmup', 'clarinets', 'common', 'tutti']);
  assert.deepEqual(blocks[3].sections, ['Toda la banda']);
  assert.match(blocks[1].objective, /Registro agudo/);
  assert.ok(blocks.every(block => block.objective.length <= 500 && block.measures.length <= 40));

  const calls = fakeServer({ 'POST /rehearsals/proposal': [200, proposal] });
  assert.equal((await proposeRehearsal(['w1'], 60)).blocks.length, 4);
  assert.deepEqual(JSON.parse(calls[0].body), { work_ids: ['w1'], duration_minutes: 60 });
});

test('the type of a block colours the calendar like the rehearsal plan', () => {
  const options = blockTypeOptions();
  assert.deepEqual(options.slice(0, 3), [['warmup', 'Calentamiento · banda completa'], ['common', 'Línea o ritmo común'], ['flutes', 'Seccional · Flautas']]);
  assert.deepEqual(options.slice(-2), [['tutti', 'Tutti'], ['other', 'Otro']]);
  assert.deepEqual(['warmup', 'common', 'clarinets', 'tutti', 'other'].map(group => agendaCalendarLabel({ group })),
    ['Calentam.', 'Común', 'Clarinetes', 'Tutti', 'Otros']);
  assert.equal(agendaCalendarLabel({ group: 'tutti', title: 'Pasada completa' }), 'Pasada', 'a run-through says so');
});

test('the agenda calendar starts at the rehearsal time and counts typed minutes as numbers', () => {
  const schedule = agendaSchedule([{ minutes: '15', group: 'warmup' }, { minutes: '45', group: 'tutti' }], '19:30');
  assert.deepEqual(schedule.map(block => [block.start, block.end, block.share]), [['19:30', '19:45', 0.25], ['19:45', '20:30', 0.75]]);
  assert.equal(agendaSchedule([{ minutes: 10 }], null)[0].start, '19:00');
});

// Escenario (2026-12-29): the next rehearsal as a timeline with one lane per family, the whole band on top; each
// block keeps its minutes on a shared time axis, and the blocks keep their order for the screen reader.
test('the agenda lanes put each block in the lane of its family, on one time axis', () => {
  const { lanes, slots, total } = agendaLanes([
    { minutes: 15, group: 'warmup' }, { minutes: 20, group: 'clarinets' }, { minutes: 20, group: 'high_brass' },
    { minutes: '10', group: 'flutes' }, { minutes: 25, group: 'tutti' },
  ], '19:30');
  assert.equal(total, 90);
  assert.deepEqual(lanes.map(lane => [lane.family, lane.label]), [['band', 'Toda la banda'], ['woodwinds', 'Viento madera'], ['brass', 'Viento metal']]);
  assert.deepEqual(slots.map(slot => [slot.lane, slot.column, slot.span, slot.start]),
    [[1, 1, 15, '19:30'], [2, 16, 20, '19:45'], [3, 36, 20, '20:05'], [2, 56, 10, '20:25'], [1, 66, 25, '20:35']]);
  assert.deepEqual(agendaLanes([{ minutes: 0, group: 'percussion' }], '19:00').slots[0].span, 1, 'a block without minutes still shows');
  assert.deepEqual(agendaLanes([{ minutes: 5, group: 'strings_rhythm' }], null).lanes.map(lane => lane.family), ['strings']);
});

test('a block without a type takes it from what the director wrote, so the calendar is always coloured', () => {
  assert.equal(blockGroup({ group: 'clarinets', title: 'Tutti' }), 'clarinets', 'a chosen type wins');
  assert.equal(blockGroup({ group: 'other', title: 'Calentamiento' }), 'warmup');
  assert.equal(blockGroup({ title: 'Tutti final' }), 'tutti');
  assert.equal(blockGroup({ title: 'Pasajes', sections: ['Clarinetes'] }), 'clarinets');
  assert.equal(blockGroup({ title: 'Pasajes', sections: 'Metales agudos' }), 'high_brass');
  assert.equal(blockGroup({ title: 'Seccional de saxos' }), 'saxophones');
  assert.equal(blockGroup({ title: 'Línea común de graves' }), 'common');
  assert.equal(blockGroup({ title: 'Afinación', sections: ['Banda completa'] }), 'warmup');
  assert.equal(blockGroup({ title: 'Lectura' }), 'other');
});

test('the director reviews a rehearsal already held, block by block', async () => {
  assert.deepEqual(reviewStatusOptions, [['resolved', 'Resuelto'], ['improve', 'Mejorable'], ['pending', 'Pendiente'], ['not_done', 'No se hizo']]);
  assert.equal(canReview({ date: '2026-10-13' }, '2026-10-13'), true);
  assert.equal(canReview({ date: '2026-10-14' }, '2026-10-13'), false, 'a rehearsal to come is not reviewed yet');
  const calls = fakeServer({ 'PUT /rehearsals/r1/review': [200, { id: 'r1' }], 'GET /rehearsals/priorities?today=2026-10-21': [200, { priorities: [] }] });
  await reviewRehearsal('r1', 'Bien', [{ status: 'pending', note: 'c. 3' }]);
  assert.deepEqual(JSON.parse(calls[0].body), { notes: 'Bien', blocks: [{ status: 'pending', note: 'c. 3' }] });
  // The director's day: what was left pending for a concert already held is no priority (2026-11-22).
  assert.deepEqual(await listReviewPriorities('2026-10-21'), []);
});

test('the summary puts the director\'s review first, then the passages of the analysis', () => {
  const rows = summaryPriorityRows(
    [{ work_id: 'w1', title: 'Persis', sections: ['Clarinetes'], parts: ['Clarinet'], measure_range: '35-48', status: 'pending', note: 'Entradas', origin: 'review' },
     { work_id: 'w1', title: 'Persis', sections: [], parts: [], measure_range: '', status: 'improve', note: '', origin: 'review' }],
    [{ work_id: 'w2', title: 'Spania', family_label_es: 'Viento metal', instrument: 'Trumpet', instrument_label_es: 'Trompeta', measure_range: '9',
       findings: ['SL002'], origin: 'analysis' }]);
  assert.deepEqual(rows.map(row => [row.section, row.title, row.measures, row.reason, row.origin]), [
    ['Clarinetes', 'Persis', 'cc. 35–48', 'Pendiente · Entradas', 'Revisión'],
    ['Toda la banda', 'Persis', '—', 'Mejorable', 'Revisión'],
    ['Viento metal', 'Spania', 'c. 9', 'Registro agudo', 'Análisis'],
  ]);
  assert.deepEqual(rows.map(row => [row.parts, row.range]), [[['Clarinet'], '35-48'], [[], ''], [['Trumpet'], '9']],
    'each priority opens its passage with its instruments');
  assert.deepEqual(rows.map(row => row.originTitle), ['Revisión del director', 'Revisión del director', 'Análisis de ScoreLint']);
});

test('the measures of a block become the passage the score viewer opens', () => {
  assert.equal(passageRange('35-48'), '35-48');
  assert.equal(passageRange('9'), '9');
  assert.equal(passageRange('1-4, 9-16'), '1-16', 'a tutti over several passages opens from the first to the last');
  assert.equal(passageRange(''), null, 'without measures the work itself is opened');
});

test('the printable sheet of a rehearsal: its facts, every block with its clock time and the review', () => {
  const rehearsal = {
    id: 'r1', date: '2026-11-03', time: '19:30', duration_minutes: 90, place: 'Casa de la Música', objectives: 'Preparar el concierto',
    works: [{ id: 'w1', title: 'Persis' }, { id: 'w2', title: 'Coral' }],
    blocks: [
      { title: 'Calentamiento', minutes: 15, objective: 'Afinación', work_id: null, work_title: null, measures: '', sections: ['Toda la banda'], group: 'warmup' },
      { title: 'Seccional · Clarinetes', minutes: 30, objective: 'Entradas', work_id: 'w1', work_title: 'Persis', measures: '12-28', sections: ['Clarinetes'],
        group: 'clarinets', review: { status: 'pending', note: 'Siguen justas' } },
      { title: 'Tutti', minutes: 30, objective: '', work_id: 'w2', work_title: 'Coral', measures: '1-40', sections: [], group: 'tutti', review: { status: 'resolved', note: '' } },
    ],
    review_notes: 'Buen ensayo.', reviewed_at: '2026-11-03T22:00:00+00:00',
  };
  const sheet = rehearsalSheet(rehearsal, '2026-10-31');
  assert.equal(sheet.title, 'Ensayo · ' + rehearsalDateText(rehearsal, '2026-10-31'));
  assert.equal(sheet.fileName, 'Ensayo 2026-11-03', 'the name the browser offers for the PDF');
  assert.deepEqual(sheet.facts, ['19:30–21:00 · 90 minutos', 'Casa de la Música', 'Obras: Persis, Coral']);
  assert.equal(sheet.objectives, 'Preparar el concierto');
  assert.deepEqual(sheet.rows.map(row => [row.time, row.title, row.minutes, row.work, row.sections, row.objective, row.review]), [
    ['19:30–19:45', 'Calentamiento', 15, 'Toda la banda · sin obra concreta', 'Toda la banda', 'Afinación', ''],
    ['19:45–20:15', 'Seccional · Clarinetes', 30, 'Persis · cc. 12–28', 'Clarinetes', 'Entradas', 'Pendiente · Siguen justas'],
    ['20:15–20:45', 'Tutti', 30, 'Coral · cc. 1–40', 'Toda la banda', '', 'Resuelto'],
  ]);
  assert.equal(sheet.unassigned, 15, 'minutes of the session without a block');
  assert.equal(sheet.notes, 'Buen ensayo.');
  const bare = rehearsalSheet({ id: 'r2', date: '2026-11-05', time: '', duration_minutes: 60, place: '', works: [], blocks: [] }, '2026-10-31');
  assert.deepEqual(bare.facts, ['60 minutos', 'Obras: Sin obras']);
  assert.deepEqual([bare.rows, bare.unassigned, bare.notes, bare.objectives], [[], 60, '', '']);
});
