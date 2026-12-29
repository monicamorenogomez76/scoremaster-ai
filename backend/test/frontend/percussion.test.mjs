import assert from 'node:assert/strict';
import test from 'node:test';
import { setLanguage } from '../../../frontend/src/i18n.js';
import { musicianPercussionNotes, percussionDistribution } from '../../../frontend/src/percussion.js';

const distribution = {
  percussionists: 4, required: 5, missing: 1, free: [],
  papers: [{ part: 'Timpani', players: 1, sure: true, together: [] },
    { part: 'Percusión 1 (Caja y Plato suspendido)', players: 2, sure: false, together: [3, 5] },
    { part: 'Percussion 3', players: 1, sure: true, together: [] }],
  groups: [{ players: [1], parts: ['Timpani', 'Percussion 3'], shared: false,
    changes: [{ from_part: 'Timpani', to_part: 'Percussion 3', measure: 9, seconds: 1.5 }] },
  { players: [2, 3], parts: ['Percusión 1 (Caja y Plato suspendido)'], shared: true, changes: [] }],
};

test('the director sees who plays each percussion paper', () => {
  setLanguage('es');
  const found = percussionDistribution(distribution);
  assert.deepEqual(found.rows, [
    { who: 'Percusionista 1', parts: 'Timpani y Percussion 3', note: '' },
    { who: 'Percusionistas 2 y 3', parts: 'Percusión 1 (Caja y Plato suspendido)', note: 'Se reparten los instrumentos entre los dos.' }]);
  assert.deepEqual(found.doubts, [
    'Percusión 1 (Caja y Plato suspendido): coinciden dos instrumentos en los compases 3, 5. Si cada uno se toca con una mano, puede tocarlo un solo percusionista.',
    'Percusionista 1: pasa de Timpani a Percussion 3 en el compás 9 con 1.5 s de silencio. Comprueba si le da tiempo a cambiar.']);
  assert.equal(found.missing, 'Falta 1 percusionista para tocar todos los papeles.');
});

test('spare percussionists and a work without percussion', () => {
  setLanguage('es');
  assert.equal(percussionDistribution({ ...distribution, missing: 0, free: [5, 6] }).free, 'Sin papel en esta obra: percusionistas 5 y 6.');
  assert.equal(percussionDistribution({ groups: [], papers: [] }), null);
  assert.equal(percussionDistribution(undefined), null);
});

test('one percussionist for a paper that may need two, when the band is short', () => {
  setLanguage('es');
  const short = { ...distribution, groups: [{ players: [2], parts: ['Percussion 2'], shared: false, changes: [], one_for_two: true }] };
  assert.equal(percussionDistribution(short).rows[0].note, 'Faltan percusionistas: lo toca uno solo si cada instrumento va con una mano.');
});

test('in English too', () => {
  setLanguage('en');
  assert.equal(percussionDistribution(distribution).rows[1].who, 'Percussionists 2 and 3');
  setLanguage('es');
});

test('the percussionist knows who they share their paper with and when to change', () => {
  setLanguage('es');
  assert.deepEqual(musicianPercussionNotes({ shares_with: [3], changes: [], free: false }),
    ['Compartes este papel con el percusionista 3: repartid los instrumentos entre vosotros.']);
  assert.deepEqual(musicianPercussionNotes({ shares_with: [], changes: [{ from_part: 'Timpani', to_part: 'Percussion 3', measure: 9, seconds: 0 }], free: false }),
    ['Pasas de Timpani a Percussion 3 en el compás 9 casi sin silencio: habla con el director si no te da tiempo a cambiar.']);
  assert.deepEqual(musicianPercussionNotes({ shares_with: [], changes: [], free: true }), ['No tienes papel de percusión en esta obra.']);
  assert.deepEqual(musicianPercussionNotes(undefined), []);
});
