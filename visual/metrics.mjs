// Runs in the document. Only record event times, geometry and counts. No text,
// URLs, input values, selectors, request bodies or user timing labels.
export function observe({ key, origin, started }) {
  if (window.top !== window || location.origin !== origin || window[key])
    return;
  const events = [];
  const offset = performance.timeOrigin - started;
  const time = (ms) => Math.round(offset + ms);
  let dropped = 0;
  const log = (kind, ms, data = {}) => {
    if (ms + offset < 0) return;
    if (events.length >= 2000) {
      dropped++;
      return;
    }
    events.push({ kind, ms: time(ms), ...data });
  };
  const life = new AbortController();
  const observers = [];
  const unsupported = [];
  const rect = (r) => [r.x, r.y, r.width, r.height].map(Math.round);
  for (const type of [
    'paint',
    'largest-contentful-paint',
    'layout-shift',
    'long-animation-frame',
    'longtask',
    'event',
    'resource',
  ]) {
    if (!PerformanceObserver.supportedEntryTypes.includes(type)) {
      unsupported.push(type);
      continue;
    }
    const observer = new PerformanceObserver((list) => {
      for (const e of list.getEntries()) {
        const record = { duration: Math.round(e.duration) };
        if (type === 'resource') {
          if (!['img', 'css', 'link'].includes(e.initiatorType)) continue;
          record.initiator = e.initiatorType;
          record.cacheHit = e.transferSize === 0 && e.decodedBodySize > 0;
        }
        if (type === 'layout-shift') {
          record.score = e.value;
          record.recentInput = e.hadRecentInput;
          record.moves = e.sources.map((s) => ({
            from: rect(s.previousRect),
            to: rect(s.currentRect),
          }));
        }
        if (type === 'largest-contentful-paint') record.area = e.size;
        if (type === 'event' && !e.interactionId) continue;
        log(type === 'paint' ? e.name : type, e.startTime, record);
      }
    });
    observer.observe({
      type,
      buffered: true,
      ...(type === 'event' ? { durationThreshold: 16 } : {}),
    });
    observers.push(observer);
  }
  for (const type of ['loading', 'loadingdone', 'loadingerror']) {
    document.fonts.addEventListener(
      type,
      (e) =>
        log('font-' + type, performance.now(), { count: e.fontfaces.length }),
      { signal: life.signal }
    );
  }
  for (const type of [
    'transitionstart',
    'transitionend',
    'animationstart',
    'animationend',
  ]) {
    document.addEventListener(type, () => log(type, performance.now()), {
      capture: true,
      signal: life.signal,
    });
  }
  window[key] = (collect) => {
    for (const observer of observers) observer.disconnect();
    life.abort();
    delete window[key];
    if (!collect) return;
    const images = [...document.images].filter(
      (i) => i.currentSrc || i.hasAttribute('src')
    );
    return {
      events,
      unsupported,
      dropped,
      readyState: document.readyState,
      pendingImages: images.filter((i) => !i.complete).length,
      brokenImages: images.filter((i) => i.complete && !i.naturalWidth).length,
      navigationMs: Math.round(offset),
      viewport: [innerWidth, innerHeight],
      dpr: devicePixelRatio,
      reducedMotion: matchMedia('(prefers-reduced-motion: reduce)').matches,
      dark: matchMedia('(prefers-color-scheme: dark)').matches,
      fonts: document.fonts.status,
      loadedFaces: [...document.fonts].filter((f) => f.status === 'loaded')
        .length,
    };
  };
  return window[key];
}

// Maximum session sum. Include shifts after input in the timeline but not CLS.
export function summarize(events) {
  let cls = 0,
    value = 0,
    first = -Infinity,
    last = -Infinity,
    lcpMs = null,
    worstEventMs = null;
  for (const e of [...events].sort((a, b) => a.ms - b.ms)) {
    if (e.kind === 'largest-contentful-paint') lcpMs = e.ms;
    if (e.kind === 'event')
      worstEventMs = Math.max(worstEventMs ?? 0, e.duration);
    if (e.kind !== 'layout-shift' || e.recentInput) continue;
    if (e.ms - last >= 1000 || e.ms - first >= 5000) {
      value = 0;
      first = e.ms;
    }
    value += e.score;
    last = e.ms;
    cls = Math.max(cls, value);
  }
  return {
    observedCLS: cls,
    lastLcpAtMs: lcpMs,
    worstObservedInteractionMs: worstEventMs,
  };
}
