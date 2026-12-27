import jpeg from 'jpeg-js';
import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

// Process after recording so JPEG work does not perturb the page under test.
function reduce(file, width, height) {
  const src = jpeg.decode(readFileSync(file), {
    useTArray: true,
    maxResolutionInMP: 16,
  });
  const scale = Math.min(width / src.width, height / src.height);
  const x0 = Math.floor((width - src.width * scale) / 2);
  const y0 = Math.floor((height - src.height * scale) / 2);
  const dst = Buffer.alloc(width * height * 4, 25);
  for (let y = 0; y < Math.floor(src.height * scale); y++) {
    for (let x = 0; x < Math.floor(src.width * scale); x++) {
      const i = (Math.floor(y / scale) * src.width + Math.floor(x / scale)) * 4;
      const o = ((y + y0) * width + x + x0) * 4;
      for (let k = 0; k < 3; k++) dst[o + k] = src.data[i + k];
    }
  }
  return dst;
}

export function filmstrip(root, frames, events) {
  if (!frames.length) throw new Error('Missing frames');
  const picks = new Set([0, frames.length - 1]);
  const candidates = new Set(picks);
  for (const e of events) {
    if (candidates.size >= 24) break;
    if (
      ![
        'gap',
        'font-loadingdone',
        'layout-shift',
        'transitionstart',
        'transitionend',
        'action',
        'largest-contentful-paint',
      ].includes(e.kind)
    )
      continue;
    const i = frames.findIndex((f) => f.ms >= e.ms);
    if (i < 0) continue;
    for (const n of [i - 1, i])
      if (n >= 0 && candidates.size < 24) candidates.add(n);
  }
  // Sample the whole journey, including motion without corresponding DOM events.
  for (let n = 0; n <= 18; n++)
    candidates.add(Math.round((n * (frames.length - 1)) / 18));
  const portrait = frames[0].height > frames[0].width;
  const w = portrait ? 210 : 384,
    h = portrait ? 420 : 240;
  const tiles = new Map();
  let prev;
  for (const i of [...candidates].sort((a, b) => a - b)) {
    const img = reduce(join(root, frames[i].file), w, h);
    tiles.set(i, img);
    if (prev) {
      let changed = 0;
      for (let j = 0; j < img.length; j += 4) {
        if (
          Math.abs(prev[j] - img[j]) +
            Math.abs(prev[j + 1] - img[j + 1]) +
            Math.abs(prev[j + 2] - img[j + 2]) >
          60
        )
          changed++;
      }
      frames[i].sampleChange = Number((changed / (w * h)).toFixed(5));
    }
    prev = img;
  }
  for (let j = 1; j < 5; j++)
    picks.add([...tiles.keys()][Math.floor((j * tiles.size) / 5)]);
  for (const i of [...candidates].sort(
    (a, b) => (frames[b].sampleChange ?? 0) - (frames[a].sampleChange ?? 0)
  )) {
    if (picks.size >= 12) break;
    picks.add(i);
  }
  const columns = Math.min(4, picks.size),
    width = columns * (w + 3),
    height = Math.ceil(picks.size / columns) * (h + 3);
  const data = Buffer.alloc(width * height * 4, 25);
  const selected = [...picks].sort((a, b) => a - b);
  selected.forEach((i, n) => {
    const img = tiles.get(i),
      x = (n % columns) * (w + 3),
      y = Math.floor(n / columns) * (h + 3);
    for (let row = 0; row < h; row++)
      img.copy(
        data,
        ((y + row) * width + x) * 4,
        row * w * 4,
        (row + 1) * w * 4
      );
  });
  writeFileSync(
    join(root, 'filmstrip.jpg'),
    jpeg.encode({ width, height, data }, 92).data
  );
  return selected.map((i) => ({ file: frames[i].file, ms: frames[i].ms }));
}
