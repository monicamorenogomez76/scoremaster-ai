// Accessibility audit (WCAG 2.1 A and AA, a legal requirement, 2026-10-26): axe-core checks every view of the
// app, signed out and signed in, in the light and the dark theme and with the phone menu open. Any violation fails
// the walkthrough, so no change can break accessibility unnoticed. axe-core is installed next to Playwright
// (AXE_MODULE, or found from PLAYWRIGHT_MODULE's folder), never as a dependency of the app.
// The test browser ignores the app's CSP only to inject axe; the app's CSP itself is checked elsewhere. It asks for
// reduced motion (WCAG 2.3.3), so no view is measured halfway through its entrance.
import { createRequire } from 'node:module';
import { dirname } from 'node:path';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { credentials, csrfToken, login } from './login.mjs';
const require = createRequire(import.meta.url);
const playwrightModule = process.env.PLAYWRIGHT_MODULE || 'playwright';
const { chromium } = require(playwrightModule);
const axePath = process.env.AXE_MODULE
  || require.resolve('axe-core/axe.min.js', { paths: [dirname(require.resolve(playwrightModule))] });
const url = process.env.SCOREMASTER_URL || 'http://127.0.0.1:8006';
const TAGS = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'];
const violations = [];

async function audit(page, where) {
  await page.addScriptTag({ path: axePath });
  const result = await page.evaluate(tags => window.axe.run(document, { runOnly: { type: 'tag', values: tags } }), TAGS);
  const found = result.violations.map(item => `${item.id} (${item.impact}): ${item.help} — `
    + item.nodes.slice(0, 3).map(node => node.target.join(' ')).join(' | '));
  violations.push(...found.map(text => `${where}: ${text}`));
  if (!found.length) console.log('PASS: no WCAG A/AA violations in ' + where);
}

// «Mi parte» (2026-12-02) is shown to a musician of a band: the account plays the clarinet in a band of its own, with a coming
// concert of one of its works, so the view is audited with its passages and their «Lo tengo» and «Me cuesta». Once.
async function joinAsMusician(page) {
  const headers = { 'X-CSRF-Token': await csrfToken(page, url) };
  const get = async path => (await page.request.get(url + path)).json();
  const post = async (path, data) => (await page.request.post(url + path, { headers, data })).json();
  let band = (await get('/bands')).bands.find(item => item.name === 'Banda de la auditoría');
  if (!band) band = await post('/bands', { name: 'Banda de la auditoría', profile: { 'clarinet.bb': 2 } });
  const musicians = (await get('/bands/' + band.id + '/musicians')).musicians;
  if (!musicians.some(item => item.email === credentials.email)) {
    await post('/bands/' + band.id + '/musicians', { email: credentials.email, instrument: 'clarinet.bb', part_number: 1 });
  }
  const [work] = (await get('/works')).works;
  if (work && !(await get('/concerts')).concerts.some(item => item.title === 'Concierto de la auditoría')) {
    const soon = new Date(Date.now() + 30 * 86400000).toISOString().slice(0, 10);
    await post('/concerts', { title: 'Concierto de la auditoría', date: soon, work_ids: [work.id], band_id: band.id });
  }
  await page.reload();
  await page.locator('#app-shell').waitFor({ state: 'visible' });
  await page.locator('[data-view-target=parts]').waitFor();
}

const browser = await chromium.launch();
try {
  for (const scheme of ['light', 'dark']) {
    const page = await browser.newPage({ locale: 'es-ES', viewport: { width: 1440, height: 900 }, colorScheme: scheme, reducedMotion: 'reduce', bypassCSP: true });
    await page.goto(url);
    await page.locator('#login-screen').waitFor({ state: 'visible' });
    await page.locator('#cookie-notice').waitFor();
    await audit(page, `access screen (${scheme})`);
    // The privacy policy opens from the notice, over the screen, and closing it leaves no trace in the address.
    await page.locator('#cookie-notice .privacy-link').click();
    await page.locator('#privacy-policy h3').first().waitFor();
    await audit(page, `privacy policy (${scheme})`);
    await page.locator('#privacy-close').click();
    await page.waitForFunction(() => !window.location.hash);
    await page.locator('#cookie-accept').click();
    await page.locator('#cookie-notice').waitFor({ state: 'detached' });
    await page.reload();
    await page.locator('#login-screen').waitFor({ state: 'visible' });
    if (await page.locator('#cookie-notice').count()) throw new Error('the notice comes back once read');
    // Password recovery: asking for the link, and the form a link opens (this one is not valid).
    await page.locator('#login-forgot').click();
    await page.locator('#login-email').fill('nadie@banda.test');
    await page.locator('#login-submit').click();
    await page.locator('#login-notice').waitFor();
    await audit(page, `password recovery (${scheme})`);
    await page.goto('about:blank');   // a new page, as when the link is opened from the email
    await page.goto(url + '/#reset=not-a-valid-link');
    await page.locator('#login-password').fill('una contraseña larga');
    await page.locator('#login-submit').click();
    await page.locator('#login-error').waitFor();
    if (new URL(page.url()).hash) throw new Error('the recovery token stays in the address bar');
    await audit(page, `new password (${scheme})`);
    await page.locator('#login-mode').click();
    // A confirmation link that is no longer valid says so on the access screen (2026-10-30).
    await page.goto('about:blank');
    await page.goto(url + '/#verify=not-a-valid-link');
    await page.locator('#login-verified').waitFor();
    if (new URL(page.url()).hash) throw new Error('the confirmation token stays in the address bar');
    await audit(page, `email confirmation (${scheme})`);
    await login(page);
    await page.waitForLoadState('networkidle');
    await joinAsMusician(page);
    for (const [view, name] of [['summary', 'Resumen'], ['repertoire', 'Repertorio'], ['band', 'Mi banda'],
      ['concerts', 'Conciertos'], ['rehearsal', 'Ensayos'], ['parts', 'Mi parte'], ['evaluation', 'Valoraciones'],
      ['settings', 'Configuración']]) {
      await page.locator(`[data-view-target=${view}]`).click();
      await page.locator(`[data-view=${view}]`).waitFor({ state: 'visible' });
      await page.waitForLoadState('networkidle');
      await audit(page, `${name} (${scheme})`);
    }
    // «Añadir obra», with the PDF option when the server has a reader (CI sets one that is never called).
    await page.locator('[data-view-target=repertoire]').click();
    await page.locator('#add-work').click();
    await page.locator('#upload-root').waitFor({ state: 'visible' });
    await page.waitForLoadState('networkidle');
    await audit(page, `Añadir obra (${scheme})`);
    await page.close();
  }
  // Configuración › Instrumentos is shown only to the administration (ADMIN_EMAILS has this account in CI).
  const admin = await browser.newPage({ locale: 'es-ES', viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce', bypassCSP: true });
  await admin.goto(url);
  await admin.locator('#cookie-accept').click();
  const adminEmail = process.env.E2E_A11Y_ADMIN_EMAIL || 'admin-a11y@banda.test';
  for (const mode of ['register', 'sign in']) {   // the account may exist from an earlier run
    await admin.locator('#login-mode').click();
    if (mode === 'register') await admin.locator('#login-name').fill('Administración');
    await admin.locator('#login-email').fill(adminEmail);
    await admin.locator('#login-password').fill('una contraseña larga');
    await admin.locator('#login-submit').click();
    await Promise.race([admin.locator('#app-shell').waitFor({ state: 'visible' }), admin.locator('#login-error').waitFor()]);
    if (await admin.locator('#app-shell').isVisible()) break;
  }
  await admin.locator('[data-view-target=settings]').click();
  await admin.locator('#settings-instruments-title').waitFor({ state: 'visible' });
  await admin.locator('.instrument-admin-list details').first().locator('summary').click();
  await admin.locator('.instrument-new summary').click();
  // dashboard.e2e.mjs, run before in CI, confirmed «Melodía» as a clarinet in the demo account (2026-10-29).
  await admin.locator('#instrument-learned-title').waitFor({ state: 'visible' });
  assert.match(await admin.locator('.instrument-learned').textContent(), /Melodía → Clarinete en Si bemol/);
  await audit(admin, 'Configuración › Instrumentos');
  await admin.locator('#account-delete').click();
  await audit(admin, 'Configuración › Borrar la cuenta');
  await admin.locator('.account-delete .secondary-action').click();
  // Configuración › Uso de la IA (M5), also only for the administration.
  await admin.locator('#settings-ai-usage-title').waitFor({ state: 'visible' });
  await admin.locator('.ai-usage [role=status]').waitFor({ state: 'detached' });
  await audit(admin, 'Configuración › Uso de la IA');
  // «Otro instrumento…» for a part the catalog does not know (never confirmed, so it stays unknown in every run).
  const unknownPart = readFileSync(new URL('../../../test-scores/high_register.musicxml', import.meta.url), 'utf8')
    .replace('<part-name>Clarinet</part-name>', '<part-name>Gaita de fole</part-name>');
  await admin.locator('[data-view-target=repertoire]').click();
  await admin.locator('#add-work').click();
  await admin.locator('#file').setInputFiles({ name: 'gaita.musicxml', mimeType: 'application/xml', buffer: Buffer.from(unknownPart) });
  const uploadIdle = () => admin.waitForFunction(() => !document.querySelector('#upload-form button[type=submit]').disabled);
  await uploadIdle();
  await admin.locator('#upload-form button[type=submit]').click();
  await admin.locator('#overview-result').waitFor({ state: 'attached' });
  await uploadIdle();
  await admin.locator('[data-view-target=band]').click();
  await admin.getByLabel('Instrumento de Gaita de fole').selectOption({ label: 'Otro instrumento…' });
  await admin.locator('.own-instrument-form').waitFor();
  await audit(admin, 'Mi banda › Otro instrumento');
  // A name another account confirmed comes proposed, and counts only once confirmed.
  await admin.locator('[data-view-target=repertoire]').click();
  await admin.locator('#add-work').click();
  await admin.locator('#file').setInputFiles({ name: 'melodia-3.musicxml', mimeType: 'application/xml',
    buffer: Buffer.from(unknownPart.replace('Gaita de fole', 'Melodía 3')) });
  await uploadIdle();
  await admin.locator('#upload-form button[type=submit]').click();
  await admin.locator('#overview-result').waitFor({ state: 'attached' });
  await uploadIdle();
  await admin.locator('[data-view-target=band]').click();
  await admin.locator('#instrument-confirmation').getByText('Propuesto: otras cuentas lo confirmaron').waitFor();
  assert.equal(await admin.getByLabel('Instrumento de Melodía 3').inputValue(), 'clarinet.bb');
  await audit(admin, 'Mi banda › nombre propuesto por otras cuentas');
  // The AI proposes the instrument (2026-10-31): Google is never called, its answer is faked at the browser.
  await admin.route('**/instrument-proposals', route => route.fulfill({ status: 200, contentType: 'application/json',
    body: JSON.stringify({ proposals: { 'Melodía 3': { instrument: 'flute', confidence: 0.6, reason: 'Tesitura de flauta.' } },
      rejected: 0 }) }));
  await admin.locator('#propose-instruments').click();
  await admin.locator('#instrument-confirmation').getByText('IA, confianza media: Tesitura de flauta.').waitFor();
  assert.equal(await admin.getByLabel('Instrumento de Melodía 3').inputValue(), 'clarinet.bb', 'what was chosen is kept');
  await audit(admin, 'Mi banda › propuesta de la IA');
  // Substitutes for what the band lacks (2026-10-31): without a key the demo chooses, and says so.
  await admin.locator('#confirm-instruments').click();
  await admin.getByLabel('Músicos de Clarinete en Si bemol').fill('0');
  await admin.locator('#update-analysis').click();
  const substitutes = admin.locator('#band-substitutes');
  await substitutes.waitFor();
  await substitutes.getByRole('button', { name: 'Proponer sustitutos' }).click();
  await substitutes.getByText(/Modo demo/).waitFor();
  assert.match(await substitutes.textContent(), /Melodía 3 \(Clarinete en Si bemol\)/);
  await audit(admin, 'Mi banda › sustitutos');
  await admin.close();
  const phone = await browser.newPage({ locale: 'es-ES', viewport: { width: 390, height: 844 }, reducedMotion: 'reduce', bypassCSP: true });
  await phone.goto(url);
  await login(phone);
  await phone.locator('#mobile-menu-button').click();
  await audit(phone, 'phone with the menu open');
  await phone.close();
  // Reflow (WCAG 1.4.10, 2026-11-20): at 320 px no view scrolls sideways. The form of the published grades took four
  // columns of 170 px and the tab Difficulty of a work grew to 751 px.
  const narrow = await browser.newPage({ locale: 'es-ES', viewport: { width: 320, height: 844 }, reducedMotion: 'reduce', bypassCSP: true });
  await narrow.goto(url);
  await login(narrow);
  const reflows = async where => {
    await narrow.waitForLoadState('networkidle');
    const wide = await narrow.evaluate(() => document.scrollingElement.scrollWidth - document.scrollingElement.clientWidth);
    if (wide > 1) violations.push(`${where} at 320 px: the page scrolls ${wide} px sideways (WCAG 1.4.10)`);
    else console.log('PASS: no sideways scroll at 320 px in ' + where);
  };
  for (const view of ['summary', 'repertoire', 'band', 'concerts', 'rehearsal', 'parts', 'evaluation', 'settings']) {
    await narrow.locator('#mobile-menu-button').click();
    await narrow.locator(`[data-view-target=${view}]:visible`).first().click();
    await narrow.locator(`[data-view=${view}]`).waitFor({ state: 'visible' });
    await reflows(view);
  }
  await narrow.locator('#mobile-menu-button').click();
  await narrow.locator('[data-view-target=repertoire]:visible').first().click();
  await narrow.locator('.work-open').first().click();
  for (const tab of await narrow.locator('.work-tabs [role=tab]').evaluateAll(tabs => tabs.map(found => found.id))) {
    await narrow.locator('#' + tab).click();
    await reflows(tab);
  }
  await narrow.close();
  // The interface in English (2026-10-30): the page declares its language, which stays on this device.
  const english = await browser.newPage({ locale: 'es-ES', viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce', bypassCSP: true });
  await english.goto(url);
  await login(english);
  await english.locator('[data-view-target=settings]').click();
  await english.getByLabel('English').check();
  await english.locator('[data-view-target=summary]').getByText('Overview').waitFor();
  assert.equal(await english.locator('html').getAttribute('lang'), 'en');
  await audit(english, 'Settings (English)');
  await english.locator('[data-view-target=summary]').click();
  await english.locator('#summary-priorities-title').getByText('Priorities by section').waitFor();
  await english.waitForLoadState('networkidle');
  await audit(english, 'Overview (English)');
  await english.locator('[data-view-target=repertoire]').click();
  await english.locator('#works-heading').getByText('Works').waitFor();
  await english.waitForLoadState('networkidle');
  await audit(english, 'Repertoire (English)');
  // Asking the repertoire (M6, 2026-11-20): a suggested question and a free one; without a key the rules answer both.
  const repertoireQuestions = english.locator('.repertoire-questions');
  await repertoireQuestions.locator('summary').click();
  await repertoireQuestions.getByRole('button', { name: 'Which are the easiest works?' }).click();
  await repertoireQuestions.locator('.work-question-answer').first().waitFor({ timeout: 60000 });
  await english.locator('#repertoire-question').fill('Which works of grade 3 do I have?');
  await repertoireQuestions.getByRole('button', { name: 'Ask', exact: true }).click();
  await repertoireQuestions.locator('.work-question-answer').nth(1).waitFor({ timeout: 60000 });
  await audit(english, 'Repertoire › Ask the repertoire (English)');
  await repertoireQuestions.locator('summary').click();
  await english.locator('.work-open').first().click();
  await english.locator('#work-tab-difficulty').click();
  await english.locator('#work-panel-difficulty').getByText('Grade of the work').waitFor();
  await audit(english, 'Work › Difficulty (English)');
  // The explanation in English too: CI has no AI key, so the demo writes it (2026-10-30).
  await english.locator('#work-explanation').getByRole('button', { name: 'Explain the difficulty' }).click();
  await english.locator('#work-explanation .explanation-summary').getByText(/ is grade \d/).waitFor();
  await audit(english, 'Work › Difficulty › explanation (English)');
  // The musical analysis of the work (2026-11-18), topic by topic: summary, timeline and tables by section.
  await english.locator('#work-tab-analysis').click();
  await english.locator('#musical-analysis .analysis-summary').getByText('Main key').waitFor({ timeout: 60000 });
  await audit(english, 'Work › Analysis (English)');
  // The map of the work (2026-11-20): another section chosen, its sheet, and the tables opened.
  const sections = english.locator('#musical-analysis .work-map-section');
  await sections.nth((await sections.count()) - 1).click();
  assert.equal(await sections.last().getAttribute('aria-pressed'), 'true');
  await english.locator('#musical-analysis .analysis-tables summary').click();
  await english.locator('#analysis-harmony').waitFor();
  await audit(english, 'Work › Analysis › map, sheet and tables (English)');
  // Its commentary topic by topic (2026-11-19): without a key, the demo writes it and says so.
  await english.locator('#musical-analysis').getByRole('button', { name: 'Write the commentary' }).click();
  await english.locator('#analysis-interpretation').waitFor({ timeout: 60000 });
  await audit(english, 'Work › Analysis with its commentary (English)');
  // Asking the work (M6, 2026-11-20): a suggested question and a free one; without a key the rules answer both.
  await english.locator('#work-tab-questions').click();
  await english.locator('#work-panel-questions').getByRole('button', { name: 'Which passages are the hardest?' }).click();
  await english.locator('#work-panel-questions .work-question-answer').first().waitFor({ timeout: 60000 });
  await english.locator('#work-question').fill('When do we rehearse it?');
  await english.locator('#work-panel-questions').getByRole('button', { name: 'Ask', exact: true }).click();
  await english.locator('#work-panel-questions .work-question-answer').nth(1).waitFor({ timeout: 60000 });
  assert.match(await english.locator('#work-panel-questions .work-question-answer').nth(1).innerText(), /rehearsal/);
  await audit(english, 'Work › Ask (English)');
  await english.locator('#work-tab-score').click();
  await english.locator('#embedded-score').getByRole('heading', { name: 'Full score' }).waitFor();
  await english.locator('#full-score-status').getByText('All voices').waitFor({ timeout: 60000 });
  await audit(english, 'Work › Score (English)');
  // The map of the work over the score (2026-11-20).
  await english.locator('#score-analysis-toggle').click();
  await english.locator('#full-score-rendering .score-map').waitFor({ timeout: 60000 });
  await audit(english, 'Work › Score with the map (English)');
  await english.locator('#score-analysis-toggle').click();
  // A PDF from the computer beside the score (2026-11-05): nothing uploaded.
  const chooser = english.locator('.score-compare-input');
  await chooser.setInputFiles({ name: 'not-a-pdf.pdf', mimeType: 'application/pdf', buffer: Buffer.from('<html></html>') });
  await english.locator('.score-compare-error').getByText('is not a PDF').waitFor();
  await chooser.setInputFiles({ name: 'work.pdf', mimeType: 'application/pdf', buffer: Buffer.from('%PDF-1.4\n%%EOF') });
  await english.locator('.score-compare-pdf iframe').waitFor();
  await audit(english, 'Work › Score with its PDF (English)');
  await english.getByRole('button', { name: 'Close the PDF' }).click();
  await english.locator('.score-compare-pdf').waitFor({ state: 'detached' });
  await english.locator('#work-tab-recordings').click();
  await english.locator('#videos-content').getByText('Recordings of').waitFor();
  await audit(english, 'Work › Recordings (English)');
  await english.locator('[data-view-target=band]').click();
  await english.locator('#band-manager-title').getByText('Your bands').waitFor();
  await english.waitForLoadState('networkidle');
  await audit(english, 'My band (English)');
  await english.locator('#new-band').click();
  await english.locator('#band-editor-title').getByText('New band').waitFor();
  await audit(english, 'My band › New band (English)');
  await english.locator('#band-editor').getByRole('button', { name: 'Cancel' }).click();
  await english.locator('[data-view-target=concerts]').click();
  await english.locator('#concerts-upcoming-title').getByText('Upcoming').waitFor();
  await english.waitForLoadState('networkidle');
  await audit(english, 'Concerts (English)');
  await english.locator('#create-concert').click();
  await english.locator('#concert-editor-title').getByText('New concert').waitFor();
  await audit(english, 'Concerts › New concert (English)');
  await english.locator('#concert-editor').getByRole('button', { name: 'Cancel' }).click();
  await english.locator('[data-view-target=rehearsal]').click();
  await english.locator('#saved-rehearsals-title').getByText('Saved rehearsals').waitFor();
  await english.waitForLoadState('networkidle');
  await audit(english, 'Rehearsals (English)');
  await english.locator('#create-rehearsal').click();
  await english.locator('#rehearsal-editor-title').getByText('New rehearsal').waitFor();
  await audit(english, 'Rehearsals › New rehearsal (English)');
  await english.locator('#rehearsal-editor').getByRole('button', { name: 'Cancel' }).click();
  await english.locator('[data-view-target=evaluation]').click();
  await english.locator('[data-view=evaluation] h1').getByText('Ratings').waitFor();
  await english.waitForLoadState('networkidle');
  await audit(english, 'Ratings (English)');
  await english.locator('[data-view-target=repertoire]').click();
  await english.locator('#back-to-list').click();
  await english.locator('#add-work').click();
  await english.locator('#upload-root').getByText('Add work').first().waitFor();
  await english.waitForLoadState('networkidle');
  await audit(english, 'Add work (English)');
  await english.locator('#sign-out').click();
  await english.locator('#login-screen').getByText('Welcome').waitFor();
  await english.reload();
  await english.locator('#login-screen').getByText('Welcome').waitFor();
  await audit(english, 'access screen (English)');
  await english.close();
} finally {
  await browser.close();
}
assert.deepEqual(violations, [], 'WCAG A/AA violations');
