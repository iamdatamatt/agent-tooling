import { viewer } from './viewer.mjs';
import { chromium } from 'playwright';
import fs from 'node:fs';
import path from 'node:path';
import { randomUUID } from 'node:crypto';
import { pathToFileURL } from 'node:url';
import { createRoot, validate } from './plan.mjs';
import { observe, summarize } from './metrics.mjs';
import { filmstrip } from './filmstrip.mjs';

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const numbered = (i) => String(i).padStart(5, '0');
const traffic = () => ({
  failedRequests: 0,
  blocked: 0,
  dependencies: [],
  httpErrors: 0,
  pageErrors: 0,
});

// External data reads are a separate opt-in from loading static assets.
export function permitsDependency(plan, url, method, kind) {
  if (
    url.protocol !== 'https:' ||
    url.username ||
    url.password ||
    !['GET', 'HEAD', 'OPTIONS'].includes(method)
  )
    return false;
  if (kind === 'fetch' || kind === 'xhr')
    return plan.dataOrigins.includes(url.origin);
  return (
    [
      'image',
      'font',
      'stylesheet',
      'media',
      'script',
      'manifest',
      'texttrack',
    ].includes(kind) && plan.assetOrigins.includes(url.origin)
  );
}

// Isolated mode intercepts each network hop, including redirects. This is additional
// protection for reviewed plans, not a sandbox for untrusted URLs or actions.
async function guard(page, plan, report, attached) {
  let session;
  const origin = new URL(plan.url).origin;

  let loading = false;
  let failure;
  let expected = plan.url;
  let verifiedFixture = false;
  let normalizing = false;
  // Permit only specifically named loopback reads after the document
  // identifies itself as a synthetic fixture. Never enable on shared Chrome.
  if (plan.fixtureReadPaths) {
    page.on('response', (r) => {
      if (r.request().isNavigationRequest() && r.frame() === page.mainFrame()) {
        verifiedFixture =
          r.ok() && r.headers()['x-audit-fixture'] === 'synthetic';
        if (!verifiedFixture) failure = 'unverified fixture';
      }
    });
  }
  // A priming request may finish (or be cancelled) during the measured reload.
  let current = report.priming ?? report;
  const startedIn = new WeakMap();
  // Keep only plan positions and browser resource classes. Do not persist URLs.
  function record(counts, url, kind, event) {
    const data = ['fetch', 'xhr'].includes(kind);
    // CDP can label a Playwright fetch as XHR when interception pauses it.
    if (data) kind = 'fetch/xhr';
    const index = (data ? plan.dataOrigins : plan.assetOrigins).indexOf(
      url.origin
    );
    const source =
      url.origin === origin
        ? 'site'
        : index < 0
          ? 'other'
          : (data ? 'data-' : 'asset-') + (index + 1);
    let row = counts.dependencies.find(
      (r) => r.source === source && r.kind === kind
    );
    if (!row) {
      row = {
        source,
        kind,
        requests: 0,
        blocked: 0,
        responses: 0,
        httpErrors: 0,
        failed: 0,
      };
      counts.dependencies.push(row);
    }
    row[event]++;
  }
  function observeRequest(request, event) {
    const counts = startedIn.get(request) ?? current;
    record(counts, new URL(request.url()), request.resourceType(), event);
    return counts;
  }
  page.on('request', (request) => {
    startedIn.set(request, current);
    observeRequest(request, 'requests');
  });
  function permitted(method, address, kind, main) {
    const url = new URL(address);
    const doc = kind === 'document';
    const local = url.origin === origin;
    const dependency = permitsDependency(plan, url, method, kind);
    const initial = loading && address === plan.url.split('#')[0];
    const syntheticRead =
      verifiedFixture &&
      local &&
      method === 'POST' &&
      ['fetch', 'xhr'].includes(kind) &&
      plan.fixtureReadPaths.includes(url.pathname);
    const allowed =
      (['GET', 'HEAD', 'OPTIONS'].includes(method) || syntheticRead) &&
      (doc ? main && initial : local || dependency) &&
      !url.username &&
      !url.password;
    if (!allowed) {
      current.blocked++;
      record(current, url, kind, 'blocked');
      if (doc && main) failure = 'navigation';
    }
    return allowed;
  }
  const intercept = async (route) => {
    const req = route.request();
    try {
      let main = true;
      if (req.isNavigationRequest()) main = req.frame() === page.mainFrame();
      if (permitted(req.method(), req.url(), req.resourceType(), main))
        await route.continue();
      else await route.abort('blockedbyclient');
    } catch {
      failure = 'interception';
      await route.abort().catch(() => {});
    }
  };
  if (attached) {
    // Extension connections own the existing target session. Use ordinary
    // Playwright routing instead of attaching a second debugger to the tab.
    if (await page.evaluate(() => !!navigator.serviceWorker?.controller))
      throw new Error('Controlled by service worker');
    await page.route('**/*', intercept);
    report.networkGuard = 'page routing (does not intercept redirected hops)';
  } else {
    session = await page.context().newCDPSession(page);
    const mainId = (await session.send('Page.getFrameTree')).frameTree.frame.id;
    session.on(
      'Fetch.requestPaused',
      async ({ requestId, request, resourceType, frameId }) => {
        try {
          if (
            permitted(
              request.method,
              request.url,
              resourceType.toLowerCase(),
              !frameId || frameId === mainId
            )
          )
            await session.send('Fetch.continueRequest', { requestId });
          else
            await session.send('Fetch.failRequest', {
              requestId,
              errorReason: 'BlockedByClient',
            });
        } catch {
          failure = 'interception';
        }
      }
    );
    await session.send('Network.enable');
    await session.send('Fetch.enable', {
      patterns: [{ urlPattern: '*', requestStage: 'Request' }],
    });
    if (plan.slow)
      await session.send('Network.emulateNetworkConditions', {
        offline: false,
        latency: 150,
        downloadThroughput: 200000,
        uploadThroughput: 90000,
      });
    report.networkGuard = 'isolated interception';
    await page.routeWebSocket('**/*', (ws) => {
      current.blocked++;
      void ws.close().catch(() => {});
    });
  }
  page.on('popup', () => {
    failure = 'popup';
  });
  page.on('download', (download) => {
    failure = 'download';
    void download.cancel().catch(() => {});
  });
  page.on('response', (r) => {
    const counts = observeRequest(r.request(), 'responses');
    if (r.status() >= 400) {
      counts.httpErrors++;
      observeRequest(r.request(), 'httpErrors');
    }
  });
  page.on('requestfailed', (request) => {
    const counts = observeRequest(request, 'failed');
    counts.failedRequests++;
  });
  page.on('pageerror', () => current.pageErrors++);
  page.on('framenavigated', (f) => {
    if (f !== page.mainFrame() || f.url() === expected) return;
    if (normalizing && verifiedFixture && !failure && !attached) {
      normalizing = false;
      const target = new URL(f.url());
      const keys = [...target.searchParams.keys()];
      target.search = '';
      if (
        target.href === plan.url &&
        keys.length === plan.fixtureQueryKeys.length &&
        plan.fixtureQueryKeys.every((k) => keys.includes(k))
      ) {
        expected = f.url();
        return;
      }
    }
    failure = 'target changed';
  });
  return {
    violated: () => !!failure,
    expect(path) {
      expected = origin + path;
      return expected;
    },
    check() {
      if (failure || page.url() !== expected) throw new Error('Unexpected page');
    },
    async checkIdentity() {
      this.check();
      if (!attached) return;
      const prompts = page.locator(
        'input[type=password]:visible,input[autocomplete=one-time-code]:visible'
      );
      if (await prompts.count()) throw new Error('Sign-in required');
      this.check();
    },
    settled() {
      normalizing = false;
    },
    async load(reload) {
      if (reload) current = report;
      normalizing = !!plan.fixtureQueryKeys;
      loading = true;
      verifiedFixture = false;
      try {
        const options = { timeout: 25000, waitUntil: 'domcontentloaded' };
        const r = reload
          ? await page.reload(options)
          : await page.goto(plan.url, options);
        if (!r || !r.ok() || (plan.fixtureReadPaths && !verifiedFixture))
          throw new Error('Page failed');
        this.check();
      } finally {
        loading = false;
      }
    },
    async release() {
      if (attached) return page.unroute('**/*', intercept).catch(() => {});
      await session.send('Fetch.disable').catch(() => {});
      await session.detach().catch(() => {});
    },
  };
}

async function act(page, a, scope) {
  switch (a.type) {
    case 'wait':
      return sleep(a.ms);
    case 'key':
      return page.keyboard.press(a.key);
    case 'scroll': {
      const steps = Math.max(1, Math.ceil(Math.abs(a.y) / 80));
      for (let i = 0; i < steps; i++) {
        await page.mouse.wheel(0, a.y / steps);
        await sleep(35);
      }
      return;
    }
    case 'hover':
      return page.locator(a.selector).hover();
    case 'click': {
      const el = page.locator(a.selector);
      const destination = a.to ? new URL(a.to, page.url()).href : page.url();
      const unsafe = await el.evaluate((node, destination) => {
        const control = node.closest('button,input,a,[role=button],summary');
        if (!control || control.closest('form,[contenteditable=true]'))
          return true;
        if (control.tagName === 'A')
          return (
            (control.target && control.target !== '_self') ||
            control.hasAttribute('download') ||
            control.hasAttribute('ping') ||
            control.href !== destination
          );
        return control.tagName === 'INPUT';
      }, destination);
      if (unsafe) throw new Error('Unsafe click target');
      await scope.checkIdentity();
      if (a.to) scope.expect(a.to);
      await el.click();
      if (a.to)
        await page.waitForURL(destination, {
          waitUntil: 'commit',
          timeout: 3000,
        });
      scope.check();
      return;
    }
  }
}

// Size and preferences for the recorder's own Chrome tab, set before it loads.
export async function emulate(page, plan) {
  if (plan.width)
    await page.setViewportSize({ width: plan.width, height: plan.height });
  if ('theme' in plan || 'reducedMotion' in plan)
    await page.emulateMedia({
      ...('theme' in plan ? { colorScheme: plan.theme } : {}),
      ...('reducedMotion' in plan
        ? { reducedMotion: plan.reducedMotion ? 'reduce' : 'no-preference' }
        : {}),
    });
}

// Evidence must match the plan, so a setting that did not take stops the run.
export async function verifyEmulation(page, plan) {
  const seen = await page.evaluate(() => ({
    width: innerWidth,
    height: innerHeight,
    theme: matchMedia('(prefers-color-scheme: dark)').matches
      ? 'dark'
      : 'light',
    reducedMotion: matchMedia('(prefers-reduced-motion: reduce)').matches,
  }));
  for (const key of Object.keys(seen))
    if (key in plan && plan[key] !== seen[key])
      throw new Error('Emulation not applied');
  return seen;
}

export async function run(raw, out, attached = false, auto = false) {
  const plan = validate(raw, attached);
  if (
    attached &&
    !auto &&
    ['width', 'theme', 'reducedMotion'].some((key) => key in raw)
  )
    throw new Error('Size and preferences need a new tab');
  let automatic;
  if (auto) {
    if (!attached || 'reload' in raw)
      throw new Error('Automatic mode needs a new tab');
    automatic = (await import('./auto-env.cjs')).default;
    const allowed = automatic.loadOrigins();
    if (
      ![
        new URL(plan.url).origin,
        ...plan.assetOrigins,
        ...plan.dataOrigins,
      ].every((origin) => allowed.includes(origin))
    )
      throw new Error('Origin excluded');
  }
  createRoot(out);
  const startedAt = Date.now();
  const report = {
    generator: 'visual-review/v1',
    version: 1,
    startedAt: new Date(startedAt).toISOString(),
    expiresAt: new Date(startedAt + 7 * 86400000).toISOString(),
    mode: auto
      ? 'automatic Chrome'
      : attached
        ? plan.reload
          ? 'attached reload'
          : 'attached existing'
        : plan.warm
          ? 'primed'
          : 'fresh',
    slow: !!plan.slow,
    requestedFps: plan.fps,
    missedSnapshots: 0,
    ...traffic(),
    ...(plan.warm ? { priming: traffic() } : {}),
    actions: [],
    frames: [],
    screenshots: [],
    complete: false,
  };
  const save = () =>
    fs.writeFileSync(
      path.join(out, 'report.json'),
      JSON.stringify(report, null, 2) + '\n'
    );
  save();
  const key = '__visual_' + randomUUID().replaceAll('-', '');
  let browser,
    page,
    scope,
    init,
    manualObserver,
    capturing = false,
    start,
    stage = 'browser launch',
    frameError = false,
    bytes = 0;
  const elapsed = () => Date.now() - start;
  const images = [];
  function writeImage(file, data) {
    // Even a failed write can leave a partial image on disk.
    const target = path.join(out, file);
    images.push(target);
    fs.writeFileSync(target, data);
  }
  const snapshot = async () => {
    await scope.checkIdentity();
    const file = 'screenshots/' + numbered(report.screenshots.length) + '.png';
    // Playwright can wait for fonts. Keep the cast running and measure this delay.
    const startMs = elapsed();
    try {
      const png = await page.screenshot({ animations: 'allow', timeout: 2000 });
      scope.check();
      writeImage(file, png);
      report.screenshots.push({ file, startMs, ms: elapsed() });
    } catch (error) {
      if (error.name !== 'TimeoutError') throw error;
      report.missedSnapshots++;
      scope.check();
    }
  };
  try {
    if (attached) {
      stage = auto
        ? 'automatic extension connection'
        : 'manual extension connection';
      browser = await chromium.connectOverCDP(
        'extension://chrome/' + encodeURIComponent(plan.profile),
        {
          noDefaults: true,
          timeout: auto ? 30000 : 180000,
          headers: {
            ...(auto
              ? { 'x-playwright-extension-token': automatic.credential() }
              : {}),
            'x-playwright-extension-client-name': 'Visual review',
            'x-playwright-extension-tab-group': 'false',
          },
        }
      );
      stage = 'selected tab check';
      const selected = browser.contexts().flatMap((c) => c.pages());
      if (
        selected.length !== 1 ||
        selected[0].url() !== (auto ? 'about:blank' : plan.url)
      )
        throw new Error('Select one exact tab');
      page = selected[0];
    } else {
      browser = await chromium.launch();
      page = await browser.newPage({
        viewport: { width: plan.width, height: plan.height },
        hasTouch: plan.mobile,
        isMobile: plan.mobile,
        colorScheme: plan.theme,
        reducedMotion: plan.reducedMotion ? 'reduce' : 'no-preference',
        serviceWorkers: 'block',
        acceptDownloads: false,
      });
    }
    report.browser = browser.version();
    page.setDefaultTimeout(6000);
    stage = 'request guard';
    scope = await guard(page, plan, report, attached);
    if (plan.warm) {
      stage = 'cache priming';
      await scope.load(false);
      await page.waitForLoadState('load', { timeout: 20000 });
      await sleep(plan.settleMs);
    }
    if (auto) {
      stage = 'size and preferences';
      await emulate(page, plan);
    }
    stage = 'observer';
    const size = attached
      ? await page.evaluate(() => ({ width: innerWidth, height: innerHeight }))
      : { width: plan.width, height: plan.height };
    if (
      size.width < 1 ||
      size.height < 1 ||
      size.width * size.height > 16000000
    )
      throw new Error('Viewport out of bounds');
    start = Date.now();
    const config = { origin: new URL(plan.url).origin, key, started: start };
    if (auto || !attached || plan.reload)
      init = await page.addInitScript(observe, config);
    else manualObserver = await page.evaluateHandle(observe, config);
    stage = 'screencast';
    await page.screencast.start({
      path: path.join(out, 'recording.webm'),
      size,
      quality: 90,
      fps: plan.fps,
      onFrame({ data, timestamp, viewportWidth, viewportHeight }) {
        if (frameError || scope.violated()) return;
        bytes += data.length;
        if (bytes > 300 * 1024 * 1024 || report.frames.length >= 3000) {
          frameError = true;
          return;
        }
        const file = 'frames/' + numbered(report.frames.length) + '.jpg';
        try {
          writeImage(file, data);
          report.frames.push({
            file,
            ms: Math.round(timestamp - start),
            width: viewportWidth,
            height: viewportHeight,
          });
        } catch {
          frameError = true;
        }
      },
    });
    capturing = true;
    stage = 'load';
    if (auto || !attached || plan.reload)
      await scope.load(!auto && (attached || plan.warm));
    if (plan.reload)
      manualObserver = await page.evaluateHandle((k) => window[k], key);
    if (
      attached &&
      (await page.evaluate(() => !!navigator.serviceWorker?.controller))
    )
      throw new Error('Worker');
    if (auto) {
      stage = 'size and preferences';
      report.view = await verifyEmulation(page, plan);
    }

    await sleep(plan.settleMs);
    scope.settled();
    stage = 'initial snapshot';
    await snapshot();
    for (const [i, a] of plan.actions.entries()) {
      stage = 'action ' + (i + 1) + ' (' + a.type + ')';
      await scope.checkIdentity();
      if (frameError || elapsed() > 90000) throw new Error('Capture limit');
      const marker = { kind: 'action', type: a.type, ms: elapsed() };
      report.actions.push(marker);
      await act(page, a, scope);
      marker.endMs = elapsed();
      await sleep(250);
      await snapshot();
    }
    stage = 'final sampling';
    await sleep(350);
    await scope.checkIdentity();
    report.metrics = manualObserver
      ? await manualObserver.evaluate((stop) => stop(true))
      : await page.evaluate((k) => window[k](true), key);
    await manualObserver?.dispose();
    manualObserver = null;
    report.summary = summarize(report.metrics.events);
    report.durationMs = elapsed();
    stage = 'video finalization';
    await page.screencast.stop();
    capturing = false;
    if (frameError || !fs.statSync(path.join(out, 'recording.webm')).size)
      throw new Error('Incomplete video');
    scope.check();
    await init?.dispose();
    init = null;
    await scope.checkIdentity();
    await scope.release();
    if (auto) await page.close();
    await browser.close();
    browser = null;
    // Compositors may skip unchanged frames. Never infer continuous coverage from fps.
    const times = [0, ...report.frames.map((f) => f.ms), report.durationMs];
    report.frameGaps = times
      .slice(1)
      .flatMap((end, i) =>
        end - times[i] > 200 ? [{ startMs: times[i], endMs: end }] : []
      );
    stage = 'filmstrip';
    report.filmstrip = filmstrip(out, report.frames, [
      ...report.frameGaps.flatMap(({ startMs, endMs }) => [
        { kind: 'gap', ms: startMs },
        { kind: 'gap', ms: endMs },
      ]),
      ...report.metrics.events,
      ...report.actions,
    ]);
    fs.writeFileSync(path.join(out, 'index.html'), viewer(report));
    report.complete = true;
  } catch {
    report.failedStage = stage;
    throw new Error('Visual review stopped during ' + stage);
  } finally {
    if (capturing) await page.screencast.stop().catch(() => {});
    if (browser) {
      await init?.dispose().catch(() => {});
      // A handle survives an SPA route change but cannot run in a new document.
      if (manualObserver) {
        await manualObserver.evaluate((stop) => stop(false)).catch(() => {});
        await manualObserver.dispose().catch(() => {});
      }
      if (scope) await scope.release();
      if (auto && page) await page.close().catch(() => {});
      await browser.close().catch(() => {});
    }
    if (!report.complete) {
      for (const file of images) fs.rmSync(file, { force: true });
      for (const name of ['filmstrip.jpg', 'recording.webm', 'index.html'])
        fs.rmSync(path.join(out, name), { force: true });
      report.frames = [];
      report.screenshots = [];
    }
    save();
  }
  return report;
}

if (
  process.argv[1] &&
  import.meta.url === pathToFileURL(process.argv[1]).href
) {
  process.umask(0o077);
  const [file, flag, out, ...rest] = process.argv.slice(2);
  try {
    if (
      !file ||
      flag !== '--out' ||
      !out ||
      !['', '--chrome', '--chrome --auto'].includes(rest.join(' '))
    )
      throw new Error('usage');
    const plan = JSON.parse(fs.readFileSync(file, 'utf8'));
    const r = await run(
      plan,
      out,
      rest.includes('--chrome'),
      rest.includes('--auto')
    );
    console.log(
      'Captured',
      r.frames.length,
      'frames and',
      r.screenshots.length,
      'screenshots. Inspect report.json for blocked requests and coverage.'
    );
  } catch (e) {
    console.error(
      e.message?.startsWith('Visual review stopped during ')
        ? e.message
        : 'Check plan, dependencies, exclusions and fresh output path outside repositories.'
    );
    process.exitCode = 1;
  }
}
