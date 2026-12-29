import assert from 'node:assert/strict';
import test from 'node:test';
import { setLanguage, t } from '../../../frontend/src/i18n.js';
import { setMovements } from '../../../frontend/src/measureNumbers.js';

// «Three Movements for an Imaginary City» (2026-12-29): each movement numbers its measures from 1 again. ScoreMaster counts
// the work on (1 to 310) and shows the number printed with its movement.
const movements = [{ first: 1, label: 'I' }, { first: 138, label: 'II' }, { first: 190, label: 'III' }];

test('a measure of a work in movements is shown with its movement', () => {
  setLanguage('es');
  setMovements(movements);
  try {
    assert.equal(t('{kind} (c. {measure})', { kind: 'Cadencia', measure: 149 }), 'Cadencia (II, c. 12)');
    assert.equal(t('compases {range}', { range: '140-145' }), 'II, compases 3-8');
    assert.equal(t('cc. {first}–{last}', { first: 4, last: 8 }), 'I, cc. 4–8');
    assert.equal(t('cc. {first}–{last}', { first: 130, last: 140 }), 'cc. I, 130–II, 3', 'across two movements');
    assert.equal(t('hemiolia (cc. {measures})', { measures: '191, 195' }), 'hemiolia (III, cc. 2, 6)');
    assert.equal(t('La obra va del compás {first} al {last}.', { first: 1, last: 310 }), 'La obra va del compás I, 1 al III, 121.');
    setLanguage('en');
    assert.equal(t('{kind} (c. {measure})', { kind: 'Cadenza', measure: 149 }), 'Cadenza (II, m. 12)');
    assert.equal(t('Percusionistas {numbers}', { numbers: '1 y 2' }), 'Percussionists 1 y 2',
      'other numbers stay as they are');
  } finally {
    setLanguage('es');
    setMovements([]);
  }
  assert.equal(t('{kind} (c. {measure})', { kind: 'Cadencia', measure: 149 }), 'Cadencia (c. 149)', 'one movement: as before');
});

test('the score drawn numbers each movement from 1, as printed in the MusicXML', async () => {
  const { printMeasureNumbers } = await import('../../../frontend/src/measureNumbers.js');
  const measure = number => ({ MeasureNumberXML: number, getPrintedMeasureNumber() { return this.MeasureNumberXML; } });
  const display = { Sheet: { SourceMeasures: [measure(137), measure(138), measure(149)] } };
  const xml = '<part id="P1"><measure number="137" text="137"></measure><measure number="138" text="1"></measure>'
    + '<measure text="12" number="149"></measure></part><part id="P2"><measure number="137" text="99"></measure></part>';
  printMeasureNumbers(display, xml);
  assert.deepEqual(display.Sheet.SourceMeasures.map(found => found.getPrintedMeasureNumber()), [137, 1, 12]);
  assert.deepEqual(display.Sheet.SourceMeasures.map(found => found.MeasureNumberXML), [137, 138, 149],
    'the count of the work stays: the viewer finds its measures by it');
  const plain = { Sheet: { SourceMeasures: [measure(149)] } };
  printMeasureNumbers(plain, '<part id="P1"><measure number="149"></measure></part>');
  assert.equal(plain.Sheet.SourceMeasures[0].getPrintedMeasureNumber(), 149, 'one movement: as before');
});

test('each work of a musician shows its measures with its own movements', async () => {
  const { withMovementsOf } = await import('../../../frontend/src/measureNumbers.js');
  setLanguage('es');
  assert.equal(withMovementsOf(movements, () => t('compases {range}', { range: '149-150' })), 'II, compases 12-13');
  assert.equal(t('compases {range}', { range: '149-150' }), 'compases 149-150', 'the next work, without movements');
});
