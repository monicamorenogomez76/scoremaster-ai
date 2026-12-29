import { createRequire } from 'node:module';
import { login } from './login.mjs';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const browser = await chromium.launch();
const page = await browser.newPage({ locale: 'es-ES', viewport: { width: 1440, height: 1000 } });
await page.route('**/vendor/smplr-1.1.0.mjs', route => route.fulfill({ contentType: 'text/javascript', body: 'export function Soundfont() { return { ready: Promise.resolve(), start() {}, stop() {}, dispose() {} }; }' }));
const errors = [];
page.on('pageerror', error => errors.push(error.message));
const score = name => `<?xml version="1.0"?><score-partwise version="4.0"><work><work-title>Synthetic workflow test</work-title></work><part-list><score-part id="P1"><part-name>${name}</part-name><score-instrument id="I1"><instrument-name>${name === 'Voice' ? 'Voice Oohs' : name}</instrument-name></score-instrument><midi-instrument id="I1"><midi-channel>1</midi-channel><midi-program>${name === 'Voice' ? 54 : 74}</midi-program></midi-instrument></score-part></part-list><part id="P1"><measure number="1"><attributes><divisions>1</divisions><key><fifths>0</fifths></key><time><beats>4</beats><beat-type>4</beat-type></time><clef><sign>G</sign><line>2</line></clef></attributes><note><pitch><step>C</step><octave>5</octave></pitch><duration>4</duration><type>whole</type></note></measure></part></score-partwise>`;
// New works are added from the repertoire; the form stays open while a file is being chosen.
const upload = async name => {
  if (!(await page.locator('#upload-form').isVisible())) await page.locator('#add-work').click();
  await page.locator('#file').setInputFiles({ name: 'synthetic.musicxml', mimeType: 'application/xml', buffer: Buffer.from(score(name)) });
  await page.waitForFunction(() => !document.querySelector('#upload-form button[type=submit]').disabled);
};
try {
  await page.goto(process.env.SCOREMASTER_URL || 'http://127.0.0.1:8005');
  await login(page);
  await page.locator('[data-view-target=repertoire]').click();
  assert.equal(await page.locator('#embedded-score').isVisible(), false);
  await upload('Flute');
  assert.equal(await page.locator('#embedded-score').isVisible(), false);
  const analysisResponse = page.waitForResponse(response => response.url().endsWith('/analyze') && response.request().method() === 'POST');
  await page.locator('#upload-form button[type=submit]').click();
  const savedAnalysis = await analysisResponse;
  assert.equal(savedAnalysis.status(), 200);
  assert.match((await savedAnalysis.json()).analysis_id, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  await page.waitForFunction(() => document.querySelector('#full-score-rendering svg') && document.querySelector('#full-score-status').getAttribute('aria-busy') === 'false', { timeout: 45000 });
  const fits = await page.locator('#full-score-rendering').evaluate(container => {
    const svg = container.querySelector('svg').getBoundingClientRect(), box = container.getBoundingClientRect();
    return svg.width <= box.width;
  });
  assert.equal(fits, true, 'page must fit width');
  assert.equal(await page.locator('[data-view-target=repertoire]').getAttribute('aria-current'), 'page');
  assert.equal(await page.locator('#work-tab-score').getAttribute('aria-selected'), 'true', 'a new work opens on its score');
  assert.equal(await page.locator('#works-content').isVisible(), false, 'the work detail replaces the list');
  await page.screenshot({ path: '/tmp/scoremaster-redesign-score.png', fullPage: true, animations: 'disabled' });
  await page.locator('#work-tab-difficulty').click();
  assert.equal(await page.locator('.family-chart').isVisible(), true);
  assert.equal(await page.locator('#difficulty-content .tree-node').first().isVisible(), true, 'the dashboard and the difficulty share the analysis view');
  // Step 20: the difficulty is explained from the analysis; without a provider, by the demo, never as AI.
  assert.ok(await page.locator('#work-explanation').evaluate(el => el.getBoundingClientRect().bottom <= window.innerHeight),
    'the explanation is seen without scrolling (2026-10-07: «¿dónde lo veo?»)');
  await page.getByRole('button', { name: 'Explicar la dificultad' }).click();
  await page.locator('#explanation-source').waitFor();
  assert.match(await page.locator('#explanation-source').textContent(), /^Modo demo · explicación redactada con reglas .* sin IA\.$/);
  assert.match(await page.locator('#work-explanation .explanation-summary').textContent(), /^«.*» tiene grado [1-6]/);
  const cited = page.locator('#work-explanation .passage-open');
  if (await cited.count()) {
    await cited.first().click();
    await page.waitForFunction(() => document.querySelector('#notation-score svg'), null, { timeout: 60000 });
    await page.locator('#notation-close').click();
  }
  console.log('PASS: the difficulty is explained in demo mode and its cited passages open');
  await page.screenshot({ path: '/tmp/scoremaster-redesign-dashboard.png', fullPage: true, animations: 'disabled' });
  await page.locator('#add-work').click();
  await page.locator('#new-score').click();
  await page.waitForFunction(() => document.querySelector('#file').files.length === 0);
  assert.equal(await page.locator('#embedded-score').isVisible(), false);
  assert.equal(await page.locator('#full-score-rendering svg').count(), 0);
  console.log('PASS: analysis visibility, page fitting and reset');
  await upload('Voice');
  await page.locator('#instrument-assignment select').selectOption('Clarinet');
  await page.locator('#upload-form button[type=submit]').click();
  await page.waitForFunction(() => document.querySelector('#full-score-rendering svg') && document.querySelector('#full-score-status').getAttribute('aria-busy') === 'false', { timeout: 45000 });
  assert.match(await page.locator('#full-score-rendering').textContent(), /Clarinet/);
  const playback = await page.evaluate(async () => {
    const source = await window.scoremasterWorkspace.loadSource();
    const body = new FormData(); body.append('file', new File([source], 'assigned.musicxml')); body.append('instrument', 'Clarinet'); body.append('first_measure', '1'); body.append('last_measure', '1');
    const { csrf_token: csrf } = await (await fetch('/auth/me')).json();
    return (await fetch('/playback', { method: 'POST', body, headers: { 'X-CSRF-Token': csrf } })).json();
  });
  assert.equal(playback.instrument, 'Clarinet'); assert.equal(playback.program, 71);
  console.log('PASS: generic instrument assignment reaches notation, analysis and playback');
  await upload('Flute');
  assert.equal(await page.locator('#embedded-score').isVisible(), false);
  assert.equal(await page.locator('#instrument-assignment').isVisible(), false);
  assert.deepEqual(errors, []);
  await page.screenshot({ path: '/tmp/scoremaster-workflow.png', fullPage: true, animations: 'disabled' });
  console.log('PASS: replacing file clears previous score without page errors');
  await page.setViewportSize({ width: 390, height: 844 });
  await upload('Flute');
  await page.locator('#upload-form button[type=submit]').click();
  await page.waitForFunction(() => document.querySelector('#full-score-rendering svg') && document.querySelector('#full-score-status').getAttribute('aria-busy') === 'false', { timeout: 45000 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true, 'mobile must not overflow horizontally');
  const size = await page.locator('#ensemble-play').boundingBox();
  assert.ok(size.width >= 44 && size.height >= 44, 'transport has a usable touch target');
  await page.locator('#ensemble-play').focus();
  await page.keyboard.press('Tab');
  await page.keyboard.press('Shift+Tab');
  assert.notEqual(await page.locator('#ensemble-play').evaluate(button => getComputedStyle(button).outlineStyle), 'none');
  await page.screenshot({ path: '/tmp/scoremaster-redesign-mobile.png', fullPage: true, animations: 'disabled' });
  console.log('PASS: mobile layout, touch target and keyboard focus');
  await page.setViewportSize({ width: 1440, height: 1000 });
  // The director chooses the measures of a line, goes to a measure and moves the enlarged score with the mouse (2026-11-25).
  if (!(await page.locator('#upload-form').isVisible())) await page.locator('#add-work').click();
  const twelve = score('Flute').replace(/<measure number="1">[\s\S]*?<\/measure>/, Array.from({ length: 12 }, (_, i) => `<measure number="${i + 1}">${i === 0 ? '<attributes><divisions>1</divisions><time><beats>4</beats><beat-type>4</beat-type></time><clef><sign>G</sign><line>2</line></clef></attributes>' : ''}<note><pitch><step>C</step><octave>5</octave></pitch><duration>4</duration><type>whole</type></note></measure>`).join(''));
  await page.locator('#file').setInputFiles({ name: 'doce.musicxml', mimeType: 'application/xml', buffer: Buffer.from(twelve) });
  await page.waitForFunction(() => !document.querySelector('#upload-form button[type=submit]').disabled);
  await page.locator('#upload-form button[type=submit]').click();
  await page.waitForFunction(() => / de 12$/.test(document.querySelector('#score-page')?.textContent) && document.querySelector('#full-score-status').getAttribute('aria-busy') === 'false');
  const drawn = () => page.waitForFunction(() => document.querySelector('#full-score-status').getAttribute('aria-busy') === 'false');
  const shown = () => page.locator('#score-page').textContent();
  await page.locator('#score-measures').selectOption('6');
  await page.waitForFunction(() => /1–6 /.test(document.querySelector('#score-page').textContent));
  await drawn();
  await page.locator('#score-go-to').fill('9');
  await page.locator('#score-go-to').press('Enter');
  await page.waitForFunction(() => /7–12 /.test(document.querySelector('#score-page').textContent));
  await drawn();
  await page.locator('#score-go-to').fill('999');
  await page.locator('#score-go-to').press('Enter');
  assert.match(await page.locator('#full-score-status').textContent(), /^La obra va del compás 1 al 12\.$/);
  assert.match(await shown(), /7–12 /);
  const viewer = page.locator('#full-score-rendering');
  await viewer.scrollIntoViewIfNeeded();
  for (let i = 0; i < 12; i++) await page.locator('#score-zoom-in').click();
  assert.equal(await page.locator('#score-zoom-label').textContent(), '200 %');
  const place = () => viewer.evaluate(box => ({ left: box.scrollLeft, edge: box.querySelector('svg').getBoundingClientRect().left - box.getBoundingClientRect().left }));
  const box = await viewer.boundingBox();
  const drag = async (from, to) => {
    await page.mouse.move(box.x + from, box.y + 60); await page.mouse.down();
    await page.mouse.move(box.x + to, box.y + 60, { steps: 4 }); await page.mouse.up();
  };
  for (let i = 0; i < 4; i++) await drag(100, box.width - 100);
  assert.equal((await place()).left, 0);
  assert.ok((await place()).edge >= 0, 'the left of an enlarged score can be reached');
  await drag(box.width - 100, 100);
  assert.ok((await place()).left > 0, 'dragging moves the enlarged score');
  await page.screenshot({ path: '/tmp/scoremaster-score-controls.png', animations: 'disabled' });
  await page.locator('#score-measures').selectOption('');
  await drawn();
  console.log('PASS: the measures of a line are chosen, a measure is gone to and the enlarged score is dragged');
  // The whole screen (2026-11-25): the controls stay in view above the score, which takes the rest; also when editing.
  assert.equal(await page.locator('#score-fullscreen').getAttribute('aria-label'), 'Pantalla completa');
  await page.locator('#score-fullscreen').click();
  await page.locator('#score-fullscreen[aria-label="Salir de pantalla completa"]').waitFor();
  const fullScreen = () => page.evaluate(() => {
    const section = document.querySelector('#embedded-score'), rendering = document.querySelector('#full-score-rendering').getBoundingClientRect();
    const seen = id => { const box = document.querySelector(id).getBoundingClientRect(); return box.width > 0 && box.top >= 0 && box.bottom <= rendering.top; };
    return { whole: document.fullscreenElement === section, beyond: section.scrollHeight - section.clientHeight,
      bottom: innerHeight - rendering.bottom, share: rendering.height / innerHeight,
      controls: ['#ensemble-play', '#score-fullscreen', '#score-prev', '#score-zoom-in', '#score-measures', '#score-go-to', '#score-edit-toggle'].every(seen) };
  });
  for (const editing of [false, true]) {
    if (editing) await page.locator('#score-edit-toggle').click();
    await drawn();
    const layout = await fullScreen();
    assert.equal(layout.whole, true);
    assert.equal(layout.beyond, 0, 'nothing is left below the screen');
    assert.ok(layout.bottom >= 0 && layout.bottom <= 24, 'the score reaches the bottom');
    assert.ok(layout.share >= (editing ? .5 : .65), `the score takes most of the screen: ${layout.share}`);
    assert.equal(layout.controls, true, 'every control is in view');
  }
  await page.screenshot({ path: '/tmp/scoremaster-fullscreen.png', animations: 'disabled' });
  await page.locator('#score-edit-toggle').click();
  await page.locator('#score-fullscreen').click();
  await page.locator('#score-fullscreen[aria-label="Pantalla completa"]').waitFor();
  await drawn();
  console.log('PASS: the whole screen keeps the controls above the score');
  if (!(await page.locator('#upload-form').isVisible())) await page.locator('#add-work').click();
  await page.locator('#file').setInputFiles({ name: 'high_register.musicxml', mimeType: 'application/xml', buffer: readFileSync(new URL('../../../test-scores/high_register.musicxml', import.meta.url)) });
  await page.waitForFunction(() => !document.querySelector('#upload-form button[type=submit]').disabled);
  await page.locator('#upload-form button[type=submit]').click();
  await page.waitForFunction(() => document.querySelector('#full-score-rendering svg') && document.querySelector('#full-score-status').getAttribute('aria-busy') === 'false');
  await page.locator('#work-tab-difficulty').click();
  await page.locator('#difficulty-content .tree-node').first().click();
  await page.locator('#difficulty-content .tree-node').first().click();
  assert.equal(await page.getByRole('button', { name: 'Escuchar', exact: true }).count(), 0);
  assert.ok(await page.getByRole('button', { name: 'Ver pasaje', exact: true }).count() > 0);
  let autoplayRequests = 0;
  page.on('request', request => { if (request.url().endsWith('/playback')) autoplayRequests++; });
  await page.getByRole('button', { name: 'Ver pasaje', exact: true }).first().click();
  await page.waitForFunction(() => document.querySelector('#notation-score svg'));
  assert.equal(await page.locator('#passage-play').isVisible(), true);
  assert.equal(await page.locator('#passage-stop').isVisible(), true);
  const viewerLayout = await page.evaluate(() => {
    const dialog = document.querySelector('#notation-dialog').getBoundingClientRect();
    const close = document.querySelector('#notation-close').getBoundingClientRect();
    const passage = getComputedStyle(document.querySelector('#passage-play'));
    const ensemble = getComputedStyle(document.querySelector('#ensemble-play'));
    return { width: dialog.width, height: dialog.height, closeVisible: close.right <= dialog.right && close.bottom <= dialog.bottom && close.width >= 44 && close.height >= 44,
      sameStyle: passage.backgroundColor === ensemble.backgroundColor && passage.borderRadius === ensemble.borderRadius };
  });
  assert.ok(viewerLayout.width >= 1400 && viewerLayout.height >= 960, 'passage uses almost the whole viewport');
  assert.equal(viewerLayout.closeVisible, true);
  assert.equal(viewerLayout.sameStyle, true, 'both viewers share their playback button styling');

  const controls = await page.locator('.passage-transport').boundingBox(), notation = await page.locator('#notation-score').boundingBox();
  assert.ok(controls.y < notation.y, 'playback controls appear before the score');
  // Opening prepares the passage's audio in advance (2026-10-07) but never plays it.
  assert.ok(autoplayRequests <= 1, 'at most the passage timeline is prepared');
  assert.equal(await page.locator('#passage-play').getAttribute('aria-label'), 'Reproducir', 'opening a passage never starts playback');
  await page.locator('#notation-close').click();
  assert.equal(await page.locator('#notation-dialog').isVisible(), false);
  console.log('PASS: one passage action opens notation with playback controls and no autoplay');
  // Not only its critical passages (2026-12-29): an instrument opens its whole part on the score, and the director goes back
  // to all the voices from the score itself.
  if (!(await page.locator('#upload-form').isVisible())) await page.locator('#add-work').click();
  await page.locator('#file').setInputFiles({ name: 'evaluation_study.musicxml', mimeType: 'application/xml', buffer: readFileSync(new URL('../../../test-scores/evaluation_study.musicxml', import.meta.url)) });
  await page.waitForFunction(() => !document.querySelector('#upload-form button[type=submit]').disabled);
  await page.locator('#upload-form button[type=submit]').click();
  await page.waitForFunction(() => document.querySelector('#full-score-rendering svg') && document.querySelector('#full-score-status').getAttribute('aria-busy') === 'false');
  const staves = () => page.evaluate(() => document.querySelectorAll('#full-score-rendering .vf-clef').length);
  const together = await staves();
  assert.deepEqual(await page.locator('#score-part option').allTextContents(), ['Todas las voces', 'Flauta', 'Clarinete', 'Tuba']);
  await page.locator('#work-tab-difficulty').click();
  await page.locator('#difficulty-content .tree-node').first().click();
  const family = await page.locator('#difficulty-content .tree-node').count();
  assert.ok(family > 0);
  await page.locator('#difficulty-content .tree-node').first().click();
  const instrument = (await page.locator('#difficulty-content .result-metric').textContent()).trim();
  await page.locator('#review-whole-part').click();
  assert.equal(await page.locator('#work-tab-score').getAttribute('aria-selected'), 'true');
  await page.waitForFunction(name => document.querySelector('#full-score-status').textContent.startsWith(name + ' · notación original'), instrument);
  assert.equal(await page.locator('#score-part option:checked').textContent(), instrument);
  assert.ok(await staves() < together, 'only the chosen part is drawn');
  assert.match(await page.locator('#ensemble-status').textContent(), /pulsa Reproducir para escuchar su parte/);
  await page.locator('#score-part').selectOption('');
  await page.waitForFunction(() => document.querySelector('#full-score-status').textContent.startsWith('Todas las voces · notación original'));
  assert.equal(await staves(), together);
  console.log('PASS: an instrument opens its whole part on the score, and all the voices come back');
  const longScore = score('Flute').replace(/<measure number="1">[\s\S]*?<\/measure>/, Array.from({ length: 45 }, (_, i) => `<measure number="${70 + i}">${i === 0 ? '<attributes><divisions>1</divisions><time><beats>4</beats><beat-type>4</beat-type></time><clef><sign>G</sign><line>2</line></clef></attributes>' : ''}<note><pitch><step>C</step><octave>5</octave></pitch><duration>4</duration><type>whole</type></note></measure>`).join(''));
  await page.evaluate(async source => {
    window.scoremasterWorkspace.setFile(new File([source], 'synthetic-long.musicxml'), source);
    await window.scoremasterWorkspace.openPassage('Flute', '70-114');
  }, longScore);
  assert.match(await page.locator('#notation-page-label').textContent(), /45 compases/);
  assert.equal(await page.locator('#notation-next').isVisible(), false);
  const retained = await page.evaluate(() => new DOMParser().parseFromString(window.scoremasterWorkspace.filterPassage(window.scoremasterWorkspace.getPassage().source, 'Flute', '70-114'), 'application/xml').querySelectorAll('measure').length);
  assert.equal(retained, 45);
  assert.equal(await page.evaluate(() => window.scoremasterWorkspace.getPassage().renderer.Sheet.SourceMeasures.length), 45, 'all bars reach the renderer');
  await page.evaluate(() => window.scoremasterWorkspace.highlightPassageMeasure(114));
  assert.equal(await page.evaluate(() => window.scoremasterWorkspace.getPassage().renderer.cursor.Iterator.CurrentMeasureIndex), 44);
  assert.equal(await page.evaluate(() => window.scoremasterWorkspace.getPassage().renderer.cursor.Hidden), false);
  await page.locator('#passage-play').click();
  await page.waitForFunction(() => document.querySelector('#passage-position').textContent.includes('Compás 70 '));
  await page.locator('#passage-play').click();
  assert.equal(await page.locator('#passage-play').getAttribute('aria-label'), 'Reproducir');
  await page.locator('#passage-speed').selectOption('0.75');
  await page.locator('#passage-volume').fill('60');
  await page.locator('#passage-play').click();
  await page.waitForFunction(() => document.querySelector('#passage-play').getAttribute('aria-label') === 'Pausar');
  await page.locator('#passage-seek').evaluate(input => { input.value = '80'; input.dispatchEvent(new Event('change')); });
  await page.waitForFunction(() => document.querySelector('#passage-position').textContent.includes('Compás 110 '));
  assert.equal(await page.evaluate(() => window.scoremasterWorkspace.getPassage().renderer.cursor.Iterator.CurrentMeasureIndex), 40);
  assert.equal(await page.evaluate(() => window.scoremasterWorkspace.getPassage().renderer.cursor.cursorElement.style.zIndex), '1');
  await page.locator('#passage-stop').click();
  assert.equal(await page.evaluate(() => window.scoremasterWorkspace.getPassage().renderer.cursor.Hidden), true);
  await page.screenshot({ path: '/tmp/scoremaster-complete-passage.png', fullPage: true });
  console.log('PASS: entire 45-bar passage rendered without next-page control');
  await page.locator('#notation-close').click();
  await page.locator('#work-tab-score').click();
  await page.evaluate(async () => window.scoremasterWorkspace.loadScore());
  assert.match(await page.locator('#score-page').textContent(), /Compases 70–73 de 45/);
  await page.locator('#ensemble-play').click();
  await page.waitForFunction(() => !document.querySelector('#ensemble-seek').disabled);
  await page.locator('#ensemble-seek').evaluate(input => { input.value = '20'; input.dispatchEvent(new Event('change')); });
  await page.waitForFunction(() => document.querySelector('#score-page').textContent.includes('Compases 78–81') && document.querySelector('#full-score-status').getAttribute('aria-busy') === 'false');
  assert.match(await page.locator('#score-page').textContent(), /78–81/);
  await page.locator('#ensemble-stop').click();
  console.log('PASS: full score automatically turns to the page playing after a seek');
  await page.setViewportSize({ width: 390, height: 844 });
  await page.evaluate(async () => window.scoremasterWorkspace.openPassage('Flute', '70-114'));
  const mobileDialog = await page.evaluate(() => {
    const close = document.querySelector('#notation-close').getBoundingClientRect();
    const viewport = document.querySelector('#notation-score').getBoundingClientRect();
    const dialog = document.querySelector('#notation-dialog');
    return { closeFits: close.left >= 0 && close.right <= window.innerWidth && close.bottom < window.innerHeight,
      noOuterScroll: dialog.scrollHeight <= dialog.clientHeight + 1, scoreHeight: viewport.height };
  });
  assert.equal(mobileDialog.closeFits, true);
  assert.equal(mobileDialog.noOuterScroll, true, 'only the notation scrolls, controls stay visible');
  assert.ok(mobileDialog.scoreHeight > 300);
  await page.screenshot({ path: '/tmp/scoremaster-passage-mobile.png' });
  await page.keyboard.press('Escape');
  assert.equal(await page.locator('#notation-dialog').isVisible(), false);
  console.log('PASS: mobile passage keeps close and controls visible with internal score scrolling');



} finally { await browser.close(); }
