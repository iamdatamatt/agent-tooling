// All image paths and visible labels come from the recorder. No page HTML,
// custom names, selector strings, or unescaped values enter the review page.
export function viewer(r) {
  const timeline = [...r.actions, ...r.metrics.events].sort(
    (a, b) => a.ms - b.ms
  );
  const json = JSON.stringify({
    frames: r.frames,
    timeline,
    shots: r.screenshots,
    summary: r.summary,
    gaps: {
      frameGaps: r.frameGaps,
      readyState: r.metrics.readyState,
      fonts: r.metrics.fonts,
      pendingImages: r.metrics.pendingImages,
      brokenImages: r.metrics.brokenImages,
      failedRequests: r.failedRequests,
      missedSnapshots: r.missedSnapshots,
      blocked: r.blocked,
      dependencies: r.dependencies,
      httpErrors: r.httpErrors,
      pageErrors: r.pageErrors,
      dropped: r.metrics.dropped,
      unsupported: r.metrics.unsupported,
    },
  }).replaceAll('<', '\\u003c');
  return `<!doctype html><html lang="en"><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self' file:; media-src 'self' file:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Visual review</title>
<style>
*{box-sizing:border-box}body{margin:0;color:#e3ebf4;background:#101820;font:16px system-ui}
main{max-width:1500px;margin:auto;padding:20px}h1{font-size:24px;margin-top:0}
section{display:grid;grid-template-columns:minmax(0,1fr) 325px;gap:18px}
aside{max-height:74vh;overflow:auto}img,video{width:100%;max-height:64vh;object-fit:contain;background:#202e40}
button,a{font:inherit;color:#9ae7dc}button{cursor:pointer;text-align:left;background:#213044;border:1px solid #384860;border-radius:5px;padding:8px}
button:hover,button:focus-visible{color:white;background:#1c5057}aside button{display:block;width:100%;margin-bottom:4px;font-size:14px}
input{width:100%;accent-color:#86efe2}output{padding:8px;font-variant-numeric:tabular-nums}
nav{display:flex;gap:8px;flex-wrap:wrap;margin:10px 0}pre{white-space:pre-wrap}summary{cursor:pointer}details{margin-top:15px}
@media(max-width:820px){section{grid-template-columns:1fr}aside{max-height:32vh}}
</style><main><h1>Visual review</h1><section><div>
<a id="source"><img id="picture" alt="Recorded frame"></a>
<input type="range" id="scrub" min="0" value="0" aria-label="Recorded frame">
<button id="prev">Previous</button> <button id="next">Next</button> <output id="clock"></output>
<nav id="shots" aria-label="Full resolution screenshots"></nav></div>
<aside id="events" aria-label="Events"><strong>Jump to an event</strong></aside></section>
<details open><summary>Observations and gaps</summary><pre id="metrics"></pre><a href="report.json">Full timeline data</a></details>
<details><summary>Play video</summary><video src="recording.webm" preload="none" controls></video></details>
<details><summary>Filmstrip</summary><a href="filmstrip.jpg"><img src="filmstrip.jpg" alt="Selected frames"></a></details></main>
<script>
const data=${json};
const byId=id=>document.getElementById(id), scrub=byId('scrub');
scrub.max=data.frames.length-1;
function show(i){
  scrub.value=i;
  const frame=data.frames[Number(scrub.value)];
  byId('picture').src=byId('source').href=frame.file;
  byId('clock').textContent=frame.ms+' ms · '+(Number(scrub.value)+1)+' / '+data.frames.length;
}
byId('next').onclick=()=>show(Number(scrub.value)+1);
byId('prev').onclick=()=>show(Number(scrub.value)-1);
scrub.oninput=()=>show(scrub.value);
byId('metrics').textContent=JSON.stringify({summary:data.summary,gaps:data.gaps},null,2);
for(const e of data.timeline){
  const b=document.createElement('button');
  b.textContent=e.ms+' ms · '+(e.type||e.kind)+(e.duration?' ('+e.duration+' ms)':'');
  b.onclick=()=>{
    const i=data.frames.findIndex(f=>f.ms>=e.ms);
    show(i<0?scrub.max:i);
    if(i<0) byId('clock').textContent+=' · No frame at or after '+e.ms+' ms. Showing the last earlier frame.';
  };
  byId('events').append(b);
}
for(const shot of data.shots){
  const link=document.createElement('a'); link.href=shot.file;
  link.textContent='PNG '+shot.ms+' ms';byId('shots').append(link);
}
show(0);
</script></html>`;
}
