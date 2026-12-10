/*
 * AutoYou Web Kit runtime, loaded by every agent website.
 *
 * - Reads where the page runs (AutoYou iOS/Android app, or Safari, Chrome,
 *   Firefox, Edge, Brave...) and how much room it has, and publishes that as
 *   data-ay-* attributes and --ay-* CSS variables, so layouts fit any webview.
 * - Watches the connection: an offline/slow banner, gentler effects on Data
 *   Saver, one retry for reads that failed in transit, and identical reads in
 *   flight at the same time share one request.
 * - Shows work in progress: anything the person started that takes a moment
 *   gets a live card with a timer, upload progress and a clear finish, and job
 *   status a page polls (progress, status) is reflected the same way.
 *
 * A page opts out with <meta name="autoyou-kit" content="off">, or keeps the
 * look but skips the task cards with content="no-tasks".
 */
(function () {
  'use strict';
  if (window.AutoYouKit) return;
  var doc = document;
  var root = doc.documentElement;
  var meta = doc.querySelector('meta[name="autoyou-kit"]');
  var mode = meta ? String(meta.getAttribute('content') || '').toLowerCase() : '';
  if (mode === 'off') return;
  var tasksEnabled = mode.indexOf('no-tasks') === -1;
  var script = doc.currentScript;
  var cssHref = script ? script.getAttribute('data-css') || '' : '';
  var nav = window.navigator || {};
  var ua = String(nav.userAgent || '');
  var now = function () { return (window.performance && performance.now) ? performance.now() : Date.now(); };

  // ------------------------------------------------------------ environment
  function detectHost() {
    var webkitBridge = window.webkit && window.webkit.messageHandlers;
    if (/AutoYou/i.test(ua) && /iPhone|iPad|iPod|Macintosh/.test(ua) && webkitBridge) return 'ios-app';
    if (webkitBridge && /iPhone|iPad|iPod/.test(ua) && !/Safari\//.test(ua)) return 'ios-app';
    if (/AutoYou/i.test(ua) && /Android/.test(ua)) return 'android-app';
    if (/Android/.test(ua) && /; wv\)/.test(ua)) return 'android-app';
    if (/AutoYou/i.test(ua) || /Electron\//.test(ua)) return 'desktop-app';
    return 'browser';
  }
  function detectBrowser() {
    if (nav.brave) return 'brave';
    if (/Edg(A|iOS)?\//.test(ua)) return 'edge';
    if (/OPR\/|Opera/.test(ua)) return 'opera';
    if (/SamsungBrowser\//.test(ua)) return 'samsung';
    if (/Firefox\/|FxiOS\//.test(ua)) return 'firefox';
    if (/CriOS\/|Chrome\//.test(ua)) return 'chrome';
    if (/Safari\//.test(ua) || /AppleWebKit/.test(ua)) return 'safari';
    return 'other';
  }
  function detectOS() {
    if (/iPhone|iPod/.test(ua)) return 'ios';
    if (/iPad/.test(ua) || (/Macintosh/.test(ua) && (nav.maxTouchPoints || 0) > 1)) return 'ipados';
    if (/Android/.test(ua)) return 'android';
    if (/Windows/.test(ua)) return 'windows';
    if (/Mac OS X|Macintosh/.test(ua)) return 'macos';
    if (/CrOS/.test(ua)) return 'chromeos';
    if (/Linux/.test(ua)) return 'linux';
    return 'other';
  }
  var env = {
    host: detectHost(),
    browser: detectBrowser(),
    os: detectOS(),
    embedded: false,
    touch: (nav.maxTouchPoints || 0) > 0 || 'ontouchstart' in window,
  };
  try { env.embedded = window.self !== window.top; } catch (_) { env.embedded = true; }
  root.setAttribute('data-ay-host', env.host);
  root.setAttribute('data-ay-browser', env.browser);
  root.setAttribute('data-ay-os', env.os);
  if (env.embedded) root.setAttribute('data-ay-embedded', '');
  if (env.touch) root.setAttribute('data-ay-touch', '');

  var sizeClass = '';
  var keyboard = 0;
  var measureQueued = false;
  function measure() {
    measureQueued = false;
    var vv = window.visualViewport;
    var w = vv ? vv.width : window.innerWidth;
    var h = vv ? vv.height : window.innerHeight;
    if (!w || !h) return;
    root.style.setProperty('--ay-vh', (h / 100).toFixed(2) + 'px');
    root.style.setProperty('--ay-vw', (w / 100).toFixed(2) + 'px');
    // The on-screen keyboard shrinks the visual viewport, not the layout one.
    var covered = vv ? Math.max(0, window.innerHeight - vv.height - vv.offsetTop) : 0;
    keyboard = covered > 120 ? Math.round(covered) : 0;
    root.style.setProperty('--ay-keyboard', keyboard + 'px');
    if (keyboard) root.setAttribute('data-ay-keyboard', ''); else root.removeAttribute('data-ay-keyboard');
    var next = w < 600 ? 'compact' : w < 1024 ? 'medium' : 'expanded';
    if (next !== sizeClass) {
      sizeClass = next;
      root.setAttribute('data-ay-size', next);
    }
    root.setAttribute('data-ay-orientation', w > h ? 'landscape' : 'portrait');
  }
  function queueMeasure() {
    if (measureQueued) return;
    measureQueued = true;
    (window.requestAnimationFrame || setTimeout)(measure);
  }
  measure();
  window.addEventListener('resize', queueMeasure, { passive: true });
  window.addEventListener('orientationchange', queueMeasure, { passive: true });
  if (window.visualViewport) {
    window.visualViewport.addEventListener('resize', queueMeasure, { passive: true });
    window.visualViewport.addEventListener('scroll', queueMeasure, { passive: true });
  }

  // ------------------------------------------------------------------ theme
  function setTheme(choice) {
    if (choice === 'dark' || choice === 'light') root.setAttribute('data-ay-theme', choice);
    else root.removeAttribute('data-ay-theme');
  }
  try {
    var themed = new URLSearchParams(location.search).get('ay_theme');
    if (themed) setTheme(themed);
  } catch (_) { /* Old browsers: follow the system appearance. */ }
  // A website that switches light/dark itself (data-theme on <html>) leads: the kit's own
  // cards and banners follow it, so they never show a dark card on a light page.
  function followSiteTheme() {
    var site = root.getAttribute('data-theme');
    if (site === 'dark' || site === 'light') root.setAttribute('data-ay-theme', site);
  }
  followSiteTheme();
  if (window.MutationObserver) {
    new MutationObserver(followSiteTheme).observe(root, { attributes: true, attributeFilter: ['data-theme'] });
  }

  // -------------------------------------------------------------- shadow UI
  var hostEl = null;
  var shadow = null;
  var dock = null;
  var banner = null;
  var live = null;
  function ui() {
    if (shadow) return shadow;
    if (!doc.body) return null;
    hostEl = doc.createElement('autoyou-kit');
    hostEl.setAttribute('aria-live', 'off');
    if (!hostEl.attachShadow) return null;
    shadow = hostEl.attachShadow({ mode: 'open' });
    if (cssHref) {
      var link = doc.createElement('link');
      link.rel = 'stylesheet';
      link.href = cssHref;
      shadow.appendChild(link);
    }
    banner = doc.createElement('div');
    banner.className = 'ayk-banner';
    banner.setAttribute('role', 'status');
    shadow.appendChild(banner);
    dock = doc.createElement('div');
    dock.className = 'ayk-dock';
    shadow.appendChild(dock);
    live = doc.createElement('div');
    live.className = 'ayk-sr';
    live.setAttribute('aria-live', 'polite');
    shadow.appendChild(live);
    // Outside <body>, so a page that rebuilds its body keeps the kit.
    root.appendChild(hostEl);
    syncHostAttrs();
    return shadow;
  }
  function announce(text) {
    if (!live) return;
    live.textContent = '';
    setTimeout(function () { live.textContent = text; }, 60);
  }

  // ---------------------------------------------------------------- network
  var netState = 'ok';
  function readNet() {
    if (nav.onLine === false) return 'offline';
    var c = nav.connection || nav.mozConnection || nav.webkitConnection;
    if (c && (c.saveData || c.effectiveType === 'slow-2g' || c.effectiveType === '2g' || (c.rtt && c.rtt > 900))) return 'slow';
    return 'ok';
  }
  function syncHostAttrs() {
    if (hostEl) hostEl.setAttribute('data-net', netState);
  }
  var bannerTimer = 0;
  function showBanner(text, tone, ms) {
    if (!ui()) return;
    clearTimeout(bannerTimer);
    banner.innerHTML = '';
    if (tone !== 'ok') {
      var dot = doc.createElement('span');
      dot.className = 'ayk-dot';
      banner.appendChild(dot);
    }
    banner.appendChild(doc.createTextNode(text));
    if (tone) banner.setAttribute('data-tone', tone); else banner.removeAttribute('data-tone');
    banner.setAttribute('data-show', '');
    if (ms) bannerTimer = setTimeout(function () { banner.removeAttribute('data-show'); }, ms);
  }
  function updateNet() {
    var next = readNet();
    if (next === netState) return;
    var was = netState;
    netState = next;
    root.setAttribute('data-ay-net', next);
    syncHostAttrs();
    if (next === 'offline') showBanner('You’re offline. Reconnecting…', '', 0);
    else if (was === 'offline') showBanner('Back online', 'ok', 2200);
  }
  root.setAttribute('data-ay-net', netState);
  updateNet();
  window.addEventListener('online', updateNet);
  window.addEventListener('offline', updateNet);
  var conn = nav.connection || nav.mozConnection || nav.webkitConnection;
  if (conn && conn.addEventListener) conn.addEventListener('change', updateNet);
  function waitOnline(limitMs) {
    if (nav.onLine !== false) return Promise.resolve();
    return new Promise(function (resolve) {
      var done = function () { window.removeEventListener('online', done); clearTimeout(t); resolve(); };
      var t = setTimeout(done, limitMs);
      window.addEventListener('online', done);
    });
  }

  // ------------------------------------------------------------------ tasks
  var tasks = [];
  var seq = 0;
  var ticker = 0;
  var CHECK = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>';
  var CROSS = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 7l10 10M17 7L7 17"/></svg>';
  function fmtElapsed(ms) {
    var s = Math.max(0, Math.round(ms / 1000));
    if (s < 60) return s + 's';
    var m = Math.floor(s / 60);
    return m + ':' + String(s % 60).padStart(2, '0');
  }
  function tick() {
    var active = false;
    var t = now();
    var list = tasks.slice();
    for (var i = 0; i < list.length; i++) {
      var task = list[i];
      if (task.state !== 'running' || !task.el) continue;
      active = true;
      if (task.progress == null) task.metaEl.textContent = fmtElapsed(t - task.started);
      if (task.expires && t > task.expires) task.remove();
    }
    if (!active) { clearInterval(ticker); ticker = 0; }
  }
  function ensureTicker() {
    if (!ticker) ticker = setInterval(tick, 1000);
  }
  function render(task) {
    if (task.el || !ui()) return;
    var el = doc.createElement('div');
    el.className = 'ayk-task';
    el.setAttribute('role', 'status');
    el.innerHTML = '<span class="ayk-icon"><span class="ayk-spinner"></span></span>' +
      '<span class="ayk-text"><div class="ayk-label"></div><div class="ayk-detail"></div></span>' +
      '<span class="ayk-meta"></span>';
    task.el = el;
    task.iconEl = el.querySelector('.ayk-icon');
    task.labelEl = el.querySelector('.ayk-label');
    task.detailEl = el.querySelector('.ayk-detail');
    task.metaEl = el.querySelector('.ayk-meta');
    dock.appendChild(el);
    // Keep the dock short on a phone: the newest three cards.
    var shown = dock.querySelectorAll('.ayk-task:not([data-leaving])');
    for (var i = 0; i < shown.length - 3; i++) shown[i].style.display = 'none';
    paint(task);
    if (task.announce) announce(task.label);
    ensureTicker();
  }
  function paint(task) {
    if (!task.el) return;
    task.labelEl.textContent = task.label;
    task.detailEl.textContent = task.detail || '';
    task.detailEl.style.display = task.detail ? '' : 'none';
    task.el.setAttribute('data-state', task.state);
    if (task.state === 'running' && task.progress == null) task.el.setAttribute('data-indeterminate', '');
    else task.el.removeAttribute('data-indeterminate');
    var p = task.state === 'running' ? (task.progress == null ? 0 : task.progress) : 1;
    task.el.style.setProperty('--p', String(Math.max(0, Math.min(1, p))));
    if (task.state === 'running') {
      task.metaEl.textContent = task.progress == null ? fmtElapsed(now() - task.started) : Math.round(task.progress * 100) + '%';
    } else {
      task.metaEl.textContent = '';
    }
  }
  function finishTask(task, state, message) {
    if (task.state !== 'running') return;
    clearTimeout(task.showTimer);
    task.state = state;
    if (message) task.detail = message;
    if (!task.el) {
      // Quick work never needed a card, but a failure the person caused still deserves one.
      if (state !== 'failed' || !task.visibleOnFail) { remove(task); return; }
      render(task);
      if (!task.el) { remove(task); return; }
    }
    task.iconEl.innerHTML = state === 'done' ? CHECK : CROSS;
    paint(task);
    announce(state === 'done' ? task.label + ' — done' : task.label + ' — ' + (task.detail || 'didn’t finish'));
    if (state === 'failed') {
      var close = doc.createElement('button');
      close.className = 'ayk-close';
      close.type = 'button';
      close.setAttribute('aria-label', 'Dismiss');
      close.innerHTML = CROSS;
      close.addEventListener('click', function () { remove(task); });
      task.el.appendChild(close);
    }
    setTimeout(function () { remove(task); }, state === 'done' ? 1100 : 5200);
  }
  function remove(task) {
    clearTimeout(task.showTimer);
    var index = tasks.indexOf(task);
    if (index >= 0) tasks.splice(index, 1);
    task.state = task.state === 'running' ? 'removed' : task.state;
    var el = task.el;
    if (!el) return;
    el.setAttribute('data-leaving', '');
    setTimeout(function () {
      if (el.parentNode) el.parentNode.removeChild(el);
      if (!dock) return;
      var hidden = dock.querySelectorAll('.ayk-task[style*="display: none"]');
      if (hidden.length) hidden[hidden.length - 1].style.display = '';
    }, 230);
  }
  /**
   * Starts a task card. Options: detail, progress (0..1), delay (ms before it
   * shows; quick work never flashes a card), key (reuse one card per job).
   */
  function startTask(label, options) {
    options = options || {};
    if (options.key) {
      for (var i = 0; i < tasks.length; i++) {
        if (tasks[i].key === options.key && tasks[i].state === 'running') {
          tasks[i].update(options);
          if (label) tasks[i].update({ label: label });
          return tasks[i];
        }
      }
    }
    var task = {
      id: ++seq,
      key: options.key || '',
      label: String(label || 'Working').slice(0, 80),
      detail: options.detail ? String(options.detail).slice(0, 120) : '',
      progress: typeof options.progress === 'number' ? options.progress : null,
      state: 'running',
      started: now(),
      announce: options.announce !== false,
      visibleOnFail: options.visibleOnFail !== false,
      expires: 0,
      el: null,
    };
    task.update = function (patch) {
      patch = patch || {};
      if (patch.label) task.label = String(patch.label).slice(0, 80);
      if ('detail' in patch) task.detail = patch.detail ? String(patch.detail).slice(0, 120) : '';
      if ('progress' in patch) task.progress = typeof patch.progress === 'number' && isFinite(patch.progress) ? Math.max(0, Math.min(1, patch.progress)) : null;
      if (patch.ttl) task.expires = now() + patch.ttl;
      paint(task);
      return task;
    };
    task.done = function (message) { finishTask(task, 'done', message); return task; };
    task.fail = function (message) { finishTask(task, 'failed', message || 'Couldn’t finish. Try again.'); return task; };
    task.remove = function () { remove(task); };
    if (options.ttl) task.expires = now() + options.ttl;
    tasks.push(task);
    var delay = typeof options.delay === 'number' ? options.delay : 0;
    if (delay > 0) task.showTimer = setTimeout(function () { if (task.state === 'running') render(task); }, delay);
    else render(task);
    return task;
  }
  function track(promise, label, options) {
    var task = startTask(label, Object.assign({ delay: 400 }, options || {}));
    Promise.resolve(promise).then(function () { task.done(); }, function () { task.fail(); });
    return promise;
  }

  var toastTimer = 0;
  function toast(text, options) {
    options = options || {};
    if (!ui()) return;
    var el = doc.createElement('div');
    el.className = 'ayk-toast';
    el.setAttribute('role', options.tone === 'error' ? 'alert' : 'status');
    if (options.tone) el.setAttribute('data-tone', options.tone);
    el.textContent = String(text || '').slice(0, 200);
    dock.appendChild(el);
    clearTimeout(toastTimer);
    setTimeout(function () {
      el.setAttribute('data-leaving', '');
      setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 230);
    }, options.ms || 2600);
  }

  // ------------------------------------------------- request instrumentation
  var lastInteraction = -1e9;
  var lastControl = null;
  function noteInteraction(event) {
    lastInteraction = now();
    var target = event.target;
    lastControl = target && target.closest ? target.closest('[data-ay-task],button,[role="button"],a,input[type="submit"]') : null;
  }
  ['pointerdown', 'keydown', 'submit', 'change', 'drop'].forEach(function (name) {
    window.addEventListener(name, noteInteraction, { capture: true, passive: true });
  });
  var QUIET = /(\/__autoyou\/|\/(events?|stream|poll|long-?poll|subscribe|heartbeat|ping|presence|ws|socket|sse|telemetry|metrics|log)(\/|\?|$)|\/api\/(stream|download|blob|media|thumb|thumbnail)s?\/|\.(png|jpe?g|gif|webp|avif|svg|ico|mp4|webm|mov|mp3|m4a|aac|ogg|wav|woff2?|ttf|css|js|map)(\?|$))/i;
  function sameOrigin(url) {
    try { return new URL(url, location.href).origin === location.origin; } catch (_) { return false; }
  }
  function controlLabel() {
    var el = lastControl;
    if (!el || now() - lastInteraction > 1500) return '';
    var explicit = el.getAttribute('data-ay-task');
    if (explicit) return explicit;
    var text = el.getAttribute('aria-label') || el.getAttribute('title') || el.value || el.textContent || '';
    text = String(text).replace(/\s+/g, ' ').trim();
    if (!text || text.length > 40 || /^[^A-Za-z0-9]+$/.test(text)) return '';
    return text;
  }
  function defaultLabel(method, uploading) {
    if (uploading) return 'Uploading';
    if (method === 'DELETE') return 'Removing';
    if (method === 'PUT' || method === 'PATCH') return 'Saving changes';
    if (method === 'GET' || method === 'HEAD') return 'Loading';
    return 'Working on it';
  }
  function isUpload(body) {
    return !!body && ((typeof FormData !== 'undefined' && body instanceof FormData) ||
      (typeof Blob !== 'undefined' && body instanceof Blob) ||
      (typeof ArrayBuffer !== 'undefined' && (body instanceof ArrayBuffer || ArrayBuffer.isView(body))));
  }
  /** A task card for a request the person started, shown only if it takes a moment. */
  function requestTask(method, url, body) {
    if (!tasksEnabled || !sameOrigin(url) || QUIET.test(String(url))) return null;
    var interactive = now() - lastInteraction < 1500;
    var writes = method !== 'GET' && method !== 'HEAD';
    if (!writes && !interactive) return null;
    var uploading = isUpload(body);
    var label = controlLabel();
    var fallback = defaultLabel(method, uploading);
    return startTask(label || fallback, {
      detail: label && label !== fallback ? fallback + '…' : '',
      delay: uploading ? 250 : 650,
      announce: true,
      visibleOnFail: interactive || writes,
    });
  }

  // Job status a page polls: reflect progress the server reports.
  var peekBudget = 0;
  var peekWindow = 0;
  var RUNNING = /^(queued|pending|waiting|starting|started|running|processing|in[_ -]?progress|working|active|uploading|downloading|transcoding|training|generating|building)$/i;
  var DONE = /^(done|complete|completed|finished|succeeded|success|ok|ready)$/i;
  var FAILED = /^(failed|failure|error|errored|cancell?ed|aborted|stopped)$/i;
  function jobFrom(data) {
    if (!data || typeof data !== 'object' || Array.isArray(data)) return null;
    var candidates = [data, data.job, data.task, data.data, data.result];
    for (var i = 0; i < candidates.length; i++) {
      var c = candidates[i];
      if (!c || typeof c !== 'object' || Array.isArray(c)) continue;
      var id = c.job_id || c.jobId || c.task_id || c.taskId;
      var progress = c.progress != null ? c.progress : c.percent != null ? c.percent : c.pct;
      if (!id && progress != null && c.id) id = c.id;
      if (!id) continue;
      var status = String(c.status || c.state || '').trim();
      if (!status && progress == null) continue;
      var p = Number(progress);
      if (!isFinite(p)) p = null; else if (p > 1.0001) p = p / 100;
      return {
        id: String(id).slice(0, 80),
        status: status,
        progress: p,
        label: c.label || c.title || c.name || c.kind || c.type || '',
        detail: c.message || c.stage || c.step || c.phase || '',
      };
    }
    return null;
  }
  function peekJob(response) {
    if (!tasksEnabled) return;
    var type = response.headers.get('content-type') || '';
    if (type.indexOf('json') === -1) return;
    var size = Number(response.headers.get('content-length') || 0);
    if (size > 65536) return;
    var t = now();
    if (t - peekWindow > 1000) { peekWindow = t; peekBudget = 6; }
    if (peekBudget-- <= 0) return;
    response.clone().json().then(function (data) {
      var job = jobFrom(data);
      if (!job) return;
      var key = 'job:' + job.id;
      var existing = null;
      for (var i = 0; i < tasks.length; i++) if (tasks[i].key === key) existing = tasks[i];
      var running = RUNNING.test(job.status) || (!job.status && job.progress != null && job.progress < 1);
      if (running) {
        var label = job.label ? String(job.label) : 'Working';
        var detail = job.detail ? String(job.detail) : '';
        if (existing) existing.update({ progress: job.progress, detail: detail, ttl: 25000 });
        else startTask(label.charAt(0).toUpperCase() + label.slice(1), { key: key, progress: job.progress, detail: detail, ttl: 25000, announce: false, visibleOnFail: true });
      } else if (existing && DONE.test(job.status)) {
        existing.done(job.detail ? String(job.detail) : '');
      } else if (existing && FAILED.test(job.status)) {
        if (/cancel|abort|stop/i.test(job.status)) existing.remove(); else existing.fail(job.detail ? String(job.detail) : '');
      }
    }, function () {});
  }

  // fetch: shared identical reads, one quiet retry for a read lost in transit, task cards.
  var inflight = Object.create(null);
  var nativeFetch = window.fetch;
  if (typeof nativeFetch === 'function') {
    window.fetch = function (input, init) {
      var request = (typeof Request !== 'undefined' && input instanceof Request) ? input : null;
      var url = request ? request.url : String(input);
      var method = String((init && init.method) || (request && request.method) || 'GET').toUpperCase();
      var body = init && init.body;
      var signal = (init && init.signal) || (request && request.signal);
      var same = sameOrigin(url);
      var self = this;
      var call = function () { return nativeFetch.call(self, input, init); };

      var readOnly = method === 'GET' || method === 'HEAD';
      var cacheMode = (init && init.cache) || '';
      var accept = '';
      try {
        var h = (init && init.headers) || (request && request.headers);
        if (h) accept = (typeof h.get === 'function' ? h.get('accept') : (h.Accept || h.accept)) || '';
      } catch (_) { accept = ''; }
      var shareable = readOnly && same && !request && !signal && !body && cacheMode !== 'no-store' && cacheMode !== 'reload' &&
        /\/api\//.test(url) && String(accept).indexOf('event-stream') === -1;
      var key = shareable ? method + ' ' + new URL(url, location.href).href : '';
      if (key && inflight[key]) {
        return inflight[key].then(function (response) { return response.clone(); });
      }

      var task = requestTask(method, url, body);
      var attempt = 0;
      var run = function () {
        return call().catch(function (error) {
          var aborted = (error && error.name === 'AbortError') || (signal && signal.aborted);
          if (aborted || !readOnly || !same || request || attempt >= 2) throw error;
          attempt++;
          return waitOnline(15000).then(function () {
            return new Promise(function (resolve) { setTimeout(resolve, attempt === 1 ? 500 : 1500); });
          }).then(run);
        });
      };
      var pending = run().then(function (response) {
        if (task) {
          if (response.status >= 500) task.fail('Something went wrong on the computer. Try again.');
          else if (response.status >= 400) task.remove();
          else task.done();
        }
        if (same && response.ok) peekJob(response);
        return response;
      }, function (error) {
        if (task) {
          if (error && error.name === 'AbortError') task.remove();
          else task.fail(nav.onLine === false ? 'You’re offline. Try again when connected.' : 'Couldn’t reach your computer. Try again.');
        }
        throw error;
      });
      if (key) {
        inflight[key] = pending;
        var clear = function () { if (inflight[key] === pending) delete inflight[key]; };
        pending.then(clear, clear);
        return pending.then(function (response) { return response.clone(); });
      }
      return pending;
    };
  }

  // XMLHttpRequest: task cards with real upload progress.
  var XHR = window.XMLHttpRequest;
  if (XHR && XHR.prototype) {
    var open = XHR.prototype.open;
    var send = XHR.prototype.send;
    XHR.prototype.open = function (method, url) {
      this.__ayMethod = String(method || 'GET').toUpperCase();
      this.__ayUrl = String(url || '');
      return open.apply(this, arguments);
    };
    XHR.prototype.send = function (body) {
      var xhr = this;
      var task = xhr.__ayUrl ? requestTask(xhr.__ayMethod, xhr.__ayUrl, body) : null;
      if (task) {
        if (isUpload(body) && xhr.upload) {
          xhr.upload.addEventListener('progress', function (event) {
            if (event.lengthComputable && event.total > 0) task.update({ progress: event.loaded / event.total, detail: Math.round(event.total / 1048576 * 10) / 10 + ' MB' });
          });
        }
        xhr.addEventListener('loadend', function () {
          if (xhr.status === 0) task.fail(nav.onLine === false ? 'You’re offline. Try again when connected.' : 'Couldn’t reach your computer. Try again.');
          else if (xhr.status >= 500) task.fail('Something went wrong on the computer. Try again.');
          else if (xhr.status >= 400) task.remove();
          else task.done();
        });
        xhr.addEventListener('abort', function () { task.remove(); });
      }
      return send.apply(this, arguments);
    };
  }

  // ------------------------------------------------------------- public API
  window.AutoYouKit = {
    version: 1,
    env: env,
    net: function () { return netState; },
    size: function () { return sizeClass; },
    keyboard: function () { return keyboard; },
    task: startTask,
    track: track,
    toast: toast,
    setTheme: setTheme,
  };
  var ready = function () {
    try { window.dispatchEvent(new CustomEvent('autoyoukit:ready', { detail: window.AutoYouKit })); } catch (_) {}
  };
  if (doc.readyState === 'loading') doc.addEventListener('DOMContentLoaded', ready); else ready();
})();
