// Windows interop can reintroduce Windows variables after a WSL launcher
// clears its own environment. Restrict both runtimes before loading Playwright.
const fs = require('node:fs');
const path = require('node:path');

const keep = new Set(require('./env-keys.json'));
for (const key of Object.keys(process.env)) {
  if (!keep.has(key.toUpperCase())) delete process.env[key];
}

// Keep private origins off command lines and out of synced client settings.
if (path.basename(process.argv[1] || '') === 'cli.js') {
  const file = path.join(__dirname, 'blocked-origins.txt');
  let raw;
  try {
    raw = fs.readFileSync(file, 'utf8');
  } catch (error) {
    if (error.code !== 'ENOENT') throw new Error('Cannot read local browser exclusions.');
  }
  if (raw !== undefined) {
    const origins = raw.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
    for (const origin of origins) {
      if (!URL.canParse(origin) || !/^https?:\/\//.test(origin) ||
          new URL(origin).origin !== origin || /[;*{}]/.test(origin)) {
        throw new Error('Invalid browser exclusion. Use one canonical HTTP(S) origin per line.');
      }
    }
    if (origins.length) process.env.PLAYWRIGHT_MCP_BLOCKED_ORIGINS = origins.join(';');
  }
}
