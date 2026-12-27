import test from 'node:test';
import jpeg from 'jpeg-js';
import assert from 'node:assert/strict';
import fs, {
  mkdtempSync,
  readdirSync,
  rmSync,
  writeFileSync,
  readFileSync,
  statSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { chromium } from 'playwright';
import { validate, createRoot } from './plan.mjs';
import { summarize } from './metrics.mjs';
import { viewer } from './viewer.mjs';
import { filmstrip } from './filmstrip.mjs';
import { startLab } from './fixtures/demo.mjs';
import {
  emulate,
  run,
  permitsDependency,
  verifyEmulation,
} from './audit.mjs';

const origin = 'https://example.org';
test('rejects unsafe origins, secrets, unsupported actions and ambiguous attachment', () => {
  for (const url of [
    'file:///a',
    'http://example.org',
    'https://x:y@example.org',
    'https://example.org/?key=secret',
    'https://example.org./',
    'https://example.org/#token=value',
  ]) {
    assert.throws(() => validate({ url }, false, []));
  }
  for (const overrides of [
    { assetOrigins: [origin] },
    { width: 0 },
    { actions: [{ type: 'fill' }] },
    { theme: 'invalid' },
  ]) {
    assert.throws(() =>
      validate({ url: 'https://example.net/', ...overrides }, false, [origin])
    );
  }
  assert.throws(() => validate({ url: origin }, true, [origin]));
  for (const overrides of [
    { width: 390 },
    { width: 100, height: 844 },
    { theme: 'sepia' },
    { reducedMotion: 'yes' },
    { mobile: true },
    { slow: true },
  ])
    assert.throws(() => validate({ url: origin, ...overrides }, true, []));
  assert.equal('theme' in validate({ url: origin }, true, []), false);
  assert.equal(
    validate(
      { url: origin, width: 390, height: 844, theme: 'light' },
      true,
      []
    ).width,
    390
  );
  assert.throws(() =>
    validate({ url: origin, profile: '../Default' }, true, [])
  );
  assert.equal(
    validate({ url: origin, profile: 'Profile 2' }, true, []).reload,
    false
  );
  assert.throws(() => createRoot(join(import.meta.dirname, 'artifacts')));
});
test('observed layout shift sessions exclude recent input and reset after a gap', () => {
  const events = [
    [5, 0.1],
    [505, 0.2],
    [600, 0.9, true],
    [1505, 0.2],
    [1506, 0.05],
  ].map(([ms, score, recentInput]) => ({
    ms,
    score,
    recentInput,
    kind: 'layout-shift',
  }));
  assert.ok(Math.abs(summarize(events.reverse()).observedCLS - 0.3) < 1e-6);
});
function scratch(t) {
  const root = mkdtempSync(join(tmpdir(), 'visual-test-'));
  t.after(() => rmSync(root, { recursive: true }));
  return join(root, 'out');
}
test('captures load, font swap, motion, layout shifts and scroll, then plays the offline viewer', async (t) => {
  const { url, server } = await startLab();
  t.after(() => server.close());
  const out = scratch(t);
  const r = await run(
    {
      url,
      width: 960,
      height: 640,
      actions: [
        { type: 'hover', selector: 'button' },
        { type: 'click', selector: 'button' },
        { type: 'wait', ms: 700 },
        { type: 'scroll', y: 440 },
        { type: 'key', key: 'Home' },
      ],
    },
    out
  );
  assert.equal(r.complete, true);
  assert.equal(r.screenshots.length, 6);
  assert.ok(r.summary.observedCLS > 0);
  assert.ok(
    r.metrics.events.some((e) => e.kind === 'layout-shift' && e.moves.length)
  );
  for (const kind of [
    'font-loadingdone',
    'longtask',
    'first-contentful-paint',
    'transitionstart',
    'transitionend',
  ]) {
    assert.ok(
      r.metrics.events.some((e) => e.kind === kind),
      kind
    );
  }
  assert.ok(r.frames.length > 4 && r.frames.some((f) => f.sampleChange > 0));
  assert.ok(r.frames.every((f) => Number.isFinite(f.ms)));
  assert.ok(statSync(join(out, 'recording.webm')).size > 1000);
  assert.ok(statSync(join(out, 'filmstrip.jpg')).size > 1000);
  assert.doesNotMatch(
    readFileSync(join(out, 'report.json'), 'utf8'),
    /127\.0\.0\.1|Show details/
  );
  assert.throws(() => createRoot(out));
  const b = await chromium.launch();
  t.after(() => b.close());
  const p = await b.newPage();
  p.setDefaultTimeout(5000);
  await p.goto(pathToFileURL(join(out, 'index.html')).href);
  await p.locator('#next').click();
  assert.equal(await p.locator('#scrub').inputValue(), '1');
  await p.locator('#events button').last().click();
  await p.waitForFunction(
    () => document.querySelector('#picture').naturalWidth > 0
  );
  await p.locator('details summary').nth(1).click();
  const duration = await p.locator('video').evaluate(async (v) => {
    await v.play();
    return v.duration;
  });
  assert.ok(duration > 1);

  const last = r.frames.at(-1).ms;
  const tail = last + 500;
  const html = viewer({
    ...r,
    actions: [{ type: 'tail', ms: tail }],
    frameGaps: [{ startMs: last, endMs: tail }],
  });
  const tailPage = join(out, 'tail.html');
  writeFileSync(tailPage, html);
  await p.goto(pathToFileURL(tailPage).href);
  await p.getByRole('button', { name: tail + ' ms · tail' }).click();
  assert.match(await p.locator('#clock').innerText(), /No frame at or after/);
  assert.match(await p.locator('#metrics').innerText(), /frameGaps/);
  await p.locator('#prev').click();
  assert.doesNotMatch(await p.locator('#clock').innerText(), /No frame/);
});

test('filmstrip stops searching events at capacity and keeps journey samples', (t) => {
  const out = scratch(t);
  createRoot(out);
  const file = 'sample.jpg';
  const image = { width: 1, height: 1, data: Buffer.alloc(4) };
  writeFileSync(join(out, file), jpeg.encode(image).data);
  const frames = Array.from({ length: 60 }, (_, ms) => ({
    file, ms, width: 1, height: 1,
  }));
  // The two endpoints and eleven disjoint pairs fill the event budget.
  const events = Array.from({ length: 11 }, (_, i) => ({
    kind: 'action', ms: i * 2 + 2,
  }));
  const baseline = filmstrip(out, frames, events);
  let extraReads = 0;
  const later = {
    kind: 'action',
    get ms() {
      extraReads++;
      return 50;
    },
  };
  assert.ok(baseline.some((pick) => pick.ms > 22 && pick.ms < 59));
  assert.deepEqual(filmstrip(out, frames, [...events, later]), baseline);
  assert.equal(extraReads, 0);
});
test('size and preferences apply to an open tab, and a mismatch stops the run', async (t) => {
  const { url, server } = await startLab();
  t.after(() => server.close());
  const b = await chromium.launch();
  t.after(() => b.close());
  const p = await b.newPage({ viewport: { width: 1200, height: 800 } });
  const plan = { width: 390, height: 844, theme: 'dark', reducedMotion: true };
  await emulate(p, plan);
  await p.goto(url);
  assert.deepEqual(await verifyEmulation(p, plan), plan);
  await emulate(p, {});
  assert.deepEqual(await verifyEmulation(p, {}), plan);
  await assert.rejects(verifyEmulation(p, { theme: 'light' }));
  await assert.rejects(verifyEmulation(p, { width: 1200 }));
  // The owner's own tab keeps its size and preferences.
  for (const [key, value] of Object.entries(plan))
    await assert.rejects(
      run(
        {
          url,
          [key]: value,
          ...(key === 'width' ? { height: 844 } : {}),
          ...(key === 'height' ? { width: 390 } : {}),
        },
        scratch(t),
        true
      ),
      /need a new tab/
    );
});
test('primed phone honors dark mode and serves a cached resource', async (t) => {
  const { url, server } = await startLab();
  t.after(() => server.close());
  const r = await run(
    {
      url,
      width: 390,
      height: 844,
      mobile: true,
      warm: true,
      theme: 'dark',
      slow: true,
      reducedMotion: true,
    },
    scratch(t)
  );
  assert.equal(r.mode, 'primed');
  assert.deepEqual(r.metrics.viewport, [390, 844]);
  assert.equal(r.metrics.dark, true);
  assert.equal(r.metrics.reducedMotion, true);
  assert.ok(r.metrics.events.some((e) => e.kind === 'resource' && e.cacheHit));
});
test('a warm reload excludes priming requests, failures and blocked traffic', async (t) => {
  let visits = 0;
  const server = createServer((req, res) => {
    if (req.url !== '/') return res.writeHead(503).end();
    res.writeHead(200, { 'Content-Type': 'text/html', 'Cache-Control': 'no-store' });
    res.end(++visits === 1
      ? `<script>
          fetch('/error');
          fetch('/blocked', {method: 'POST'}).catch(() => {});
          throw new Error('priming only');
        </script>`
      : '<p>Reload</p>');
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => server.close());
  const url = 'http://127.0.0.1:' + server.address().port + '/';
  // Replay late network events deterministically at the reload boundary.
  const browser = await chromium.launch();
  t.after(() => browser.close());
  t.mock.method(chromium, 'launch', async () => browser);
  const open = browser.newPage.bind(browser);
  t.mock.method(browser, 'newPage', async (options) => {
    const page = await open(options);
    const late = { url: () => url + 'late', resourceType: () => 'image' };
    const cancelled = { url: () => url + 'cancelled', resourceType: () => 'font' };
    page.once('load', () => {
      page.emit('request', late);
      page.emit('request', cancelled);
    });
    const reload = page.reload.bind(page);
    t.mock.method(page, 'reload', (options) => {
      page.emit('response', { request: () => late, status: () => 503 });
      page.emit('requestfailed', cancelled);
      return reload(options);
    });
    return page;
  });
  const r = await run(
    { url, warm: true, settleMs: 350, width: 480, height: 320 },
    scratch(t)
  );
  assert.equal(visits, 2);
  for (const phase of [r.priming, r]) {
    const doc = phase.dependencies.find((row) => row.kind === 'document');
    assert.equal(doc.requests, 1);
    assert.equal(doc.responses, 1);
  }
  for (const name of ['httpErrors', 'blocked', 'pageErrors', 'failedRequests']) {
    assert.ok(r.priming[name] >= 1, name);
    assert.equal(r[name], 0, name);
  }
  assert.equal(r.priming.dependencies.find((row) => row.kind === 'image').httpErrors, 1);
  assert.equal(r.priming.dependencies.find((row) => row.kind === 'font').failed, 1);
  assert.ok(!r.dependencies.some((row) => ['fetch/xhr', 'image', 'font'].includes(row.kind)));
});
test('blocks a cross-origin redirect before contact, including redirect from a subresource', async (t) => {
  let touched = false;
  const other = createServer((req, res) => {
    touched = true;
    res.end();
  });
  other.listen(0, '127.0.0.1');
  await once(other, 'listening');
  t.after(() => other.close());
  const server = createServer((req, res) => {
    if (req.url === '/')
      return res
        .writeHead(200, { 'Content-Type': 'text/html' })
        .end('<img src="/redirect"><p>Test</p>');
    res
      .writeHead(302, {
        Location: 'http://127.0.0.1:' + other.address().port + '/',
      })
      .end();
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => server.close());
  const url = 'http://127.0.0.1:' + server.address().port + '/';
  const r = await run(
    { url, settleMs: 350, width: 480, height: 320 },
    scratch(t)
  );
  assert.ok(r.blocked >= 1);
  const out = scratch(t);
  await assert.rejects(run({ url: url + 'redirect' }, out));
  assert.equal(touched, false);
  assert.equal(
    JSON.parse(readFileSync(join(out, 'report.json'))).complete,
    false
  );
});
test('denied subframes and broken resources mark coverage gaps without losing the main page', async (t) => {
  let contacted = false;
  const server = createServer((req, res) => {
    if (req.url === '/image') return req.socket.destroy();
    if (req.url === '/embed') contacted = true;
    res
      .writeHead(200, { 'Content-Type': 'text/html' })
      .end('<h1>Page</h1><img src="/image"><iframe src="/embed"></iframe>');
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => server.close());
  const url = 'http://127.0.0.1:' + server.address().port + '/';
  const r = await run(
    { url, settleMs: 400, width: 480, height: 320 },
    scratch(t)
  );
  assert.equal(contacted, false);
  assert.ok(r.complete && r.blocked >= 1 && r.failedRequests >= 1);
  assert.equal(r.metrics.brokenImages, 1);
});
test('an unexpected route or unsafe action discards partial recordings', async (t) => {
  const server = createServer((req, res) =>
    res
      .writeHead(200, { 'Content-Type': 'text/html' })
      .end(
        '<button onclick="history.pushState(null,0,\'/elsewhere\');history.back()">go</button><form><button>submit</button></form>'
      )
  );
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => server.close());
  for (const selector of ['body>button', 'form button']) {
    const url = 'http://127.0.0.1:' + server.address().port + '/';
    const out = scratch(t);
    await assert.rejects(
      run(
        {
          url,
          settleMs: 250,
          width: 480,
          height: 320,
          actions: [{ type: 'click', selector }],
        },
        out
      ),
      /action 1/
    );
    assert.throws(() => statSync(join(out, 'recording.webm')));
    assert.equal(
      JSON.parse(readFileSync(join(out, 'report.json'))).frames.length,
      0
    );
  }
});

import { prune } from './prune.mjs';
import { dirname } from 'node:path';
test('retention cleanup refuses unmarked, unexpired or mixed directories', (t) => {
  const out = scratch(t);
  createRoot(out);
  const root = dirname(out);
  const data = {
    startedAt: new Date(0).toISOString(),
    expiresAt: new Date(7 * 86400000).toISOString(),
  };
  const save = () =>
    writeFileSync(join(out, 'report.json'), JSON.stringify(data));
  save();
  assert.equal(prune(root, true), 0);
  data.generator = 'visual-review/v1';
  save();
  assert.equal(prune(root, true, 500), 0);
  writeFileSync(join(out, 'frames/00000.jpg'), 'test');
  writeFileSync(join(out, 'unrelated'), 'test');
  assert.equal(prune(root, true), 0);
  rmSync(join(out, 'unrelated'));
  assert.equal(prune(root), 1);
  assert.equal(prune(root, true), 1);
  assert.equal(prune(root), 0);
});
test('automatic access requires explicit Chrome mode and forbids reload', async (t) => {
  const raw = { url: origin };
  const error = /Automatic mode needs a new tab/;
  await assert.rejects(run(raw, scratch(t), false, true), error);
  await assert.rejects(run({ ...raw, reload: true }, scratch(t), true, true), error);
});

async function mockAutomatic(t, pages) {
  // Keep the extension, local allowlist and saved credential out of the suite.
  t.mock.method(fs, 'readFileSync', (file, ...args) => {
    if (String(file).endsWith('blocked-origins.txt')) return 'https://blocked.invalid';
    if (String(file).endsWith('auto-origins.txt')) return origin;
    return readFileSync(file, ...args);
  });
  const automatic = (await import('./auto-env.cjs')).default;
  const credential = t.mock.method(automatic, 'credential', () => 'synthetic');
  const version = t.mock.fn(() => 'synthetic');
  const connect = t.mock.method(chromium, 'connectOverCDP', async () => ({
    contexts: () => [{ pages: () => pages }],
    version,
    close: async () => {},
  }));
  return { credential, connect, version };
}

test('automatic mode rejects unlisted destinations before reading credentials', async (t) => {
  const { credential, connect } = await mockAutomatic(t, []);
  const denied = 'https://unlisted.invalid';
  for (const change of [
    { url: denied },
    { assetOrigins: [denied] },
    { dataOrigins: [denied] },
  ]) {
    await assert.rejects(
      run({ url: origin, ...change }, scratch(t), true, true),
      /Origin excluded/
    );
  }
  assert.equal(credential.mock.callCount(), 0);
  assert.equal(connect.mock.callCount(), 0);
});

test('automatic mode rejects an existing tab or multiple blank tabs', async (t) => {
  const pages = [];
  const { connect, version } = await mockAutomatic(t, pages);
  for (const urls of [[origin + '/'], ['about:blank', 'about:blank']]) {
    pages.length = 0;
    for (const url of urls) pages.push({ url: () => url });
    await assert.rejects(
      run({ url: origin }, scratch(t), true, true),
      /Visual review stopped during selected tab check/
    );
  }
  assert.equal(connect.mock.callCount(), 2);
  assert.equal(version.mock.callCount(), 0);
});

// Exercise the recorder's manual branch using an isolated loopback page.
async function manualLab(t) {
  const server = createServer((req, res) => {
    res.writeHead(200, { 'Content-Type': 'text/html' });
    res.end(`<button onclick="
      window.observed = Object.keys(window).some(k => k.startsWith('__visual_'));
      history.pushState(null, '', '/unexpected')
    ">Go</button>
      <input type="password" hidden>`);
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => server.close());
  const browser = await chromium.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 480, height: 320 } });
  const url = 'http://127.0.0.1:' + server.address().port + '/';
  await page.goto(url);
  t.mock.method(chromium, 'connectOverCDP', async () => ({
    contexts: () => browser.contexts(),
    version: () => browser.version(),
    close: async () => {}, // Disconnect without closing the owner's page.
  }));
  return { page, plan: { url, settleMs: 250 } };
}

function assertDiscarded(out) {
  const report = JSON.parse(readFileSync(join(out, 'report.json')));
  assert.equal(report.complete, false);
  assert.deepEqual(report.frames, []);
  assert.deepEqual(report.screenshots, []);
  assert.deepEqual(readdirSync(join(out, 'frames')), []);
  assert.deepEqual(readdirSync(join(out, 'screenshots')), []);
  assert.ok(!fs.existsSync(join(out, 'recording.webm')));
}

for (const delay of [0, 100]) {
  test('manual capture stops on a prompt before ' + (delay ? 'completion' : 'an action'), async (t) => {
    const { page, plan } = await manualLab(t);
    const screenshot = page.screenshot.bind(page);
    t.mock.method(page, 'screenshot', async (options) => {
      const png = await screenshot(options);
      await page.evaluate((ms) => {
        const show = () => { document.querySelector('input').hidden = false; };
        if (ms) setTimeout(show, ms);
        else show();
      }, delay);
      return png;
    });
    if (!delay) plan.actions = [{ type: 'key', key: 'Tab' }];
    const press = t.mock.method(page.keyboard, 'press');
    const out = scratch(t);
    await assert.rejects(
      run(plan, out, true),
      delay ? /final sampling/ : /action 1/
    );
    assert.equal(press.mock.callCount(), 0);
    assert.equal(await page.locator('input').isVisible(), true);
    assertDiscarded(out);
  });
}

for (const reload of [false, true]) {
  test('manual SPA rejection detaches the observer, reload=' + reload, async (t) => {
    const { page, plan } = await manualLab(t);
    const out = scratch(t);
    const actions = [{ type: 'click', selector: 'button' }];
    await assert.rejects(run({ ...plan, reload, actions }, out, true), /action 1/);
    assert.equal(page.isClosed(), false);
    assert.equal(page.url(), plan.url + 'unexpected');
    assert.equal(await page.evaluate(() => window.observed), true);
    assert.deepEqual(
      await page.evaluate(() => Object.keys(window).filter((k) => k.startsWith('__visual_'))),
      []
    );
    assertDiscarded(out);
  });
}

for (const ext of ['.jpg', '.png']) {
  test('failed capture deletes a partial ' + ext, async (t) => {
    const { page, plan } = await manualLab(t);
    const out = scratch(t);
    let injected = false;
    t.mock.method(fs, 'writeFileSync', (file, data, ...args) => {
      if (String(file).startsWith(out) && String(file).endsWith(ext)) {
        injected = true;
        writeFileSync(file, data.subarray(0, 16));
        throw new Error('Synthetic write failure');
      }
      return writeFileSync(file, data, ...args);
    });
    await assert.rejects(
      run(plan, out, true),
      ext === '.jpg' ? /video finalization/ : /initial snapshot/
    );
    assert.equal(injected, true);
    assert.equal(page.isClosed(), false);
    assertDiscarded(out);
  });
}

test('records reviewed SPA transitions, rejects foreign or ambiguous destinations', async (t) => {
  for (const to of [
    '//example.org',
    'https://example.org',
    '/../a',
    '/a?b',
    '/a#x=y',
    '/a\\b',
  ]) {
    assert.throws(() =>
      validate(
        { url: origin, actions: [{ type: 'click', selector: 'button', to }] },
        false,
        []
      )
    );
  }
  const server = createServer((req, res) =>
    res
      .writeHead(200, { 'Content-Type': 'text/html' })
      .end(
        '<a href="/next" onclick="event.preventDefault();history.pushState(null,0,this.href)">More</a><button onclick="location.hash=\'details\'">details</button>'
      )
  );
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => server.close());
  const url = 'http://127.0.0.1:' + server.address().port + '/';
  const out = scratch(t);
  const r = await run(
    {
      url,
      settleMs: 250,
      width: 480,
      height: 320,
      actions: [
        { type: 'click', selector: 'a', to: '/next' },
        { type: 'click', selector: 'button', to: '/next#details' },
      ],
    },
    out
  );
  assert.equal(r.screenshots.length, 3);
  assert.doesNotMatch(readFileSync(join(out, 'report.json'), 'utf8'), /\/next/);
});
test('POST reads need an explicit path on a marked, isolated loopback fixture', async (t) => {
  const fixtureReadPaths = ['/report'];
  assert.throws(() => validate({ url: origin, fixtureReadPaths }, false, []));
  assert.throws(() =>
    validate({ url: 'http://127.0.0.1:1234/', fixtureReadPaths }, true, [])
  );
  const received = [];
  const server = createServer((req, res) => {
    if (req.method === 'POST') {
      received.push(req.url);
      return res.end('ok');
    }
    res
      .writeHead(200, {
        'Content-Type': 'text/html',
        ...(req.url === '/' ? { 'X-Audit-Fixture': 'synthetic' } : {}),
      })
      .end(
        '<h1>Report</h1><script>for(const url of ["/report?period=day","/other"])fetch(url,{method:"POST"}).catch(()=>{})</script>'
      );
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => server.close());
  const url = 'http://127.0.0.1:' + server.address().port + '/';
  const plan = { url, settleMs: 250, width: 480, height: 320 };
  await run(plan, scratch(t));
  await assert.rejects(
    run({ ...plan, url: url + 'unmarked', fixtureReadPaths }, scratch(t))
  );
  assert.deepEqual(received, []);
  const r = await run({ ...plan, fixtureReadPaths }, scratch(t));
  assert.deepEqual(received, ['/report?period=day']);
  assert.ok(r.blocked > 0);
});

test('only an isolated marked fixture can normalize startup query keys once', async (t) => {
  const server = createServer((req, res) => {
    res.writeHead(200, {
      'Content-Type': 'text/html',
      ...(req.url === '/unmarked' ? {} : { 'X-Audit-Fixture': 'synthetic' }),
    }).end(`<h1>Test</h1><script>
      history.replaceState(null,'','?tab=fixtureValue');
      if(location.pathname==='/again') history.replaceState(null,'','?tab=second');
    </script>`);
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => server.close());
  const url = 'http://127.0.0.1:' + server.address().port + '/';
  const plan = {
    url,
    fixtureReadPaths: ['/report'],
    fixtureQueryKeys: ['tab'],
    settleMs: 300,
    width: 480,
    height: 320,
  };
  for (const changes of [
    { warm: true },
    { url: origin },
    { fixtureQueryKeys: ['tab', 'tab'] },
    { assetOrigins: ['https://example.org'] },
  ])
    assert.throws(() => validate({ ...plan, ...changes }, false, []));
  assert.throws(() => validate(plan, true, []));
  const result = await run(plan, scratch(t));
  assert.doesNotMatch(JSON.stringify(result), /fixtureValue/);
  assert.ok(Array.isArray(result.frameGaps));
  for (const changes of [
    { url: url + 'unmarked' },
    { url: url + 'again' },
    { fixtureQueryKeys: ['other'] },
  ])
    await assert.rejects(run({ ...plan, ...changes }, scratch(t)));
});

test('keeps read-only data dependencies separate from static assets and navigation', () => {
  const url = 'https://example.net/';
  const tile = new URL(origin + '/tile/1/2');
  const plan = validate({ url, dataOrigins: [origin] }, true, []);
  for (const kind of ['fetch', 'xhr']) {
    for (const method of ['GET', 'HEAD', 'OPTIONS'])
      assert.equal(permitsDependency(plan, tile, method, kind), true);
    for (const method of ['POST', 'PUT', 'DELETE', 'PATCH'])
      assert.equal(permitsDependency(plan, tile, method, kind), false);
    for (const target of [
      'https://other.example.org',
      'https://user@example.org',
      'http://example.org',
    ])
      assert.equal(
        permitsDependency(plan, new URL(target), 'GET', kind),
        false
      );
  }
  for (const kind of [
    'script',
    'document',
    'websocket',
    'image',
    'eventsource',
  ])
    assert.equal(permitsDependency(plan, tile, 'GET', kind), false);
  const assets = validate({ url, assetOrigins: [origin] }, false, []);
  assert.equal(permitsDependency(assets, tile, 'GET', 'image'), true);
  assert.equal(permitsDependency(assets, tile, 'GET', 'fetch'), false);
  for (const dataOrigins of [
    [origin],
    ['https://*.example.net'],
    ['https://example.net/path'],
    ['http://example.net'],
    origin,
    null,
    Array(21).fill(url),
  ])
    assert.throws(() => validate({ url, dataOrigins }, true, [origin]));
  assert.throws(() =>
    validate(
      {
        url: 'http://127.0.0.1:5555/',
        fixtureReadPaths: ['/data'],
        dataOrigins: [origin],
      },
      false,
      []
    )
  );
});

test('counts denied fetches separately from HTTP errors without keeping URLs', async (t) => {
  const server = createServer((req, res) => {
    if (req.url === '/')
      return res
        .writeHead(200, { 'Content-Type': 'text/html' })
        .end(
          '<script>fetch("https://outside.invalid/private-marker").catch(()=>{});fetch("/missing-marker")</script>'
        );
    res.writeHead(503).end();
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => server.close());
  const out = scratch(t);
  const r = await run(
    { url: 'http://127.0.0.1:' + server.address().port + '/', settleMs: 500 },
    out
  );
  assert.equal(
    r.dependencies.find((x) => x.source === 'other' && x.kind === 'fetch/xhr')
      .blocked,
    1
  );
  assert.equal(
    r.dependencies.find((x) => x.source === 'site' && x.kind === 'fetch/xhr')
      .httpErrors,
    1
  );
  for (const file of ['report.json', 'index.html'])
    assert.doesNotMatch(
      readFileSync(join(out, file), 'utf8'),
      /outside\.invalid|private-marker|missing-marker/
    );
});
