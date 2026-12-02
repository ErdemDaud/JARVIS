/* ==========================================================================
   Arc Reactor HUD — the three-panel cockpit skin.

   Everything that configures the assistant lives in shell.js; this file only
   draws the assistant.
   ========================================================================== */

const $ = (id) => document.getElementById(id);
const {
  escapeHtml, truncate, shortModel, formatArgs, formatUptime, formatDuration, clockString,
} = window.shellHelpers;

const STATE_LABELS = {
  idle: 'Standing by',
  listening: 'Listening',
  thinking: 'Working',
  speaking: 'Speaking',
};

const QUICK_COMMANDS = [
  'How is the system holding up?',
  "What's the weather?",
  'Take a screenshot and tell me what you see',
  'Open Spotify',
  'Set a timer for ten minutes',
  "What's on my clipboard?",
  'Search the web for today’s headlines',
  'Lock the workstation',
];

class ArcHud {
  constructor(shell) {
    this.shell = shell;
    this.streaming = null;
    this.streamBuffer = '';

    this.reactor = new Reactor($('reactor'));
    this.spectrum = new Spectrum($('spectrum'));
    this.reactor.start();
    this.spectrum.start();

    this.buildChips();
    this.bindUi();
    this.startClock();
  }

  get settings() { return this.shell.settings; }
  get state() { return this.shell.state; }

  /* ─────────────────────────────── events ────────────────────────────── */
  handle(message) {
    switch (message.type) {
      case 'link':
        $('linkDot').classList.toggle('online', message.online);
        if (!message.online) this.setState('idle');
        break;

      case 'hello':
        this.applyState(message);
        this.log('system', 'JARVIS', 'All systems nominal. Standing by.');
        break;

      case 'settings.applied':
      case 'config.changed':
        this.renderHeader();
        this.renderSubsystems();
        break;

      case 'telemetry':
        this.renderTelemetry(message.stats);
        break;

      case 'state':
        this.setState(message.state);
        break;

      case 'audio.level':
        this.reactor.setLevel(message.level || 0, message.bands, message.wake_score || 0);
        this.spectrum.setBands(message.bands);
        break;

      case 'llm.power':
        this.renderPower();
        break;

      case 'listening.started':
        this.caption('LISTENING', 'Go ahead…', 'user');
        break;

      case 'listening.timeout':
      case 'listening.empty':
        this.caption('STANDBY', 'I did not catch anything.');
        break;

      case 'listening.cancelled':
        this.caption('STANDBY', 'Cancelled.');
        break;

      case 'wake.detected':
        this.shell.toast('Wake word detected');
        break;

      case 'wake.ignored':
        this.log('system', 'MIC', `Heard “${message.text}” — no wake word, ignoring.`);
        break;

      case 'wake.unavailable':
        this.shell.toast('Wake word model unavailable — say “Jarvis” at the start instead', 'warn');
        break;

      case 'stt.transcribing':
        this.caption('TRANSCRIBING', `${message.seconds}s of audio…`);
        break;

      case 'stt.final':
        this.log('system', 'STT',
          `${message.duration}s transcribed in ${message.elapsed}s (${message.realtime_factor}× realtime, ${message.device})`);
        break;

      case 'stt.ignored':
        this.caption('STANDBY', 'Yes? I am listening.');
        this.log('system', 'MIC',
          `Nothing was asked${message.text ? ` (heard “${message.text}”)` : ''} — standing by.`);
        break;

      case 'stt.empty':
        this.caption('STANDBY', 'I did not catch that.');
        break;

      case 'stt.loading':
        this.shell.toast(`Loading ${message.model} on ${message.device}…`);
        break;

      case 'stt.ready':
        this.shell.toast(`Recognition ready — ${message.model} on ${message.device}`);
        this.refreshStatus();
        break;

      case 'stt.error':
        this.log('error', 'STT', message.message);
        this.shell.toast('Speech recognition failed to load', 'bad');
        break;

      case 'mic.opened':
        this.log('system', 'MIC', `Input: ${message.device}`);
        break;

      case 'mic.error':
        this.log('error', 'MIC', message.message);
        this.shell.toast('The microphone could not be opened', 'bad');
        break;

      case 'user.message':
        this.log('user', message.source === 'voice' ? 'YOU (VOICE)' : 'YOU', message.text);
        this.caption('HEARD', message.text, 'user');
        break;

      case 'assistant.delta':
        this.streamDelta(message.text);
        break;

      case 'assistant.message':
        this.finishStream(message.text, message);
        break;

      case 'assistant.offline':
        this.caption('CORE OFFLINE', 'The reasoning core is switched off.');
        this.log('system', 'CORE', 'Heard you, but the reasoning core is off — nothing was sent to a model.');
        break;

      case 'assistant.error':
        this.log('error', 'ERROR', message.message);
        break;

      case 'tool.started':
        this.log('tool', 'TOOL', `${message.tool}(${formatArgs(message.arguments)})`);
        break;

      case 'tool.finished':
        this.log(message.ok ? 'tool' : 'tool failed', 'RESULT', message.summary || '');
        break;

      case 'timer.started':
      case 'timer.cancelled':
        this.refreshTimers();
        break;

      case 'timer.fired':
        this.shell.toast(message.message, 'warn');
        this.refreshTimers();
        break;

      case 'llm.degenerate':
        if (this.streaming) {
          this.streaming.remove();
          this.streaming = null;
          this.streamBuffer = '';
        }
        this.caption('STANDBY', 'Say “Hey Jarvis”, or press the reactor to speak.');
        this.log('error', 'MODEL FAULT',
          `${message.provider} (${shortModel(message.model)}) returned corrupted output; generation was stopped and the reply discarded.`);
        this.log('system', 'RAW', truncate(message.preview || '', 240));
        this.shell.toast('Model returned corrupted output — reply discarded', 'bad');
        break;

      case 'llm.error':
        this.log('error', message.provider.toUpperCase(), message.message);
        break;

      case 'llm.fallback':
        this.shell.toast(`Falling back to ${message.provider}`, 'warn');
        break;

      case 'speech.error':
        this.log('error', 'VOICE', message.message);
        break;

      case 'circuit.drawn':
        this.shell.showCircuit(message);
        this.log('system', 'DRAW', `${message.title} rendered.`);
        break;

      case 'documents.changed':
        this.shell.renderAttachments(message.documents);
        break;

      case 'model.changed':
        this.renderHeader();
        break;

      case 'documents.added':
        this.log('system', 'DOC', `${message.document.name} — ${message.document.pages} page${message.document.pages === 1 ? '' : 's'} ready.`);
        break;

      case 'documents.rejected':
        this.log('error', 'DOC', message.message);
        break;

      case 'speech.degraded':
        this.log('warn', 'VOICE', `${message.message} — switching to the offline voice.`);
        break;

      case 'speech.restored':
        this.log('system', 'VOICE', 'Neural voice back online.');
        break;

      case 'history.cleared':
        $('log').innerHTML = '';
        break;
    }
  }

  /* ─────────────────────────────── state ─────────────────────────────── */
  applyState(payload) {
    this.reactor.setQuality(this.settings.ui?.reactor_quality || 'high');
    this.renderHeader();
    this.renderTelemetry(payload.telemetry);
    this.renderSubsystems();
    this.renderTimers(payload.timers || []);
    this.setState(payload.status?.state || 'idle');
  }

  setState(state) {
    if (this.shell.llmEnabled === false) state = 'offline';
    document.body.dataset.state = state;
    this.reactor.setState(state);
    this.spectrum.setState(state);
    $('stateChip').className = `state-chip ${state}`;
    $('stateText').textContent = STATE_LABELS[state] || state;
    $('coreLabel').textContent = state === 'listening' ? 'LISTENING' : 'SPEAK';
  }

  async refreshStatus() {
    const payload = await window.jarvisApi('/api/state');
    this.shell.state = payload;
    this.shell.settings = payload.settings;
    this.renderHeader();
    this.renderSubsystems();
  }

  async refreshTimers() {
    const payload = await window.jarvisApi('/api/state');
    this.renderTimers(payload.timers || []);
  }

  /* ─────────────────────────────── render ────────────────────────────── */
  renderHeader() {
    const provider = this.settings.llm?.provider || 'ollama';
    const model = this.settings.llm?.[provider]?.model || '';
    const label = { ollama: 'OLLAMA', groq: 'GROQ', anthropic: 'CLAUDE' }[provider] || provider;
    $('providerValue').textContent =
      this.shell.state?.model_label || `${label} · ${shortModel(model)}`;
    $('providerPill').title =
      provider === 'ollama'
        ? 'Click to switch to the next local model'
        : 'Active model — change it in Settings ▸ Intelligence';

    const mode = this.settings.audio?.mode || 'wake_word';
    $('modeValue').textContent =
      { wake_word: 'WAKE WORD', push_to_talk: 'PUSH TO TALK', open_mic: 'OPEN MIC' }[mode] || mode;

    this.renderPower();
  }

  renderPower() {
    const on = this.shell.llmEnabled !== false;
    $('powerState').textContent = on ? 'ON' : 'OFF';
    $('powerBtn').classList.toggle('is-off', !on);
    document.body.classList.toggle('core-off', !on);
    $('powerBtn').title = on
      ? 'Switch the reasoning core off — releases video memory and stops replies'
      : 'Reasoning core is off. Click to bring it back.';
    this.reactor.setState(on ? (this.state.status?.state || 'idle') : 'offline');
    this.spectrum.setState(on ? 'idle' : 'offline');
    if (!on) {
      $('stateChip').className = 'state-chip offline';
      $('stateText').textContent = 'Core offline';
    }
  }

  renderTelemetry(stats) {
    if (!stats) return;
    setArc($('cpuArc'), stats.cpu.percent);
    $('cpuValue').innerHTML = `${Math.round(stats.cpu.percent)}<i>%</i>`;

    if (stats.gpu) {
      setArc($('gpuArc'), stats.gpu.utilization);
      $('gpuValue').innerHTML = `${Math.round(stats.gpu.utilization)}<i>%</i>`;
      $('gpuValue').title = `${stats.gpu.name} — ${stats.gpu.temperature_c}°C, ${stats.gpu.memory_used_gb}/${stats.gpu.memory_total_gb} GB`;
    } else {
      setArc($('gpuArc'), 0);
      $('gpuValue').textContent = 'n/a';
    }

    $('ramValue').textContent = `${Math.round(stats.memory.percent)}%`;
    $('ramBar').style.width = `${stats.memory.percent}%`;
    $('ramUsed').textContent = `${stats.memory.used_gb} GB used`;
    $('ramTotal').textContent = `${stats.memory.total_gb} GB`;

    $('diskValue').textContent = `${Math.round(stats.disk.percent)}%`;
    $('diskBar').style.width = `${stats.disk.percent}%`;
    $('diskFree').textContent = `${stats.disk.free_gb} GB free`;
    $('diskTotal').textContent = `${stats.disk.total_gb} GB`;

    const cores = $('cores');
    const values = stats.cpu.per_core || [];
    if (cores.children.length !== values.length) cores.innerHTML = values.map(() => '<i></i>').join('');
    values.forEach((value, index) => (cores.children[index].style.height = `${Math.max(4, value)}%`));

    const battery = stats.battery;
    $('powerValue').textContent = battery.present ? `${battery.percent}% ${battery.plugged ? '⚡' : ''}` : 'MAINS';
    $('uptimeValue').textContent = formatUptime(stats.uptime_seconds);
    $('hostValue').textContent = stats.host;
    $('hostValue').title = stats.os;
  }

  renderSubsystems() {
    const status = this.state.status || {};
    const stt = status.stt || {};
    const tts = status.tts || {};
    const engine = this.settings.tts?.engine || 'edge';

    const rows = [
      {
        name: 'Model', level: 'ok',
        detail: `${this.settings.llm?.provider || '—'} · ${shortModel(this.settings.llm?.[this.settings.llm?.provider]?.model || '')}`,
      },
      {
        name: 'Hearing',
        level: stt.status === 'ready' ? 'ok' : stt.status === 'error' ? 'bad' : 'warn',
        detail: stt.status === 'ready' ? `${stt.model} · ${stt.device}/${stt.compute_type}`
          : stt.status === 'error' ? stt.error : `${stt.model} · loading`,
      },
      {
        name: 'Voice', level: tts.error ? 'bad' : 'ok',
        detail: tts.error || `${tts.engine} · ${this.settings.tts?.[engine]?.voice || '—'}`,
      },
      {
        name: 'Wake', level: status.wake_ready ? 'ok' : status.mode === 'wake_word' ? 'warn' : '',
        detail: status.wake_ready ? '“Hey Jarvis” armed'
          : status.mode === 'wake_word' ? 'fallback: say “Jarvis” first' : 'not required in this mode',
      },
      {
        name: 'VAD', level: status.vad === 'silero' ? 'ok' : 'warn',
        detail: status.vad === 'silero' ? 'Silero v5' : 'energy gate',
      },
      {
        name: 'Mic', level: status.running ? 'ok' : 'bad',
        detail: status.running ? `capturing · ${status.mode}` : status.error || 'offline',
      },
    ];

    $('subsystems').innerHTML = rows
      .map((row) => `<li><span class="led ${row.level}"></span><span class="name">${row.name}</span>` +
        `<span class="detail" title="${escapeHtml(row.detail)}">${escapeHtml(row.detail)}</span></li>`)
      .join('');
  }

  renderTimers(timers) {
    const panel = $('timersPanel');
    if (!timers.length) { panel.hidden = true; return; }
    panel.hidden = false;
    $('timers').innerHTML = timers
      .map((t) => `<li><span>${escapeHtml(t.label || 'Timer')}</span><b>${formatDuration(t.remaining_seconds)}</b></li>`)
      .join('');
  }

  buildChips() {
    $('chips').innerHTML = QUICK_COMMANDS.map((c) => `<button class="chip">${escapeHtml(c)}</button>`).join('');
    $('chips').addEventListener('click', (event) => {
      const chip = event.target.closest('.chip');
      if (chip) this.shell.submit(chip.textContent);
    });
  }

  /* ─────────────────────────────── console ───────────────────────────── */
  log(kind, who, text) {
    if (!text) return;
    const entry = document.createElement('div');
    entry.className = `entry ${kind}`;
    entry.innerHTML =
      `<div class="entry-head"><span class="who">${who}</span><span>${clockString()}</span></div>` +
      `<div class="entry-body">${escapeHtml(text)}</div>`;
    const log = $('log');
    log.appendChild(entry);
    while (log.children.length > 220) log.removeChild(log.firstChild);
    log.scrollTop = log.scrollHeight;
    return entry;
  }

  streamDelta(text) {
    if (!this.streaming) {
      this.streaming = this.log('jarvis', 'JARVIS', ' ');
      this.streaming.querySelector('.entry-body').textContent = '';
      this.streaming.querySelector('.entry-body').classList.add('cursor');
      this.streamBuffer = '';
    }
    this.streamBuffer += text;
    this.streaming.querySelector('.entry-body').textContent = this.streamBuffer;
    this.caption('JARVIS', this.streamBuffer);
    $('log').scrollTop = $('log').scrollHeight;
  }

  finishStream(text, meta) {
    if (this.streaming) {
      const body = this.streaming.querySelector('.entry-body');
      body.classList.remove('cursor');
      body.textContent = text || this.streamBuffer;
      if (meta?.model) {
        this.streaming.querySelector('.entry-head')
          .insertAdjacentHTML('beforeend', `<span>${shortModel(meta.model)}</span>`);
      }
      this.streaming = null;
      this.streamBuffer = '';
    } else if (text) {
      this.log('jarvis', 'JARVIS', text);
    }
    if (text) this.caption('JARVIS', text);
  }

  caption(tag, text, variant = '') {
    $('captionTag').textContent = tag;
    $('captionText').textContent = text;
    $('caption').className = `caption ${variant}`;
  }

  /* ─────────────────────────────── binding ───────────────────────────── */
  bindUi() {
    $('coreButton').addEventListener('click', () => this.shell.send({ type: 'trigger' }));

    $('composer').addEventListener('submit', (event) => {
      event.preventDefault();
      this.shell.submit($('prompt').value);
      $('prompt').value = '';
    });

    $('clearLog').addEventListener('click', () => {
      $('log').innerHTML = '';
      this.shell.send({ type: 'clear' });
    });

    $('providerPill').addEventListener('click', (event) =>
      (event.shiftKey ? this.shell.cycleModel() : this.shell.openModelPicker()));
    $('modePill').addEventListener('click', () => this.cycleMode());
    $('powerBtn').addEventListener('click', () => this.shell.togglePower());
    $('openSettings').addEventListener('click', () => this.shell.openSettings());
    this.shell.bindWindowControls($('windowControls'));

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

  async cycleMode() {
    const order = ['wake_word', 'push_to_talk', 'open_mic'];
    const current = this.settings.audio?.mode || 'wake_word';
    const next = order[(order.indexOf(current) + 1) % order.length];
    const payload = await window.jarvisApi('/api/settings', { patch: { 'audio.mode': next } });
    this.shell.state = payload;
    this.shell.settings = payload.settings;
    this.renderHeader();
    this.renderSubsystems();
    this.shell.toast(`Listening mode: ${next.replace(/_/g, ' ')}`);
  }

  startClock() {
    const tick = () => {
      const now = new Date();
      $('clock').textContent = now.toTimeString().slice(0, 8);
      $('clockDate').textContent = now
        .toLocaleDateString('en-GB', { weekday: 'long', day: 'numeric', month: 'short', year: 'numeric' })
        .toUpperCase();
    };
    tick();
    setInterval(tick, 1000);
  }
}

function setArc(circle, percent) {
  const circumference = 2 * Math.PI * 42;
  circle.style.strokeDashoffset = circumference * (1 - Math.max(0, Math.min(100, percent)) / 100);
  if (percent > 88) circle.style.stroke = '#ff6b6b';
  else if (percent > 70) circle.style.stroke = '#ffb648';
  else circle.style.stroke = '';
}

window.addEventListener('DOMContentLoaded', async () => {
  const shell = new Shell();
  await shell.mount();
  const hud = new ArcHud(shell);
  window.hud = hud;
  window.shell = shell;
  shell.connect((message) => hud.handle(message));
});
