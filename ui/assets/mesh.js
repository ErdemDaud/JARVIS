/* ==========================================================================
   Neural Mesh — an endless procedural lattice you fly through.

   Ported from the Claude Design canvas "JARVIS Neural HUD v2". The mesh is not
   a stored model: cells and edges are derived from a hash of their integer
   coordinates, so the structure is infinite and deterministic. The camera
   drifts forwards for ever and the visible block is rebuilt whenever it crosses
   a cell boundary.

   Unlike the design mock, every value here is real: the mode comes from the
   assistant's own state machine, impulses fire on actual speech and tool
   activity, and the console is the live event log.
   ========================================================================== */

const $ = (id) => document.getElementById(id);
const { escapeHtml, shortModel, formatArgs, truncate } = window.shellHelpers;

const THEMES = {
  cyan: {
    label: 'ARC CYAN', acc: [90, 216, 255], hot: [205, 250, 255], dim: [48, 138, 186], bg: [4, 7, 12],
    css: { acc: '#5ad8ff', acc2: '#bdf3ff', bg0: '#04070c', line: 'rgba(90,216,255,.15)', soft: 'rgba(90,216,255,.5)' },
  },
  amber: {
    label: 'HIGGS AMBER', acc: [255, 152, 42], hot: [255, 230, 170], dim: [176, 96, 26], bg: [10, 6, 3],
    css: { acc: '#ff982a', acc2: '#ffe4a5', bg0: '#0a0603', line: 'rgba(255,152,42,.16)', soft: 'rgba(255,152,42,.5)' },
  },
  violet: {
    label: 'SYNAPSE VIOLET', acc: [186, 110, 255], hot: [255, 150, 240], dim: [118, 62, 186], bg: [6, 4, 12],
    css: { acc: '#ba6eff', acc2: '#ff91eb', bg0: '#06040c', line: 'rgba(186,110,255,.18)', soft: 'rgba(186,110,255,.5)' },
  },
};

const FLAVOURS = {
  web:     { label: 'WEB · ISOTROPIC', cell: [1.6, 1.6, 1.6], fill: 0.62, pEdge: 0.30, zBias: 0.00, trail: 0.40, far: 12.5 },
  columns: { label: 'COLUMNS · DEEP',  cell: [2.0, 2.0, 1.05], fill: 0.54, pEdge: 0.17, zBias: 0.34, trail: 0.52, far: 12.0 },
  fibre:   { label: 'FIBRE · SPARSE',  cell: [2.3, 2.3, 2.3], fill: 0.46, pEdge: 0.22, zBias: 0.05, trail: 0.85, far: 14.0 },
};

// Half the edge directions; each is tested forwards and backwards.
const OFFSETS = [
  [1, 0, 0], [0, 1, 0], [0, 0, 1], [1, 1, 0], [1, -1, 0], [1, 0, 1], [1, 0, -1],
  [0, 1, 1], [0, 1, -1], [1, 1, 1], [1, 1, -1], [1, -1, 1], [1, -1, -1],
];

const MODE_LABELS = {
  boot: 'ENTERING MESH',
  idle: 'STANDING BY',
  listening: 'LISTENING',
  thinking: 'THINKING',
  speaking: 'RESPONDING',
  offline: 'CORE OFFLINE',
};

class NeuralMesh {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.theme = localStorage.getItem('mesh.theme') || 'cyan';
    this.flavour = localStorage.getItem('mesh.flavour') || 'web';
    this.mode = 'boot';
    this.level = 0;
    this.booting = true;
    this.bootT = 0;
    this.t = 0;
    this.waveAcc = 0;
    this.mx = 0;
    this.my = 0;
    this.last = performance.now();

    this.applyTheme();
    this.fit();
    new ResizeObserver(() => this.fit()).observe(canvas.parentElement);
    window.addEventListener('mousemove', (e) => this.onMouse(e));
    this.resetCamera();
  }

  /* ───────────────────────────── appearance ──────────────────────────── */
  th() { return THEMES[this.theme] || THEMES.cyan; }
  fl() { return FLAVOURS[this.flavour] || FLAVOURS.web; }

  applyTheme() {
    const css = this.th().css;
    const root = document.documentElement;
    Object.keys(css).forEach((k) => root.style.setProperty('--' + k, css[k]));
    document.body.style.background = css.bg0;
    localStorage.setItem('mesh.theme', this.theme);
  }

  setTheme(name) { this.theme = name; this.applyTheme(); }
  setFlavour(name) {
    this.flavour = name;
    localStorage.setItem('mesh.flavour', name);
    this.resetCamera();
  }
  setMode(mode) { this.mode = mode; }
  setLevel(level) { this.level = level; }

  rgba(c, a) { return `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${a})`; }
  mix(a, b, t) { return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t]; }

  onMouse(e) {
    const r = this.canvas.getBoundingClientRect();
    this.mx = ((e.clientX - r.left) / r.width - 0.5) * 0.26;
    this.my = ((e.clientY - r.top) / r.height - 0.5) * -0.20;
  }

  fit() {
    const host = this.canvas.parentElement;
    if (!host) return;
    const w = host.clientWidth;
    const h = host.clientHeight;
    this.dpr = Math.min(2, window.devicePixelRatio || 1);
    this.canvas.width = Math.max(2, Math.round(w * this.dpr));
    this.canvas.height = Math.max(2, Math.round(h * this.dpr));
    this.W = w; this.H = h; this.cx = w / 2; this.cy = h / 2;
    this.foc = Math.min(w, h) * 1.05;
  }

  /* ─────────────────── procedural, unbounded structure ───────────────── */
  hash(i, j, k, salt) {
    let n = Math.imul(i, 374761393) ^ Math.imul(j, 668265263) ^ Math.imul(k, 1274126177) ^ Math.imul(salt + 1, 2246822519);
    n = Math.imul(n ^ (n >>> 13), 1274126177);
    return ((n ^ (n >>> 16)) >>> 0) / 4294967296;
  }
  hasCell(i, j, k) { return this.hash(i, j, k, 7) < this.fl().fill; }
  cellPos(i, j, k) {
    const C = this.fl().cell;
    return {
      x: (i + 0.5 + (this.hash(i, j, k, 11) - 0.5) * 0.8) * C[0],
      y: (j + 0.5 + (this.hash(i, j, k, 13) - 0.5) * 0.8) * C[1],
      z: (k + 0.5 + (this.hash(i, j, k, 17) - 0.5) * 0.8) * C[2],
    };
  }
  edgeP(index) {
    const f = this.fl();
    return f.pEdge + (OFFSETS[index][2] !== 0 ? f.zBias : 0);
  }
  linked(i, j, k, index) { return this.hash(i, j, k, 40 + index) < this.edgeP(index); }

  neighbours(i, j, k) {
    const out = [];
    for (let n = 0; n < OFFSETS.length; n++) {
      const o = OFFSETS[n];
      const a = [i + o[0], j + o[1], k + o[2]];
      if (this.hasCell(a[0], a[1], a[2]) && this.linked(i, j, k, n)) out.push(a);
      const b = [i - o[0], j - o[1], k - o[2]];
      if (this.hasCell(b[0], b[1], b[2]) && this.linked(b[0], b[1], b[2], n)) out.push(b);
    }
    return out;
  }

  randDir() {
    let x = Math.random() * 2 - 1;
    let y = (Math.random() * 2 - 1) * 0.7;
    let z = Math.random() * 2 - 1;
    const m = Math.hypot(x, y, z) || 1;
    return { x: x / m, y: y / m, z: z / m };
  }
  norm(v) { const m = Math.hypot(v.x, v.y, v.z) || 1; return { x: v.x / m, y: v.y / m, z: v.z / m }; }

  resetCamera() {
    const d = this.randDir();
    this.cam = { p: { x: 0.3, y: 0.2, z: 0.1 }, d, tg: { ...d }, sp: 0.34 };
    this.acts = new Map();
    this.pulses = [];
    this.rings = [];
    this.vis = null;
    this.lastCell = null;
    this.rebuild();
  }

  rebuild() {
    const C = this.fl().cell;
    const R = 6;
    const ci = Math.floor(this.cam.p.x / C[0]);
    const cj = Math.floor(this.cam.p.y / C[1]);
    const ck = Math.floor(this.cam.p.z / C[2]);
    this.lastCell = `${ci},${cj},${ck}`;

    const nodes = [];
    const edges = [];
    const R2 = R * R;
    for (let di = -R; di <= R; di++)
      for (let dj = -R; dj <= R; dj++)
        for (let dk = -R; dk <= R; dk++) {
          if (di * di + dj * dj + dk * dk > R2) continue;
          const i = ci + di, j = cj + dj, k = ck + dk;
          if (!this.hasCell(i, j, k)) continue;
          const p = this.cellPos(i, j, k);
          const key = `${i},${j},${k}`;
          nodes.push({ i, j, k, key, x: p.x, y: p.y, z: p.z });
          for (let n = 0; n < OFFSETS.length; n++) {
            if (!this.linked(i, j, k, n)) continue;
            const o = OFFSETS[n];
            const ai = i + o[0], aj = j + o[1], ak = k + o[2];
            if (!this.hasCell(ai, aj, ak)) continue;
            const q = this.cellPos(ai, aj, ak);
            edges.push({ ax: p.x, ay: p.y, az: p.z, bx: q.x, by: q.y, bz: q.z, ka: key, kb: `${ai},${aj},${ak}` });
          }
        }
    this.vis = { nodes, edges };
  }

  /* ───────────────────────────── impulses ────────────────────────────── */
  wave(strong) {
    if (!this.vis || !this.vis.nodes.length) return;
    const cam = this.cam;
    let best = null;
    for (let tries = 0; tries < 60 && !best; tries++) {
      const n = this.vis.nodes[(Math.random() * this.vis.nodes.length) | 0];
      const vx = n.x - cam.p.x, vy = n.y - cam.p.y, vz = n.z - cam.p.z;
      const d = Math.hypot(vx, vy, vz);
      if (d < 1.2 || d > 5) continue;
      if ((vx * cam.d.x + vy * cam.d.y + vz * cam.d.z) / d < 0.15) continue;
      best = n;
    }
    if (!best) best = this.vis.nodes[(Math.random() * this.vis.nodes.length) | 0];

    const roll = Math.random();
    const r = this.randDir();
    let dir;
    if (roll < 0.42) dir = this.norm({ x: r.x - cam.d.x * 0.55, y: r.y - cam.d.y * 0.55, z: r.z - cam.d.z * 0.55 });
    else if (roll < 0.82) dir = this.norm({ x: cam.d.x + r.x * 0.42, y: cam.d.y + r.y * 0.42, z: cam.d.z + r.z * 0.42 });
    else dir = r;

    this.acts.set(best.key, 1.5);
    this.rings.push({ x: best.x, y: best.y, z: best.z, r: 0, a: 0.9 });
    cam.tg = this.norm({ x: cam.d.x * 0.28 + dir.x, y: cam.d.y * 0.28 + dir.y, z: cam.d.z * 0.28 + dir.z });
    cam.sp = Math.min(2.4, cam.sp + (strong ? 1.5 : 0.95));
    this.emit(best, dir, 0, 3, null);
  }

  emit(node, dir, depth, count, exclude) {
    if (this.pulses.length > 700 || depth > 11) return;
    const nb = this.neighbours(node.i, node.j, node.k);
    if (!nb.length) return;

    const candidates = [];
    for (const c of nb) {
      const key = `${c[0]},${c[1]},${c[2]}`;
      if (key === exclude) continue;
      const q = this.cellPos(c[0], c[1], c[2]);
      const vx = q.x - node.x, vy = q.y - node.y, vz = q.z - node.z;
      const l = Math.hypot(vx, vy, vz) || 0.001;
      candidates.push({ i: c[0], j: c[1], k: c[2], key, x: q.x, y: q.y, z: q.z, l, dot: (vx * dir.x + vy * dir.y + vz * dir.z) / l });
    }
    candidates.sort((a, b) => b.dot - a.dot);

    let taken = 0;
    for (const c of candidates) {
      if (taken >= count) break;
      if (depth > 0 && c.dot < -0.05) break;
      this.pulses.push({
        ax: node.x, ay: node.y, az: node.z, from: node.key,
        b: c, p: 0, sp: (1.5 + Math.random() * 0.6) / c.l, depth, dir,
      });
      taken++;
    }
  }

  /** How often the mesh fires on its own, in seconds between waves. */
  rate() {
    const base = { boot: 0.12, idle: 2.6, listening: 1.5, thinking: 0.7, speaking: 1.2, offline: 5.5 };
    return base[this.mode] === undefined ? 2.6 : base[this.mode];
  }

  /* ─────────────────────────────── loop ──────────────────────────────── */
  start() {
    const frame = (now) => {
      const dt = Math.min(0.05, Math.max(0.001, (now - this.last) / 1000));
      this.last = now;
      this.t += dt;
      this.bootT = this.booting ? Math.min(1, this.bootT + dt / 2.4) : 1;
      try { this.step(dt); this.draw(); } catch (e) { /* never let one frame stop the loop */ }
      requestAnimationFrame(frame);
    };
    requestAnimationFrame(frame);
  }

  step(dt) {
    const cam = this.cam;
    this.waveAcc += dt;
    const interval = this.booting ? 0.16 : this.rate();
    if (this.waveAcc > interval) { this.waveAcc = 0; this.wave(false); }

    const ease = 1 - Math.exp(-dt * 1.15);
    cam.d = this.norm({
      x: cam.d.x + (cam.tg.x - cam.d.x) * ease,
      y: cam.d.y + (cam.tg.y - cam.d.y) * ease,
      z: cam.d.z + (cam.tg.z - cam.d.z) * ease,
    });
    const cruise = this.booting ? 3.4 : this.mode === 'offline' ? 0.06 : 0.30;
    cam.sp += (cruise - cam.sp) * (1 - Math.exp(-dt * 0.75));
    const drift = 1 + 0.12 * Math.sin(this.t * 0.5);
    cam.p.x += cam.d.x * cam.sp * dt * drift;
    cam.p.y += cam.d.y * cam.sp * dt * drift;
    cam.p.z += cam.d.z * cam.sp * dt * drift;

    const C = this.fl().cell;
    const key = `${Math.floor(cam.p.x / C[0])},${Math.floor(cam.p.y / C[1])},${Math.floor(cam.p.z / C[2])}`;
    if (key !== this.lastCell) this.rebuild();

    const decay = Math.pow(0.16, dt);
    this.acts.forEach((v, k) => {
      const n = v * decay;
      if (n < 0.02) this.acts.delete(k); else this.acts.set(k, n);
    });

    const boost = this.mode === 'thinking' ? 1.5 : 1;
    for (let i = this.pulses.length - 1; i >= 0; i--) {
      const pu = this.pulses[i];
      pu.p += pu.sp * dt * boost;
      if (pu.p < 1) continue;

      this.pulses.splice(i, 1);
      this.acts.set(pu.b.key, 1.35);
      const j = 0.26;
      const nd = this.norm({
        x: pu.dir.x + (Math.random() - 0.5) * j,
        y: pu.dir.y + (Math.random() - 0.5) * j,
        z: pu.dir.z + (Math.random() - 0.5) * j,
      });
      const dist = Math.hypot(pu.b.x - cam.p.x, pu.b.y - cam.p.y, pu.b.z - cam.p.z);
      if (pu.depth < 10 && dist < 13) {
        this.emit(pu.b, nd, pu.depth + 1, pu.depth < 1 ? 2 : (Math.random() < 0.45 ? 2 : 1), pu.from);
      } else {
        this.rings.push({ x: pu.b.x, y: pu.b.y, z: pu.b.z, r: 0, a: 0.4 });
      }
    }

    for (let i = this.rings.length - 1; i >= 0; i--) {
      const r = this.rings[i];
      r.r += dt * 1.5;
      r.a -= dt * 1.1;
      if (r.a <= 0) this.rings.splice(i, 1);
    }
  }

  /* ──────────────────────────── projection ───────────────────────────── */
  basis() {
    const d = this.cam.d;
    let rt = { x: d.z, y: 0, z: -d.x };
    if (Math.hypot(rt.x, rt.z) < 0.001) rt = { x: 1, y: 0, z: 0 };
    rt = this.norm(rt);
    const up = this.norm({
      x: rt.z * d.y - rt.y * d.z,
      y: rt.x * d.z - rt.z * d.x,
      z: rt.y * d.x - rt.x * d.y,
    });
    const f = this.norm({
      x: d.x + rt.x * this.mx + up.x * this.my,
      y: d.y + rt.y * this.mx + up.y * this.my,
      z: d.z + rt.z * this.mx + up.z * this.my,
    });
    let r2 = this.norm({ x: f.z, y: 0, z: -f.x });
    if (!isFinite(r2.x)) r2 = rt;
    const u2 = this.norm({
      x: r2.z * f.y - r2.y * f.z,
      y: r2.x * f.z - r2.z * f.x,
      z: r2.y * f.x - r2.x * f.y,
    });
    return { r: r2, u: u2, f };
  }

  proj(x, y, z, B) {
    const p = this.cam.p;
    const vx = x - p.x, vy = y - p.y, vz = z - p.z;
    const lz = vx * B.f.x + vy * B.f.y + vz * B.f.z;
    if (lz < 0.22) return null;
    const lx = vx * B.r.x + vy * B.r.y + vz * B.r.z;
    const ly = vx * B.u.x + vy * B.u.y + vz * B.u.z;
    const s = this.foc / lz;
    return { x: this.cx + lx * s, y: this.cy - ly * s, lz, s };
  }

  fog(lz, far) {
    let a = 1 - lz / far;
    if (a < 0) return 0;
    a = a * a * a;
    if (lz < 1.0) a *= Math.max(0, (lz - 0.22) / 0.78);
    return a;
  }

  /* ────────────────────────────── drawing ────────────────────────────── */
  draw() {
    const ctx = this.ctx;
    if (!ctx || !this.vis) return;
    const th = this.th();
    const f = this.fl();
    const W = this.W, H = this.H;

    const off = this.mode === 'offline';
    const acc = off ? [150, 70, 80] : th.acc;
    const hot = off ? [200, 120, 130] : th.hot;
    const dim = off ? [70, 34, 40] : th.dim;
    const fade = this.bootT * (off ? 0.55 : 1);
    const far = f.far;
    const B = this.basis();

    ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    ctx.globalCompositeOperation = 'source-over';
    ctx.fillStyle = `rgba(${th.bg[0]},${th.bg[1]},${th.bg[2]},0.34)`;
    ctx.fillRect(0, 0, W, H);
    ctx.globalCompositeOperation = 'lighter';

    // Centre bloom, breathing with the assistant's state and its voice level.
    const breathe = 0.5 + 0.5 * Math.sin(this.t * 0.8);
    const amp = (this.mode === 'speaking' ? 0.9 : this.mode === 'listening' ? 0.6 : 0.32) + this.level * 0.6;
    const g = ctx.createRadialGradient(this.cx, this.cy, 0, this.cx, this.cy, Math.max(W, H) * 0.55);
    g.addColorStop(0, this.rgba(acc, (0.035 + 0.03 * breathe) * amp * fade));
    g.addColorStop(1, 'rgba(0,0,0,0)');
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, W, H);

    for (const e of this.vis.edges) {
      const a = this.proj(e.ax, e.ay, e.az, B); if (!a) continue;
      const b = this.proj(e.bx, e.by, e.bz, B); if (!b) continue;
      const fa = this.fog((a.lz + b.lz) / 2, far); if (fa < 0.02) continue;
      const glow = Math.min(1, Math.max(this.acts.get(e.ka) || 0, this.acts.get(e.kb) || 0) * 0.75);
      ctx.beginPath();
      ctx.moveTo(a.x, a.y);
      ctx.lineTo(b.x, b.y);
      ctx.strokeStyle = glow > 0.03
        ? this.rgba(this.mix(dim, acc, glow), (0.38 + glow * 0.6) * fa * fade)
        : this.rgba(dim, 0.40 * fa * fade);
      ctx.lineWidth = Math.max(0.5, (0.85 + glow * 1.6) * Math.min(1.8, 2.2 / ((a.lz + b.lz) / 2)));
      ctx.stroke();
    }

    for (const n of this.vis.nodes) {
      const p = this.proj(n.x, n.y, n.z, B); if (!p) continue;
      const fa = this.fog(p.lz, far); if (fa < 0.02) continue;
      const act = Math.min(1, this.acts.get(n.key) || 0);
      const r = Math.max(0.6, (1.0 + act * 3.4) * Math.min(2.6, 2.2 / p.lz));
      ctx.beginPath();
      ctx.arc(p.x, p.y, r, 0, 6.2832);
      ctx.fillStyle = this.rgba(this.mix(dim, hot, act), (0.9 + act * 0.1) * fa * fade);
      ctx.fill();
      if (act > 0.06) {
        ctx.beginPath();
        ctx.arc(p.x, p.y, r * 6.5, 0, 6.2832);
        ctx.fillStyle = this.rgba(acc, act * 0.16 * fa * fade);
        ctx.fill();
      }
    }

    for (const rg of this.rings) {
      const p = this.proj(rg.x, rg.y, rg.z, B); if (!p) continue;
      const fa = this.fog(p.lz, far); if (fa < 0.03) continue;
      ctx.beginPath();
      ctx.arc(p.x, p.y, rg.r * p.s * 0.5, 0, 6.2832);
      ctx.strokeStyle = this.rgba(acc, Math.max(0, rg.a) * 0.3 * fa * fade);
      ctx.lineWidth = 1.1;
      ctx.stroke();
    }

    const trail = f.trail;
    for (const pu of this.pulses) {
      const t1 = pu.p;
      const t0 = Math.max(0, pu.p - trail);
      const q1 = this.proj(pu.ax + (pu.b.x - pu.ax) * t1, pu.ay + (pu.b.y - pu.ay) * t1, pu.az + (pu.b.z - pu.az) * t1, B);
      if (!q1) continue;
      const q0 = this.proj(pu.ax + (pu.b.x - pu.ax) * t0, pu.ay + (pu.b.y - pu.ay) * t0, pu.az + (pu.b.z - pu.az) * t0, B);
      const fa = this.fog(q1.lz, far); if (fa < 0.03) continue;

      if (q0) {
        const gr = ctx.createLinearGradient(q0.x, q0.y, q1.x, q1.y);
        gr.addColorStop(0, this.rgba(acc, 0));
        gr.addColorStop(1, this.rgba(hot, 0.9 * fa * fade));
        ctx.beginPath();
        ctx.moveTo(q0.x, q0.y);
        ctx.lineTo(q1.x, q1.y);
        ctx.strokeStyle = gr;
        ctx.lineWidth = Math.max(0.8, 2.3 * Math.min(1.8, 2.2 / q1.lz));
        ctx.stroke();
      }
      const rr = Math.max(1.6, 3.6 * Math.min(2.6, 2.6 / q1.lz));
      const halo = [[rr * 6, this.rgba(acc, 0.14 * fa * fade)],
                    [rr * 2.2, this.rgba(hot, 0.22 * fa * fade)],
                    [rr, this.rgba(hot, 0.98 * fa * fade)],
                    [rr * 0.5, `rgba(255,255,255,${0.85 * fa * fade})`]];
      for (const [radius, fill] of halo) {
        ctx.beginPath();
        ctx.arc(q1.x, q1.y, radius, 0, 6.2832);
        ctx.fillStyle = fill;
        ctx.fill();
      }
    }

    ctx.globalCompositeOperation = 'source-over';
  }
}

/* ────────────────────────────── the front end ─────────────────────────── */

class MeshHud {
  constructor(shell) {
    this.shell = shell;
    this.mesh = new NeuralMesh($('mesh'));
    this.mesh.start();
    this.streaming = null;
    this.streamBuffer = '';
    this.mode = 'boot';

    this.bindUi();
    this.startClock();
    setTimeout(() => {
      this.mesh.booting = false;
      $('boot').remove();
      this.setState('idle');
    }, 3200);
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
        this.log('SYS', 'Mesh traversal engaged · unbounded topology');
        this.log('JARVIS', 'We are inside, sir. Standing by.');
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
        break;

      case 'audio.level':
        this.mesh.setLevel(message.level || 0);
        break;

      case 'llm.power':
        this.renderChrome();
        this.setState(this.shell.llmEnabled === false ? 'offline' : 'idle');
        break;

      case 'listening.started':
        this.mesh.wave(true);
        break;

      case 'wake.detected':
        this.mesh.wave(true);
        this.shell.toast('Wake word detected');
        break;

      case 'user.message':
        this.log('YOU', message.text);
        this.mesh.wave(true);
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
        this.mesh.wave(false);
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
        this.log('FAULT', message.message);
        break;

      case 'mic.error':
      case 'stt.error':
      case 'speech.error':
        this.log('FAULT', message.message);
        break;

      case 'circuit.drawn':
        this.shell.showCircuit(message);
        this.log('DRAW', `${message.title} rendered.`);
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
    this.mode = state;
    this.mesh.setMode(state);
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
    $('cpuStat').textContent = `${Math.round(stats.cpu.percent)}%`;
    $('memStat').textContent = `${Math.round(stats.memory.percent)}%`;
    $('gpuStat').textContent = stats.gpu ? `${Math.round(stats.gpu.utilization)}%` : 'n/a';
    const h = Math.floor(stats.uptime_seconds / 3600);
    $('upStat').textContent = h >= 24 ? `${Math.floor(h / 24)}d ${h % 24}h` : `${h}h`;
  }

  /* ────────────────────────────── console ────────────────────────────── */
  log(who, text) {
    if (!text) return;
    const entry = document.createElement('div');
    entry.className = 'mesh-entry';
    entry.innerHTML =
      `<div class="mesh-entry-head"><span class="who">${escapeHtml(who)}</span>` +
      `<span class="at">${new Date().toTimeString().slice(0, 8)}</span></div>` +
      `<div class="mesh-entry-body">${escapeHtml(text)}</div>`;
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
      if (!$('console').classList.contains('open')) this.showSubtitle('');
    }
    this.streamBuffer += text;
    this.streaming.querySelector('.mesh-entry-body').textContent = this.streamBuffer;
    this.showSubtitle(this.streamBuffer);
    $('log').scrollTop = $('log').scrollHeight;
  }

  finishStream(text) {
    if (this.streaming) {
      this.streaming.querySelector('.mesh-entry-body').textContent = text || this.streamBuffer;
      this.streaming = null;
      this.streamBuffer = '';
    } else if (text) {
      this.log('JARVIS', text);
    }
    if (text) this.showSubtitle(text);
  }

  showSubtitle(text) {
    const node = $('subtitle');
    node.textContent = text;
    node.classList.toggle('visible', !!text);
    clearTimeout(this.subtitleTimer);
    if (text) this.subtitleTimer = setTimeout(() => node.classList.remove('visible'), 9000);
  }

  /* ─────────────────────────────── binding ───────────────────────────── */
  bindUi() {
    $('mesh').addEventListener('click', () => this.shell.send({ type: 'trigger' }));
    $('micBtn').addEventListener('click', (e) => { e.stopPropagation(); this.shell.send({ type: 'trigger' }); });

    $('composerForm').addEventListener('submit', (event) => {
      event.preventDefault();
      this.shell.submit($('prompt').value);
      $('prompt').value = '';
    });

    $('consoleToggle').addEventListener('click', () => this.toggleConsole());
    $('consoleTab').addEventListener('click', () => this.toggleConsole());
    $('consoleClose').addEventListener('click', () => this.toggleConsole());
    $('consoleClear').addEventListener('click', () => {
      $('log').innerHTML = '';
      this.shell.send({ type: 'clear' });
    });

    $('modelTag').addEventListener('click', (event) =>
      (event.shiftKey ? this.shell.cycleModel() : this.shell.openModelPicker()));
    $('openSettings').addEventListener('click', () => this.shell.openSettings());
    $('powerBtn').addEventListener('click', () => this.shell.togglePower());
    this.shell.bindWindowControls($('windowControls'));

    $('flavours').addEventListener('click', (event) => {
      const button = event.target.closest('[data-flavour]');
      if (!button) return;
      this.mesh.setFlavour(button.dataset.flavour);
      this.syncAppearance();
    });
    $('themes').addEventListener('click', (event) => {
      const dot = event.target.closest('[data-theme]');
      if (!dot) return;
      this.mesh.setTheme(dot.dataset.theme);
      this.syncAppearance();
    });
    this.syncAppearance();

    $('chips').addEventListener('click', (event) => {
      const chip = event.target.closest('.mesh-chip');
      if (chip) this.shell.submit(chip.textContent);
    });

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
  }

  toggleConsole() {
    const open = $('console').classList.toggle('open');
    $('consoleTab').classList.toggle('hidden', open);
    $('consoleToggle').classList.toggle('active', open);
  }

  syncAppearance() {
    document.querySelectorAll('[data-flavour]').forEach((b) =>
      b.classList.toggle('active', b.dataset.flavour === this.mesh.flavour));
    document.querySelectorAll('[data-theme]').forEach((d) =>
      d.classList.toggle('active', d.dataset.theme === this.mesh.theme));
    $('meshStat').textContent = this.mesh.fl().label;
    $('themeLabel').textContent = this.mesh.th().label;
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
  const hud = new MeshHud(shell);
  window.hud = hud;
  window.shell = shell;
  shell.connect((message) => hud.handle(message));
});
