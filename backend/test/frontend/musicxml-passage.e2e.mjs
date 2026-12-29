// MusicXML passage filter in a real browser (it needs DOMParser): no server involved.
// 2026-10-14: in Persis the three trumpets are one MusicXML part with three staves. A campaign passage
// of «B♭ Trumpet 1» showed the three staves while the audio played only the first, so the third
// trumpet was seen but not heard when it played alone.
import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';
import assert from 'node:assert/strict';
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');

// Loaded as a plain script: its imports go, and its messages stay in Spanish.
const source = 'const t = text => text;\n' + readFileSync(new URL('../../../frontend/src/score/musicxml-passage.js', import.meta.url), 'utf8')
  .replace(/^import .*$/gm, '').replace(/^export /gm, '');
const note = (staff, step) => `<note><pitch><step>${step}</step><octave>5</octave></pitch><duration>4</duration><voice>${staff}</voice><type>whole</type><staff>${staff}</staff></note>`;
const backup = '<backup><duration>4</duration></backup>';
const score = `<?xml version="1.0"?><score-partwise version="4.0"><part-list>
  <score-part id="P1"><part-name>B♭ Trumpet</part-name></score-part>
  <score-part id="P2"><part-name>Voice</part-name></score-part>
  <score-part id="P3"><part-name>Voice</part-name></score-part>
</part-list>
<part id="P1">
  <measure number="1"><attributes><divisions>1</divisions><key number="1"><fifths>0</fifths></key><key number="2"><fifths>0</fifths></key><key number="3"><fifths>0</fifths></key>
    <time><beats>4</beats><beat-type>4</beat-type></time><staves>3</staves>
    <clef number="1"><sign>G</sign><line>2</line></clef><clef number="2"><sign>G</sign><line>2</line></clef><clef number="3"><sign>G</sign><line>2</line></clef></attributes>
    ${note(1, 'C')}${backup}${note(2, 'E')}${backup}${note(3, 'G')}</measure>
  <measure number="2">${note(1, 'D')}${backup}${note(2, 'F')}${backup}${note(3, 'A')}</measure>
</part>
<part id="P2"><measure number="1"><attributes><divisions>1</divisions></attributes>${note(1, 'C')}</measure><measure number="2">${note(1, 'C')}</measure></part>
<part id="P3"><measure number="1"><attributes><divisions>1</divisions></attributes>${note(1, 'B')}</measure><measure number="2">${note(1, 'B')}</measure></part>
</score-partwise>`;

const browser = await chromium.launch();
try {
  const page = await browser.newPage({ locale: 'es-ES' });
  await page.goto('about:blank');
  await page.addScriptTag({ content: source + '\nwindow.filterMusicXmlPassage = filterMusicXmlPassage;' });
  // Parts, staves and the pitches of each staff that the filtered passage keeps.
  const kept = selection => page.evaluate(([xml, wanted]) => {
    const out = new DOMParser().parseFromString(window.filterMusicXmlPassage(xml, wanted, '1-2'), 'application/xml');
    return [...out.getElementsByTagName('part')].map(part => ({
      id: part.getAttribute('id'),
      name: [...out.getElementsByTagName('score-part')].find(entry => entry.getAttribute('id') === part.getAttribute('id'))
        .getElementsByTagName('part-name')[0].textContent,
      staves: part.getElementsByTagName('staves')[0]?.textContent ?? null,
      clefs: [...part.getElementsByTagName('clef')].map(clef => clef.getAttribute('number')),
      notes: [...part.getElementsByTagName('note')].map(item => (item.getElementsByTagName('staff')[0]?.textContent ?? '1') + item.getElementsByTagName('step')[0].textContent),
    }));
  }, [score, selection]);

  assert.deepEqual(await kept(['B♭ Trumpet 1']), [{ id: 'P1', name: 'B♭ Trumpet 1', staves: '1', clefs: ['1'], notes: ['1C', '1D'] }],
    'a passage of one trumpet shows only its staff, the one the audio plays');
  assert.deepEqual(await kept(['B♭ Trumpet 1', 'B♭ Trumpet 3']), [{ id: 'P1', name: 'B♭ Trumpet', staves: '2', clefs: ['1', '2'],
    notes: ['1C', '2G', '1D', '2A'] }], 'two trumpets of the part keep their two staves, renumbered');
  // A removed staff leaves its time: the next staff after a <backup> still starts on the beat.
  const timing = await page.evaluate(xml => {
    const out = new DOMParser().parseFromString(window.filterMusicXmlPassage(xml, ['B♭ Trumpet 1', 'B♭ Trumpet 3'], '1-1'), 'application/xml');
    let time = 0; const starts = [];
    for (const element of out.getElementsByTagName('measure')[0].children) {
      const duration = Number(element.getElementsByTagName('duration')[0]?.textContent || 0);
      if (element.localName === 'note') { starts.push(time); time += duration; }
      if (element.localName === 'backup') time -= duration;
      if (element.localName === 'forward') time += duration;
    }
    return starts;
  }, score);
  assert.deepEqual(timing, [0, 0], 'both kept staves start at the beginning of the measure');
  assert.deepEqual((await kept(['B♭ Trumpet']))[0].notes, ['1C', '2E', '3G', '1D', '2F', '3A'], 'the whole part when it is named whole');
  assert.deepEqual((await kept('B♭ Trumpet 3'))[0].notes, ['1G', '1A'], 'a single instrument keeps its staff, as before');
  assert.deepEqual((await kept(['Voice 2'])).map(part => [part.id, part.notes]), [['P3', ['1B', '1B']]], 'parts sharing a name are told apart by number');
  // A part that changes instrument (2026-11-17): the analysis names each instrument; the viewer shows the written part.
  assert.deepEqual((await kept('B♭ Trumpet (Bells)')).map(part => [part.id, part.name]), [['P1', 'B♭ Trumpet (Bells)']], 'an instrument of a part is shown from it');
  assert.deepEqual((await kept(['B♭ Trumpet (Wood Blocks)']))[0].notes, ['1C', '2E', '3G', '1D', '2F', '3A']);
  console.log('PASS: a passage shows the staves it plays, also inside a multi-staff part');
  // 2026-12-29, «Parade of the Charioteers»: two readings that the notation engine could not draw. A page is drawn from the
  // filtered passage, so the passage is what has to be drawable.
  await page.addScriptTag({ path: new URL('../../../frontend/node_modules/opensheetmusicdisplay/build/opensheetmusicdisplay.min.js', import.meta.url).pathname });
  // The measures drawn: the notation engine may draw fewer than the page has, and say nothing.
  const drawn = (xml, range, part = null) => page.evaluate(async ([xml, range, part]) => {
    const target = document.createElement('div');
    target.style.width = '900px';
    document.body.replaceChildren(target);
    try {
      const display = new window.opensheetmusicdisplay.OpenSheetMusicDisplay(target, { autoResize: false, backend: 'svg', drawTitle: false });
      await display.load(window.filterMusicXmlPassage(xml, part, range));
      display.render();
      return display.GraphicSheet.MeasureList.length;
    } catch (error) { return error.message; }
  }, [xml, range, part]);
  const work = (...parts) => `<?xml version="1.0"?><score-partwise version="4.0"><part-list>${parts.map((_, at) =>
    `<score-part id="P${at + 1}"><part-name>Part ${at + 1}</part-name></score-part>`).join('')}</part-list>${
    parts.map((measures, at) => `<part id="P${at + 1}">${measures.map((body, number) => `<measure number="${number + 1}">${body}</measure>`).join('')}</part>`).join('')}</score-partwise>`;
  const rest = '<note><rest measure="yes"/><duration>8</duration></note>';
  const full = '<attributes><divisions>2</divisions><key><fifths>0</fifths></key><time><beats>4</beats><beat-type>4</beat-type></time><clef><sign>G</sign><line>2</line></clef></attributes>';
  // A part read without clef nor key, and another one shorter than it.
  const noKey = work(['<attributes><divisions>2</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>' + rest, rest, rest, rest],
    [full + rest, rest]);
  assert.equal(await drawn(noKey, '1-4'), 4, 'a part without clef nor key is drawn next to a shorter one');
  // A part whose attributes come after a <forward> of the whole measure, followed by a dynamic.
  const late = work([full + '<note><pitch><step>C</step><octave>5</octave></pitch><duration>4</duration><type>half</type></note>'
    + '<note><pitch><step>D</step><octave>5</octave></pitch><duration>4</duration><type>half</type></note>'],
  ['<forward><duration>8</duration></forward>' + full.replace('<sign>G</sign><line>2</line>', '<sign>F</sign><line>4</line>')
    + '<direction placement="below"><direction-type><dynamics><pp/></dynamics></direction-type></direction>']);
  assert.equal(await drawn(late, '1-1'), 1, 'a part whose attributes follow a forward is drawn');
  // A part shorter than the work has no measures in the last pages.
  const short = work([full + rest, rest, rest, rest, rest, rest], [full + rest, rest]);
  assert.equal(await drawn(short, '5-6'), 2, 'a page after the end of a shorter part is drawn');
  assert.equal(await page.evaluate(xml => new DOMParser().parseFromString(window.filterMusicXmlPassage(xml, null, '5-6'), 'application/xml')
    .querySelectorAll('part#P2 measure').length, short), 2, 'with rests in the shorter part, so the page keeps its staves');
  const fails = [];
  const expect = async (actual, expected, message) => { if (actual !== expected) fails.push(`${message}: ${actual}`); };
  await expect(await drawn(short, '1-4'), 4, 'a part that ends in the middle of a page does not cut the other voices');
  // Two parts that end in the same page, one of them in 6/8 (the engine failed with «reading 'denominator'»).
  const sixEight = '<attributes><divisions>2</divisions><key><fifths>0</fifths></key><time><beats>6</beats><beat-type>8</beat-type></time><clef><sign>G</sign><line>2</line></clef></attributes>';
  const restSix = '<note><rest measure="yes"/><duration>6</duration></note>';
  const endings = work([full + rest, rest, rest, rest], [full + rest, rest], [sixEight + restSix]);
  await expect(await drawn(endings, '1-4'), 4, 'parts that end in the page are completed in their own time');
  // A part reviewed alone after its end, and in its last page.
  await expect(await drawn(short, '5-6', 'Part 2'), 2, 'a part alone after its end shows its rests');
  await expect(await drawn(short, '1-4', 'Part 2'), 4, 'and its last page is whole');
  // A line of the PDF is any range of measures, not a page of four: it goes through the same filter.
  await expect(await drawn(short, '2-6'), 5, 'a line of the PDF past the end of a part keeps all its measures');
  assert.deepEqual(fails, []);
  console.log('PASS: the pages of «Parade» readings can be drawn');
} finally {
  await browser.close();
}
