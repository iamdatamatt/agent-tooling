import fs from 'node:fs';
import path from 'node:path';

function check(ok, field) {
  if (!ok) throw new Error('Invalid ' + field);
}
function exactKeys(value, keys) {
  check(
    value &&
      typeof value === 'object' &&
      !Array.isArray(value) &&
      Object.keys(value).every((key) => keys.includes(key)),
    'option'
  );
}
function integer(value, min, max) {
  check(Number.isInteger(value) && value >= min && value <= max, 'number');
  return value;
}

export function blockedOrigins() {
  let text;
  try {
    text = fs.readFileSync(
      new URL('blocked-origins.txt', import.meta.url),
      'utf8'
    );
  } catch (e) {
    if (e.code === 'ENOENT') return [];
    throw e;
  }
  return text
    .split(/\r?\n/)
    .map((s) => s.trim())
    .filter(Boolean)
    .map((s) => {
      check(new URL(s).origin === s && /^https?:/.test(s), 'origin exclusion');
      return s;
    });
}

export function validate(raw, attached, blocked = blockedOrigins()) {
  exactKeys(raw, [
    'url',
    'actions',
    'assetOrigins',
    'dataOrigins',
    'settleMs',
    'fps',
    'width',
    'height',
    'theme',
    'reducedMotion',
    ...(attached
      ? ['reload', 'profile']
      : [
          'mobile',
          'warm',
          'slow',
          'fixtureReadPaths',
          'fixtureQueryKeys',
        ]),
  ]);
  const plan = {
    actions: [],
    assetOrigins: [],
    dataOrigins: [],
    settleMs: 1500,
    fps: 30,
    ...(attached
      ? { profile: 'Default', reload: false }
      : {
          width: 1440,
          height: 900,
          mobile: false,
          theme: 'light',
          warm: false,
          slow: false,
          reducedMotion: false,
        }),
    ...raw,
  };
  const url = new URL(plan.url);
  check(
    ['https:', 'http:'].includes(url.protocol) &&
      !url.username &&
      !url.password &&
      !url.search &&
      !/[?=&]/.test(url.hash) &&
      !url.hostname.endsWith('.') &&
      !blocked.includes(url.origin),
    'target'
  );
  check(
    url.protocol === 'https:' ||
      ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname),
    'insecure target'
  );
  plan.url = url.href;
  if ('fixtureQueryKeys' in plan) {
    const keys = plan.fixtureQueryKeys;
    check(
      !attached &&
        !plan.warm &&
        plan.fixtureReadPaths &&
        Array.isArray(plan.assetOrigins) &&
        !plan.assetOrigins.length &&
        Array.isArray(plan.dataOrigins) &&
        !plan.dataOrigins.length &&
        Array.isArray(keys) &&
        keys.length > 0 &&
        keys.length <= 8 &&
        new Set(keys).size === keys.length &&
        keys.every(
          (k) =>
            typeof k === 'string' && /^[a-zA-Z][a-zA-Z0-9_-]{0,39}$/.test(k)
        ),
      'fixture query keys'
    );
  }
  if ('fixtureReadPaths' in plan) {
    check(
      !attached &&
        url.hostname === '127.0.0.1' &&
        url.port &&
        Array.isArray(plan.fixtureReadPaths) &&
        plan.fixtureReadPaths.length > 0 &&
        plan.fixtureReadPaths.length <= 20 &&
        plan.fixtureReadPaths.every(
          (p) =>
            typeof p === 'string' &&
            /^\/[a-zA-Z0-9._~/-]+$/.test(p) &&
            !p.includes('//') &&
            new URL(p, url).pathname === p
        ),
      'loopback reads'
    );
  }
  check(
    Array.isArray(plan.assetOrigins) && plan.assetOrigins.length <= 20,
    'asset origins'
  );
  check(
    Array.isArray(plan.dataOrigins) &&
      plan.dataOrigins.length <= 20 &&
      !(plan.fixtureReadPaths && plan.dataOrigins.length),
    'data origins'
  );
  for (const origin of [...plan.assetOrigins, ...plan.dataOrigins]) {
    const asset = new URL(origin);
    check(
      asset.origin === origin &&
        asset.protocol === 'https:' &&
        !/[;*{}]/.test(origin) &&
        !asset.hostname.endsWith('.') &&
        !blocked.includes(origin),
      'dependency origin'
    );
  }
  if (attached) {
    // Unset means the tab keeps its own size and preferences.
    check('width' in plan === 'height' in plan, 'viewport');
    check(
      typeof plan.profile === 'string' &&
        /^(Default|Profile [0-9]+)$/.test(plan.profile),
      'profile'
    );
  }
  if ('width' in plan) {
    integer(plan.width, 280, 3840);
    integer(plan.height, 280, 2160);
  }
  if ('theme' in plan)
    check(['light', 'dark'].includes(plan.theme), 'theme');
  for (const flag of attached
    ? ['reload', ...('reducedMotion' in plan ? ['reducedMotion'] : [])]
    : ['warm', 'slow', 'mobile', 'reducedMotion'])
    check(typeof plan[flag] === 'boolean', 'flag');
  integer(plan.fps, 1, 60);
  integer(plan.settleMs, 250, 15000);
  check(Array.isArray(plan.actions) && plan.actions.length <= 30, 'actions');
  for (const a of plan.actions) {
    switch (a.type) {
      case 'wait':
        exactKeys(a, ['type', 'ms']);
        integer(a.ms, 1, 15000);
        break;
      case 'scroll':
        exactKeys(a, ['type', 'y']);
        integer(a.y, -5000, 5000);
        break;
      case 'hover':
      case 'click':
        exactKeys(
          a,
          a.type === 'click' ? ['type', 'selector', 'to'] : ['type', 'selector']
        );
        if ('to' in a) {
          check(
            typeof a.to === 'string' &&
              /^\/(?!\/)[a-zA-Z0-9._~/-]*(?:#[a-zA-Z0-9._~/-]+)?$/.test(a.to) &&
              new URL(a.to, url).href === url.origin + a.to,
            'same-document destination'
          );
        }
        check(
          typeof a.selector === 'string' &&
            a.selector.length > 0 &&
            a.selector.length <= 500,
          'selector'
        );
        break;
      case 'key':
        exactKeys(a, ['type', 'key']);
        check(
          [
            'Escape',
            'Tab',
            'Shift+Tab',
            'PageDown',
            'PageUp',
            'ArrowDown',
            'ArrowUp',
            'Home',
            'End',
          ].includes(a.key),
          'key'
        );
        break;
      default:
        throw new Error('Unknown action');
    }
  }
  return plan;
}

export function createRoot(out) {
  // Reject the repository, including symlink aliases. Require a fresh leaf.
  let parent = fs.realpathSync(path.dirname(path.resolve(out)));
  while (true) {
    check(!fs.existsSync(path.join(parent, '.git')), 'output in a repository');
    if (parent === path.dirname(parent)) break;
    parent = path.dirname(parent);
  }
  fs.mkdirSync(out, { mode: 0o700 });
  for (const dir of ['screenshots', 'frames'])
    fs.mkdirSync(path.join(out, dir), { mode: 0o700 });
}
