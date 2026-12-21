// Explicit Windows-only opt-in. Never use this preload for isolated browsers,
// manual sessions, package installation, tests or commands supplied by a page.
require('./safe-env.cjs');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

function origins(file) {
  const lines = fs
    .readFileSync(path.join(__dirname, file), 'utf8')
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
  if (!lines.length) throw new Error('Empty origin list');
  for (const line of lines) {
    const url = new URL(line);
    if (
      url.origin !== line ||
      url.hostname.endsWith('.') ||
      /[;*{}]/.test(line) ||
      !(
        url.protocol === 'https:' ||
        (url.protocol === 'http:' &&
          ['127.0.0.1', 'localhost'].includes(url.hostname)) ||
        (file === 'blocked-origins.txt' && url.protocol === 'http:')
      )
    )
      throw new Error('Invalid origin');
  }
  return lines;
}
function loadOrigins() {
  const allow = origins('auto-origins.txt');
  const excluded = origins('blocked-origins.txt');
  if (allow.some((entry) => excluded.includes(entry)))
    throw new Error('Conflicting origins');
  return allow;
}
function credential() {
  if (process.platform !== 'win32') throw new Error('Windows required');
  const script = `
    $ErrorActionPreference = 'Stop'
    if (-not (Get-Process -Name chrome -ErrorAction SilentlyContinue)) { exit 2 }
    $file = Join-Path $env:LOCALAPPDATA 'VisualReview\\extension.dpapi'
    $secure = ConvertTo-SecureString ([System.IO.File]::ReadAllText($file))
    try {
      $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
      try { [Console]::Out.Write([Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)) }
      finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer) }
    } finally { $secure.Dispose() }`;
  const binary = path.join(
    process.env.SYSTEMROOT,
    'System32',
    'WindowsPowerShell',
    'v1.0',
    'powershell.exe'
  );
  const result = spawnSync(
    binary,
    ['-NoProfile', '-NonInteractive', '-Command', script],
    {
      timeout: 10000,
      windowsHide: true,
      stdio: ['ignore', 'pipe', 'pipe'],
      maxBuffer: 8192,
    }
  );
  try {
    if (
      result.status !== 0 ||
      !result.stdout ||
      result.stdout.length < 16 ||
      result.stdout.length > 1024
    )
      throw new Error('Unavailable');
    return result.stdout.toString();
  } finally {
    result.stdout?.fill(0);
    result.stderr?.fill(0);
  }
}
module.exports = { credential, loadOrigins };
if (
  require.main === module ||
  (path.basename(process.argv[1] || '') === 'cli.js' &&
    process.argv.includes('--extension'))
) {
  try {
    const allowed = loadOrigins();
    if (require.main === module) {
      if (process.argv[2] !== '--status') throw new Error('Use --status');
      credential();
      console.log(
        'Automatic Chrome configured. This does not test attachment.'
      );
    } else {
      process.env.PLAYWRIGHT_MCP_ALLOWED_ORIGINS = allowed.join(';');
      process.env.PLAYWRIGHT_MCP_EXTENSION_TOKEN = credential();
    }
  } catch {
    console.error(
      'Automatic Chrome unavailable. Check open Chrome, local exclusions, allowed origins and Windows setup.'
    );
    process.exitCode = 1;
    if (require.main !== module) process.exit(1);
  }
}
