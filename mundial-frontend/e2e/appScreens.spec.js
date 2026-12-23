import { expect, test } from '@playwright/test';
import { mockApi } from './mockApi.js';
import { INVITE_CODE } from './fixtures.js';

// the logged in app is a chunk of its own (pages/appScreens.js): who waits for
// it, what works without further downloads, and what a failed download does

// any uncaught error in the page fails the test
test.beforeEach(({ page }) => {
  page.on('pageerror', (err) => { throw err; });
});

const chunk = (name) => new RegExp(`/assets/${name}-[^/]+\\.js$`);
const APP = chunk('appScreens');

// holds matching requests back until the returned function is called
async function hold(page, url) {
  let release;
  const wait = new Promise((resolve) => { release = resolve; });
  await page.route(url, async (route) => {
    await wait;
    await route.fallback();
  });
  return release;
}

// urls of the scripts the page asked for
function watchScripts(page) {
  const urls = [];
  page.on('request', (r) => { if (r.url().endsWith('.js')) urls.push(r.url()); });
  return urls;
}

// full document loads: the first visit + every reload (tab switches do not count)
function watchDocuments(page) {
  const count = { value: 0 };
  page.on('request', (r) => { if (r.isNavigationRequest()) count.value += 1; });
  return count;
}

// remembers if the grey page placeholder was on screen, even for one frame
const watchPlaceholder = (page) => page.addInitScript(() => {
  new MutationObserver(() => {
    if (document.querySelector('[aria-label="Ładuję stronę"]')) window.sawPlaceholder = true;
  }).observe(document, { childList: true, subtree: true });
});
const sawPlaceholder = (page) => page.evaluate(() => window.sawPlaceholder === true);

const navLink = (page, name) => page.getByRole('navigation').first().getByRole('link', { name, exact: true });
const heading = (page, name) => page.getByRole('heading', { level: 1, name });
const startScreen = (page) => page.getByRole('region', { name: 'Najbliższy mecz' });
const errorScreen = (page) => page.getByRole('heading', { name: 'Coś poszło nie tak' });

async function logIn(page) {
  await page.getByLabel('Email').fill('bartek@example.com');
  await page.getByLabel('Hasło', { exact: true }).fill('tajne-haslo');
  await page.getByRole('button', { name: 'Zaloguj się' }).click();
}

async function signUp(page) {
  await page.getByLabel('Nick').fill('nowy');
  await page.getByLabel('Email').fill('nowy@example.com');
  await page.getByLabel('Hasło', { exact: true }).fill('tajne-haslo');
  await page.getByRole('button', { name: 'Zarejestruj się' }).click();
}

const invitedLeague = (page) => page.getByRole('heading', { name: 'Biuro' });

test('a visitor\'s first screens do not wait for the logged in app', async ({ page }) => {
  await mockApi(page);
  await watchPlaceholder(page);
  await hold(page, APP);
  const scripts = watchScripts(page);

  for (const [path, title] of [
    ['/', /Masz czutkę\?/],
    [`/join/${INVITE_CODE}`, 'Dołącz do gry!'],
    ['/login', 'czutka'],
  ]) {
    await page.goto(path, { waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('heading', { name: title })).toBeVisible();
    expect(await sawPlaceholder(page), path).toBe(false);
  }
  // they are part of the first download, and the app is fetched ahead
  expect(scripts.filter((url) => chunk('(Landing|Login|Register)').test(url))).toEqual([]);
  expect(scripts.some((url) => APP.test(url))).toBe(true);
});

test('a player\'s screens are asked for at start, one spinner until they are there', async ({ page }) => {
  await mockApi(page, { loggedIn: true });
  await watchPlaceholder(page);
  const releaseApp = await hold(page, APP);
  const releaseMe = await hold(page, (url) => url.pathname === '/api/auth/me');
  const scripts = watchScripts(page);

  await page.goto('/', { waitUntil: 'domcontentloaded' });
  // asked for while the server has not said yet who is here
  await expect.poll(() => scripts.some((url) => APP.test(url))).toBe(true);
  const spinner = page.getByRole('status').filter({ hasText: 'Ładuję…' });
  await spinner.evaluate((el) => { window.firstSpinner = el; });

  releaseMe();
  await page.waitForResponse('**/api/auth/me');
  await page.waitForTimeout(200);
  // the very same spinner, not a second one after it
  expect(await spinner.evaluate((el) => el === window.firstSpinner)).toBe(true);

  releaseApp();
  await expect(startScreen(page)).toBeVisible();
  expect(await sawPlaceholder(page)).toBe(false);
});

test('log in opens the start screen with nothing left to download', async ({ page }) => {
  await mockApi(page);
  await watchPlaceholder(page);
  const scripts = watchScripts(page);
  await page.goto('/login', { waitUntil: 'networkidle' });
  const before = scripts.length;

  await logIn(page);
  await expect(startScreen(page)).toBeVisible();
  expect(await sawPlaceholder(page)).toBe(false);
  expect(scripts.length).toBe(before);
});

// sent before the app's code arrived: the form's own spinner covers the wait
for (const [what, path, send, api, busy, shown] of [
  ['log-in', '/login', logIn, '**/api/auth/login', 'Logowanie…', startScreen],
  ['sign-up', `/join/${INVITE_CODE}`, signUp, '**/api/auth/me', 'Rejestracja…', invitedLeague],
]) {
  test(`a very quick ${what} waits on the button, not on a second spinner`, async ({ page }) => {
    await mockApi(page);
    const release = await hold(page, APP);
    await page.goto(path, { waitUntil: 'domcontentloaded' });
    await expect(page.getByLabel('Email')).toBeVisible();
    const answered = page.waitForResponse(api);
    await send(page);
    await answered;
    await page.waitForTimeout(200);
    await expect(page.getByRole('button', { name: busy })).toBeDisabled();

    release();
    await expect(shown(page)).toBeVisible();
  });
}

test('sign-up from an invite opens the league with nothing left to download', async ({ page }) => {
  await mockApi(page);
  await watchPlaceholder(page);
  const scripts = watchScripts(page);
  await page.goto(`/join/${INVITE_CODE}`, { waitUntil: 'networkidle' });
  const before = scripts.length;

  await signUp(page);
  await expect(invitedLeague(page)).toBeVisible();
  expect(await sawPlaceholder(page)).toBe(false);
  expect(scripts.length).toBe(before);
});

test('once the app has started, the main tabs work offline', async ({ page, context }) => {
  await mockApi(page, { loggedIn: true });
  await watchPlaceholder(page);
  const documents = watchDocuments(page);
  const scripts = watchScripts(page);
  await page.goto('/', { waitUntil: 'networkidle' });
  await expect(startScreen(page)).toBeVisible();
  const before = scripts.length;
  await context.setOffline(true);

  for (const [link, title] of [['Mecze', 'Mecze'], ['Typy', 'Moje typy'], ['Ligi', 'Ligi'], ['Ranking', 'Ranking']]) {
    await navLink(page, link).click();
    await expect(heading(page, title)).toBeVisible();
  }
  await page.getByRole('link', { name: 'Profil i ustawienia' }).click();
  await expect(heading(page, 'Ustawienia')).toBeVisible();
  await navLink(page, 'Start').click();
  await expect(navLink(page, 'Start')).toHaveAttribute('aria-current', 'page');

  expect(await sawPlaceholder(page)).toBe(false);
  expect(scripts.length).toBe(before);
  expect(documents.value).toBe(1);
});

test('a download that failed at start is asked for again, without a reload', async ({ page }) => {
  await mockApi(page);
  const documents = watchDocuments(page);
  let requests = 0;
  await page.route(APP, (route) => {
    requests += 1;
    return requests === 1 ? route.abort('connectionreset') : route.fallback();
  });

  await page.goto('/login', { waitUntil: 'networkidle' });
  expect(requests).toBe(1);
  await logIn(page);
  await expect(startScreen(page)).toBeVisible();
  expect(requests).toBe(2);
  expect(documents.value).toBe(1);
});

// after a deploy: the old files are gone until the page is loaded again
for (const [what, name, path, shown] of [
  ['the app', 'appScreens', '/', startScreen],
  ['a rarely opened page', 'Rules', '/rules', (page) => heading(page, 'Zasady punktacji')],
]) {
  test(`after a deploy, ${what} reloads once and opens`, async ({ page }) => {
    await mockApi(page, { loggedIn: true });
    const documents = watchDocuments(page);
    await page.route(chunk(name), (route) => (documents.value > 1
      ? route.fallback()
      : route.fulfill({ status: 404, body: 'gone' })));

    await page.goto(path);
    await expect(shown(page)).toBeVisible();
    expect(documents.value).toBe(2);
    // the one reload is counted per build, so the next deploy gets its own
    const sw = await (await page.request.get('/sw.js')).text();
    const buildId = sw.match(/const BUILD_ID = '([^']+)'/)[1];
    expect(await page.evaluate(() => Object.keys(sessionStorage))).toContain(`czutka-chunk-reload:${buildId}`);
  });

  test(`${what} still missing: one reload, however slow the server, then the error screen`, async ({ page }) => {
    await page.clock.install();
    await mockApi(page, { loggedIn: true });
    const documents = watchDocuments(page);
    await page.route(chunk(name), (route) => route.fulfill({ status: 404, body: 'gone' }));
    // after the reload the server takes ten minutes to say who is here
    let release;
    const wait = new Promise((resolve) => { release = resolve; });
    await page.route((url) => url.pathname === '/api/auth/me', async (route) => {
      if (documents.value > 1) await wait;
      await route.fallback();
    });

    await page.goto(path, { waitUntil: 'commit' });
    await expect.poll(() => documents.value).toBe(2);
    await page.waitForLoadState('domcontentloaded');
    await page.clock.fastForward('10:00');
    release();

    await expect(errorScreen(page)).toBeVisible();
    await page.waitForTimeout(500);
    expect(documents.value).toBe(2);
  });
}

// before a reload the server is asked: without a good answer the error screen
// shows instead, and the one reload is kept for later
for (const [what, answer] of [
  ['cannot be reached', (route) => route.abort('internetdisconnected')],
  ['answers with an error', (route) => route.fulfill({ status: 503 })],
  ['never answers', () => {}],
]) {
  test(`a server that ${what} gets no reload, which is still there later`, async ({ page }) => {
    await page.clock.install();
    await mockApi(page, { loggedIn: true });
    const documents = watchDocuments(page);
    let down = true;
    let checks = 0;
    await page.route((url) => url.pathname === '/', (route) => {
      if (route.request().method() !== 'HEAD') return route.fallback();
      checks += 1;
      return down ? answer(route) : route.fallback();
    });
    // the file is there only for a third load of the page
    await page.route(chunk('Rules'), (route) => (documents.value > 2
      ? route.fallback()
      : route.fulfill({ status: 404, body: 'gone' })));

    await page.goto('/rules');
    await expect.poll(() => checks).toBe(1);
    await page.clock.fastForward('00:09');
    await expect(errorScreen(page)).toBeVisible();
    await page.waitForTimeout(500);
    expect(documents.value).toBe(1);

    down = false;
    await page.goto('/rules');
    await expect(heading(page, 'Zasady punktacji')).toBeVisible();
    expect(documents.value).toBe(3);
  });
}

test('offline, a page never downloaded shows the error screen and does not reload', async ({ page, context }) => {
  await mockApi(page, { loggedIn: true });
  const documents = watchDocuments(page);
  await page.goto('/settings', { waitUntil: 'networkidle' });
  await context.setOffline(true);

  await page.getByRole('link', { name: 'Zasady punktacji' }).click();
  await expect(errorScreen(page)).toBeVisible();
  await page.waitForTimeout(500);
  expect(documents.value).toBe(1);
});

test('a dead signal the browser does not notice does not reload either', async ({ page }) => {
  await mockApi(page, { loggedIn: true });
  const documents = watchDocuments(page);
  await page.goto('/settings', { waitUntil: 'networkidle' });
  // the browser still says "online", but nothing reaches the server
  await page.route((url) => url.pathname === '/' || chunk('Rules').test(url.href), (route) => route.abort('internetdisconnected'));

  await page.getByRole('link', { name: 'Zasady punktacji' }).click();
  await expect(errorScreen(page)).toBeVisible();
  await page.waitForTimeout(500);
  expect(documents.value).toBe(1);
});

test('with storage blocked a missing file ends on the error screen, without a reload', async ({ page }) => {
  await mockApi(page, { loggedIn: true });
  await page.addInitScript(() => {
    Object.defineProperty(window, 'sessionStorage', {
      get() { throw new DOMException('blocked', 'SecurityError'); },
    });
  });
  const documents = watchDocuments(page);
  await page.route(APP, (route) => route.fulfill({ status: 404, body: 'gone' }));

  await page.goto('/');
  await expect(errorScreen(page)).toBeVisible();
  await page.waitForTimeout(500);
  expect(documents.value).toBe(1);
});
