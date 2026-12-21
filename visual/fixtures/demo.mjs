// Loopback-only calibration target. The delays and jank here are intentional.
import http from 'node:http';
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { once } from 'node:events';

const font = readFileSync(
  new URL(
    '../node_modules/@fontsource/roboto-mono/files/roboto-mono-latin-400-normal.woff2',
    import.meta.url
  )
);
const html = `<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Visual audit lab</title>
<style>
@font-face{font-family:Late;src:url(/late.woff2);font-display:swap}
body{margin:0;background:#edf2f0;color:#143633;font:18px system-ui}
main{max-width:42rem;margin:6vh auto;padding:0 6vw 120vh}
header{font-weight:bold;letter-spacing:.08em}
h1{font:400 clamp(32px,6vw,58px)/1.1 Late,serif;max-width:15ch}
button{background:#114c41;color:white;border:none;border-radius:8px;padding:15px;font:inherit}
button:hover{background:#226756}
#notice{background:#f9ca66}
#panel{opacity:0;transform:translateY(40px);transition:all .6s;background:white;padding:24px}
#panel.open{opacity:1;transform:none}
@media(prefers-reduced-motion:reduce){#panel{transition:none}}
@media(prefers-color-scheme:dark){body{background:#112b26;color:white}#notice,#panel{color:#143633}}
</style>
<main><header>VISUAL AUDIT LAB</header><div id="notice"></div>
<h1>A late arrival</h1><p>This local page intentionally moves during loading.</p>
<button type="button" aria-expanded="false" aria-controls="panel">Show details</button>
<section id="panel">The panel slides into place.</section></main>
<script>
setTimeout(()=>{const banner=document.querySelector('#notice');banner.textContent='A delayed banner';banner.style.padding='36px 12px'},450);
setTimeout(()=>{const end=performance.now()+105;while(performance.now()<end){}},720);
const button=document.querySelector('button');
button.onclick=()=>{const shown=document.querySelector('#panel').classList.toggle('open');button.setAttribute('aria-expanded',String(shown))};
</script></html>`;

export async function startLab(port = 0) {
  const server = http.createServer((req, res) => {
    if (req.url === '/late.woff2') {
      res.writeHead(200, {
        'Content-Type': 'font/woff2',
        'Cache-Control': 'max-age=600',
      });
      setTimeout(() => res.end(font), 1050);
    } else if (req.url === '/') {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end(html);
    } else res.writeHead(404).end();
  });
  server.listen(port, '127.0.0.1');
  await once(server, 'listening');
  return { url: 'http://127.0.0.1:' + server.address().port + '/', server };
}
if (
  process.argv[1] &&
  import.meta.url === pathToFileURL(process.argv[1]).href
) {
  console.log((await startLab()).url);
}
