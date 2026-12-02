/* ==========================================================================
   Arc reactor renderer + frequency spectrum
   ========================================================================== */

const STATE_COLOURS = {
  idle:      [79, 216, 255],
  listening: [56, 227, 155],
  thinking:  [255, 182, 72],
  speaking:  [157, 240, 255],
  offline:   [120, 60, 70],
};

const QUALITY = {
  high:   { particles: 64, bloom: true, dataRing: 72 },
  medium: { particles: 32, bloom: true, dataRing: 48 },
  low:    { particles: 0,  bloom: false, dataRing: 32 },
};

const lerp = (a, b, t) => a + (b - a) * t;

class Reactor {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.state = 'idle';
    this.quality = QUALITY.high;

    this.colour = [...STATE_COLOURS.idle];
    this.target = [...STATE_COLOURS.idle];

    this.level = 0;
    this.smoothLevel = 0;
    this.bands = new Array(28).fill(0);
    this.smoothBands = new Array(28).fill(0);
    this.wakeScore = 0;

    this.rotations = { outer: 0, data: -0.4, mid: 0.9, coils: 0, core: 0, sweep: 0 };
    this.particles = [];
    this.pulse = 0;
    this.running = false;

    this._resize = this._resize.bind(this);
    // A window listener alone misses the first layout pass (webfonts, grid
    // settling), which would leave the backing store at 1x1.
    new ResizeObserver(this._resize).observe(canvas);
    window.addEventListener('resize', this._resize);
    this._resize();
    this._seedParticles();
  }

  setQuality(name) {
    this.quality = QUALITY[name] || QUALITY.high;
    this._seedParticles();
  }

  setState(state) {
    this.state = state;
    this.target = STATE_COLOURS[state] || STATE_COLOURS.idle;
  }

  setLevel(level, bands, wakeScore = 0) {
    this.level = level;
    if (Array.isArray(bands) && bands.length) this.bands = bands;
    this.wakeScore = wakeScore;
  }

  _seedParticles() {
    const count = this.quality.particles;
    this.particles = Array.from({ length: count }, () => ({
      angle: Math.random() * Math.PI * 2,
      radius: 0.30 + Math.random() * 0.30,
      speed: (0.12 + Math.random() * 0.5) * (Math.random() < 0.3 ? -1 : 1),
      size: 0.6 + Math.random() * 1.9,
      alpha: 0.25 + Math.random() * 0.7,
      wobble: Math.random() * Math.PI * 2,
    }));
  }

  _resize() {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const rect = this.canvas.getBoundingClientRect();
    const size = Math.max(1, Math.min(rect.width, rect.height));
    this.canvas.width = Math.round(size * dpr);
    this.canvas.height = Math.round(size * dpr);
    this.dpr = dpr;
    this.size = size;
  }

  start() {
    if (this.running) return;
    this.running = true;
    let previous = performance.now();
    const frame = (now) => {
      if (!this.running) return;
      const dt = Math.min(0.05, (now - previous) / 1000);
      previous = now;
      this._update(dt);
      this._draw();
      requestAnimationFrame(frame);
    };
    requestAnimationFrame(frame);
  }

  _update(dt) {
    for (let i = 0; i < 3; i++) {
      this.colour[i] = lerp(this.colour[i], this.target[i], Math.min(1, dt * 4));
    }
    this.smoothLevel = lerp(this.smoothLevel, this.level, Math.min(1, dt * 12));
    for (let i = 0; i < this.smoothBands.length; i++) {
      const value = this.bands[i] || 0;
      const rate = value > this.smoothBands[i] ? dt * 22 : dt * 8;
      this.smoothBands[i] = lerp(this.smoothBands[i], value, Math.min(1, rate));
    }

    const busy =
      this.state === 'offline' ? 0.12
      : this.state === 'thinking' ? 3.1
      : this.state === 'speaking' ? 1.9
      : 1;
    const drive = busy + this.smoothLevel * 2.2;
    this.rotations.outer += dt * 0.16 * drive;
    this.rotations.data -= dt * 0.09 * drive;
    this.rotations.mid -= dt * 0.30 * drive;
    this.rotations.coils += dt * 0.12 * drive;
    this.rotations.core -= dt * 0.22 * drive;
    this.rotations.sweep += dt * 1.15 * (this.state === 'thinking' ? 2.4 : 1);
    this.pulse += dt * (1.6 + this.smoothLevel * 4);
  }

  _rgba(alpha, shift = 0) {
    const [r, g, b] = this.colour;
    return `rgba(${Math.round(Math.min(255, r + shift))},${Math.round(Math.min(255, g + shift))},${Math.round(Math.min(255, b + shift))},${alpha})`;
  }

  _draw() {
    const { ctx } = this;
    const px = this.canvas.width;
    if (px < 8) return;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, px, px);
    ctx.translate(px / 2, px / 2);

    const R = px / 2;            // outer bound in device pixels
    const energy = this.state === 'offline' ? 0 : this.smoothLevel;
    const breath = 1 + Math.sin(this.pulse) * 0.012 + energy * 0.05;

    this._glow(R, energy);
    this._outerRing(R * 0.93 * breath);
    this._dataRing(R * 0.80 * breath, energy);
    this._segmentRing(R * 0.66 * breath);
    this._sweep(R * 0.66 * breath);
    this._coils(R * 0.50 * breath);
    this._innerCore(R * 0.31 * breath, energy);
    if (this.quality.particles) this._particles(R);
    if (this.state === 'idle' && this.wakeScore > 0.05) this._wakeArc(R * 0.955, this.wakeScore);
  }

  _glow(R, energy) {
    const { ctx } = this;
    const radius = R * (0.62 + energy * 0.3);
    const gradient = ctx.createRadialGradient(0, 0, R * 0.05, 0, 0, radius);
    gradient.addColorStop(0, this._rgba(0.34 + energy * 0.34, 60));
    gradient.addColorStop(0.42, this._rgba(0.11 + energy * 0.12));
    gradient.addColorStop(1, this._rgba(0));
    ctx.fillStyle = gradient;
    ctx.beginPath();
    ctx.arc(0, 0, radius, 0, Math.PI * 2);
    ctx.fill();
  }

  _outerRing(r) {
    const { ctx } = this;
    ctx.save();
    ctx.rotate(this.rotations.outer);

    ctx.strokeStyle = this._rgba(0.30);
    ctx.lineWidth = Math.max(1, r * 0.006);
    ctx.setLineDash([r * 0.30, r * 0.10, r * 0.03, r * 0.10]);
    ctx.beginPath();
    ctx.arc(0, 0, r, 0, Math.PI * 2);
    ctx.stroke();
    ctx.setLineDash([]);

    // Corner brackets, four quadrants.
    ctx.strokeStyle = this._rgba(0.75);
    ctx.lineWidth = Math.max(1.2, r * 0.011);
    for (let i = 0; i < 4; i++) {
      const start = (i * Math.PI) / 2 - 0.20;
      ctx.beginPath();
      ctx.arc(0, 0, r * 0.955, start, start + 0.40);
      ctx.stroke();
    }
    ctx.restore();
  }

  _dataRing(r, energy) {
    const { ctx } = this;
    const count = this.quality.dataRing;
    ctx.save();
    ctx.rotate(this.rotations.data);
    ctx.lineCap = 'round';

    for (let i = 0; i < count; i++) {
      const angle = (i / count) * Math.PI * 2;
      const band = this.smoothBands[Math.floor((i / count) * this.smoothBands.length) % this.smoothBands.length] || 0;
      const idle = 0.14 + Math.sin(this.pulse * 0.8 + i * 0.35) * 0.05;
      const length = r * (0.035 + (band * 0.6 + idle * 0.5) * 0.20);
      const inner = r;
      const outer = r + length;

      ctx.strokeStyle = this._rgba(0.22 + band * 0.7);
      ctx.lineWidth = Math.max(1, r * 0.014);
      ctx.beginPath();
      ctx.moveTo(Math.cos(angle) * inner, Math.sin(angle) * inner);
      ctx.lineTo(Math.cos(angle) * outer, Math.sin(angle) * outer);
      ctx.stroke();
    }

    ctx.strokeStyle = this._rgba(0.16 + energy * 0.2);
    ctx.lineWidth = Math.max(1, r * 0.004);
    ctx.beginPath();
    ctx.arc(0, 0, r * 0.985, 0, Math.PI * 2);
    ctx.stroke();
    ctx.restore();
  }

  _segmentRing(r) {
    const { ctx } = this;
    ctx.save();
    ctx.rotate(this.rotations.mid);

    const segments = 10;
    const gap = 0.10;
    const span = (Math.PI * 2) / segments - gap;
    ctx.lineWidth = Math.max(2, r * 0.05);
    ctx.lineCap = 'butt';
    for (let i = 0; i < segments; i++) {
      const start = i * ((Math.PI * 2) / segments);
      const pulse = 0.30 + 0.24 * Math.sin(this.pulse * 1.2 + i * 0.8);
      ctx.strokeStyle = this._rgba(pulse);
      ctx.beginPath();
      ctx.arc(0, 0, r, start, start + span);
      ctx.stroke();
    }

    ctx.lineWidth = Math.max(1, r * 0.008);
    ctx.strokeStyle = this._rgba(0.55);
    ctx.beginPath();
    ctx.arc(0, 0, r * 1.09, 0, Math.PI * 2);
    ctx.stroke();
    ctx.restore();
  }

  _sweep(r) {
    const { ctx } = this;
    ctx.save();
    ctx.rotate(this.rotations.sweep);
    const gradient = ctx.createLinearGradient(0, -r, 0, r);
    gradient.addColorStop(0, this._rgba(0));
    gradient.addColorStop(0.5, this._rgba(0.5, 40));
    gradient.addColorStop(1, this._rgba(0));
    ctx.strokeStyle = gradient;
    ctx.lineWidth = Math.max(1.5, r * 0.02);
    ctx.beginPath();
    ctx.arc(0, 0, r * 1.09, -0.55, 0.55);
    ctx.stroke();
    ctx.restore();
  }

  _coils(r) {
    const { ctx } = this;
    const coils = 10;
    ctx.save();
    ctx.rotate(this.rotations.coils);

    for (let i = 0; i < coils; i++) {
      ctx.save();
      ctx.rotate((i / coils) * Math.PI * 2);
      ctx.translate(0, -r);

      const w = r * 0.19;
      const h = r * 0.30;

      // Trapezoid body, wide edge outward — the film's copper windings.
      ctx.beginPath();
      ctx.moveTo(-w * 0.62, -h / 2);
      ctx.lineTo(w * 0.62, -h / 2);
      ctx.lineTo(w * 0.44, h / 2);
      ctx.lineTo(-w * 0.44, h / 2);
      ctx.closePath();

      const dim = this.state === 'offline' ? 0.28 : 1;
      const gradient = ctx.createLinearGradient(0, -h / 2, 0, h / 2);
      gradient.addColorStop(0, `rgba(255, 214, 148, ${0.92 * dim})`);
      gradient.addColorStop(0.55, `rgba(196, 132, 58, ${0.75 * dim})`);
      gradient.addColorStop(1, `rgba(84, 52, 22, ${0.6 * dim})`);
      ctx.fillStyle = gradient;
      if (this.quality.bloom) {
        ctx.shadowColor = this._rgba(0.55);
        ctx.shadowBlur = r * 0.16;
      }
      ctx.fill();
      ctx.shadowBlur = 0;

      ctx.strokeStyle = 'rgba(38, 22, 8, 0.55)';
      ctx.lineWidth = Math.max(0.6, r * 0.008);
      for (let y = -h / 2 + h * 0.16; y < h / 2; y += h * 0.19) {
        ctx.beginPath();
        ctx.moveTo(-w * 0.5, y);
        ctx.lineTo(w * 0.5, y);
        ctx.stroke();
      }
      ctx.restore();
    }
    ctx.restore();
  }

  _innerCore(r, energy) {
    const { ctx } = this;

    ctx.save();
    ctx.rotate(this.rotations.core);
    ctx.strokeStyle = this._rgba(0.6, 30);
    ctx.lineWidth = Math.max(1, r * 0.035);
    ctx.beginPath();
    for (let i = 0; i < 3; i++) {
      const angle = (i / 3) * Math.PI * 2 - Math.PI / 2;
      const x = Math.cos(angle) * r * 0.94;
      const y = Math.sin(angle) * r * 0.94;
      i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y);
    }
    ctx.closePath();
    ctx.stroke();
    ctx.restore();

    ctx.strokeStyle = this._rgba(0.85, 40);
    ctx.lineWidth = Math.max(1.4, r * 0.045);
    ctx.beginPath();
    ctx.arc(0, 0, r * 0.66, 0, Math.PI * 2);
    ctx.stroke();

    const hot = ctx.createRadialGradient(0, 0, 0, 0, 0, r * 0.66);
    hot.addColorStop(0, `rgba(255,255,255,${0.72 + energy * 0.28})`);
    hot.addColorStop(0.35, this._rgba(0.62, 70));
    hot.addColorStop(1, this._rgba(0));
    ctx.fillStyle = hot;
    ctx.beginPath();
    ctx.arc(0, 0, r * 0.66, 0, Math.PI * 2);
    ctx.fill();
  }

  _particles(R) {
    const { ctx } = this;
    const energy = this.smoothLevel;
    for (const particle of this.particles) {
      particle.angle += particle.speed * 0.004 * (1 + energy * 2.5);
      particle.wobble += 0.03;
      const radius = R * (particle.radius + Math.sin(particle.wobble) * 0.015 + energy * 0.05);
      const x = Math.cos(particle.angle) * radius;
      const y = Math.sin(particle.angle) * radius;

      ctx.fillStyle = this._rgba(particle.alpha * (0.4 + energy * 0.6), 40);
      ctx.beginPath();
      ctx.arc(x, y, particle.size * (this.dpr * 0.6) * (1 + energy), 0, Math.PI * 2);
      ctx.fill();
    }
  }

  _wakeArc(r, score) {
    const { ctx } = this;
    ctx.save();
    ctx.strokeStyle = `rgba(56,227,155,${0.25 + score * 0.7})`;
    ctx.lineWidth = Math.max(1.5, r * 0.012);
    ctx.lineCap = 'round';
    ctx.beginPath();
    ctx.arc(0, 0, r, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * Math.min(1, score));
    ctx.stroke();
    ctx.restore();
  }
}

class Spectrum {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.bands = new Array(28).fill(0);
    this.smooth = new Array(28).fill(0);
    this.peaks = new Array(28).fill(0);
    this.colour = [...STATE_COLOURS.idle];
    this.target = [...STATE_COLOURS.idle];
    this._resize = this._resize.bind(this);
    new ResizeObserver(this._resize).observe(canvas);
    window.addEventListener('resize', this._resize);
    this._resize();
  }

  setState(state) { this.target = STATE_COLOURS[state] || STATE_COLOURS.idle; }
  setBands(bands) { if (Array.isArray(bands) && bands.length) this.bands = bands; }

  _resize() {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const rect = this.canvas.getBoundingClientRect();
    this.canvas.width = Math.round(rect.width * dpr);
    this.canvas.height = Math.round(rect.height * dpr);
    this.dpr = dpr;
  }

  start() {
    const frame = () => {
      this._draw();
      requestAnimationFrame(frame);
    };
    requestAnimationFrame(frame);
  }

  _draw() {
    const { ctx, canvas } = this;
    const w = canvas.width;
    const h = canvas.height;
    if (w < 8 || h < 4) return;
    ctx.clearRect(0, 0, w, h);

    for (let i = 0; i < 3; i++) this.colour[i] = lerp(this.colour[i], this.target[i], 0.08);
    const [r, g, b] = this.colour.map(Math.round);

    const count = this.smooth.length;
    const gap = w * 0.004;
    const barWidth = (w - gap * (count - 1)) / count;

    for (let i = 0; i < count; i++) {
      const value = this.bands[i] || 0;
      const rate = value > this.smooth[i] ? 0.5 : 0.12;
      this.smooth[i] = lerp(this.smooth[i], value, rate);
      this.peaks[i] = Math.max(this.peaks[i] - 0.006, this.smooth[i]);

      const barHeight = Math.max(h * 0.035, this.smooth[i] * h * 0.92);
      const x = i * (barWidth + gap);
      const y = h - barHeight;

      const gradient = ctx.createLinearGradient(0, y, 0, h);
      gradient.addColorStop(0, `rgba(${r},${g},${b},0.95)`);
      gradient.addColorStop(1, `rgba(${r},${g},${b},0.12)`);
      ctx.fillStyle = gradient;
      ctx.fillRect(x, y, barWidth, barHeight);

      const peakY = h - Math.max(h * 0.035, this.peaks[i] * h * 0.92);
      ctx.fillStyle = `rgba(255,255,255,0.55)`;
      ctx.fillRect(x, peakY - this.dpr, barWidth, this.dpr * 1.4);
    }
  }
}

window.Reactor = Reactor;
window.Spectrum = Spectrum;
