import assert from 'node:assert/strict';
import test from 'node:test';
import { loadMyConcerts, musicianWorkFile, partItem, passageItem } from '../../../frontend/src/musician.js';

function fakeServer(routes) {
  globalThis.fetch = async (url, options = {}) => {
    const [status, body, headers] = routes[(options.method || 'GET') + ' ' + url] || [404, { detail: 'La obra no está en tus próximos conciertos.' }];
    return new Response(typeof body === 'string' ? body : JSON.stringify(body), { status, headers });
  };
}

const work = { work_id: 'w1', title: 'Marcha de la plaza', parts: ['Clarinet 1', 'Clarinets 1 2'],
  passages: [{ part: 'Clarinet 1', measure_range: '9-15', core_range: '10-12' }] };

test('the coming concerts of the musician are loaded', async () => {
  fakeServer({ 'GET /me/concerts': [200, { concerts: [{ concert_id: 'c1', works: [work] }] }] });
  assert.deepEqual((await loadMyConcerts())[0].works, [work]);
});

test('a work of a concert is opened by its file, through the concert', async () => {
  fakeServer({ 'GET /me/concerts/c1/works/w1/file': [200, '<score-partwise/>', { 'Content-Disposition': 'attachment; filename="marcha.musicxml"' }] });
  const file = await musicianWorkFile('c1', 'w1');
  assert.equal(file.name, 'marcha.musicxml');
  assert.equal(await file.text(), '<score-partwise/>');
  await assert.rejects(musicianWorkFile('c1', 'otra'), /No se pudo abrir la obra/);
});

test('a passage opens its part at its measures, and the whole part every part of the musician', () => {
  assert.deepEqual(passageItem(work, work.passages[0]),
    { work_id: 'w1', parts: ['Clarinet 1'], measure_range: '9-15', label: 'Marcha de la plaza · Clarinet 1' });
  assert.deepEqual(partItem(work), { work_id: 'w1', parts: ['Clarinet 1', 'Clarinets 1 2'], measure_range: '1', label: 'Marcha de la plaza' });
});
