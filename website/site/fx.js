'use strict';
/* Googli Manager V6 motion engine. No dependencies, no network, CSP-safe (external file, no eval).
   - Scroll scrubbing, parallax, pinned module track, tilt, magnetic buttons, count-ups
   - Hero "wagon wheel" canvas (pauses when hidden / offscreen / reduced motion)
   - Page transitions via the View Transitions API with a plain fallback */
(() => {
  const doc = document, root = doc.documentElement;
  root.classList.add('js');
  const $ = (s, r = doc) => r.querySelector(s), $$ = (s, r = doc) => [...r.querySelectorAll(s)];
  const reduceMQ = matchMedia('(prefers-reduced-motion: reduce)');
  const fineMQ = matchMedia('(hover: hover) and (pointer: fine)');
  const wideMQ = matchMedia('(min-width: 901px)');
  const reduced = () => reduceMQ.matches || root.classList.contains('motionPaused');
  const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
  const lerp = (a, b, t) => a + (b - a) * t;
  const ease = t => 1 - Math.pow(1 - t, 3);
  let landingOn = true;

  /* ---------- count-up ---------- */
  function count(el) {
    const target = Number(el.dataset.count);
    if (!Number.isFinite(target)) return;
    if (el.dataset.counted === String(target)) return;
    el.dataset.counted = String(target);
    if (reduced()) { el.textContent = target.toLocaleString(); return; }
    const t0 = performance.now(), dur = 1100;
    (function step(t) {
      const f = clamp((t - t0) / dur, 0, 1);
      el.textContent = Math.round(target * ease(f)).toLocaleString();
      if (f < 1 && el.isConnected) requestAnimationFrame(step);
    })(t0);
  }

  /* ---------- in-view reveals (charts draw once, counters start once) ---------- */
  let io = null;
  if ('IntersectionObserver' in window) {
    io = new IntersectionObserver(entries => entries.forEach(e => {
      if (!e.isIntersecting) return;
      e.target.classList.add('in');
      $$('[data-count]', e.target).forEach(count);
      if (e.target.matches('[data-count]')) count(e.target);
      io.unobserve(e.target);
    }), { threshold: 0.25 });
    $$('.mcard,.panel,.pcard').forEach(el => io.observe(el));
  } else {
    $$('.mcard,.panel,.pcard').forEach(el => el.classList.add('in'));
  }

  /* ---------- tilt (3D cards) ---------- */
  function tilt(el) {
    const max = Number(el.dataset.tilt) || 8;
    let raf = 0, px = .5, py = .5;
    el.addEventListener('pointermove', e => {
      if (e.pointerType !== 'mouse' || reduced()) return;
      const r = el.getBoundingClientRect();
      px = (e.clientX - r.left) / r.width; py = (e.clientY - r.top) / r.height;
      if (raf) return;
      raf = requestAnimationFrame(() => {
        raf = 0;
        el.style.setProperty('--ry', ((px - .5) * 2 * max).toFixed(2) + 'deg');
        el.style.setProperty('--rx', (-(py - .5) * 2 * max).toFixed(2) + 'deg');
        el.style.setProperty('--rz', '0deg');
        el.style.setProperty('--mx', (px * 100).toFixed(1) + '%');
        el.style.setProperty('--my', (py * 100).toFixed(1) + '%');
      });
    });
    el.addEventListener('pointerleave', () => {
      if (raf) { cancelAnimationFrame(raf); raf = 0; }
      ['--rx', '--ry', '--rz'].forEach(k => el.style.removeProperty(k));
    });
  }
  $$('[data-tilt]').forEach(tilt);

  /* ---------- magnetic buttons + dashboard card spotlight (one shared pointer listener) ---------- */
  const mags = $$('.magnetic').map(el => ({ el, x: 0, y: 0, tx: 0, ty: 0 }));
  let magRaf = 0, lastPtr = null;
  function magLoop() {
    let busy = false;
    for (const m of mags) {
      m.x = lerp(m.x, m.tx, .18); m.y = lerp(m.y, m.ty, .18);
      if (Math.abs(m.x - m.tx) < .05 && Math.abs(m.y - m.ty) < .05) { m.x = m.tx; m.y = m.ty; } else busy = true;
      m.el.style.translate = m.x || m.y ? `${m.x.toFixed(2)}px ${m.y.toFixed(2)}px` : '';
    }
    magRaf = busy ? requestAnimationFrame(magLoop) : 0;
  }
  function magUpdate(e) {
    for (const m of mags) {
      const r = m.el.getBoundingClientRect(), mx = r.left + r.width / 2, my = r.top + r.height / 2;
      const dx = e.clientX - mx, dy = e.clientY - my, near = Math.hypot(dx, dy) < Math.max(r.width, r.height) * .85;
      m.tx = near ? dx * .26 : 0; m.ty = near ? dy * .32 : 0;
    }
    if (!magRaf) magRaf = requestAnimationFrame(magLoop);
  }
  doc.addEventListener('pointermove', e => {
    if (e.pointerType !== 'mouse' || reduced()) return;
    if (landingOn && mags.length) { lastPtr = e; if (!magUpdate.t) magUpdate.t = requestAnimationFrame(() => { magUpdate.t = 0; magUpdate(lastPtr); }); }
    const c = e.target.closest && e.target.closest('#view .card');
    if (c) { const r = c.getBoundingClientRect(); c.style.setProperty('--mx', (e.clientX - r.left) + 'px'); c.style.setProperty('--my', (e.clientY - r.top) + 'px'); }
  }, { passive: true });
  doc.addEventListener('pointerleave', () => { mags.forEach(m => { m.tx = 0; m.ty = 0; }); if (!magRaf) magRaf = requestAnimationFrame(magLoop); });

  /* ---------- scroll: progress, nav, parallax, scrubbed chart, pinned module track ---------- */
  const progress = $('#progress'), nav = $('#topnav'), hero = $('#hero');
  const mod = $('#modules'), rail = $('#rail'), mbar = $('#mbar'), pin = $('#pin');
  const fieldEl = $('#field');
  const lineFig = $('#lineChart'), line = $('#scrubLine'), area = lineFig && $('.area', lineFig), dots = lineFig ? $$('.dots circle', lineFig) : [];
  const speedEls = $$('[data-speed]');
  let pinned = false, dist = 0, ticking = false;

  function layoutModules() {
    if (!landingOn || !mod || !rail) return;
    pinned = !rail.classList.contains('orbitDeck') && wideMQ.matches && !reduced();
    mod.classList.toggle('pinned', pinned);
    if (!pinned) { mod.style.height = ''; rail.style.transform = ''; return; }
    dist = Math.max(0, rail.scrollWidth - pin.clientWidth);
    mod.style.height = Math.round(innerHeight + dist) + 'px';
  }
  function updateModules() {
    if (!pinned) return;
    const r = mod.getBoundingClientRect(), span = Math.max(1, r.height - innerHeight);
    const p = clamp(-r.top / span, 0, 1);
    rail.style.transform = `translate3d(${(-dist * p).toFixed(1)}px,0,0)`;
    mbar.style.transform = `scaleX(${p.toFixed(4)})`;
  }
  function updateLine() {
    if (!line) return;
    const r = lineFig.getBoundingClientRect();
    if (r.bottom < -80 || r.top > innerHeight + 80) return;
    const p = reduced() ? 1 : clamp((innerHeight * .92 - r.top) / (innerHeight * .62), 0, 1);
    line.style.strokeDasharray = '1 1';
    line.style.strokeDashoffset = (1 - p).toFixed(4);
    if (area) area.style.opacity = p.toFixed(3);
    dots.forEach(d => d.classList.toggle('on', Number(d.getAttribute('cx')) / 600 <= p + .001));
  }
  function updateParallax() {
    if (reduced()) { speedEls.forEach(el => { el.style.translate = ''; }); if (fieldEl) fieldEl.style.translate = ''; return; }
    for (const el of speedEls) {
      const pr = el.parentElement.getBoundingClientRect();
      if (pr.bottom < -200 || pr.top > innerHeight + 200) continue;
      const off = pr.top + pr.height / 2 - innerHeight / 2;
      el.style.translate = `0 ${(off * Number(el.dataset.speed)).toFixed(1)}px`;
    }
    if (fieldEl && scrollY < innerHeight * 1.3) fieldEl.style.translate = `0 ${(scrollY * .14).toFixed(1)}px`;
  }
  function frame() {
    if (!landingOn) return;
    const y = scrollY, max = root.scrollHeight - innerHeight;
    if (progress) progress.style.transform = `scaleX(${max > 0 ? clamp(y / max, 0, 1).toFixed(4) : 0})`;
    if (nav) nav.classList.toggle('solid', y > 40);
    updateParallax(); updateModules(); updateLine();
  }
  function onScroll() {
    if (!landingOn || ticking) return;
    ticking = true;
    requestAnimationFrame(() => { ticking = false; frame(); });
  }
  addEventListener('scroll', onScroll, { passive: true });
  let rz = 0;
  addEventListener('resize', () => { clearTimeout(rz); rz = setTimeout(() => { layoutModules(); frame(); }, 120); });
  wideMQ.addEventListener && wideMQ.addEventListener('change', () => { layoutModules(); frame(); });
  reduceMQ.addEventListener && reduceMQ.addEventListener('change', () => { layoutModules(); frame(); });
  // Keyboard users tabbing into an off-screen card: scroll the page so the card slides into view.
  rail && rail.addEventListener('focusin', e => {
    if (!pinned) return;
    pin.scrollLeft = 0;
    const c = e.target.closest('.mcard'); if (!c || dist <= 0) return;
    const want = clamp((c.offsetLeft - innerWidth * .06) / dist, 0, 1);
    const top = mod.getBoundingClientRect().top + scrollY;
    scrollTo({ top: top + want * dist, behavior: 'auto' });
  });

  /* ---------- hero wagon wheel ---------- */
  function Field(canvas) {
    const ctx = canvas.getContext('2d');
    if (!ctx || !hero) return null;
    const bg = doc.createElement('canvas'), bctx = bg.getContext('2d');
    const slots = $$('#slots i'), sbRuns = $('#sbRuns'), sbWk = $('#sbWk'), hint = $('#hint');
    const COL = { 1: '#7fd6b5', 2: '#7fd6b5', 3: '#efe9da', 5: '#ffc857', 4: '#ffc857', 6: '#ff4a42', W: '#ff4a42' };
    const K = { 1: .32, 2: .55, 3: .78, 4: 1, 5: 1.12, 6: 1.24, W: .22 };
    const MIX = [[1, .26], [2, .22], [3, .1], [4, .16], [5, .04], [6, .14], ['W', .08]];
    const shots = [];
    let W = 1, H = 1, dpr = 1, cx = 0, cy = 0, R = 1, ox = 0, oy = 0, pw = 0, ph = 0;
    let aim = null, aimAt = 0, aimPt = null, running = false, visible = true, autoTimer = 0;
    const score = { r: 0, w: 0, b: 0 };

    function size() {
      const r = canvas.getBoundingClientRect();
      W = Math.max(1, r.width); H = Math.max(1, r.height);
      dpr = Math.min(devicePixelRatio || 1, 2);
      canvas.width = bg.width = Math.round(W * dpr);
      canvas.height = bg.height = Math.round(H * dpr);
      if (W < 900) { cx = W * .5; cy = H * .50; R = Math.min(W * .47, H * .46); }
      else { cx = W * .63; cy = H * .52; R = Math.min(W * .31, H * .42); }
      pw = R * .09; ph = R * .38; ox = cx; oy = cy + ph * .42;
      drawBg();
    }
    function drawBg() {
      const c = bctx;
      c.setTransform(dpr, 0, 0, dpr, 0, 0); c.clearRect(0, 0, W, H);
      const g = c.createRadialGradient(cx, cy, R * .1, cx, cy, R * 1.08);
      g.addColorStop(0, 'rgba(26,84,64,.8)'); g.addColorStop(1, 'rgba(14,46,37,.8)');
      c.fillStyle = g; c.beginPath(); c.arc(cx, cy, R * 1.06, 0, 7); c.fill();
      c.save(); c.beginPath(); c.arc(cx, cy, R * 1.06, 0, 7); c.clip();
      c.translate(cx, cy); c.rotate(-.35); c.fillStyle = 'rgba(255,255,255,.035)';
      const bw = R * .2; for (let x = -R * 1.5; x < R * 1.5; x += bw * 2) c.fillRect(x, -R * 1.5, bw, R * 3);
      c.restore();
      c.strokeStyle = 'rgba(239,233,218,.55)'; c.lineWidth = 2; c.beginPath(); c.arc(cx, cy, R, 0, 7); c.stroke();
      c.setLineDash([3, 7]); c.lineWidth = 1.2; c.strokeStyle = 'rgba(239,233,218,.3)';
      c.beginPath(); c.arc(cx, cy, R * .5, 0, 7); c.stroke(); c.setLineDash([]);
      c.fillStyle = 'rgba(214,190,130,.3)'; c.fillRect(cx - pw / 2, cy - ph / 2, pw, ph);
      c.strokeStyle = 'rgba(239,233,218,.65)'; c.lineWidth = 1.2; c.strokeRect(cx - pw / 2, cy - ph / 2, pw, ph);
      c.beginPath();
      for (const y of [cy - ph / 2 + ph * .09, cy + ph / 2 - ph * .09]) { c.moveTo(cx - pw * .9, y); c.lineTo(cx + pw * .9, y); }
      c.stroke();
      c.fillStyle = 'rgba(239,233,218,.9)';
      for (const y of [cy - ph / 2 + ph * .02, cy + ph / 2 - ph * .02]) for (const dx of [-pw * .18, 0, pw * .18]) { c.beginPath(); c.arc(cx + dx, y, 1.4, 0, 7); c.fill(); }
    }
    // distance along a ray from the batter to a circle of radius k*R around the field centre
    function reach(a, k) {
      const dx = Math.cos(a), dy = Math.sin(a), fx = ox - cx, fy = oy - cy, b = fx * dx + fy * dy, c = fx * fx + fy * fy - (k * R) * (k * R);
      return Math.max(8, -b + Math.sqrt(Math.max(0, b * b - c)));
    }
    function pick() { let x = Math.random(), acc = 0; for (const [v, p] of MIX) { acc += p; if (x < acc) return v; } return 1; }
    function gauss() { return (Math.random() + Math.random() + Math.random() - 1.5) / 1.5; }
    function record(r) {
      if (score.w >= 10) { score.r = 0; score.w = 0; score.b = 0; }
      const i = score.b % 6;
      if (i === 0) slots.forEach(s => { s.textContent = ''; delete s.dataset.r; s.classList.remove('has'); });
      const s = slots[i];
      if (s) { s.textContent = r; s.dataset.r = r; s.classList.add('has'); }
      if (r === 'W') score.w++; else score.r += r;
      score.b++;
      if (sbRuns) sbRuns.textContent = score.r;
      if (sbWk) sbWk.textContent = score.w;
    }
    function fire(angle, runs, silent, age) {
      const r = runs == null ? pick() : runs;
      const a = angle == null ? ((aim != null && performance.now() - aimAt < 3000) ? aim + gauss() * .35 : Math.random() * Math.PI * 2) : angle;
      const len = reach(a, K[r]);
      const now = performance.now();
      shots.push({ a, len, r, c: COL[r], t0: now - (age || 0), dur: reduced() ? 1 : (r === 'W' ? 520 : 600 + len * .8), ring: 0 });
      while (shots.length > 34) shots.shift();
      if (!silent) record(r);
      kick();
    }
    function draw(now) {
      ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.clearRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(bg, 0, 0);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.lineCap = 'round';
      for (const s of shots) {
        const t = clamp((now - s.t0) / s.dur, 0, 1), e = ease(t);
        const x = ox + Math.cos(s.a) * s.len * e, y = oy + Math.sin(s.a) * s.len * e;
        const rest = Math.max(.14, .6 - (now - s.t0 - s.dur) / 20000);
        ctx.strokeStyle = s.c; ctx.lineWidth = s.r === 6 ? 2.4 : s.r === 4 ? 2 : 1.4;
        ctx.globalAlpha = t < 1 ? .9 : rest;
        ctx.beginPath(); ctx.moveTo(ox, oy); ctx.lineTo(x, y); ctx.stroke();
        if (t < 1) {
          ctx.globalAlpha = 1; ctx.shadowColor = s.c; ctx.shadowBlur = 16; ctx.fillStyle = '#fff';
          ctx.beginPath(); ctx.arc(x, y, 3.6, 0, 7); ctx.fill(); ctx.shadowBlur = 0;
        } else {
          if (!s.ring) s.ring = now;
          const rt = (now - s.ring) / 700;
          if (rt < 1) {
            ctx.globalAlpha = 1 - rt; ctx.lineWidth = 2;
            ctx.beginPath(); ctx.arc(x, y, 6 + rt * (s.r === 6 ? 36 : s.r === 4 ? 24 : 12), 0, 7); ctx.stroke();
          }
          if (s.r === 'W') {
            ctx.globalAlpha = Math.max(.5, rest + .3); ctx.lineWidth = 2.2; ctx.beginPath();
            ctx.moveTo(x - 6, y - 6); ctx.lineTo(x + 6, y + 6); ctx.moveTo(x + 6, y - 6); ctx.lineTo(x - 6, y + 6); ctx.stroke();
          } else {
            ctx.globalAlpha = Math.min(.9, rest + .25); ctx.fillStyle = s.c;
            ctx.beginPath(); ctx.arc(x, y, s.r === 6 ? 3.6 : 2.4, 0, 7); ctx.fill();
          }
        }
      }
      ctx.globalAlpha = 1;
      if (aim != null && aimPt && now - aimAt < 2500) {
        const d = Math.min(Math.hypot(aimPt.x - ox, aimPt.y - oy), R * 1.15);
        ctx.setLineDash([4, 7]); ctx.lineWidth = 1.2; ctx.strokeStyle = 'rgba(239,233,218,.45)';
        ctx.globalAlpha = clamp(1 - (now - aimAt - 1500) / 1000, 0, 1) * .9;
        ctx.beginPath(); ctx.moveTo(ox, oy); ctx.lineTo(ox + Math.cos(aim) * d, oy + Math.sin(aim) * d); ctx.stroke();
        ctx.setLineDash([]); ctx.beginPath(); ctx.arc(ox, oy, 5, 0, 7); ctx.stroke(); ctx.globalAlpha = 1;
      }
    }
    function busy(now) { return shots.some(s => now - s.t0 < s.dur + 750) || (aim != null && now - aimAt < 2500); }
    function loop(now) {
      draw(now);
      if (busy(now) && visible && landingOn && !doc.hidden) requestAnimationFrame(loop); else running = false;
    }
    function kick() { if (!running && visible && landingOn && !doc.hidden) { running = true; requestAnimationFrame(loop); } }
    function schedule() {
      clearTimeout(autoTimer);
      if (reduced()) return;
      autoTimer = setTimeout(() => { if (visible && landingOn && !doc.hidden) fire(); schedule(); }, 1300 + Math.random() * 900);
    }
    function point(e) {
      const r = canvas.getBoundingClientRect();
      return { x: e.clientX - r.left, y: e.clientY - r.top };
    }
    hero.addEventListener('pointermove', e => {
      if (e.pointerType === 'touch' || reduced()) return;
      const p = point(e); aimPt = p; aim = Math.atan2(p.y - oy, p.x - ox); aimAt = performance.now(); kick();
    }, { passive: true });
    hero.addEventListener('click', e => {
      if (e.target.closest('a,button,.pcard,.floaty') || (e.pointerType === 'mouse' && e.button !== 0)) return;
      const p = point(e); aimPt = p; aim = Math.atan2(p.y - oy, p.x - ox); aimAt = performance.now();
      fire(aim, null);
    });
    if ('IntersectionObserver' in window) new IntersectionObserver(es => { visible = es[0].isIntersecting; if (visible) { draw(performance.now()); kick(); } }, { threshold: 0 }).observe(hero);
    doc.addEventListener('visibilitychange', () => { if (!doc.hidden) kick(); });
    if ('ResizeObserver' in window) new ResizeObserver(() => { size(); draw(performance.now()); kick(); }).observe(canvas);
    addEventListener('resize', () => { size(); draw(performance.now()); });

    size();
    if (hint && !fineMQ.matches) hint.textContent = 'Tap the field to play a shot.';
    for (let i = 0; i < 11; i++) fire(Math.random() * Math.PI * 2, [1, 2, 4, 1, 6, 2, 3, 4, 1, 2, 4][i], true, 2500 + i * 700);
    draw(performance.now());
    requestAnimationFrame(() => canvas.classList.add('on'));
    setTimeout(schedule, 1500);
    return { kick, draw: () => draw(performance.now()), size };
  }
  const field = fieldEl ? Field(fieldEl) : null;

  /* ---------- page transitions ---------- */
  function transition(update, opts = {}) {
    if (reduced() || !doc.startViewTransition) { update(); return Promise.resolve(); }
    if (opts.wipe) {
      root.classList.add('vt-wipe');
      if (opts.origin) { root.style.setProperty('--vx', opts.origin.x + 'px'); root.style.setProperty('--vy', opts.origin.y + 'px'); }
    }
    let t;
    try { t = doc.startViewTransition(() => { update(); }); } catch { update(); root.classList.remove('vt-wipe'); return Promise.resolve(); }
    const done = () => root.classList.remove('vt-wipe');
    t.finished.then(done, done);
    return t.finished.catch(() => {});
  }

  /* ---------- hooks for the dashboard ---------- */
  function enhance(scope) {
    if (!scope) return;
    $$('[data-count]', scope).forEach(count);
    $$('.card', scope).forEach((c, i) => c.style.setProperty('--n', Math.min(i, 7)));
  }
  function setLanding(on) {
    landingOn = !!on;
    if (landingOn) { layoutModules(); frame(); field && field.kick(); }
  }

  window.GMFX = { transition, enhance, setLanding, reduced };
  const boot = () => { layoutModules(); frame(); };
  boot();
  doc.fonts && doc.fonts.ready && doc.fonts.ready.then(() => { boot(); field && (field.size(), field.draw()); });
  addEventListener('load', boot);
})();

/* V7: projected stadium geometry + spatial module deck. No network, no WebGPU requirement. */
(() => {
  const d=document, root=d.documentElement, $=s=>d.querySelector(s);
  const reduced=matchMedia('(prefers-reduced-motion: reduce)'), wide=matchMedia('(min-width: 901px)');
  const pause=$('#motionToggle'), dashPause=$('#dashMotion'), scene=$('#arenaScene'), canvas=$('#arenaCanvas'), landing=$('#landing');
  const clamp=(v,a,b)=>Math.min(b,Math.max(a,v));
  const paused=()=>reduced.matches||root.classList.contains('motionPaused');
  let drawScene=()=>{},wake=()=>{};
  if(scene&&canvas){
    const ctx=canvas.getContext('2d',{alpha:true});
    if(ctx){
      const TAU=Math.PI*2, N=64, rings=[];
      let w=1,h=1,dpr=1,angle=-.53,target=angle,last=0,raf=0,visible=true,drag=null,clock=0;
      const V=(x,y,z)=>[x,y,z];
      const at=(r,y,a)=>V(Math.cos(a)*r,y,Math.sin(a)*r*.80);
      const circle=(r,y,n=N)=>Array.from({length:n},(_,i)=>at(r,y,i*TAU/n));
      // A real three-dimensional mesh: vertical risers, sloped seating tiers and facade panels.
      function band(r0,y0,r1,y1,colors){for(let i=0;i<N;i++){const a=i*TAU/N,b=(i+1)*TAU/N;rings.push({p:[at(r0,y0,a),at(r0,y0,b),at(r1,y1,b),at(r1,y1,a)],color:colors[i%colors.length]});}}
      band(1.00,0,1.05,.14,['#3c5360','#334956']);
      band(1.05,.14,1.14,.14,['#6a7b80','#596e77']);
      for(let i=0;i<5;i++){const r=1.14+i*.075,y=.14+i*.067;band(r,y,r+.055,y+.055,['#344e60','#3b5666','#44616c','#304757']);band(r+.055,y+.055,r+.075,y+.067,['#657a82','#435b6b']);}
      band(1.515,.475,1.56,.49,['#c1a774','#7e7760','#c1a774','#6e7d85']);
      band(1.56,.49,1.56,-.18,['#202f40','#26394b','#293d50','#1b2b3b']);
      band(1.56,-.18,1.50,-.23,['#172531','#202d3d']);
      let sn=0,cs=1,scale=1,cx=0,cy=0;
      function project(p){const [x,y,z]=p;const u=x*cs-z*sn,v=x*sn+z*cs;const depth=v*.79+y*.61,k=4.8/(4.8-depth);return {x:cx+u*scale*k,y:cy+(v*.61-y*.79)*scale*k,d:depth};}
      function path(ps){if(!ps.length)return;ctx.beginPath();ctx.moveTo(ps[0].x,ps[0].y);for(let i=1;i<ps.length;i++)ctx.lineTo(ps[i].x,ps[i].y);ctx.closePath();}
      function poly(points,color,stroke){const ps=points.map(project);path(ps);if(color){ctx.fillStyle=color;ctx.fill();}if(stroke){ctx.strokeStyle=stroke;ctx.lineWidth=.75;ctx.stroke();}}
      function line(points,color,width=1){const ps=points.map(project);ctx.beginPath();ctx.moveTo(ps[0].x,ps[0].y);ps.slice(1).forEach(p=>ctx.lineTo(p.x,p.y));ctx.strokeStyle=color;ctx.lineWidth=width;ctx.stroke();}
      function rect(x,z,dx,dz,y,color){poly([V(x,y,z),V(x+dx,y,z),V(x+dx,y,z+dz),V(x,y,z+dz)],color);}
      const lightAngles=[.27,1.85,3.4,4.98];
      function lamp(a){const b=at(1.47,.36,a),t=at(1.47,1.10,a);line([b,t],'#758b98',1.6);const pp=project(t);const p2=project(at(1.47,1.11,a+.10));const p3=project(at(1.47,1.11,a-.10));ctx.strokeStyle='#b8c9cf';ctx.lineWidth=4;ctx.beginPath();ctx.moveTo(p2.x,p2.y);ctx.lineTo(p3.x,p3.y);ctx.stroke();const glow=ctx.createRadialGradient(pp.x,pp.y,1,pp.x,pp.y,Math.max(10,scale*.18));glow.addColorStop(0,'#fff1c4a8');glow.addColorStop(.15,'#ffe1a73a');glow.addColorStop(1,'#ffe1a700');ctx.fillStyle=glow;ctx.fillRect(pp.x-scale*.18,pp.y-scale*.18,scale*.36,scale*.36);ctx.fillStyle='#fff2d4';ctx.beginPath();ctx.arc(pp.x,pp.y,2.4,0,TAU);ctx.fill();}
      const shots=[{a:-.70,r:1.02,lift:.68},{a:2.45,r:.94,lift:.36},{a:.30,r:.72,lift:.22}];
      function shot(s,phase){const p=[];for(let i=0;i<=32;i++){const t=i/32;p.push(V(Math.cos(s.a)*s.r*t,.025+Math.sin(Math.PI*t)*s.lift, .18+Math.sin(s.a)*s.r*t*.78));}line(p,'#f1cb8450',1.2);const n=clamp(Math.floor(phase*32),0,32);if(n>1)line(p.slice(Math.max(0,n-10),n+1),'#f1cb84cf',2);const b=project(p[n]);const glow=ctx.createRadialGradient(b.x,b.y,0,b.x,b.y,10);glow.addColorStop(0,'#ffdd9a');glow.addColorStop(1,'#ffdd9a00');ctx.fillStyle=glow;ctx.fillRect(b.x-10,b.y-10,20,20);ctx.fillStyle='#fff2d4';ctx.beginPath();ctx.arc(b.x,b.y,2.6,0,TAU);ctx.fill();}
      function draw(t=clock){if(!w||!h)return;sn=Math.sin(angle);cs=Math.cos(angle);scale=Math.min(w/3.85,h/3.10);cx=w*.5;cy=h*.49;ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,w,h);
        const shadow=ctx.createRadialGradient(cx,cy+scale*.35,scale*.23,cx,cy+scale*.35,scale*1.7);shadow.addColorStop(0,'#0008');shadow.addColorStop(1,'#0000');ctx.fillStyle=shadow;ctx.fillRect(0,0,w,h);
        poly(circle(1.50,-.23),'#182a36','#344c5a');
        // Field surface and mowing stripes are clipped to the projected oval.
        poly(circle(1.02,.005),'#265348','#749c8c');ctx.save();path(circle(.99,.012).map(project));ctx.clip();
        for(let i=-5;i<5;i++)rect(i*.21,-1,.21,2,.012,i%2===0?'#315d4f':'#2b5549');ctx.restore();
        line([...circle(.94,.018),at(.94,.018,0)],'#d0e2c4aa',1.4);line([...circle(.46,.02),at(.46,.02,0)],'#d0e2c44f',.8);
        rect(-.11,-.29,.22,.58,.024,'#b2a07b');rect(-.075,-.26,.15,.52,.027,'#c8b38c');for(const z of [-.23,.23]){line([V(-.16,.03,z),V(.16,.03,z)],'#f1e9d7',1.25);for(const x of [-.036,0,.036])line([V(x,.03,z),V(x,.12,z)],'#f8e5b8',1.1);}
        // Back-to-front projection of the stadium faces, so near stands occlude distant ones.
        const faces=rings.map(f=>{const p=f.p.map(project);return {p,color:f.color,depth:p.reduce((n,v)=>n+v.d,0)/p.length};}).sort((a,b)=>a.depth-b.depth);
        for(const f of faces){path(f.p);ctx.fillStyle=f.color;ctx.fill();ctx.strokeStyle='#0e1c2735';ctx.lineWidth=.45;ctx.stroke();}
        for(const a of lightAngles)lamp(a);
        shots.forEach((s,i)=>shot(s,paused()?.76:((t/2800+i*.37)%1)));
      }
      function size(){const r=canvas.getBoundingClientRect();if(!r.width||!r.height)return;w=r.width;h=r.height;dpr=Math.min(devicePixelRatio||1,wide.matches?1.75:1.35);canvas.width=Math.round(w*dpr);canvas.height=Math.round(h*dpr);draw();scene.classList.add('ready');}
      function active(){return visible&&!d.hidden&&!landing.hidden;}
      function frame(t){raf=0;if(!active())return;if(t-last>=32){const dt=Math.min(64,t-last||32);last=t;if(!paused()&&!drag){target+=dt*.000105;clock+=dt;}angle+=(target-angle)*.13;draw();}if(!paused()||Math.abs(target-angle)>.002)raf=requestAnimationFrame(frame);}
      wake=()=>{if(active()&&!raf){last=performance.now();raf=requestAnimationFrame(frame);}};drawScene=()=>{draw();wake();};
      function rotate(delta){target+=delta;if(paused()){angle=target;draw();}else wake();}
      $('#orbitLeft').addEventListener('click',()=>rotate(-.55));$('#orbitRight').addEventListener('click',()=>rotate(.55));
      canvas.addEventListener('pointerdown',e=>{if(e.button!==0)return;drag={x:e.clientX,y:e.clientY,id:e.pointerId,angle:target,moving:false};if(e.pointerType==='mouse')canvas.setPointerCapture(e.pointerId);});
      canvas.addEventListener('pointermove',e=>{if(!drag||drag.id!==e.pointerId)return;const dx=e.clientX-drag.x,dy=e.clientY-drag.y;if(!drag.moving&&Math.abs(dx)<7)return;if(!drag.moving&&Math.abs(dy)>Math.abs(dx)){drag=null;return;}drag.moving=true;target=drag.angle+dx*.012;if(paused()){angle=target;draw();}else wake();});
      const end=e=>{if(drag?.id===e.pointerId){drag=null;wake();}};canvas.addEventListener('pointerup',end);canvas.addEventListener('pointercancel',end);canvas.addEventListener('lostpointercapture',end);
      if('ResizeObserver'in window)new ResizeObserver(size).observe(canvas);else addEventListener('resize',size);
      if('IntersectionObserver'in window)new IntersectionObserver(es=>{visible=es[0].isIntersecting;if(visible){size();wake();}else if(raf){cancelAnimationFrame(raf);raf=0;}}).observe(scene);
      new MutationObserver(()=>{if(landing.hidden){if(raf)cancelAnimationFrame(raf);raf=0;}else{size();wake();}}).observe(landing,{attributes:true,attributeFilter:['hidden']});
      d.addEventListener('visibilitychange',()=>{if(d.hidden){if(raf)cancelAnimationFrame(raf);raf=0;}else wake();});
      size();wake();
    }
  }
  // Use native scrolling on touch devices and when reduced-motion is requested.
  const deck=$('#rail'),prev=$('#galleryPrev'),next=$('#galleryNext'),index=$('#galleryIndex');
  let activeIndex=0, spatial=false, scrollRaf=0, dragDeck=null;
  const cards=deck?[...deck.querySelectorAll('.mcard')]:[];
  const label=()=>{if(index)index.textContent=`${String(activeIndex+1).padStart(2,'0')} / ${String(cards.length).padStart(2,'0')}`;};
  function position(){if(!spatial)return;const spacing=Math.min(335,innerWidth*.235);cards.forEach((c,i)=>{let delta=i-activeIndex;if(delta>cards.length/2)delta-=cards.length;if(delta<-cards.length/2)delta+=cards.length;const abs=Math.abs(delta),x=delta*spacing;const focus=c.contains(d.activeElement);c.style.setProperty('--gx',`${x}px`);c.style.setProperty('--gy',`${abs*14}px`);c.style.setProperty('--gz',`${-abs*165}px`);c.style.setProperty('--gr',`${-delta*17}deg`);c.style.setProperty('--go',abs>2?'0':'1');c.style.setProperty('--gzIndex',String(12-abs));c.classList.toggle('active',delta===0);if(delta!==0&&focus)(delta<0?prev:next).focus();c.inert=delta!==0;});label();}
  function select(i){if(!cards.length)return;activeIndex=(i+cards.length)%cards.length;if(spatial)position();else{const c=cards[activeIndex];deck.scrollTo({left:c.offsetLeft-deck.offsetLeft-(deck.clientWidth-c.offsetWidth)/2,behavior:paused()?'instant':'smooth'});label();}}
  function mode(){if(!deck)return;spatial=wide.matches&&!paused();deck.classList.toggle('spatial',spatial);if(spatial){deck.scrollLeft=0;position();}else{cards.forEach(c=>{c.inert=false;c.classList.remove('active');});label();}}
  if(deck&&cards.length){prev.addEventListener('click',()=>select(activeIndex-1));next.addEventListener('click',()=>select(activeIndex+1));deck.addEventListener('keydown',e=>{if(!['ArrowLeft','ArrowRight'].includes(e.key))return;e.preventDefault();select(activeIndex+(e.key==='ArrowRight'?1:-1));});deck.addEventListener('pointerdown',e=>{if(!spatial||e.button!==0||e.target.closest('button,a'))return;dragDeck={id:e.pointerId,x:e.clientX};deck.setPointerCapture(e.pointerId);});deck.addEventListener('pointerup',e=>{if(!dragDeck||dragDeck.id!==e.pointerId)return;const dx=e.clientX-dragDeck.x;dragDeck=null;if(Math.abs(dx)>36)select(activeIndex+(dx<0?1:-1));});deck.addEventListener('pointercancel',()=>dragDeck=null);deck.addEventListener('lostpointercapture',()=>dragDeck=null);deck.addEventListener('scroll',()=>{if(spatial||scrollRaf)return;scrollRaf=requestAnimationFrame(()=>{scrollRaf=0;const r=deck.getBoundingClientRect(),mid=r.left+r.width/2;let best=Infinity;cards.forEach((c,i)=>{const b=c.getBoundingClientRect(),dist=Math.abs(b.left+b.width/2-mid);if(dist<best){best=dist;activeIndex=i;}});label();});},{passive:true});wide.addEventListener('change',mode);addEventListener('resize',()=>{if(spatial)position();});mode();}
  function updateMotion(){const off=paused();for(const control of [pause,dashPause])if(control){control.textContent=reduced.matches?'Reduced motion':off?'Resume motion':'Pause motion';control.disabled=reduced.matches;control.setAttribute('aria-pressed',String(off));}mode();drawScene();}
  for(const control of [pause,dashPause])control?.addEventListener('click',()=>{root.classList.toggle('motionPaused');updateMotion();});reduced.addEventListener('change',updateMotion);updateMotion();
})();

/* V8 film engine. Original procedural WebGL sphere, no external scripts or assets.
   Static vector first frame; GPU only on actual input, with a lightweight fallback. */
(() => {
  const d=document, root=d.documentElement, $=s=>d.querySelector(s), landing=$('#landing'), stage=$('#ballStage'), canvas=$('#ballGL'), opening=$('#opening');
  if(!stage||!canvas)return;
  const cpuCanvas=$('#ballCPU');let cpu=null,grainPattern=null;
  const mq=matchMedia('(prefers-reduced-motion: reduce)'), clamp=(x,a=0,b=1)=>Math.min(b,Math.max(a,x)), mix=(a,b,p)=>a+(b-a)*p;
  const paused=()=>mq.matches||root.classList.contains('motionPaused');
  let visible=true,gl=null,program=null,ready=false,attempted=false,raf=0,prev=0,spin=.21,turn=.21,tilt=.13,targetTilt=.13,drag=null,clock=0;
  const vertex=`attribute vec2 a;varying vec2 v;void main(){v=a;gl_Position=vec4(a,0.,1.);}`;
  // V11: distance-field leather sphere, stitched displacement, area lighting and fog.
  const fragment=`precision highp float;
  varying vec2 v; uniform vec2 res; uniform vec2 rotation; uniform float tick;
  float hash(vec3 p){p=fract(p*.1031);p+=dot(p,p.yxz+33.33);return fract((p.x+p.y)*p.z);}
  mat3 ry(float a){float c=cos(a),s=sin(a);return mat3(c,0.,-s,0.,1.,0.,s,0.,c);}
  mat3 rx(float a){float c=cos(a),s=sin(a);return mat3(1.,0.,0.,0.,c,s,0.,-s,c);}
  vec3 local(vec3 p){vec3 q=ry(rotation.x)*rx(rotation.y)*p;q.xy=mat2(.83,-.557,.557,.83)*q.xy;return q;}
  float dist(vec3 p){vec3 q=local(p);float band=1.-smoothstep(.012,.044,abs(q.x));return length(p)-1.+band*.013;}
  vec3 normal(vec3 p){vec2 e=vec2(.0015,0.);return normalize(vec3(dist(p+e.xyy)-dist(p-e.xyy),dist(p+e.yxy)-dist(p-e.yxy),dist(p+e.yyx)-dist(p-e.yyx)));}
  void main(){
    vec2 uv=v*res/min(res.x,res.y)/.698;uv.y-=.025*sin(tick*.85);
    float radius=length(uv);float halo=exp(-abs(radius-1.04)*6.5)*.16;
    float fog=exp(-dot(uv,uv)*.8)*.095;
    vec3 bg=vec3(.10,.38,.93)*(halo+fog);
    if(radius>1.025){gl_FragColor=vec4(bg, min(.32,halo+fog));return;}
    vec3 ro=vec3(uv,3.),rd=vec3(0.,0.,-1.);float t=0.;bool hit=false;
    for(int i=0;i<26;i++){float h=dist(ro+rd*t);if(h<.0015){hit=true;break;}t+=max(.001,h);if(t>5.)break;}
    if(!hit){gl_FragColor=vec4(bg,halo+fog);return;}
    vec3 p=ro+rd*t,n=normal(p),q=local(p);float lat=q.x;float a=atan(q.y,q.z);
    float grain=hash(floor(q*430.));float macro=hash(floor(q*55.));
    float groove=1.-smoothstep(.012,.028,abs(lat));float band=1.-smoothstep(.078,.092,abs(lat));
    float row1=1.-smoothstep(.005,.011,abs(abs(lat)-.042));float row2=1.-smoothstep(.004,.010,abs(abs(lat)-.072));
    float stitch=max(row1,row2*.85)*smoothstep(.20,.42,abs(sin(a*58.+lat*38.)));
    vec3 base=mix(vec3(.035,.14,.39),vec3(.075,.27,.62),.34+.40*macro+.18*grain);
    base=mix(base,vec3(.012,.025,.065),groove*.95);base=mix(base,vec3(.022,.071,.18),band*.40);base=mix(base,vec3(.86,.94,1.),stitch*.95);
    vec3 key=normalize(vec3(-.65,.8,1.));vec3 fill=normalize(vec3(.95,.12,.25));vec3 view=vec3(0.,0.,1.);
    float kd=max(dot(n,key),0.);float fd=max(dot(n,fill),0.);float spec=pow(max(dot(n,normalize(key+view)),0.),34.);
    float sharp=pow(max(dot(n,normalize(vec3(-.6,.9,.5)+view)),0.),95.);float rim=pow(1.-max(n.z,0.),2.5);
    vec3 col=base*(.19+kd*1.45+fd*.28)+vec3(.57,.80,1.)*spec*.88+vec3(.9,.98,1.)*sharp*.65+vec3(.10,.39,1.)*rim*(.5+fd*.8);
    col+=vec3(.08,.14,.24)*max(dot(n,normalize(vec3(.3,-1.,.4))),0.);col*=.93+.07*grain;
    float aa=1.-smoothstep(.988,1.008,radius);gl_FragColor=vec4(col,max(aa,halo));
  }`;
  let uniforms={};
  function compile(kind,source){const s=gl.createShader(kind);gl.shaderSource(s,source);gl.compileShader(s);if(!gl.getShaderParameter(s,gl.COMPILE_STATUS)){const e=gl.getShaderInfoLog(s);gl.deleteShader(s);throw Error(e);}return s;}
  function start(){if(attempted||paused()||!visible||landing.hidden)return;attempted=true;try{
    gl=canvas.getContext('webgl',{alpha:true,antialias:false,premultipliedAlpha:false,powerPreference:'low-power',preserveDrawingBuffer:false});if(!gl){startCPU();return;}
    const vs=compile(gl.VERTEX_SHADER,vertex),fs=compile(gl.FRAGMENT_SHADER,fragment);program=gl.createProgram();gl.attachShader(program,vs);gl.attachShader(program,fs);gl.linkProgram(program);gl.deleteShader(vs);gl.deleteShader(fs);if(!gl.getProgramParameter(program,gl.LINK_STATUS))throw Error('Shader link failed');gl.useProgram(program);
    const b=gl.createBuffer();gl.bindBuffer(gl.ARRAY_BUFFER,b);gl.bufferData(gl.ARRAY_BUFFER,new Float32Array([-1,-1,1,-1,-1,1,-1,1,1,-1,1,1]),gl.STATIC_DRAW);const a=gl.getAttribLocation(program,'a');gl.enableVertexAttribArray(a);gl.vertexAttribPointer(a,2,gl.FLOAT,false,0,0);for(const name of ['res','rotation','tick'])uniforms[name]=gl.getUniformLocation(program,name);
    cpu=null;ready=true;size();draw();stage.classList.remove('cpuReady');stage.classList.add('glReady');wake();
  }catch{ready=false;stage.classList.remove('glReady');startCPU();}}
  function startCPU(){try{cpu=cpuCanvas.getContext('2d',{alpha:true});if(!cpu)return;const noise=d.createElement('canvas');noise.width=noise.height=96;const nc=noise.getContext('2d');const img=nc.createImageData(96,96);let seed=117;for(let i=0;i<img.data.length;i+=4){seed=(seed*1664525+1013904223)>>>0;const n=seed>>>24;img.data[i]=img.data[i+1]=img.data[i+2]=n;img.data[i+3]=24;}nc.putImageData(img,0,0);grainPattern=cpu.createPattern(noise,'repeat');ready=true;size();stage.classList.add('cpuReady');wake();}catch{ready=false;}}
  function cpuDraw(){const w=cpuCanvas.width,h=cpuCanvas.height,cx=w/2,cy=h/2+Math.sin(clock/1180)*h*.008,R=Math.min(w,h)*.349;cpu.clearRect(0,0,w,h);if(R<1)return;const circle=()=>{cpu.beginPath();cpu.arc(cx,cy,R,0,Math.PI*2);};let g=cpu.createRadialGradient(cx-R*.40,cy-R*.43,R*.015,cx,cy,R*1.06);g.addColorStop(0,'#c0edff');g.addColorStop(.27,'#397dc9');g.addColorStop(.65,'#153e7b');g.addColorStop(1,'#02091e');circle();cpu.fillStyle=g;cpu.fill();cpu.save();circle();cpu.clip();if(grainPattern){cpu.fillStyle=grainPattern;cpu.fillRect(cx-R,cy-R,R*2,R*2);}const c=Math.cos(spin),z=Math.sin(spin),a=Math.cos(tilt),b=Math.sin(tilt),C=.83,S=.557;
    function point(lat,t){const qx=lat,qy=Math.sqrt(1-lat*lat)*Math.cos(t),qz=Math.sqrt(1-lat*lat)*Math.sin(t);const x=C*qx+S*qy,y=-S*qx+C*qy;const xx=c*x-z*qz,zz=z*x+c*qz,yy=a*y+b*zz,depth=-b*y+a*zz;return {x:cx+xx*R,y:cy-yy*R,depth};}
    function seam(lat,weight,color,dashes){cpu.beginPath();let last=false;for(let i=0;i<=256;i++){const t=i/256*Math.PI*2,p=point(lat,t);if(p.depth>0){if(last)cpu.lineTo(p.x,p.y);else cpu.moveTo(p.x,p.y);last=true;}else last=false;}cpu.strokeStyle=color;cpu.lineWidth=Math.max(1,R*weight);cpu.setLineDash(dashes? [R*.012,R*.022]:[]);cpu.stroke();}
    seam(0,.085,'#071a3b',false);seam(0,.018,'#3d8ce5',false);for(const lat of [-.077,-.043,.043,.077])seam(lat,.012,'#dcefff',true);cpu.setLineDash([]);const shine=cpu.createRadialGradient(cx-R*.37,cy-R*.44,0,cx-R*.37,cy-R*.44,R*.65);shine.addColorStop(0,'#e8f9ff55');shine.addColorStop(1,'#d0ecff00');circle();cpu.fillStyle=shine;cpu.fill();cpu.restore();circle();cpu.strokeStyle='#6ebeff80';cpu.lineWidth=1;cpu.stroke();
  }
  function size(){if(!ready)return;const r=stage.getBoundingClientRect();if(r.width<=0||r.height<=0)return;const ratio=Math.min(devicePixelRatio||1,innerWidth<=900?1.25:1.55,850/Math.max(r.width,r.height));const targetCanvas=cpu?cpuCanvas:canvas;targetCanvas.width=Math.max(1,Math.round(r.width*ratio));targetCanvas.height=Math.max(1,Math.round(r.height*ratio));if(!cpu)gl.viewport(0,0,canvas.width,canvas.height);draw();}
  function draw(){if(!ready)return;if(cpu){cpuDraw();return;}if(!canvas.width||!canvas.height)return;gl.uniform2f(uniforms.res,canvas.width,canvas.height);gl.uniform2f(uniforms.rotation,spin,tilt);gl.uniform1f(uniforms.tick,clock/1000);gl.drawArrays(gl.TRIANGLES,0,6);}
  function active(){return ready&&visible&&!landing.hidden&&!d.hidden&&!paused();}
  function frame(t){raf=0;if(!active())return;const dt=Math.min(50,t-prev);if(t-prev>=30){prev=t;if(!drag){turn+=dt*.00023;clock+=dt;}spin=mix(spin,turn,.14);tilt=mix(tilt,targetTilt,.12);draw();}raf=requestAnimationFrame(frame);}
  function wake(){if(active()&&!raf){prev=performance.now();raf=requestAnimationFrame(frame);}}
  function halt(){if(raf)cancelAnimationFrame(raf);raf=0;}
  function rotate(n){if(!paused())start();turn+=n;if(ready){spin=turn;draw();wake();}else stage.style.setProperty('--posterTurn',`${turn*45}deg`);}
  $('#ballLeft').addEventListener('click',()=>rotate(-.55));$('#ballRight').addEventListener('click',()=>rotate(.55));
  stage.addEventListener('pointerdown',e=>{if(e.target.closest('button')||e.button!==0)return;start();drag={id:e.pointerId,x:e.clientX,y:e.clientY,spin:turn,moving:false};if(e.pointerType==='mouse')stage.setPointerCapture(e.pointerId);});
  stage.addEventListener('pointermove',e=>{if(!drag||drag.id!==e.pointerId){if(!paused()&&e.pointerType==='mouse'){start();const r=stage.getBoundingClientRect();targetTilt=clamp((e.clientY-r.top)/r.height-.5,-.5,.5)*.42+.13;}return;}const dx=e.clientX-drag.x,dy=e.clientY-drag.y;if(!drag.moving&&Math.abs(dx)<7)return;if(!drag.moving&&Math.abs(dy)>Math.abs(dx)){drag=null;return;}drag.moving=true;turn=drag.spin+dx*.012;if(ready){spin=turn;draw();}else stage.style.setProperty('--posterTurn',`${turn*45}deg`);});
  for(const event of ['pointerup','pointercancel','lostpointercapture'])stage.addEventListener(event,e=>{if(drag?.id===e.pointerId)drag=null;});
  stage.addEventListener('pointerleave',()=>{targetTilt=.13;});canvas.addEventListener('webglcontextlost',e=>{e.preventDefault();halt();ready=false;stage.classList.remove('glReady');startCPU();});canvas.addEventListener('webglcontextrestored',()=>{attempted=false;start();});
  if('ResizeObserver'in window)new ResizeObserver(size).observe(stage);else addEventListener('resize',size);
  if('IntersectionObserver'in window)new IntersectionObserver(es=>{visible=es[0].isIntersecting;if(visible){size();wake();}else halt();}).observe(stage);
  for(const event of ['wheel','pointerdown','touchstart','keydown'])addEventListener(event,()=>{if(visible&&!landing.hidden)start();},{passive:true,once:true});
  const motion=$('#openingMotion'), existing=$('#motionToggle');motion.addEventListener('click',()=>existing.click());
  function syncMotion(){motion.textContent=mq.matches?'Reduced motion':paused()?'Resume motion':'Pause motion';motion.disabled=mq.matches;motion.setAttribute('aria-pressed',String(paused()));if(paused())halt();else wake();}
  new MutationObserver(syncMotion).observe(root,{attributes:true,attributeFilter:['class']});mq.addEventListener('change',syncMotion);syncMotion();
  d.addEventListener('visibilitychange',()=>d.hidden?halt():wake());new MutationObserver(()=>{if(landing.hidden)halt();else{size();wake();schedule();}}).observe(landing,{attributes:true,attributeFilter:['hidden']});
  // Scroll drives one coherent visual story. No scroll hijacking or JS layout pinning.
  const visual=$('#sequenceVisual'), steps=[...d.querySelectorAll('[data-chapter]')], section=$('#sequence'), labels=[['THE DELIVERY','01—06'],['THE MATCH','PITCH VIEW'],['THE ANALYSIS','FORM']];let queued=false,phase=-1;
  function scrollFrame(){queued=false;if(landing.hidden)return;const rect=opening.getBoundingClientRect();if(rect.bottom>0&&!paused()&&innerWidth>900)stage.style.setProperty('--ballScroll',`${clamp(-rect.top,0,400)*.12}px`);else stage.style.removeProperty('--ballScroll');if(!visual||!steps.length)return;
    const line=innerHeight*(innerWidth<=900?.56:.54);let i=0;for(let j=0;j<steps.length;j++){if(steps[j].getBoundingClientRect().top<line)i=j;}
    const box=steps[i].getBoundingClientRect(), local=clamp((line-box.top)/Math.max(1,box.height));const r=section.getBoundingClientRect(), p=clamp((-r.top+innerHeight*.25)/Math.max(1,r.height-innerHeight*.65));
    if(i!==phase){phase=i;steps.forEach((step,j)=>step.classList.toggle('current',j===i));visual.dataset.phase=String(i);$('#seqNo').textContent=`0${i+1}`;$('#seqMode').textContent=labels[i][0];$('#seqValue').textContent=labels[i][1];}
    visual.style.setProperty('--seqP',p.toFixed(4));visual.style.setProperty('--chapterP',paused()?'1':clamp(.22+local*1.55).toFixed(4));
  }
  function schedule(){if(!queued){queued=true;requestAnimationFrame(scrollFrame);}}
  addEventListener('scroll',schedule,{passive:true});addEventListener('resize',schedule);mq.addEventListener('change',schedule);schedule();
  // Dashboard headings follow navigation; ranking rows and charts animate on actual data changes.
  const dash=$('#dashboard'), view=$('#view');let oldHeading='';
  const signalIO='IntersectionObserver'in window?new IntersectionObserver(es=>{for(const e of es){if(e.isIntersecting){e.target.classList.add('signalIn');signalIO.unobserve(e.target);}}},{threshold:.16}):null;
  const base=window.GMFX?.enhance;if(base)window.GMFX.enhance=function(scope){base(scope);if(!scope||paused())return;const heading=$('#heading')?.textContent||'';if(heading!==oldHeading){oldHeading=heading;dash.classList.remove('broadcast');void dash.offsetWidth;dash.classList.add('broadcast');}scope.querySelectorAll('.rank li').forEach((el,i)=>el.style.setProperty('--n',Math.min(i,8)));scope.querySelectorAll('.signalMap').forEach(el=>signalIO?signalIO.observe(el):el.classList.add('signalIn'));};
  if(view)new MutationObserver(records=>{if(paused())return;for(const rec of records){for(const node of rec.addedNodes){if(node.nodeType!==1)continue;if(node.matches?.('.rank'))node.querySelectorAll('li').forEach((el,i)=>el.style.setProperty('--n',Math.min(i,8)));}}}).observe(view,{childList:true,subtree:true});
})();

/* V9: launch choreography, scroll depth, viewport-aware CSS motion, and dashboard staging. */
(()=>{
  const d=document, root=d.documentElement, $=s=>d.querySelector(s), mq=matchMedia('(prefers-reduced-motion: reduce)');
  const paused=()=>mq.matches||root.classList.contains('motionPaused');
  const intro=$('#brandIntro'), landing=$('#landing'), hero=$('#opening'), stage=$('#ballStage');
  // V12 opening film owns the introduction lifecycle below.
  // Background light follows the visitor; only a few CSS variables change per frame.
  let ptr=null,pointerRAF=0;
  if(hero)hero.addEventListener('pointermove',e=>{if(paused()||e.pointerType!=='mouse')return;ptr={x:e.clientX,y:e.clientY};if(pointerRAF)return;pointerRAF=requestAnimationFrame(()=>{pointerRAF=0;const r=hero.getBoundingClientRect(),x=Math.max(0,Math.min(1,(ptr.x-r.left)/Math.max(1,r.width))),y=Math.max(0,Math.min(1,(ptr.y-r.top)/Math.max(1,r.height)));hero.style.setProperty('--light-x',`${(x*100).toFixed(1)}%`);hero.style.setProperty('--light-y',`${(y*100).toFixed(1)}%`);stage?.style.setProperty('--hud-x',`${((.5-y)*13).toFixed(2)}deg`);stage?.style.setProperty('--hud-y',`${((x-.5)*17).toFixed(2)}deg`);});},{passive:true});
  hero?.addEventListener('pointerleave',()=>{stage?.style.removeProperty('--hud-x');stage?.style.removeProperty('--hud-y');});
  let scrollRAF=0;function scroll(){scrollRAF=0;if(!hero||landing.hidden||paused())return;const r=hero.getBoundingClientRect();if(r.bottom>=0)hero.style.setProperty('--heroP',Math.max(0,Math.min(1,-r.top/Math.max(1,r.height))).toFixed(4));}
  addEventListener('scroll',()=>{if(!scrollRAF)scrollRAF=requestAnimationFrame(scroll);},{passive:true});
  // Observe loops so animation does not waste frames on off-screen sections.
  const io='IntersectionObserver'in window?new IntersectionObserver(entries=>{for(const e of entries){e.target.classList.toggle('gmOffscreen',!e.isIntersecting);if(e.isIntersecting&&!paused()&&e.target.matches('.insight,.arenaStrip,.closing')&&!e.target.classList.contains('gmVisible')){e.target.classList.add('gmVisible');e.target.querySelectorAll('.panel').forEach((el,i)=>el.style.setProperty('--vr',i));}}},{rootMargin:'0px',threshold:.01}):null;
  d.querySelectorAll('.opening,.sequenceVisual,.kineticStrip,.arenaHero,#modules,.insight,.arenaStrip,.closing').forEach(el=>{if(io){el.classList.add('gmOffscreen');io.observe(el);}});
  let observedHero=null;const view=$('#view');
  function dashDecor(scope){if(!scope)return;scope.querySelectorAll('.dashQuick button').forEach((el,i)=>el.style.setProperty('--quick-i',i));scope.querySelectorAll('.dashScore>div').forEach((el,i)=>el.style.setProperty('--score-i',i));scope.querySelectorAll('tbody').forEach(t=>Array.from(t.rows).slice(0,16).forEach((r,i)=>{r.style.setProperty('--row-i',i);r.classList.add('v9TableRow');}));const newHero=view?.querySelector('.card.hero');if(observedHero!==newHero){if(observedHero)io?.unobserve(observedHero);observedHero=newHero;if(newHero)io?.observe(newHero);}}
  const base=window.GMFX?.enhance;if(base)window.GMFX.enhance=scope=>{base(scope);dashDecor(scope);};
  if(view){let queued=false;new MutationObserver(()=>{if(!queued){queued=true;requestAnimationFrame(()=>{queued=false;dashDecor(view);});}}).observe(view,{childList:true,subtree:true});}
  // Native view transitions when available; accessible, brief fallback when not.
  const transition=window.GMFX?.transition;if(transition)window.GMFX.transition=(update,opts={})=>{if(paused()||d.startViewTransition)return transition(update,opts);update();const el=landing.hidden?view:landing;if(el?.animate)el.animate([{opacity:.55,transform:'translateY(8px)'},{opacity:1,transform:'none'}],{duration:350,easing:'cubic-bezier(.16,1,.3,1)'});return Promise.resolve();};
})();

/* V9 spatial story: real perspective projection of hand-cricket number tokens,
   a match field and a six-delivery illustrative chart. One renderer, visible only. */
(()=>{
  const d=document,root=d.documentElement,visual=d.querySelector('#sequenceVisual'),canvas=d.querySelector('#seqCanvas'),landing=d.querySelector('#landing');
  if(!canvas||!visual||!landing)return;
  const ctx=canvas.getContext('2d',{alpha:true});if(!ctx)return;
  const mq=matchMedia('(prefers-reduced-motion: reduce)'),pause=()=>mq.matches||root.classList.contains('motionPaused');
  const TAU=Math.PI*2,clamp=(x,a=0,b=1)=>Math.max(a,Math.min(b,x)),lerp=(a,b,p)=>a+(b-a)*p;
  let on=false,raf=0,W=0,H=0,ratio=1,phase=0,oldPhase=0,fade=1,t=0,last=0,progress=.4;
  const colors=['#9de4ff','#62adff','#d7f4ff','#5688dd','#5dd1ff','#a6bcff'];
  function resize(){const r=canvas.getBoundingClientRect();if(!r.width||!r.height)return;ratio=Math.min(devicePixelRatio||1,1.5,820/Math.max(r.width,r.height));W=r.width;H=r.height;canvas.width=Math.max(1,Math.round(W*ratio));canvas.height=Math.max(1,Math.round(H*ratio));if(on&&!pause())draw();}
  function projector(yaw,pitch,zoom=1){const cy=Math.cos(yaw),sy=Math.sin(yaw),cx=Math.cos(pitch),sx=Math.sin(pitch),scale=Math.min(W,H)*.315*zoom;return p=>{const [x,y,z]=p,a=x*cy-z*sy,b=x*sy+z*cy,c=y*cx-b*sx,q=y*sx+b*cx,k=4.7/(4.7-q);return {x:W*.5+a*scale*k,y:H*.51-c*scale*k,z:q,k};};}
  function line(points,project,stroke,width=1,dash=[]){if(points.length<2)return;ctx.beginPath();points.forEach((v,i)=>{const p=project(v);i?ctx.lineTo(p.x,p.y):ctx.moveTo(p.x,p.y);});ctx.strokeStyle=stroke;ctx.lineWidth=width;ctx.setLineDash(dash);ctx.stroke();ctx.setLineDash([]);}
  function poly(points,project,fill,stroke){ctx.beginPath();points.forEach((v,i)=>{const p=project(v);i?ctx.lineTo(p.x,p.y):ctx.moveTo(p.x,p.y);});ctx.closePath();if(fill){ctx.fillStyle=fill;ctx.fill();}if(stroke){ctx.strokeStyle=stroke;ctx.lineWidth=.9;ctx.stroke();}}
  function ring(r,y,project,stroke,width=1){const pts=[];for(let j=0;j<=100;j++){const a=j/100*TAU;pts.push([Math.cos(a)*r,y,Math.sin(a)*r]);}line(pts,project,stroke,width);}
  function label(p,text,color='#d7eeff',size=13){ctx.font=`700 ${size}px system-ui,sans-serif`;ctx.textAlign='center';ctx.textBaseline='middle';ctx.fillStyle=color;ctx.fillText(text,p.x,p.y);}
  function sphere(p,r,color='#3b94e9'){const rad=r*Math.min(W,H)*.315*p.k;const g=ctx.createRadialGradient(p.x-rad*.38,p.y-rad*.42,0,p.x,p.y,rad);g.addColorStop(0,'#e1f6ff');g.addColorStop(.29,color);g.addColorStop(1,'#0c244e');ctx.beginPath();ctx.arc(p.x,p.y,Math.max(1,rad),0,TAU);ctx.fillStyle=g;ctx.fill();ctx.strokeStyle='#9dd7ff88';ctx.lineWidth=1;ctx.stroke();return rad;}
  function delivery(){const project=projector(t*.19+progress*.65,.36+.13*Math.sin(t*.5),1.02);ring(1.4,-.12,project,'#9fcfff77');ring(1.12,-.12,project,'#73bfff40');ring(1.65,-.12,project,'#8bc8ff24');const center=project([0,.05,0]),items=[];for(let j=0;j<6;j++){const a=j/6*TAU+t*.23;const q=[Math.cos(a)*1.22,.1+.2*Math.sin(a*2+t*.6),Math.sin(a)*1.22];items.push({j,p:project(q),q});}items.sort((a,b)=>a.p.z-b.p.z);for(const it of items.filter(it=>it.p.z<0)){token(it);}const r=sphere(center,.55,'#428fe2');ctx.save();ctx.beginPath();ctx.arc(center.x,center.y,r,0,TAU);ctx.clip();ctx.translate(center.x,center.y);ctx.rotate(-.52+t*.12);ctx.beginPath();ctx.ellipse(0,0,r*.46,r*1.01,0,0,TAU);ctx.strokeStyle='#071e43';ctx.lineWidth=r*.11;ctx.stroke();for(const x of [-1,1]){ctx.beginPath();ctx.ellipse(x*r*.04,0,r*.46,r*1.01,0,0,TAU);ctx.lineWidth=1.5;ctx.setLineDash([3,4]);ctx.strokeStyle='#dcf5ff';ctx.stroke();}ctx.restore();for(const it of items.filter(it=>it.p.z>=0)){token(it);}function token(it){const rad=sphere(it.p,.18,colors[it.j]);label(it.p,String(it.j+1),'#071a36',Math.max(10,Math.round(rad*.94)));}}
  function match(){const project=projector(.54+progress*.75+Math.sin(t*.32)*.12,.77,1.02);const ground=[];for(let j=0;j<96;j++){const a=j/96*TAU;ground.push([1.52*Math.cos(a),-.28,1.52*Math.sin(a)]);}poly(ground,project,'#113d65','#87bdfa88');ring(1.53,-.27,project,'#9ccfff',1.6);ring(.86,-.27,project,'#b6dfff77',1);for(let z=-1.2;z<=1.2;z+=.25){const x=Math.sqrt(Math.max(0,1.49**2-z*z));line([[-x,-.27,z],[x,-.27,z]],project,'#8cc5ff20');}poly([[-.18,-.265,-.62],[.18,-.265,-.62],[.18,-.265,.62],[-.18,-.265,.62]],project,'#b9d2e6','#e1f6ff');for(const z of [-.52,.52]){line([[-.24,-.257,z],[.24,-.257,z]],project,'#fff',1.2);for(const x of [-.055,0,.055])line([[x,-.26,z],[x,-.06,z]],project,'#eef7ff',2);}const destinations=[[-1.25,-.26,-.53],[1.04,-.26,-.91],[1.14,-.26,.64],[-.82,-.26,1.18]];destinations.forEach((end,i)=>{const pts=[];for(let j=0;j<=44;j++){const u=j/44;pts.push([lerp(0,end[0],u),-.18+Math.sin(u*Math.PI)*(.38+i*.06),lerp(.44,end[2],u)]);}line(pts,project,colors[i]+'bb',1.5,[3,3]);const u=(t*.36+i*.23)%1,spot=project([lerp(0,end[0],u),-.18+Math.sin(u*Math.PI)*(.38+i*.06),lerp(.44,end[2],u)]);sphere(spot,.04,colors[i]);});}
  function chart(){const project=projector(.43+Math.sin(t*.3)*.14+progress*.3,.43,1.0),base=-.66,values=[1,4,2,6,3,6];for(let j=0;j<7;j++){const y=base+j*.21;line([[-1.47,y,-.62],[1.47,y,-.62]],project,'#9ed6ff30');}poly([[-1.48,base,-.61],[1.48,base,-.61],[1.48,base,.65],[-1.48,base,.65]],project,'#142b54','#81baff66');const faces=[];for(let i=0;i<6;i++){const x=-1.24+i*.49,y=base+values[i]*.22*clamp(fade*1.8+progress*.22),w=.30,z=.35;const a=[x-w/2,base,-z],b=[x+w/2,base,-z],c=[x+w/2,base,z],d=[x-w/2,base,z],e=[a[0],y,a[2]],f=[b[0],y,b[2]],g=[c[0],y,c[2]],h=[d[0],y,d[2]];for(const [pts,col] of [[[a,b,f,e],'#21558e'],[[b,c,g,f],'#174577'],[[c,d,h,g],'#499bee'],[[d,a,e,h],'#316ca9'],[[e,f,g,h],'#a0ddff']]){faces.push({pts,col,z:pts.reduce((sum,v)=>sum+project(v).z,0)/4});}}faces.sort((a,b)=>a.z-b.z).forEach(f=>poly(f.pts,project,f.col,'#b5e1ff68'));for(let i=0;i<6;i++){const x=-1.24+i*.49,y=base+values[i]*.22*clamp(fade*1.8+progress*.22);label(project([x,y+.12,.03]),String(values[i]),'#ecf9ff',Math.max(11,Math.min(15,W*.035)));label(project([x,base-.13,.46]),String(i+1),'#a3c6ed',10);}}
  const scenes=[delivery,match,chart];
  function draw(){if(W<1||H<1)return;ctx.setTransform(ratio,0,0,ratio,0,0);ctx.clearRect(0,0,W,H);if(fade<1&&oldPhase!==phase){ctx.globalAlpha=1-fade;scenes[oldPhase]();}ctx.globalAlpha=fade;scenes[phase]();ctx.globalAlpha=1;}
  function active(){return on&&!d.hidden&&!landing.hidden&&!pause();}
  function frame(now){raf=0;if(!active())return;if(now-last>=30){const dt=Math.min(55,now-last);last=now;t+=dt/1000;const next=Number(visual.dataset.phase)||0;if(next!==phase){oldPhase=phase;phase=next;fade=0;}fade=clamp(fade+dt/750);const local=parseFloat(visual.style.getPropertyValue('--chapterP'));progress=lerp(progress,Number.isFinite(local)?local:.4,.1);draw();visual.classList.add('seqReady');}raf=requestAnimationFrame(frame);}
  function wake(){if(active()&&!raf){resize();last=performance.now();raf=requestAnimationFrame(frame);}else if(!active()&&raf){cancelAnimationFrame(raf);raf=0;}}
  if('IntersectionObserver'in window){const observer=new IntersectionObserver(es=>{on=es[0].isIntersecting;wake();},{threshold:.01});observer.observe(visual);}else{return;}if('ResizeObserver'in window)new ResizeObserver(()=>{if(on&&!pause())resize();}).observe(canvas);else addEventListener('resize',resize);new MutationObserver(wake).observe(root,{attributes:true,attributeFilter:['class']});new MutationObserver(wake).observe(landing,{attributes:true,attributeFilter:['hidden']});mq.addEventListener?.('change',wake);d.addEventListener('visibilitychange',wake);
})();

/* V11 unified motion choreography: native scrolling with interpolated scene
   progress, accessible text splitting and view-local reveal animations. */
(()=>{
 const d=document,root=d.documentElement,landing=d.querySelector('#landing'),view=d.querySelector('#view'),mq=matchMedia('(prefers-reduced-motion: reduce)');
 const paused=()=>mq.matches||root.classList.contains('motionPaused');
 const clamp=(x,a=0,b=1)=>Math.max(a,Math.min(b,x));
 const story=d.querySelector('#sequenceVisual'),steps=d.querySelector('.sequenceSteps'),hero=d.querySelector('#opening'),closing=d.querySelector('#closing');
 let progress=0,target=0,raf=0,active=false;
 function scrub(){raf=0;if(!landing||landing.hidden||paused()||d.hidden)return;
   progress+=(target-progress)*.16;if(Math.abs(target-progress)<.001)progress=target;
   if(story){story.style.setProperty('--v11-scene',progress.toFixed(4));story.style.setProperty('--v11-roll',`${(progress-.5)*12}deg`);}
   if(hero){const r=hero.getBoundingClientRect();hero.style.setProperty('--v11-exit',clamp(-r.top/r.height).toFixed(4));}
   if(closing){const r=closing.getBoundingClientRect();closing.style.setProperty('--v11-end',clamp((innerHeight-r.top)/Math.max(1,r.height)).toFixed(4));}
   if(Math.abs(progress-target)>.001)raf=requestAnimationFrame(scrub);
 }
 function schedule(){if(paused()||landing?.hidden||d.hidden)return;if(steps){const r=steps.getBoundingClientRect();target=clamp((innerHeight*.62-r.top)/Math.max(1,r.height-innerHeight*.28));}if(!raf)raf=requestAnimationFrame(scrub);}
 addEventListener('scroll',schedule,{passive:true});addEventListener('resize',schedule,{passive:true});
 mq.addEventListener?.('change',schedule);d.addEventListener('visibilitychange',schedule);schedule();
 // Keep the semantic heading intact via aria-label, with decorative words hidden from AT.
 function split(el){if(!el||el.dataset.split||el.children.length||paused())return;const value=el.textContent;el.setAttribute('aria-label',value);el.dataset.split='1';const words=value.split(/(\s+)/);const frag=d.createDocumentFragment();let i=0;for(const w of words){if(!w.trim()){frag.append(d.createTextNode(w));continue;}const span=d.createElement('span');span.className='v11-word';span.setAttribute('aria-hidden','true');span.textContent=w;span.style.setProperty('--word-i',i++);frag.append(span);}el.replaceChildren(frag);}
 const headings=[...d.querySelectorAll('.sequenceSteps h3,.modHead h2,.insHead h2,.closing h2')];
 let observer=null;if('IntersectionObserver'in window){observer=new IntersectionObserver(entries=>{for(const e of entries){if(!e.isIntersecting)continue;observer.unobserve(e.target);if(paused())continue;const el=e.target;split(el);const words=el.querySelectorAll('.v11-word');if(words.length){words.forEach((w,i)=>w.animate([{transform:'translateY(18px) rotateX(-40deg)',opacity:.2},{transform:'none',opacity:1}],{duration:650,delay:35*i,easing:'cubic-bezier(.16,1,.3,1)'}));}else if(el.animate)el.animate([{clipPath:'inset(12% 0 0 0)',opacity:.55,transform:'translateY(15px)'},{clipPath:'inset(0)',opacity:1,transform:'none'}],{duration:650,easing:'cubic-bezier(.16,1,.3,1)'});}}, {threshold:.2});headings.forEach(el=>observer.observe(el));}
 const base=window.GMFX?.enhance;if(base)window.GMFX.enhance=scope=>{base(scope);if(!scope||paused())return;const cards=scope.querySelectorAll(':scope > .card,:scope > .grid > .card,:scope > .cols > .card,:scope > .studioHighlights,:scope > .studioTools');cards.forEach((el,i)=>{if(el.dataset.v11Animated)return;el.dataset.v11Animated='1';el.style.setProperty('--v11-i',Math.min(i,7));el.classList.add('v11-entrance');});};
})();

/* V11 actual WebGL mesh chart. Numeric legend and CSS projected bars remain
   the authoritative and accessible fallback; no network, no user tracking. */
(()=>{
 const d=document,root=d.documentElement,view=d.querySelector('#view'),dash=d.querySelector('#dashboard'),mq=matchMedia('(prefers-reduced-motion: reduce)');if(!view||!dash)return;
 const paused=()=>mq.matches||root.classList.contains('motionPaused');
 let current=null,raf=0,dirty=false,visible=false,resize=null,io=null;
 const vertex=`attribute vec3 aPosition;attribute vec3 aColor;varying vec3 vColor;void main(){gl_Position=vec4(aPosition,1.);vColor=aColor;}`;
 const fragment=`precision mediump float;varying vec3 vColor;void main(){gl_FragColor=vec4(vColor,1.);}`;
 function release(){if(raf)cancelAnimationFrame(raf);raf=0;io?.disconnect();resize?.disconnect();io=resize=null;if(current){current.plot.classList.remove('gpuPlot');if(current.gl&&!current.gl.isContextLost()){current.gl.deleteBuffer(current.buffer);current.gl.deleteProgram(current.program);current.gl.getExtension('WEBGL_lose_context')?.loseContext();}current=null;}visible=false;}
 function compile(gl,kind,source){const sh=gl.createShader(kind);gl.shaderSource(sh,source);gl.compileShader(sh);if(!gl.getShaderParameter(sh,gl.COMPILE_STATUS)){gl.deleteShader(sh);throw Error('Mesh shader compile');}return sh;}
 function initialize(c){if(c.attempted||paused()||!visible||dash.hidden)return;c.attempted=true;try{const gl=c.canvas.getContext('webgl',{alpha:true,antialias:true,powerPreference:'low-power'});if(!gl){startProjected(c);return;}c.gl=gl;const v=compile(gl,gl.VERTEX_SHADER,vertex),f=compile(gl,gl.FRAGMENT_SHADER,fragment),program=gl.createProgram();gl.attachShader(program,v);gl.attachShader(program,f);gl.linkProgram(program);gl.deleteShader(v);gl.deleteShader(f);if(!gl.getProgramParameter(program,gl.LINK_STATUS))throw Error('Mesh link');c.program=program;c.buffer=gl.createBuffer();gl.useProgram(program);gl.enable(gl.DEPTH_TEST);gl.depthFunc(gl.LEQUAL);gl.clearColor(0,0,0,0);c.pos=gl.getAttribLocation(program,'aPosition');c.color=gl.getAttribLocation(program,'aColor');c.start=performance.now();c.plot.classList.add('gpuPlot');c.plot.dataset.renderer='webgl';draw(c,0);wake();}catch{startProjected(c);}}
 function startProjected(c){try{let ctx=c.canvas.getContext('2d',{alpha:true});if(!ctx){const clone=c.canvas.cloneNode(false);c.canvas.replaceWith(clone);c.canvas=clone;ctx=clone.getContext('2d',{alpha:true});}if(!ctx)return;c.ctx=ctx;c.start=performance.now();c.plot.classList.add('gpuPlot');c.plot.dataset.renderer='canvas';draw(c,0);wake();}catch{c.plot.classList.remove('gpuPlot');c.plot.dataset.renderer='css';}}
 function draw(c,progress){const {gl,canvas,values}=c;if(!c.ctx&&(!gl||gl.isContextLost()||!c.program))return;const r=c.plot.getBoundingClientRect();if(!r.width||!r.height)return;
   const ratio=Math.min(devicePixelRatio||1,1.5,800/Math.max(r.width,r.height));const w=Math.max(1,Math.round(r.width*ratio)),h=Math.max(1,Math.round(r.height*ratio));if(canvas.width!==w||canvas.height!==h){canvas.width=w;canvas.height=h;if(!c.ctx)gl.viewport(0,0,w,h);}if(!c.ctx)gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT);
   const yaw=(Number(d.querySelector('#studioAngle')?.value)||0)*Math.PI/180+.23,pitch=.32,cs=Math.cos(yaw),sn=Math.sin(yaw),cp=Math.cos(pitch),sp=Math.sin(pitch),aspect=w/h,scale=Math.min(.62,aspect*.44),N=values.length,max=Math.max(1,...values),tri=[],lines=[];
   function project(x,y,z){const a=x*cs-z*sn,b=x*sn+z*cs,yy=y*cp-b*sp,zz=y*sp+b*cp,k=4.8/(4.8-zz);return [a*scale*k/aspect,yy*scale*k-.04,-zz*.18];}
   function push(out,p,col){out.push(...project(...p),...col);}
   function face(p,col){for(const i of [0,1,2,0,2,3])push(tri,p[i],col);}
   function line(a,b,col){push(lines,a,col);push(lines,b,col);}
   const floor=-.90,front=.55,back=-.55;
   for(let i=0;i<=8;i++){const x=-1.8+i*.45;line([x,floor,back],[x,floor,front],[.20,.31,.41]);}
   for(let i=0;i<=5;i++){const y=floor+i*.45;line([-1.8,y,back],[1.8,y,back],[.14,.23,.32]);}
   for(let i=0;i<=4;i++){const z=back+i*(front-back)/4;line([-1.8,floor,z],[1.8,floor,z],[.19,.30,.40]);}
   const spacing=3.2/Math.max(1,N),bw=Math.min(.48,spacing*.68);values.forEach((v,i)=>{const x=-1.6+spacing*(i+.5),x0=x-bw/2,x1=x+bw/2,z0=-.23,z1=.23,y0=floor,p=Math.max(0,Math.min(1,progress*1.4-i*.075)),e=1-Math.pow(1-p,3),y1=y0+v/max*2.04*e;const a=[x0,y0,z0],b=[x1,y0,z0],c0=[x1,y1,z0],d0=[x0,y1,z0],e0=[x0,y0,z1],f=[x1,y0,z1],g=[x1,y1,z1],hh=[x0,y1,z1];if(y1>y0){face([a,b,c0,d0],[.12,.34,.57]);face([e0,f,g,hh],[.25,.65,.84]);face([b,f,g,c0],[.11,.34,.53]);face([a,e0,hh,d0],[.16,.44,.65]);face([d0,c0,g,hh],[.65,.91,1]);for(const [u,vv] of [[d0,c0],[c0,g],[g,hh],[hh,d0],[e0,hh],[f,g]])line(u,vv,[.77,.95,1]);}});
   function render(array,mode){if(!array.length)return;gl.bindBuffer(gl.ARRAY_BUFFER,c.buffer);gl.bufferData(gl.ARRAY_BUFFER,new Float32Array(array),gl.DYNAMIC_DRAW);gl.enableVertexAttribArray(c.pos);gl.enableVertexAttribArray(c.color);gl.vertexAttribPointer(c.pos,3,gl.FLOAT,false,24,0);gl.vertexAttribPointer(c.color,3,gl.FLOAT,false,24,12);gl.drawArrays(mode,0,array.length/6);}
   if(c.ctx){const ctx=c.ctx;ctx.clearRect(0,0,w,h);const pix=(a,b)=>[(a+1)*w/2,(1-b)*h/2];const color=(a,i)=>`rgb(${Math.round(a[i]*255)},${Math.round(a[i+1]*255)},${Math.round(a[i+2]*255)})`;const ground=[],edge=[],faces=[];
     for(let i=0;i<lines.length;i+=12){(lines[i+3]>.5?edge:ground).push(i);}function strokes(list){for(const i of list){ctx.beginPath();ctx.moveTo(...pix(lines[i],lines[i+1]));ctx.lineTo(...pix(lines[i+6],lines[i+7]));ctx.strokeStyle=color(lines,i+3);ctx.lineWidth=ratio*.8;ctx.stroke();}}
     strokes(ground);for(let i=0;i<tri.length;i+=36){faces.push({i,z:(tri[i+2]+tri[i+8]+tri[i+14]+tri[i+32])/4});}faces.sort((a,b)=>b.z-a.z);for(const {i} of faces){ctx.beginPath();ctx.moveTo(...pix(tri[i],tri[i+1]));ctx.lineTo(...pix(tri[i+6],tri[i+7]));ctx.lineTo(...pix(tri[i+12],tri[i+13]));ctx.lineTo(...pix(tri[i+30],tri[i+31]));ctx.closePath();ctx.fillStyle=color(tri,i+3);ctx.fill();ctx.strokeStyle='#bdefff35';ctx.lineWidth=ratio*.7;ctx.stroke();}return;}
   render(tri,gl.TRIANGLES);render(lines,gl.LINES);
 }
 function frame(t){raf=0;const c=current;if(!c||!visible||paused()||dash.hidden||d.hidden||(!c.program&&!c.ctx))return;const p=Math.min(1,(t-c.start)/950);draw(c,p);if(p<1)raf=requestAnimationFrame(frame);}
 function wake(){if(!raf&&current&&visible&&!paused()&&!d.hidden&&!dash.hidden&&(current.program||current.ctx))raf=requestAnimationFrame(frame);}
 function attach(){dirty=false;const plot=view.querySelector('.studioPlot');if(current?.plot===plot){if(plot&&!paused()){initialize(current);wake();}return;}release();if(!plot)return;const canvas=plot.querySelector('.meshPlot');if(!canvas)return;const values=plot.dataset.values?.split(',').map(x=>Math.max(0,Number(x)||0)).slice(0,6)||[];if(!values.length)return;const c={plot,canvas,values,attempted:false,gl:null,program:null,start:0};current=c;plot.dataset.renderer='css';canvas.addEventListener('webglcontextlost',e=>{e.preventDefault();if(current===c){plot.classList.remove('gpuPlot');plot.dataset.renderer='css';c.program=null;startProjected(c);}});if('IntersectionObserver'in window){io=new IntersectionObserver(es=>{if(current!==c)return;visible=es[0].isIntersecting;if(visible){initialize(c);wake();}else if(raf){cancelAnimationFrame(raf);raf=0;}},{rootMargin:'0px',threshold:.06});io.observe(plot);}else{visible=true;initialize(c);}if('ResizeObserver'in window){resize=new ResizeObserver(()=>{if(current===c&&(c.program||c.ctx)&&visible&&!paused())wake();});resize.observe(plot);}}
 function schedule(){if(!dirty){dirty=true;requestAnimationFrame(attach);}}
 new MutationObserver(schedule).observe(view,{childList:true,subtree:true});
 d.addEventListener('input',e=>{if(e.target.id==='studioAngle'&&(current?.program||current?.ctx)&&visible&&!paused()){current.start=performance.now()-1000;wake();}});
 function state(){if(paused()){if(raf)cancelAnimationFrame(raf);raf=0;current?.plot.classList.remove('gpuPlot');}else if(current){if(current.program||current.ctx){current.plot.classList.add('gpuPlot');wake();}else initialize(current);}}
 new MutationObserver(state).observe(root,{attributes:true,attributeFilter:['class']});mq.addEventListener?.('change',state);d.addEventListener('visibilitychange',()=>{if(d.hidden&&raf){cancelAnimationFrame(raf);raf=0;}else wake();});new MutationObserver(()=>{if(dash.hidden){if(raf)cancelAnimationFrame(raf);raf=0;}else schedule();}).observe(dash,{attributes:true,attributeFilter:['hidden']});schedule();
})();

/* V12: original opening film, with a continuous perspective camera and a world-space particle field.
   Canvas 2D projection (no GPU required). No network, no audio, no third-party assets. */
(()=>{
  const d=document,root=d.documentElement,film=d.querySelector('#brandIntro'),canvas=d.querySelector('#arrivalWorld');
  if(!film||!canvas)return;
  const mq=matchMedia('(prefers-reduced-motion: reduce)'),skip=d.querySelector('#introSkip'),replay=d.querySelector('#replayIntro'),landing=d.querySelector('#landing'),dashboard=d.querySelector('#dashboard'),center=film.querySelector('.arrivalCenter'),emblem=film.querySelector('.introEmblem'),name=film.querySelector('.introName'),words=[...name.children],sub=center.querySelector('p'),final=film.querySelector('.arrivalFinal'),time=d.querySelector('#arrivalTime');
  const D=6400, clamp=(n,a=0,b=1)=>Math.max(a,Math.min(b,n)),smooth=(a,b,t)=>{let x=clamp((t-a)/(b-a));return x*x*(3-2*x)},mix=(a,b,t)=>a+(b-a)*t;
  let seed=319;const rand=()=>{seed=(Math.imul(seed,1664525)+1013904223)>>>0;return seed/4294967296};
  const grass=Array.from({length:4200},(_,i)=>({x:(rand()-.5)*(i<2600?52:150),z:i<2600?-29+rand()*52:23+rand()*122,h:.12+rand()*.65,c:rand(),lean:(rand()-.5)*.6,ph:rand()*6.28}));
  const particles=Array.from({length:155},()=>({x:(rand()-.5)*55,y:rand()*13-1,z:rand()*85+2,phase:rand()*6.28,v:.6+rand()*2,size:.03+rand()*.13,c:rand()}));
  const haze=Array.from({length:8},()=>({x:rand(),y:rand()*.65+.07,r:.16+rand()*.18,p:rand()*6.28}));
  let w=1,h=1,dpr=1,raf=0,t0=0,closing=0,active=false,oldOverflow='',focusBefore=null,oldInert=[],lastSecond=-1;
  let ctx=null;try{ctx=canvas.getContext('2d',{alpha:false});}catch{}
  function size(){const r=film.getBoundingClientRect();w=Math.max(1,r.width);h=Math.max(1,r.height);dpr=Math.min(devicePixelRatio||1,w<600?1.5:1.65);canvas.width=Math.round(w*dpr);canvas.height=Math.round(h*dpr);}
  function path(points,fill,stroke,line=1){if(points.length<2)return;ctx.beginPath();ctx.moveTo(points[0][0],points[0][1]);for(let i=1;i<points.length;i++)ctx.lineTo(points[i][0],points[i][1]);if(fill){ctx.closePath();ctx.fillStyle=fill;ctx.fill()}if(stroke){ctx.strokeStyle=stroke;ctx.lineWidth=line;ctx.stroke()}}
  function glow(x,y,r,inner,outer='rgba(96,177,234,0)'){if(r<1)return;const g=ctx.createRadialGradient(x,y,0,x,y,r);g.addColorStop(0,inner);g.addColorStop(1,outer);ctx.fillStyle=g;ctx.fillRect(x-r,y-r,r*2,r*2)}
  function world(t){if(!ctx)return;const a=smooth(2.65,5.8,t),fog=1-smooth(2.5,5.1,t),zoom=smooth(3.05,6.35,t),mobile=w<600, camZ=mix(-27,-5,zoom),camY=mix(3.2,5.5,a),f=h*.90,horizon=h*mix(.53,.44,a),centerX=w*.5;
    ctx.setTransform(dpr,0,0,dpr,0,0);ctx.globalAlpha=1;ctx.globalCompositeOperation='source-over';
    const sky=ctx.createLinearGradient(0,0,0,h);sky.addColorStop(0,'#061221');sky.addColorStop(.42,a>.5?'#16324c':'#24425c');sky.addColorStop(.58,'#466781');sky.addColorStop(1,'#0a1625');ctx.fillStyle=sky;ctx.fillRect(0,0,w,h);
    glow(w*.51,horizon*.82,Math.max(w,h)*.66,`rgba(159,205,237,${.16+.20*fog})`);
    for(const p of haze){const x=(p.x+.021*t*Math.sin(p.p))*w,y=p.y*h+Math.sin(t*.3+p.p)*h*.035;glow(x,y,p.r*Math.max(w,h),`rgba(164,202,227,${.026+.031*fog})`)}
    const proj=(x,y,z)=>{const dz=z-camZ;if(dz<.45)return null;let q=f/dz;return[centerX+x*q,horizon+(camY-y)*q,q]};
    // Distant bowl and layered seating. Elliptical geometry stays in a single coordinate system.
    const arc=(rx,rz,y)=>Array.from({length:65},(_,i)=>{const ang=Math.PI+i/64*Math.PI;return proj(rx*Math.cos(ang),y,85-rz*Math.sin(ang))}).filter(Boolean);
    ctx.globalAlpha=.20+.8*a;
    const roof=arc(68,50,17),upper=arc(65,49,13),lower=arc(58,43,2),rim=arc(57,43,1.6);
    path([...roof,...upper.slice().reverse()],'#233e55');path([...upper,...lower.slice().reverse()],'#102d43');path([...lower,...rim.slice().reverse()],'#7291a7');
    for(let j=0;j<7;j++){const q=j/7;path(arc(mix(58,65,q),mix(43,49,q),mix(2,13,q)),null,'#7599b244',.8)}
    for(let i=0;i<65;i+=4){const p=roof[i],q=lower[i];if(p&&q)path([p,q],null,'#90a9bf36',1)}
    path(roof,null,'#a7d1ee88',1.2);
    // Grass surface is a perspective field, not a still background.
    const turf=ctx.createLinearGradient(0,horizon,0,h);turf.addColorStop(0,'#345c61');turf.addColorStop(.28,'#193c42');turf.addColorStop(1,'#061a24');
    ctx.fillStyle=turf;ctx.fillRect(0,horizon+1,w,h-horizon); // bowl is painted back above the field
    path([...roof,...upper.slice().reverse()],'#253f55');path([...upper,...lower.slice().reverse()],'#122e41');for(let j=0;j<7;j++){const q=j/7;path(arc(mix(58,65,q),mix(43,49,q),mix(2,13,q)),null,'#7599b24f',.85)}path(roof,null,'#a7d1ee88',1.3);
    for(let z=0;z<132;z+=12){const p=[proj(-80,0,z),proj(80,0,z),proj(80,0,z+6),proj(-80,0,z+6)];if(p.every(Boolean))path(p,'rgba(125,189,177,.055)')}
    const boundary=Array.from({length:97},(_,i)=>{const q=i/96*2*Math.PI;return proj(49*Math.cos(q),.035,65+40*Math.sin(q))}).filter(Boolean);path(boundary,null,'#a1cbd87a',1.2);
    const pitch=[proj(-2,0,43),proj(2,0,43),proj(2,0,65),proj(-2,0,65)];if(pitch.every(Boolean)){path(pitch,'#b4b7a4b8','#e1e3d093',.8);for(let z of [46,62])path([proj(-2,0,z),proj(2,0,z)],null,'#edf4ebba',1.1)}
    // Close grass forms a wind-swept foreground; far grass remains a finer texture. Batch paths by colour.
    const groups=[[],[],[],[]];
    for(const g of grass){if(mobile&&g.c<.32)continue;const p=proj(g.x,0,g.z);if(!p||p[0]<-25||p[0]>w+25||p[1]<horizon||p[1]>h+80)continue;const q=proj(g.x+g.lean*.3+Math.sin(t*1.8+g.ph)*g.h*.25,g.h,g.z);if(!q)continue;groups[Math.min(3,Math.floor(g.c*4))].push([p,q]);}
    const grassColors=['#23595c88','#377b788f','#70aeab9f','#b1ddd1aa'];
    groups.forEach((group,i)=>{ctx.beginPath();for(const [p,q] of group){ctx.moveTo(p[0],p[1]);ctx.quadraticCurveTo(p[0],(p[1]+q[1])*.52,q[0],q[1]);}ctx.strokeStyle=grassColors[i];ctx.lineWidth=.7+i*.20;ctx.stroke()});
    // Stumps and bails stand at each end of the pitch.
    for(const z of [43,65])for(const x of [-.22,0,.22]){const p=proj(x,0,z),q=proj(x,.78,z);if(p&&q)path([p,q],null,'#eaf2efce',Math.max(1,p[2]*.065));}
    for(const z of [43,65]){const p=proj(-.28,.8,z),q=proj(.28,.8,z);if(p&&q)path([p,q],null,'#eaf2efce',1.2)}
    // Four illuminated floodlight masts with perspective-scaled lights and haze.
    for(const [x,z] of [[-48,43],[48,43],[-54,104],[54,104]]){const b=proj(x,0,z),p=proj(x,22,z);if(!b||!p)continue;path([b,p],null,'#9db7c982',Math.max(1,p[2]*.15));const sw=p[2]*3.8,sh=p[2]*1.35;const beam=ctx.createLinearGradient(p[0],p[1],centerX,h*.78);beam.addColorStop(0,'#bbdfff20');beam.addColorStop(1,'#bbdfff00');path([[p[0]-sw*.3,p[1]],[centerX+(x<0?-w*.09:w*.09),h*.85],[centerX+(x<0?w*.25:-w*.25),h*.88],[p[0]+sw*.3,p[1]]],beam);ctx.fillStyle='#142c40';ctx.fillRect(p[0]-sw/2,p[1]-sh/2,sw,sh);for(let j=0;j<3;j++)for(let k=0;k<7;k++){ctx.fillStyle='#dbf2ff';ctx.fillRect(p[0]-sw/2+(k+.28)*sw/7,p[1]-sh/2+(j+.20)*sh/3,Math.max(.6,sw*.085),Math.max(.6,sh*.19))}glow(p[0],p[1],Math.min(w,h)*.25,'rgba(159,220,255,.20)');glow(p[0],p[1],sw*1.7,'rgba(227,246,255,.32)')}
    ctx.globalAlpha=1;
    // Initial dense fog recedes as the camera advances. It never masks the skip control.
    const mist=ctx.createLinearGradient(0,0,0,h);mist.addColorStop(0,`rgba(8,24,41,${.34*fog})`);mist.addColorStop(.46,`rgba(35,63,85,${.65*fog})`);mist.addColorStop(.77,`rgba(10,25,40,${.75*fog})`);mist.addColorStop(1,`rgba(5,15,26,${.85*fog})`);ctx.fillStyle=mist;ctx.fillRect(0,0,w,h);
    // Drifting silver-blue flakes, animated in depth. Larger near-camera particles are softly blurred.
    const flakes=[];for(const p of particles){if(mobile&&p.c<.22)continue;const z=camZ+2+((p.z-t*p.v*1.8+170)%85),x=p.x+Math.sin(t*.48+p.phase)*2.1,y=p.y-Math.sin(t*.35+p.phase)*1.7;const q=proj(x,y,z);if(!q)continue;const r=clamp(q[2]*p.size, .55, mobile?7:11);if(q[0]<-20||q[0]>w+20||q[1]<-20||q[1]>h+20)continue;flakes.push({q,r,p,z})}flakes.sort((x,y)=>y.z-x.z);
    for(const {q,r,p} of flakes){const flicker=.26+.48*(.5+.5*Math.sin(t*1.7+p.phase));ctx.save();ctx.translate(q[0],q[1]);ctx.rotate(p.phase+t*.22);ctx.globalAlpha=flicker*(.55+.45*fog);if(r>4){ctx.shadowColor='#b0e2ff';ctx.shadowBlur=r*1.6}ctx.fillStyle=p.c>.72?'#d9f1ff':'#77bce6';ctx.beginPath();ctx.moveTo(-r,0);ctx.quadraticCurveTo(0,-r*.7,r,0);ctx.quadraticCurveTo(0,r*.55,-r,0);ctx.fill();ctx.restore()}
    ctx.globalAlpha=1;
  }
  function paint(t){const p=clamp(t/6.4);film.style.setProperty('--film-time',p.toFixed(4));const fade=1-smooth(3.1,4.05,t),reveal=smooth(.35,1.55,t);center.style.opacity=fade;emblem.style.opacity=reveal;emblem.style.transform=`translateY(${(1-reveal)*15-smooth(3,4.1,t)*22}px) scale(${.91+.09*reveal+.13*smooth(3,4.2,t)})`;name.style.opacity=smooth(.95,1.5,t);words.forEach((word,i)=>{word.style.clipPath=`inset(0 ${100*(1-smooth(1.02+i*.28,1.95+i*.28,t))}% 0 0)`});sub.style.opacity=smooth(1.75,2.4,t);final.style.opacity=smooth(4.32,5.2,t)*(1-smooth(6.12,6.4,t));final.style.transform=`translateY(${(1-smooth(4.3,5.3,t))*12}px)`;const sec=Math.min(6,Math.floor(t));if(sec!==lastSecond){time.textContent=`0${sec} / 06`;lastSecond=sec}world(t);}
  function release(){if(!active)return;active=false;cancelAnimationFrame(raf);raf=0;clearTimeout(closing);film.hidden=true;film.classList.remove('depart');root.style.overflow=oldOverflow;oldInert.forEach(([el,v])=>el.inert=v);oldInert=[];root.style.setProperty('--intro-offset','0ms');if(film.contains(d.activeElement)||d.activeElement===d.body){const next=focusBefore?.isConnected&&!focusBefore.closest('[hidden]')?focusBefore:landing?.hidden?d.querySelector('#heading'):d.querySelector('#loginHero');next?.focus?.({preventScroll:true})}}
  function finish(immediate=false){if(!active||film.classList.contains('depart'))return;cancelAnimationFrame(raf);raf=0;root.style.setProperty('--intro-offset','0ms');if(immediate){release();return}film.classList.add('depart');closing=setTimeout(release,660)}
  function frame(now){if(!active)return;const t=Math.min(6.4,(now-t0)/1000);paint(t);if(t>=6.4){finish();return}raf=requestAnimationFrame(frame)}
  function start(manual=false){if(active||mq.matches||root.classList.contains('motionPaused'))return;active=true;focusBefore=d.activeElement;oldOverflow=root.style.overflow;root.style.overflow='hidden';oldInert=[...d.body.children].filter(el=>el!==film&& !['SCRIPT','STYLE'].includes(el.tagName)).map(el=>[el,el.inert]);oldInert.forEach(([el])=>el.inert=true);film.classList.remove('depart');film.hidden=false;lastSecond=-1;if(!manual)root.style.setProperty('--intro-offset','5900ms');size();paint(0);skip.focus({preventScroll:true});t0=performance.now();raf=requestAnimationFrame(frame);try{sessionStorage.setItem('gm-v12-intro','1')}catch{}}
  skip.addEventListener('click',()=>finish());replay?.addEventListener('click',()=>{if(!mq.matches&&!root.classList.contains('motionPaused')){window.scrollTo({top:0,behavior:'instant'});start(true)}});
  d.addEventListener('keydown',e=>{if(!active)return;if(e.key==='Escape'){e.preventDefault();finish()}else if(e.key==='Tab'){e.preventDefault();skip.focus({preventScroll:true})}});
  mq.addEventListener?.('change',()=>{if(mq.matches&&active){if(film.classList.contains('depart'))release();else finish(true)}});
  addEventListener('resize',()=>{if(active){size();paint(Math.min(6.4,(performance.now()-t0)/1000))}},{passive:true});
  d.addEventListener('visibilitychange',()=>{if(d.hidden&&active){if(film.classList.contains('depart'))release();else finish(true)}});
  let played=false;try{played=sessionStorage.getItem('gm-v12-intro')==='1'}catch{}if(!played)start();
})();
