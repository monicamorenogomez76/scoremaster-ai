import assert from 'node:assert/strict';
import test from 'node:test';
import {
  apiFetch, currentUser, onUnauthorized, planPolling, planResult, requestPasswordReset, resendVerification, resetPassword, resetTokenFrom, signIn, signOut,
  verifyEmail, verifyTokenFrom,
} from '../../../frontend/src/api.js';

function fakeServer(routes) {
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, method: options.method || 'GET', headers: new Headers(options.headers), body: options.body });
    const [status, body] = routes[url] || [404, { detail: 'No encontrado' }];
    return new Response(status === 204 ? null : JSON.stringify(body), { status });
  };
  return calls;
}

test('signing in keeps the CSRF token and sends it only on state-changing requests', async () => {
  const calls = fakeServer({
    '/auth/login': [200, { user: { email: 'a@b.org', display_name: 'A' }, csrf_token: 'token-1' }],
    '/analyze': [200, {}], '/works': [200, []],
  });
  assert.deepEqual(await signIn('a@b.org', 'secreta-larga'), { email: 'a@b.org', display_name: 'A' });
  assert.equal(calls[0].headers.get('Content-Type'), 'application/json');
  assert.deepEqual(JSON.parse(calls[0].body), { email: 'a@b.org', password: 'secreta-larga' });

  await apiFetch('/analyze', { method: 'POST', body: new FormData() });
  await apiFetch('/works');
  assert.equal(calls[1].headers.get('X-CSRF-Token'), 'token-1');
  assert.equal(calls[2].headers.get('X-CSRF-Token'), null);
});

test('a failed sign in reports the server message', async () => {
  fakeServer({ '/auth/login': [401, { detail: 'Email o contraseña incorrectos.' }] });
  await assert.rejects(signIn('a@b.org', 'mala'), { message: 'Email o contraseña incorrectos.' });
});

test('the current user comes from the session cookie, or nobody', async () => {
  fakeServer({ '/auth/me': [200, { user: { email: 'a@b.org', display_name: 'A' }, csrf_token: 'token-2' }] });
  assert.equal((await currentUser()).email, 'a@b.org');
  fakeServer({ '/auth/me': [401, { detail: 'Inicia sesión para continuar.' }] });
  assert.equal(await currentUser(), null);
});

test('an expired session notifies the app, and signing out forgets the token', async () => {
  const calls = fakeServer({
    '/auth/me': [200, { user: { email: 'a@b.org', display_name: 'A' }, csrf_token: 'token-3' }],
    '/auth/logout': [204, null], '/analyze': [401, { detail: 'Inicia sesión para continuar.' }],
  });
  await currentUser();
  let expired = 0;
  const stop = onUnauthorized(() => { expired += 1; });
  await apiFetch('/analyze', { method: 'POST' });
  assert.equal(expired, 1);
  stop();

  await signOut();
  assert.equal(calls.at(-1).headers.get('X-CSRF-Token'), 'token-3');
  await apiFetch('/analyze', { method: 'POST' });
  assert.equal(calls.at(-1).headers.get('X-CSRF-Token'), null);
});

test('a recovery link carries its token in the fragment, and using it signs in with a new CSRF token', async () => {
  assert.equal(resetTokenFrom('#reset=abc_DEF-123'), 'abc_DEF-123');
  assert.equal(resetTokenFrom('#repertoire'), '');
  assert.equal(resetTokenFrom(''), '');
  const calls = fakeServer({
    '/auth/password/forgot': [202, { detail: 'Si hay una cuenta con ese email, te hemos enviado un enlace.' }],
    '/auth/password/reset': [200, { user: { email: 'a@b.org', display_name: 'A' }, csrf_token: 'token-4' }],
    '/analyze': [200, {}],
  });
  assert.equal(await requestPasswordReset('a@b.org'), 'Si hay una cuenta con ese email, te hemos enviado un enlace.');
  assert.deepEqual(JSON.parse(calls[0].body), { email: 'a@b.org' });
  assert.equal((await resetPassword('abc', 'otra contraseña larga')).email, 'a@b.org');
  assert.deepEqual(JSON.parse(calls[1].body), { token: 'abc', password: 'otra contraseña larga' });
  await apiFetch('/analyze', { method: 'POST' });
  assert.equal(calls[2].headers.get('X-CSRF-Token'), 'token-4');
});

test('an expired recovery link reports the server message', async () => {
  fakeServer({ '/auth/password/reset': [400, { detail: 'El enlace no es válido o ha caducado. Pide otro.' }] });
  await assert.rejects(resetPassword('abc', 'otra contraseña larga'), { message: 'El enlace no es válido o ha caducado. Pide otro.' });
});

test('every request tells the server the language of the interface', async () => {
  const { setLanguage } = await import('../../../frontend/src/i18n.js');
  const calls = fakeServer({ '/auth/login': [200, { user: { email: 'a@b.org' }, csrf_token: 'x' }], '/works': [200, []],
    '/auth/password/forgot': [202, { detail: 'Sent.' }] });
  setLanguage('en');
  await signIn('a@b.org', 'secreta-larga');
  await apiFetch('/works');
  await requestPasswordReset('a@b.org');
  setLanguage('es');
  await apiFetch('/works');
  assert.deepEqual(calls.map(call => call.headers.get('Accept-Language')), ['en', 'en', 'en', 'es']);
});

test('a confirmation link carries its token in the fragment, and asking for another needs the session', async () => {
  assert.equal(verifyTokenFrom('#verify=abc_DEF-123'), 'abc_DEF-123');
  assert.equal(verifyTokenFrom('#reset=abc'), '');
  const calls = fakeServer({
    '/auth/email/verify': [200, { email_verified: true }],
    '/auth/login': [200, { user: { email: 'a@b.org' }, csrf_token: 'token-5' }],
    '/auth/email/resend': [202, { detail: 'Si el email aún no está confirmado, te hemos enviado otro enlace.' }],
  });
  assert.equal(await verifyEmail('abc'), true);
  assert.deepEqual(JSON.parse(calls[0].body), { token: 'abc' });
  await signIn('a@b.org', 'secreta-larga');
  assert.equal(await resendVerification(), 'Si el email aún no está confirmado, te hemos enviado otro enlace.');
  assert.equal(calls[2].headers.get('X-CSRF-Token'), 'token-5');
});

test('an expired confirmation link reports the server message', async () => {
  fakeServer({ '/auth/email/verify': [400, { detail: 'El enlace no es válido o ha caducado. Pide otro.' }] });
  await assert.rejects(verifyEmail('abc'), { message: 'El enlace no es válido o ha caducado. Pide otro.' });
});

// 2026-11-17: «No se pudo enviar el PDF» and «No se pudo preparar la reproducción» hid what the server said, twice.
test('an answer without a message of the server says its status', async () => {
  const { failureMessage } = await import('../../../frontend/src/api.js');
  assert.equal(await failureMessage(new Response('<html>Bad gateway</html>', { status: 502 }), 'No se pudo enviar el PDF.'),
    'No se pudo enviar el PDF. Respuesta del servidor: 502.');
  assert.equal(await failureMessage(new Response(JSON.stringify({ detail: 'La partitura supera 8 MB.' }), { status: 413 }), 'X.'),
    'La partitura supera 8 MB.');
});

test('a request that never reaches the server says so', async () => {
  globalThis.fetch = async () => { throw new TypeError('Failed to fetch'); };
  await assert.rejects(apiFetch('/works'), { message: 'No se pudo conectar con el servidor. Comprueba la conexión y vuelve a intentarlo.' });
  globalThis.fetch = async () => { throw new DOMException('Cancelado', 'AbortError'); };
  await assert.rejects(apiFetch('/works'), { name: 'AbortError' });
});

// 2026-12-29: proposals and concert plans are calculated in turn outside the request; the app asks until they are done.
test('a plan waits its turn, says how many go before it and returns its result', async () => {
  planPolling.pause = 0;
  const answers = [[202, { id: 'j1', state: 'waiting', ahead: 2 }], [200, { id: 'j1', state: 'running', ahead: 0 }],
    [200, { id: 'j1', state: 'done', ahead: 0, result: { blocks: [1] } }]];
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push([options.method || 'GET', url]);
    const [status, body] = answers.shift();
    return new Response(JSON.stringify(body), { status });
  };
  const seen = [];
  assert.deepEqual(await planResult('/rehearsals/proposal', { method: 'POST' }, 'No se pudo', job => seen.push(job.ahead)), { blocks: [1] });
  assert.deepEqual(seen, [2, 0]);
  assert.deepEqual(calls, [['POST', '/rehearsals/proposal'], ['GET', '/plan-jobs/j1'], ['GET', '/plan-jobs/j1']]);
});

test('a plan that fails gives the reason from the server', async () => {
  planPolling.pause = 0;
  globalThis.fetch = async () => new Response(JSON.stringify({ id: 'j2', state: 'failed', ahead: 0, error: 'Alguna obra del ensayo no existe.' }), { status: 202 });
  await assert.rejects(planResult('/rehearsals/proposal', { method: 'POST' }, 'No se pudo'), { message: 'Alguna obra del ensayo no existe.' });
});
