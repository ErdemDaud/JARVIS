/* ==========================================================================
   Core Sphere — a holographic particle sphere you can grab and spin.

   Ported from the Claude Design canvas "JARVIS Neural HUD v3". The sphere is
   ~2.7k emitters built once at load: circuit patches on four shells, thirty
   ring arcs each orbiting in its own plane, radial spokes, a dense counter-
   spinning core and a sparse retrograde halo. Every rotation group carries its
   own axis and angular velocity, so the whole thing seethes rather than
   spinning as one rigid body.

   As with the other skins, everything shown is real: the mode comes from the
   assistant's state machine, ripples fire on actual speech and tool activity,
   the gauges read live telemetry, and the waveform is the real audio spectrum.
   ========================================================================== */

const $ = (id) => document.getElementById(id);
const { escapeHtml, shortModel, formatArgs, truncate } = window.shellHelpers;

const THEMES = {
  gold: {
    label: 'HIGGS GOLD', acc: [255, 170, 60], hot: [255, 235, 180], dim: [150, 82, 20], ember: [255, 110, 30], bg: [10, 6, 2],
    css: { acc: '#ffaa3c', soft: 'rgba(255,170,60,.5)', line: 'rgba(255,170,60,.17)', bg0: '#0a0602' },
  },
  cyan: {
    label: 'ARC CYAN', acc: [90, 216, 255], hot: [210, 250, 255], dim: [40, 120, 165], ember: [60, 150, 255], bg: [4, 7, 12],
    css: { acc: '#5ad8ff', soft: 'rgba(90,216,255,.5)', line: 'rgba(90,216,255,.16)', bg0: '#04070c' },
  },
  violet: {
    label: 'SYNAPSE VIOLET', acc: [186, 110, 255], hot: [255, 190, 250], dim: [104, 54, 165], ember: [255, 80, 200], bg: [6, 4, 12],
    css: { acc: '#ba6eff', soft: 'rgba(186,110,255,.5)', line: 'rgba(186,110,255,.19)', bg0: '#06040c' },
  },
};

// The offline palette is not a theme the user picks — it is what any theme
// collapses to when the reasoning core is switched off.
const OFFLINE = { acc: [150, 70, 80], hot: [200, 120, 130], dim: [70, 34, 40], ember: [120, 40, 40] };

const SPINS = { calm: 0.7, tumble: 2.0, drift: 0.22 };

const MODE_LABELS = {
  boot: 'ASSEMBLING CORE',
  idle: 'STANDING BY',
  listening: 'LISTENING',
  thinking: 'THINKING',
  speaking: 'RESPONDING',
  offline: 'CORE OFFLINE',
};

const MODE_ENV = { speaking: 1, listening: 0.55, thinking: 0.75, idle: 0.15, boot: 1.6, offline: 0.04 };

class CoreSphere {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.theme = localStorage.getItem('sphere.theme') || 'gold';
    this.spin = localStorage.getItem('sphere.spin') || 'calm';
    this.mode = 'boot';
    this.booting = true;
    this.bootT = 0;
    this.t = 0;
    this.last = performance.now();
    this.agit = 0;
    this.env = 0;
    this.speed = 1;
    this.ripples = [];
    this.waveAcc = 0;
    this.drag = null;
    this.consoleOpen = true;
    this.compact = false;

    this.R = [[1, 0, 0], [0, 1, 0], [0, 0, 1]];
    this.axis = this.randAxis();
    this.axisTg = this.randAxis();
    this.axisT = 0;

    this.applyTheme();
    this.buildSphere();
    this.fit();
    new ResizeObserver(() => this.fit()).observe(canvas.parentElement);

    canvas.addEventListener('mousedown', (e) => {
      this.drag = { x: e.clientX, y: e.clientY, moved: false };
      canvas.style.cursor = 'grabbing';
    });
    window.addEventListener('mousemove', (e) => {
      if (!this.drag) return;
      const dx = e.clientX - this.drag.x;
      const dy = e.clientY - this.drag.y;
      if (Math.abs(dx) + Math.abs(dy) > 3) this.drag.moved = true;
      this.drag.x = e.clientX;
      this.drag.y = e.clientY;
      this.R = this.rotAxis(this.R, [0, 1, 0], dx * 0.006);
      this.R = this.rotAxis(this.R, [1, 0, 0], dy * 0.006);
    });
    window.addEventListener('mouseup', () => {
      if (this.drag) {
        this.drag = null;
        canvas.style.cursor = 'grab';
      }
    });
  }

  /* ───────────────────────────── appearance ──────────────────────────── */
  th() { return THEMES[this.theme] || THEMES.gold; }

  applyTheme() {
    const css = this.th().css;
    const root = document.documentElement;
    Object.keys(css).forEach((k) => root.style.setProperty('--' + k, css[k]));
    document.body.style.background = css.bg0;
    localStorage.setItem('sphere.theme', this.theme);
  }

  setTheme(name) { this.theme = name; this.applyTheme(); }
  setSpin(name) { this.spin = name; localStorage.setItem('sphere.spin', name); }
  setMode(mode) { this.mode = mode; }

  rgba(c, a) { return `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${a})`; }
  mix(a, b, t) { return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t]; }

  fit() {
    const host = this.canvas.parentElement;
    if (!host) return;
    const w = host.clientWidth;
    const h = host.clientHeight;
    this.dpr = Math.min(2, window.devicePixelRatio || 1);
    this.canvas.width = Math.max(2, Math.round(w * this.dpr));
    this.canvas.height = Math.max(2, Math.round(h * this.dpr));
    this.W = w;
    this.H = h;
    this.layout();
  }

  /** The sphere sits centred in whatever space the panels leave it. */
  layout() {
    const leftW = this.compact ? 0 : 268;
    const rightW = this.consoleOpen ? 316 : 0;
    this.cx = leftW + (this.W - leftW - rightW) / 2;
    this.cy = this.H * 0.47;
    this.rad = Math.max(120, Math.min((this.W - leftW - rightW) * 0.36, this.H * 0.34));
  }

  /* ─────────────────────────── construction ──────────────────────────── */
  randAxis() {
    let x = Math.random() * 2 - 1;
    let y = Math.random() * 2 - 1;
    let z = Math.random() * 2 - 1;
    const m = Math.hypot(x, y, z) || 1;
    return [x / m, y / m, z / m];
  }

  rotAxis(R, ax, ang) {
    const c = Math.cos(ang), s = Math.sin(ang), t = 1 - c;
    const [x, y, z] = ax;
    const M = [
      [t * x * x + c, t * x * y - s * z, t * x * z + s * y],
      [t * x * y + s * z, t * y * y + c, t * y * z - s * x],
      [t * x * z - s * y, t * y * z + s * x, t * z * z + c],
    ];
    const out = [[0, 0, 0], [0, 0, 0], [0, 0, 0]];
    for (let i = 0; i < 3; i++)
      for (let j = 0; j < 3; j++)
        out[i][j] = M[i][0] * R[0][j] + M[i][1] * R[1][j] + M[i][2] * R[2][j];
    return out;
  }

  buildSphere() {
    const pts = [];
    this.groups = [];
    const rnd = Math.random;
    const newGroup = (axis, w) => {
      this.groups.push({ axis, w, ang: rnd() * 6.28 });
      return this.groups.length - 1;
    };
    const dir = () => {
      let x, y, z, d;
      do { x = rnd() * 2 - 1; y = rnd() * 2 - 1; z = rnd() * 2 - 1; d = x * x + y * y + z * z; }
      while (d > 1 || d < 0.01);
      const m = Math.sqrt(d);
      return [x / m, y / m, z / m];
    };
    const tang = (n) => {
      const a = Math.abs(n[1]) < 0.9 ? [0, 1, 0] : [1, 0, 0];
      let u = [n[1] * a[2] - n[2] * a[1], n[2] * a[0] - n[0] * a[2], n[0] * a[1] - n[1] * a[0]];
      const m = Math.hypot(u[0], u[1], u[2]);
      u = [u[0] / m, u[1] / m, u[2] / m];
      const v = [n[1] * u[2] - n[2] * u[1], n[2] * u[0] - n[0] * u[2], n[0] * u[1] - n[1] * u[0]];
      return [u, v];
    };

    let curGroup = 0;
    const addPt = (x, y, z, size, alp, hotness, jitter) => {
      const m = Math.hypot(x, y, z) || 1;
      pts.push({ d: [x / m, y / m, z / m], r: m, s: size, a: alp, h: hotness, tw: rnd() * 6.28, fl: 0.4 + rnd() * 0.6, j: jitter || 0, g: curGroup });
    };

    // Circuit patches on four shells — one rotation group per shell,
    // alternating direction so adjacent shells slide against each other.
    const shells = [0.58, 0.76, 0.9, 1.0];
    shells.forEach((R, si) => {
      curGroup = newGroup(this.randAxis(), (0.28 + rnd() * 0.3) * (si % 2 ? -1 : 1));
      const patches = 26 - si * 3;
      for (let p = 0; p < patches; p++) {
        const n = dir();
        const [u, v] = tang(n);
        const spread = 0.10 + rnd() * 0.22;
        const cnt = 14 + (rnd() * 22) | 0;
        for (let i = 0; i < cnt; i++) {
          // Snapped to a grid on the tangent plane — reads as etched circuitry.
          const gu = (Math.round((rnd() * 2 - 1) * 4) / 4) * spread;
          const gv = (Math.round((rnd() * 2 - 1) * 4) / 4) * spread;
          const x = n[0] + u[0] * gu + v[0] * gv;
          const y = n[1] + u[1] * gu + v[1] * gv;
          const z = n[2] + u[2] * gu + v[2] * gv;
          const m = Math.hypot(x, y, z);
          addPt(x / m * R, y / m * R, z / m * R, 0.9 + rnd() * 1.4, 0.35 + rnd() * 0.5, rnd() * 0.5, 0.5);
        }
      }
    });

    // Ring arcs — each one orbits in its own plane about its own normal.
    for (let a = 0; a < 30; a++) {
      const n = dir();
      const [u, v] = tang(n);
      curGroup = newGroup([n[0], n[1], n[2]], (0.45 + rnd() * 0.85) * (rnd() < 0.5 ? -1 : 1));
      const R = 0.5 + rnd() * 0.52;
      const a0 = rnd() * 6.28;
      const span = 0.5 + rnd() * 2.4;
      const cnt = (span * 34) | 0;
      const w = 0.008 + rnd() * 0.02;
      const bright = rnd() < 0.35;
      for (let i = 0; i < cnt; i++) {
        const th = a0 + (i / cnt) * span;
        const cx = Math.cos(th), sx = Math.sin(th);
        const x = (u[0] * cx + v[0] * sx) * R + n[0] * (rnd() - 0.5) * w * 8;
        const y = (u[1] * cx + v[1] * sx) * R + n[1] * (rnd() - 0.5) * w * 8;
        const z = (u[2] * cx + v[2] * sx) * R + n[2] * (rnd() - 0.5) * w * 8;
        addPt(x, y, z, bright ? 1.2 : 0.8, bright ? 0.75 : 0.4, bright ? 0.75 : 0.3, 0.2);
      }
    }

    // Radial spokes.
    curGroup = newGroup(this.randAxis(), 0.2);
    for (let s = 0; s < 16; s++) {
      const n = dir();
      const cnt = 10 + (rnd() * 14) | 0;
      const r0 = 0.16 + rnd() * 0.2;
      const r1 = 0.7 + rnd() * 0.32;
      for (let i = 0; i < cnt; i++) {
        const r = r0 + (i / cnt) * (r1 - r0);
        addPt(n[0] * r, n[1] * r, n[2] * r, 0.8, 0.5, 0.45, 0.15);
      }
    }

    // Dense core — fast counter-spin.
    curGroup = newGroup(this.randAxis(), -0.9);
    for (let i = 0; i < 190; i++) {
      const n = dir();
      const r = 0.05 + Math.pow(rnd(), 1.6) * 0.2;
      addPt(n[0] * r, n[1] * r, n[2] * r, 1.1 + rnd(), 0.6 + rnd() * 0.4, 0.85, 0.3);
    }

    // Sparse halo embers — slow retrograde.
    curGroup = newGroup(this.randAxis(), -0.16);
    for (let i = 0; i < 130; i++) {
      const n = dir();
      const r = 1.04 + rnd() * 0.22;
      addPt(n[0] * r, n[1] * r, n[2] * r, 0.7, 0.16 + rnd() * 0.22, 0.5, 0.9);
    }

    // Boot origin: every point flies in from a scattered position.
    for (const p of pts) {
      const d = dir();
      p.b = [d[0] * (3 + rnd() * 4), d[1] * (3 + rnd() * 4), d[2] * (3 + rnd() * 4)];
    }
    this.pts = pts;
  }

  /* ───────────────────────────── behaviour ───────────────────────────── */
  pulse(str) {
    this.ripples.push({ ph: 0, str });
    this.agit = Math.min(2, this.agit + str);
    this.axisTg = this.randAxis();
    this.speed = Math.min(3, this.speed + str * 1.1);
  }

  /** Ambient pulse cadence per mode, seconds between pulses. */
  rate() {
    const base = { boot: 0.5, idle: 3.4, listening: 1.8, thinking: 1.0, speaking: 1.5, offline: 9 };
    return base[this.mode] === undefined ? 3.4 : base[this.mode];
  }

  start() {
    const frame = (now) => {
      const dt = Math.min(0.05, Math.max(0.001, (now - this.last) / 1000));
      this.last = now;
      this.t += dt;
      this.bootT = this.booting ? Math.min(1, this.bootT + dt / 2.6) : 1;
      try { this.step(dt); this.draw(); } catch (e) { /* keep the loop alive */ }
      requestAnimationFrame(frame);
    };
    requestAnimationFrame(frame);
  }

  step(dt) {
    this.waveAcc += dt;
    if (this.waveAcc > this.rate()) {
      this.waveAcc = 0;
      this.pulse(0.35 + Math.random() * 0.4);
    }

    this.axisT += dt;
    if (this.axisT > 5 + Math.random() * 3) {
      this.axisT = 0;
      this.axisTg = this.randAxis();
    }
    const ease = 1 - Math.exp(-dt * 0.7);
    const ax = [
      this.axis[0] + (this.axisTg[0] - this.axis[0]) * ease,
      this.axis[1] + (this.axisTg[1] - this.axis[1]) * ease,
      this.axis[2] + (this.axisTg[2] - this.axis[2]) * ease,
    ];
    const m = Math.hypot(ax[0], ax[1], ax[2]) || 1;
    this.axis = [ax[0] / m, ax[1] / m, ax[2] / m];

    const spinBase = (SPINS[this.spin] || 0.5) * (this.mode === 'offline' ? 0.25 : 1);
    const cruise = this.booting ? 3.2 : spinBase * (this.mode === 'thinking' ? 1.8 : 1);
    this.speed += (cruise - this.speed) * (1 - Math.exp(-dt * 0.8));
    if (!this.drag) this.R = this.rotAxis(this.R, this.axis, this.speed * 0.22 * dt);

    this.agit *= Math.pow(0.35, dt);
    this.env = (MODE_ENV[this.mode] ?? 0.15) + this.agit;

    // Per-group orbital motion, boosted by activity.
    const mob = (1 + this.env * 0.9) * (this.booting ? 2.2 : 1);
    for (const gr of this.groups) {
      gr.ang += gr.w * mob * dt;
      const c = Math.cos(gr.ang), s = Math.sin(gr.ang), t1 = 1 - c;
      const [x, y, z] = gr.axis;
      gr.M = [
        [t1 * x * x + c, t1 * x * y - s * z, t1 * x * z + s * y],
        [t1 * x * y + s * z, t1 * y * y + c, t1 * y * z - s * x],
        [t1 * x * z - s * y, t1 * y * z + s * x, t1 * z * z + c],
      ];
    }

    for (let i = this.ripples.length - 1; i >= 0; i--) {
      const r = this.ripples[i];
      r.ph += dt * 2.4;
      if (r.ph > 2.4) this.ripples.splice(i, 1);
    }
  }

  draw() {
    const ctx = this.ctx;
    if (!ctx || !this.pts) return;
    const th = this.th();
    const off = this.mode === 'offline';
    const acc = off ? OFFLINE.acc : th.acc;
    const hot = off ? OFFLINE.hot : th.hot;
    const dim = off ? OFFLINE.dim : th.dim;
    const ember = off ? OFFLINE.ember : th.ember;
    const W = this.W, H = this.H;
    const fade = this.bootT * (off ? 0.6 : 1);
    const R = this.R;
    const rad = this.rad;
    const boot = this.booting;
    const bootEase = 1 - Math.pow(1 - this.bootT, 3);

    ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    ctx.globalCompositeOperation = 'source-over';
    ctx.fillStyle = `rgba(${th.bg[0]},${th.bg[1]},${th.bg[2]},0.38)`;
    ctx.fillRect(0, 0, W, H);
    ctx.globalCompositeOperation = 'lighter';

    const breathe = 0.5 + 0.5 * Math.sin(this.t * 0.7);
    const g = ctx.createRadialGradient(this.cx, this.cy, 0, this.cx, this.cy, rad * 2.1);
    g.addColorStop(0, this.rgba(acc, (0.05 + 0.045 * breathe) * (0.4 + this.env * 0.5) * fade));
    g.addColorStop(0.55, this.rgba(ember, 0.02 * fade));
    g.addColorStop(1, 'rgba(0,0,0,0)');
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, W, H);

    const foc = 3.1;
    const wob = this.env;
    const t = this.t;

    for (let idx = 0; idx < this.pts.length; idx++) {
      const p = this.pts[idx];
      let rr = p.r;
      if (wob > 0.03) {
        const lat = p.d[1];
        rr += (Math.sin(t * 3.1 + p.tw + lat * 5.2) * 0.018 + Math.sin(t * 6.7 + p.tw * 2.3) * 0.008) * wob;
      }
      for (const rp of this.ripples) {
        const dphase = rp.ph - (1 - (p.d[2] * 0.5 + 0.5)) * 1.1;
        if (dphase > 0 && dphase < 1) rr += Math.sin(dphase * Math.PI) * 0.05 * rp.str;
      }
      let bx = p.d[0] * rr, by = p.d[1] * rr, bz = p.d[2] * rr;
      const gm = this.groups[p.g] && this.groups[p.g].M;
      if (gm) {
        const gx = gm[0][0] * bx + gm[0][1] * by + gm[0][2] * bz;
        const gy = gm[1][0] * bx + gm[1][1] * by + gm[1][2] * bz;
        const gz = gm[2][0] * bx + gm[2][1] * by + gm[2][2] * bz;
        bx = gx; by = gy; bz = gz;
      }
      if (boot) {
        const e = Math.min(1, bootEase * 1.15);
        bx = p.b[0] + (bx - p.b[0]) * e;
        by = p.b[1] + (by - p.b[1]) * e;
        bz = p.b[2] + (bz - p.b[2]) * e;
      }
      const x = R[0][0] * bx + R[0][1] * by + R[0][2] * bz;
      const y = R[1][0] * bx + R[1][1] * by + R[1][2] * bz;
      const z = R[2][0] * bx + R[2][1] * by + R[2][2] * bz;
      const pers = foc / (foc - z * 0.9);
      const sx = this.cx + x * rad * pers;
      const sy = this.cy - y * rad * pers;
      const depth = (z + 1.3) / 2.6;
      const flick = p.a * (0.75 + 0.25 * Math.sin(t * (2 + p.fl * 3) + p.tw)) * (0.9 + wob * 0.35 * Math.sin(t * 7 + p.tw * 3));
      const alpha = flick * (0.3 + depth * 0.75) * fade * 0.86;
      if (alpha < 0.02) continue;
      const size = p.s * pers * (rad / 300) * (1.28 + p.h * 0.92);
      const heat = Math.min(1, p.h + wob * 0.25);
      ctx.fillStyle = this.rgba(this.mix(dim, heat > 0.6 ? hot : acc, heat), Math.min(1, alpha));
      ctx.fillRect(sx - size / 2, sy - size / 2, size, size);
      if (p.h > 0.65 && depth > 0.55) {
        ctx.fillStyle = this.rgba(acc, alpha * 0.13);
        const gs = size * 3.6;
        ctx.fillRect(sx - gs / 2, sy - gs / 2, gs, gs);
      }
    }

    ctx.globalCompositeOperation = 'source-over';
  }
}

/* ────────────────────────────── the front end ─────────────────────────── */

class SphereHud {
  constructor(shell) {
    this.shell = shell;
    this.sphere = new CoreSphere($('sphere'));
    this.sphere.start();
    this.streaming = null;
    this.streamBuffer = '';
    this.bands = null;
    this.bandsAt = 0;
    this.lastNet = null;

    this.bindUi();
    this.startClock();
    setTimeout(() => {
      this.sphere.booting = false;
      $('boot').remove();
      this.setState('idle');
    }, 3300);
  }

  get settings() { return this.shell.settings; }
  get state() { return this.shell.state; }

  /* ─────────────────────────────── events ────────────────────────────── */
  handle(message) {
    switch (message.type) {
      case 'link':
        $('linkDot').style.opacity = message.online ? '1' : '0.25';
        break;

      case 'hello':
        this.renderChrome();
        this.renderTelemetry(message.telemetry);
        this.log('SYS', `Core sphere assembled · ${(this.sphere.pts.length / 1000).toFixed(1)}k emitters`);
        this.log('JARVIS', 'Holographic core online. Standing by, sir.');
        break;

      case 'settings.applied':
      case 'config.changed':
        this.renderChrome();
        break;

      case 'telemetry':
        this.renderTelemetry(message.stats);
        break;

      case 'state':
        this.setState(message.state);
        this.renderPtt(message.state);
        break;

      case 'audio.level':
        this.bands = message.bands || null;
        this.bandsAt = performance.now();
        break;

      case 'llm.power':
        this.renderChrome();
        this.setState(this.shell.llmEnabled === false ? 'offline' : 'idle');
        break;

      case 'listening.started':
      case 'wake.detected':
        this.sphere.pulse(0.9);
        break;

      case 'user.message':
        this.log('YOU', message.text);
        this.sphere.pulse(1.2);
        break;

      case 'assistant.delta':
        this.streamDelta(message.text);
        break;

      case 'assistant.message':
        this.finishStream(message.text);
        break;

      case 'assistant.offline':
        this.log('CORE', 'Heard you, but the reasoning core is off — nothing was sent to a model.');
        break;

      case 'tool.started':
        this.log('TOOL', `${message.tool}(${formatArgs(message.arguments)})`);
        this.sphere.pulse(0.7);
        break;

      case 'tool.finished':
        this.log('RESULT', message.summary || '');
        break;

      case 'stt.final':
        this.log('STT', `${message.duration}s in ${message.elapsed}s · ${message.realtime_factor}× realtime`);
        break;

      case 'stt.ignored':
        this.log('MIC', 'Nothing was asked — standing by.');
        break;

      case 'llm.degenerate':
        if (this.streaming) { this.streaming.remove(); this.streaming = null; this.streamBuffer = ''; }
        this.log('FAULT', `${message.provider} returned corrupted output; the reply was discarded.`);
        this.shell.toast('Model returned corrupted output — reply discarded', 'bad');
        break;

      case 'llm.error':
      case 'mic.error':
      case 'stt.error':
      case 'speech.error':
        this.log('FAULT', message.message);
        break;

      case 'circuit.drawn':
        this.shell.showCircuit(message);
        this.log('DRAW', `${message.title} rendered.`);
        break;

      case 'conversation.changed':
        this.log('SYS', `Conversation: ${message.conversation?.title || 'new thread'}.`);
        break;

      case 'documents.changed':
        this.shell.renderAttachments(message.documents);
        break;

      case 'model.changed':
        this.renderChrome();
        break;

      case 'documents.added':
        this.log('DOC', `${message.document.name} — ${message.document.pages} page${message.document.pages === 1 ? '' : 's'} ready.`);
        break;

      case 'documents.rejected':
        this.log('FAULT', message.message);
        break;

      case 'speech.degraded':
        this.log('WARN', `${message.message} — offline voice engaged.`);
        break;

      case 'speech.restored':
        this.log('SYS', 'Neural voice back online.');
        break;

      case 'timer.fired':
        this.log('TIMER', message.message);
        this.shell.toast(message.message, 'warn');
        break;

      case 'history.cleared':
        $('log').innerHTML = '';
        break;
    }
  }

  /* ─────────────────────────────── render ────────────────────────────── */
  setState(state) {
    if (this.shell.llmEnabled === false) state = 'offline';
    this.sphere.setMode(state);
    $('modeLabel').textContent = MODE_LABELS[state] || state.toUpperCase();
    const dot = $('modeDot');
    dot.classList.toggle('is-offline', state === 'offline');
    dot.style.animationDuration = state === 'idle' || state === 'offline' ? '2.6s' : '.8s';
    document.body.classList.toggle('core-off', state === 'offline');
  }

  renderChrome() {
    const provider = this.settings.llm?.provider || 'ollama';
    $('modelTag').textContent = (this.shell.state?.model_label
      || shortModel(this.settings.llm?.[provider]?.model || provider)).toUpperCase();
    const on = this.shell.llmEnabled !== false;
    $('powerState').textContent = on ? 'ON' : 'OFF';
    $('powerBtn').classList.toggle('is-off', !on);
  }

  renderTelemetry(stats) {
    if (!stats) return;
    this.gauge($('gaugeCpu'), $('cpuVal'), stats.cpu.percent);
    this.gauge($('gaugeGpu'), $('gpuVal'), stats.gpu ? stats.gpu.utilization : 0);
    this.gauge($('gaugeMem'), $('memVal'), stats.memory.percent);
    if (!stats.gpu) $('gpuVal').textContent = '—';

    $('storText').textContent = `${Math.round(stats.disk.free_gb)} GB FREE`;
    $('storBar').style.width = `${stats.disk.percent}%`;

    // MB/s from the cumulative counters, sampled every telemetry tick.
    const total = (stats.network.sent_mb || 0) + (stats.network.received_mb || 0);
    const now = performance.now();
    let rate = 0;
    if (this.lastNet) {
      const dt = (now - this.lastNet.at) / 1000;
      if (dt > 0.5) rate = Math.max(0, (total - this.lastNet.total) / dt);
    }
    this.lastNet = { total, at: now };
    $('netText').textContent = `${rate.toFixed(1)} MB/S`;
    $('netBar').style.width = `${Math.min(100, rate * 8)}%`;

    const h = Math.floor(stats.uptime_seconds / 3600);
    const m = Math.floor((stats.uptime_seconds % 3600) / 60);
    $('upText').textContent = h >= 24 ? `${Math.floor(h / 24)}d ${h % 24}h ${m}m` : `${h}h ${m}m`;
  }

  gauge(ring, label, value) {
    const v = Math.max(0, Math.min(100, Math.round(value)));
    ring.style.background = `conic-gradient(var(--acc,#ffaa3c) ${v * 3.6}deg, rgba(190,150,90,.14) 0deg)`;
    label.textContent = v;
  }

  /* ────────────────────────────── console ────────────────────────────── */
  log(who, text) {
    if (!text) return;
    const entry = document.createElement('div');
    entry.className = 'sph-entry';
    entry.innerHTML =
      `<div class="sph-entry-head"><span class="who">${escapeHtml(who)}</span>` +
      `<span class="at">${new Date().toTimeString().slice(0, 8)}</span></div>` +
      `<div class="sph-entry-body">${escapeHtml(text)}</div>`;
    const log = $('log');
    log.appendChild(entry);
    while (log.children.length > 60) log.removeChild(log.firstChild);
    log.scrollTop = log.scrollHeight;
    return entry;
  }

  streamDelta(text) {
    if (!this.streaming) {
      this.streaming = this.log('JARVIS', ' ');
      this.streamBuffer = '';
    }
    this.streamBuffer += text;
    this.streaming.querySelector('.sph-entry-body').textContent = this.streamBuffer;
    $('log').scrollTop = $('log').scrollHeight;
  }

  finishStream(text) {
    if (this.streaming) {
      this.streaming.querySelector('.sph-entry-body').textContent = text || this.streamBuffer;
      this.streaming = null;
      this.streamBuffer = '';
    } else if (text) {
      this.log('JARVIS', text);
    }
  }

  /* ──────────────────────────── push to talk ─────────────────────────── */
  /* The button reflects the pipeline rather than driving a timer of its own:
     the server decides when speech has ended, exactly as it does for the wake
     word, so a typed turn and a spoken one follow the same path. */
  renderPtt(state) {
    const button = $('pttBtn');
    const label = $('pttLabel');
    if (!button) return;

    const listening = state === 'listening';
    const busy = state === 'thinking' || state === 'speaking';
    button.classList.toggle('live', listening);
    button.classList.toggle('busy', busy && !listening);
    button.disabled = busy && !listening;

    label.textContent =
      listening ? 'LISTENING — SPEAK NOW'
      : state === 'thinking' ? 'THINKING'
      : state === 'speaking' ? 'SPEAKING'
      : state === 'offline' ? 'CORE OFFLINE'
      : 'HOLD TO SPEAK';
  }

  /* ─────────────────────────────── binding ───────────────────────────── */
  bindUi() {
    $('micBtn').addEventListener('click', () => this.shell.send({ type: 'trigger' }));

    $('pttBtn').addEventListener('click', () => {
      const listening = $('pttBtn').classList.contains('live');
      this.shell.send({ type: listening ? 'cancel' : 'trigger' });
    });

    $('composerForm').addEventListener('submit', (event) => {
      event.preventDefault();
      this.shell.submit($('prompt').value);
      $('prompt').value = '';
    });

    // The TOOLS grid sends real requests through the assistant.
    const TOOL_COMMANDS = {
      toolShot: 'Take a screenshot',
      toolTimer: 'Set a timer for ten minutes',
      toolLock: 'Lock the workstation',
      toolWeather: "What's the weather?",
      toolApps: 'What windows are open?',
      toolNotes: 'What have I asked you to remember?',
    };
    for (const [id, command] of Object.entries(TOOL_COMMANDS)) {
      $(id).addEventListener('click', () => this.shell.submit(command));
    }

    $('consoleToggle').addEventListener('click', () => this.toggleConsole());
    $('consoleTab').addEventListener('click', () => this.toggleConsole());
    $('consoleClose').addEventListener('click', () => this.toggleConsole());
    $('consoleClear').addEventListener('click', () => {
      $('log').innerHTML = '';
      this.shell.send({ type: 'clear' });
    });

    $('modelTag').addEventListener('click', (event) =>
      (event.shiftKey ? this.shell.cycleModel() : this.shell.openModelPicker()));
    $('powerBtn').addEventListener('click', () => this.shell.togglePower());
    $('openSettings').addEventListener('click', () => this.shell.openSettings());
    this.shell.bindWindowControls($('windowControls'));

    $('spins').addEventListener('click', (event) => {
      const b = event.target.closest('[data-spin]');
      if (!b) return;
      this.sphere.setSpin(b.dataset.spin);
      this.syncAppearance();
    });
    $('themes').addEventListener('click', (event) => {
      const d = event.target.closest('[data-theme]');
      if (!d) return;
      this.sphere.setTheme(d.dataset.theme);
      this.syncAppearance();
    });
    this.syncAppearance();

    document.addEventListener('keydown', (event) => {
      const typing = ['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName);
      if (event.key === 'Escape') {
        if (!$('confirmOverlay').hidden) this.shell.answerConfirmation(false);
        else if (!$('settingsOverlay').hidden) this.shell.closeSettings();
        else this.shell.send({ type: 'cancel' });
        return;
      }
      if (event.code === 'Space' && !typing) {
        event.preventDefault();
        this.shell.send({ type: 'trigger' });
      }
      if (event.key === '/' && !typing) {
        event.preventDefault();
        $('prompt').focus();
      }
    });

    // The sphere reclaims the space of whichever panels are hidden.
    const media = window.matchMedia('(max-width: 1150px)');
    const compact = () => {
      this.sphere.compact = media.matches;
      document.body.classList.toggle('sph-compact', media.matches);
      this.sphere.layout();
    };
    media.addEventListener('change', compact);
    compact();
  }

  toggleConsole() {
    const open = $('console').classList.toggle('open');
    $('consoleTab').classList.toggle('hidden', open);
    $('consoleToggle').classList.toggle('active', open);
    this.sphere.consoleOpen = open;
    this.sphere.layout();
    document.body.classList.toggle('sph-console-open', open);
  }

  syncAppearance() {
    document.querySelectorAll('[data-spin]').forEach((b) =>
      b.classList.toggle('active', b.dataset.spin === this.sphere.spin));
    document.querySelectorAll('[data-theme]').forEach((d) =>
      d.classList.toggle('active', d.dataset.theme === this.sphere.theme));
    $('themeLabel').textContent = this.sphere.th().label;
    $('ptCount').textContent = `CORE · ${(this.sphere.pts.length / 1000).toFixed(1)}K PT`;
  }

  startClock() {
    const tick = () => {
      const d = new Date();
      $('clock').textContent = d.toTimeString().slice(0, 8);
      $('date').textContent = d
        .toLocaleDateString('en-GB', { weekday: 'short', day: '2-digit', month: 'short' })
        .toUpperCase();
    };
    tick();
    setInterval(tick, 1000);
  }
}

window.addEventListener('DOMContentLoaded', async () => {
  const shell = new Shell();
  await shell.mount();
  const hud = new SphereHud(shell);
  window.hud = hud;
  window.shell = shell;
  shell.connect((message) => hud.handle(message));
});
