/* ==========================================================================
   Shared shell — settings sheet, approval dialog, toasts, window controls.

   Both front ends (Arc HUD and Neural Mesh) mount this. Only the part of the
   interface that visualises the assistant differs between them; everything
   that configures it is the same, so it lives here once.
   ========================================================================== */

(() => {
  const api = (path, body) =>
    fetch(path, {
      method: body === undefined ? 'GET' : 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    }).then((r) => r.json());

  const SKINS = [
    {
      id: 'sphere',
      name: 'Core Sphere',
      tagline: 'Holographic core',
      detail:
        'A 2.7k-emitter holographic sphere — circuit shells, orbiting ring arcs and a counter-spinning core. Grab it and spin it. Telemetry gauges on the left, console on the right.',
      accent: '#ffaa3c',
    },
    {
      id: 'arc',
      name: 'Arc Reactor HUD',
      tagline: 'Three-panel cockpit',
      detail:
        'Telemetry gauges on the left, a rotating arc reactor at the centre, console on the right. Everything visible at once.',
      accent: '#4fd8ff',
    },
    {
      id: 'mesh',
      name: 'Neural Mesh',
      tagline: 'Infinite traversal',
      detail:
        'A procedurally generated neural lattice you fly through endlessly. Impulses race along the edges as JARVIS thinks. Chrome stays out of the way.',
      accent: '#ba6eff',
    },
  ];

  function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, (c) =>
      ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])
    );
  }

  function truncate(value, limit) {
    const text = String(value ?? '');
    return text.length > limit ? `${text.slice(0, limit)}…` : text;
  }

  function shortModel(model) {
    if (!model) return '—';
    return model.replace('-versatile', '').replace(':latest', '').slice(0, 26);
  }

  /** "Today", "Yesterday", or the date — how a person names a day. */
  function dayLabel(day) {
    const today = new Date();
    const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
    if (day === iso(today)) return 'TODAY';
    const yesterday = new Date(today);
    yesterday.setDate(today.getDate() - 1);
    if (day === iso(yesterday)) return 'YESTERDAY';
    const parsed = new Date(day + 'T00:00:00');
    return parsed.toLocaleDateString(undefined, { day: 'numeric', month: 'short' }).toUpperCase();
  }

  function clockOf(stamp) {
    return new Date(stamp * 1000).toTimeString().slice(0, 5);
  }

  function lastSeen(stamp) {
    if (!stamp) return 'never';
    const seconds = Date.now() / 1000 - stamp;
    if (seconds < 90) return 'just now';
    if (seconds < 3600) return `${Math.round(seconds / 60)} min ago`;
    if (seconds < 86400) return `${Math.round(seconds / 3600)} h ago`;
    return `${Math.round(seconds / 86400)} d ago`;
  }

  function formatArgs(args) {
    if (!args || !Object.keys(args).length) return '';
    return Object.entries(args)
      .map(([k, v]) => `${k}=${JSON.stringify(v)}`)
      .join(', ')
      .slice(0, 120);
  }

  function formatUptime(seconds) {
    const hours = Math.floor(seconds / 3600);
    const days = Math.floor(hours / 24);
    return days ? `${days}d ${hours % 24}h` : `${hours}h ${Math.floor((seconds % 3600) / 60)}m`;
  }

  function formatDuration(seconds) {
    const m = Math.floor(seconds / 60);
    return `${String(m).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`;
  }

  function clockString() {
    return new Date().toTimeString().slice(0, 8);
  }

  function fillOptions(select, pairs, selected, keepUnknown = false) {
    if (!select) return;
    if (!pairs.length && keepUnknown && selected) pairs = [[selected, selected]];
    select.innerHTML = pairs.map(([v, l]) => `<option value="${v}">${l}</option>`).join('');
    if (selected && !pairs.some(([v]) => v === selected)) {
      select.insertAdjacentHTML('afterbegin', `<option value="${selected}">${selected}</option>`);
    }
    if (selected) select.value = selected;
  }

  function fillDeviceSelect(select, devices, current) {
    if (!select) return;
    select.innerHTML =
      '<option value="">System default</option>' +
      devices.map((d) => `<option value="${d.index}">${escapeHtml(d.name)}</option>`).join('');
    if (current !== null && current !== undefined) select.value = String(current);
  }

  class Shell {
    constructor() {
      this.settings = {};
      this.state = {};
      this.llmEnabled = true;
      this.socket = null;
      this.reconnectDelay = 800;
      this.listeners = [];
      this.pendingConfirm = null;
      this.confirmTimer = null;
    }

    $(id) {
      return document.getElementById(id);
    }

    /* ─────────────────────────────── mount ──────────────────────────────── */
    async mount() {
      const markup = await fetch('/assets/shell.html').then((r) => r.text());
      const host = document.createElement('div');
      host.innerHTML = markup;
      while (host.firstChild) document.body.appendChild(host.firstChild);
      this.bindShell();
      this.bindDropZone();
      this.bindAttachments();
      this.bindModelPicker();
      this.bindInspector();
      this.bindSkinButton();
      this.bindPhoneTab();
      this.bindConversations();
      this.bindRecordToggle();
    }

    /* ─────────────────────────────── socket ─────────────────────────────── */
    connect(onMessage) {
      this.onMessage = onMessage || this.onMessage;
      const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
      this.socket = new WebSocket(`${protocol}//${location.host}/ws`);

      this.socket.onopen = () => {
        this.reconnectDelay = 800;
        this.emit({ type: 'link', online: true });
      };
      this.socket.onmessage = (event) => {
        let message;
        try { message = JSON.parse(event.data); } catch { return; }
        this.route(message);
        this.emit(message);
      };
      this.socket.onclose = () => {
        this.emit({ type: 'link', online: false });
        setTimeout(() => this.connect(), this.reconnectDelay);
        this.reconnectDelay = Math.min(8000, this.reconnectDelay * 1.6);
      };
    }

    emit(message) {
      if (this.onMessage) this.onMessage(message);
    }

    send(payload) {
      if (this.socket && this.socket.readyState === WebSocket.OPEN) {
        this.socket.send(JSON.stringify(payload));
        return true;
      }
      return false;
    }

    submit(text) {
      text = (text || '').trim();
      if (!text) return;
      if (!this.send({ type: 'text', text })) api('/api/chat', { text, source: 'text' });
    }

    /** Events every skin handles identically. */
    route(message) {
      switch (message.type) {
        case 'hello':
          this.state = message;
          this.settings = message.settings || {};
          this.llmEnabled = message.llm_enabled !== false;
          this.syncFromState(message);
          this.populate();
          break;
        case 'config.changed':
          if (message.config) this.settings = message.config;
          if (message.status) this.state.status = message.status;
          break;
        case 'model.changed':
          this.state.model_label = message.label;
          break;
        case 'conversation.forgotten':
          if (!this.$('chatsDrawer')?.hidden) this.loadConversations();
          break;
        case 'conversation.changed':
          this.state.conversation = message.conversation;
          if (!this.$('chatsDrawer')?.hidden) this.loadConversations();
          break;
        case 'documents.changed':
          this.state.documents = message.documents || [];
          break;
        case 'llm.power':
          this.llmEnabled = message.enabled;
          break;
        case 'tool.confirm_required':
          this.askConfirmation(message);
          break;
        case 'tool.confirm_closed':
          this.closeConfirmation();
          break;
      }
    }

    /* ────────────────────────────── settings ────────────────────────────── */
    openSettings(tab) {
      this.$('settingsOverlay').hidden = false;
      this.populate();
      this.loadDevices();
      this.loadPairedDevices();
      this.loadRecordState();
      if (tab) document.querySelector(`.tab[data-tab="${tab}"]`)?.click();
    }

    closeSettings() {
      this.$('settingsOverlay').hidden = true;
    }

    async loadDevices() {
      const devices = await api('/api/devices');
      fillDeviceSelect(this.$('inputDevice'), devices.input || [], this.settings.audio?.input_device);
      fillDeviceSelect(this.$('outputDevice'), devices.output || [], this.settings.audio?.output_device);
    }

    populate() {
      const s = this.settings;
      const choices = this.state.choices || {};
      if (!this.$('llmProvider')) return;

      this.$('llmProvider').value = s.llm?.provider || 'ollama';
      this.$('verbosity').value = s.assistant?.verbosity || 'concise';
      this.$('userTitle').value = s.assistant?.user_title || 'Sir';
      this.$('historyTurns').value = s.llm?.history_turns ?? 12;
      this.$('ollamaHost').value = s.llm?.ollama?.host || '';
      this.$('groqKey').placeholder = s.llm?.groq?.api_key_set ? `saved — ${s.llm.groq.api_key_hint}` : 'gsk_…';
      this.$('anthropicKey').placeholder = s.llm?.anthropic?.api_key_set
        ? `saved — ${s.llm.anthropic.api_key_hint}`
        : 'sk-ant-…';
      this.$('anthropicEffort').value = s.llm?.anthropic?.effort || 'low';
      this.$('ollamaThink').checked = !!s.llm?.ollama?.think;

      fillOptions(this.$('sttModel'), (choices.stt_models || []).map((m) => [m.id, m.label]), s.stt?.model);
      this.$('sttDevice').value = s.stt?.device || 'auto';

      this.$('ttsEngine').value = s.tts?.engine || 'edge';
      this.refreshVoiceOptions();
      this.$('ttsRate').value = s.tts?.edge?.rate || '+0%';
      this.$('ttsPitch').value = s.tts?.edge?.pitch || '+0Hz';
      this.$('ttsVolume').value = Math.round((s.tts?.volume ?? 0.9) * 100);
      this.$('volumeReadout').textContent = `${this.$('ttsVolume').value}%`;
      this.$('autoSpeak').checked = s.tts?.auto_speak !== false;

      this.$('audioMode').value = s.audio?.mode || 'wake_word';
      this.$('wakeThreshold').value = s.audio?.wake?.threshold ?? 0.45;
      this.$('wakeReadout').textContent = this.$('wakeThreshold').value;
      this.$('silenceMs').value = s.audio?.vad?.silence_ms ?? 1500;
      this.$('silenceReadout').textContent = `${this.$('silenceMs').value} ms`;
      this.$('vadThreshold').value = s.audio?.vad?.threshold ?? 0.45;
      this.$('vadReadout').textContent = this.$('vadThreshold').value;
      this.$('bargeIn').checked = s.audio?.barge_in !== false;

      this.$('reactorQuality').value = s.ui?.reactor_quality || 'high';
      this.$('alwaysOnTop').checked = !!s.ui?.always_on_top;
      this.$('hotkeyTalk').value = s.hotkeys?.talk || 'ctrl+alt+j';
      this.$('keepAlive').value = String(s.performance?.keep_alive ?? '5m');

      this.renderSkins();
      this.renderTools(this.state.tools || []);
      this.loadModelLists();
      this.loadProviderStatus();
    }

    renderSkins() {
      const grid = this.$('skinGrid');
      if (!grid) return;
      const active = this.settings.ui?.skin || 'sphere';
      grid.innerHTML = SKINS.map(
        (skin) => `
        <button class="skin-card${skin.id === active ? ' active' : ''}" data-skin="${skin.id}"
                style="--skin-accent:${skin.accent}">
          <span class="skin-mark"></span>
          <span class="skin-name">${escapeHtml(skin.name)}</span>
          <span class="skin-tagline">${escapeHtml(skin.tagline)}</span>
          <span class="skin-detail">${escapeHtml(skin.detail)}</span>
          <span class="skin-state">${skin.id === active ? 'IN USE' : 'SWITCH TO THIS'}</span>
        </button>`
      ).join('');
    }

    renderTools(tools) {
      const grid = this.$('toolGrid');
      if (!grid) return;
      grid.innerHTML = tools
        .map(
          (t) => `<div class="tool-card">
            <h5>${t.name}</h5>
            <p>${escapeHtml(t.description)}</p>
            ${t.confirm ? '<span class="flag">needs approval</span>' : ''}
          </div>`
        )
        .join('');
    }

    refreshVoiceOptions() {
      const engine = this.$('ttsEngine').value;
      const voices = (this.state.choices?.voices || {})[engine] || [];
      fillOptions(this.$('ttsVoice'), voices.map((v) => [v, v]), this.settings.tts?.[engine]?.voice);
      this.$('ttsVoice').disabled = voices.length === 0;
    }

    async loadModelLists() {
      const [ollama, groq, anthropic] = await Promise.all([
        api('/api/models/ollama'),
        api('/api/models/groq'),
        api('/api/models/anthropic'),
      ]);
      // Free text rather than a fixed list so a model pulled a moment ago can be
      // typed before the list refreshes.
      this.$('ollamaModelList').innerHTML = (ollama.models || [])
        .map((m) => `<option value="${m}">`)
        .join('');
      this.$('ollamaModel').value = this.settings.llm?.ollama?.model || '';
      fillOptions(
        this.$('ollamaVisionModel'),
        [['', 'Automatic — any model that can see'], ...(ollama.models || []).map((m) => [m, m])],
        this.settings.llm?.ollama?.vision_model || ''
      );
      fillOptions(this.$('groqModel'), (groq.models || []).map((m) => [m, m]), this.settings.llm?.groq?.model, true);
      fillOptions(
        this.$('anthropicModel'),
        (anthropic.models || []).map((m) => [m, m]),
        this.settings.llm?.anthropic?.model,
        true
      );
    }

    async loadProviderStatus() {
      const providers = await api('/api/providers');
      for (const [name, info] of Object.entries(providers)) {
        const node = this.$(`${name}Status`);
        if (!node) continue;
        node.textContent = info.available ? 'ready' : info.reason;
        node.className = `status ${info.available ? 'ok' : 'bad'}`;
      }
    }

    collect() {
      const engine = this.$('ttsEngine').value;
      const patch = {
        'llm.provider': this.$('llmProvider').value,
        'llm.history_turns': Number(this.$('historyTurns').value) || 12,
        'llm.ollama.host': this.$('ollamaHost').value.trim(),
        'llm.ollama.vision_model': this.$('ollamaVisionModel').value,
        'llm.anthropic.effort': this.$('anthropicEffort').value,
        'llm.ollama.think': this.$('ollamaThink').checked,
        'assistant.verbosity': this.$('verbosity').value,
        'assistant.user_title': this.$('userTitle').value.trim() || 'Sir',

        'tts.engine': engine,
        'tts.auto_speak': this.$('autoSpeak').checked,
        'tts.volume': Number(this.$('ttsVolume').value) / 100,
        'tts.edge.rate': this.$('ttsRate').value.trim() || '+0%',
        'tts.edge.pitch': this.$('ttsPitch').value.trim() || '+0Hz',

        'stt.model': this.$('sttModel').value,
        'stt.device': this.$('sttDevice').value,

        'audio.mode': this.$('audioMode').value,
        'audio.barge_in': this.$('bargeIn').checked,
        'audio.wake.threshold': Number(this.$('wakeThreshold').value),
        'audio.vad.threshold': Number(this.$('vadThreshold').value),
        'audio.vad.silence_ms': Number(this.$('silenceMs').value),

        'ui.reactor_quality': this.$('reactorQuality').value,
        'ui.always_on_top': this.$('alwaysOnTop').checked,
        'performance.keep_alive': this.$('keepAlive').value,
        'hotkeys.talk': this.$('hotkeyTalk').value.trim(),
      };

      if (this.$('ttsVoice').value) patch[`tts.${engine}.voice`] = this.$('ttsVoice').value;
      if (this.$('ollamaModel').value.trim()) patch['llm.ollama.model'] = this.$('ollamaModel').value.trim();
      if (this.$('groqModel').value) patch['llm.groq.model'] = this.$('groqModel').value;
      if (this.$('anthropicModel').value) patch['llm.anthropic.model'] = this.$('anthropicModel').value;
      if (this.$('groqKey').value.trim()) patch['llm.groq.api_key'] = this.$('groqKey').value.trim();
      if (this.$('anthropicKey').value.trim()) patch['llm.anthropic.api_key'] = this.$('anthropicKey').value.trim();
      if (this.$('inputDevice').value !== '') patch['audio.input_device'] = Number(this.$('inputDevice').value);
      if (this.$('outputDevice').value !== '') patch['audio.output_device'] = Number(this.$('outputDevice').value);
      return patch;
    }

    async apply() {
      const payload = await api('/api/settings', { patch: this.collect() });
      this.state = payload;
      this.settings = payload.settings;

      this.$('groqKey').value = '';
      this.$('anthropicKey').value = '';
      this.$('saveNote').textContent = 'Applied.';
      setTimeout(() => (this.$('saveNote').textContent = ''), 2200);

      if (window.pywebview?.api?.set_always_on_top) {
        window.pywebview.api.set_always_on_top(!!this.settings.ui?.always_on_top);
      }
      // Deliberately not re-populating: that re-queries Ollama for model lists and
      // used to leave the sheet frozen for seconds while a model was loading.
      this.emit({ type: 'settings.applied', settings: this.settings });
      return payload;
    }

    async switchSkin(id) {
      if (id === (this.settings.ui?.skin || 'sphere')) return;
      await api('/api/settings', { patch: { 'ui.skin': id } });
      this.toast(`Switching to ${SKINS.find((s) => s.id === id)?.name ?? id}…`);
      setTimeout(() => location.reload(), 450);
    }

    /** Step to the next installed local model. */
    async cycleModel() {
      const result = await api('/api/llm/cycle_model', {});
      if (!result.ok) {
        this.toast(`Cannot switch — ${result.reason}`, 'warn');
        return null;
      }
      this.state = result;
      this.settings = result.settings;
      this.toast(`Model: ${result.label || result.model}`);
      this.emit({ type: 'settings.applied', settings: this.settings });
      return result.model;
    }

    /* ────────────────────────────── power ───────────────────────────────── */
    async togglePower() {
      const enabled = this.llmEnabled === false;
      this.llmEnabled = enabled;
      this.emit({ type: 'llm.power', enabled });
      const result = await api('/api/llm/power', { enabled });
      this.llmEnabled = result.enabled;
      this.emit({ type: 'llm.power', enabled: result.enabled });
      this.toast(enabled ? 'Core online' : 'Core offline — video memory released');
      return result.enabled;
    }

    /* ───────────────────────────── feedback ─────────────────────────────── */
    toast(text, kind = '') {
      const host = this.$('toasts');
      if (!host) return;
      const node = document.createElement('div');
      node.className = `toast ${kind}`;
      node.textContent = text;
      host.appendChild(node);
      setTimeout(() => {
        node.style.opacity = '0';
        node.style.transition = 'opacity .3s';
        setTimeout(() => node.remove(), 320);
      }, 4200);
    }

    askConfirmation(request) {
      this.$('confirmTitle').textContent = `Authorise ${request.tool.replace(/_/g, ' ')}`;
      this.$('confirmBody').textContent = request.description || 'This action changes the machine state.';
      this.$('confirmArgs').textContent = Object.keys(request.arguments || {}).length
        ? JSON.stringify(request.arguments, null, 2)
        : '';
      this.$('confirmOverlay').hidden = false;
      this.pendingConfirm = request.id;

      const bar = this.$('confirmProgress');
      const total = (request.timeout || 45) * 1000;
      const started = performance.now();
      clearInterval(this.confirmTimer);
      this.confirmTimer = setInterval(() => {
        const remaining = Math.max(0, 1 - (performance.now() - started) / total);
        bar.style.width = `${remaining * 100}%`;
        if (remaining <= 0) this.closeConfirmation();
      }, 100);
    }

    closeConfirmation() {
      clearInterval(this.confirmTimer);
      this.$('confirmOverlay').hidden = true;
      this.pendingConfirm = null;
    }

    answerConfirmation(approved) {
      if (!this.pendingConfirm) return;
      this.send({ type: 'confirm', id: this.pendingConfirm, approved });
      this.closeConfirmation();
    }

    /* ───────────────────────────── binding ──────────────────────────────── */
    bindShell() {
      this.$('closeSettings').addEventListener('click', () => this.closeSettings());
      this.$('applySettings').addEventListener('click', () => this.apply());

      this.$('tabs').addEventListener('click', (event) => {
        const tab = event.target.closest('.tab');
        if (!tab) return;
        document.querySelectorAll('.tab').forEach((n) => n.classList.toggle('active', n === tab));
        document
          .querySelectorAll('.tab-panel')
          .forEach((n) => n.classList.toggle('active', n.dataset.panel === tab.dataset.tab));
      });

      this.$('skinGrid').addEventListener('click', (event) => {
        const card = event.target.closest('.skin-card');
        if (card) this.switchSkin(card.dataset.skin);
      });

      this.$('ttsEngine').addEventListener('change', () => this.refreshVoiceOptions());
      this.$('testVoice').addEventListener('click', async () => {
        await this.apply();
        api('/api/speak', { text: 'All systems are online and functioning within normal parameters.' });
      });

      this.$('ttsVolume').addEventListener('input', (e) => (this.$('volumeReadout').textContent = `${e.target.value}%`));
      this.$('wakeThreshold').addEventListener('input', (e) => (this.$('wakeReadout').textContent = e.target.value));
      this.$('vadThreshold').addEventListener('input', (e) => (this.$('vadReadout').textContent = e.target.value));
      this.$('silenceMs').addEventListener('input', (e) => (this.$('silenceReadout').textContent = `${e.target.value} ms`));
      this.$('openDataFolder').addEventListener('click', () => window.pywebview?.api?.open_data_folder?.());

      this.$('confirmApprove').addEventListener('click', () => this.answerConfirmation(true));
      this.$('confirmDeny').addEventListener('click', () => this.answerConfirmation(false));
    }

    /* ──────────────────────── dropped documents ─────────────────────────── */
    bindDropZone() {
      // WebView2 hands over a File object but not its path, so the bytes go up
      // through a normal multipart POST rather than a filename the server reads.
      const overlay = this.$('dropOverlay');
      let depth = 0;   // dragenter/dragleave fire per child element

      const show = (on) => overlay && (overlay.hidden = !on);

      document.addEventListener('dragenter', (event) => {
        if (!Array.from(event.dataTransfer?.types || []).includes('Files')) return;
        depth += 1;
        show(true);
      });
      document.addEventListener('dragover', (event) => {
        if (Array.from(event.dataTransfer?.types || []).includes('Files')) event.preventDefault();
      });
      document.addEventListener('dragleave', () => {
        depth = Math.max(0, depth - 1);
        if (depth === 0) show(false);
      });
      document.addEventListener('drop', async (event) => {
        const files = Array.from(event.dataTransfer?.files || []);
        if (!files.length) return;
        event.preventDefault();
        depth = 0;
        show(false);
        for (const file of files) await this.uploadDocument(file);
      });
    }

    async uploadDocument(file) {
      const body = new FormData();
      body.append('file', file, file.name);
      this.toast(`Reading ${file.name}…`);
      try {
        const response = await fetch('/api/documents', { method: 'POST', body });
        const result = await response.json();
        if (!result.ok) {
          this.toast(result.error || `Could not read ${file.name}.`, 'warn');
          return null;
        }
        this.toast(result.summary);
        return result.document;
      } catch (error) {
        this.toast(`Could not read ${file.name}: ${error.message}`, 'warn');
        return null;
      }
    }

    bindAttachments() {
      const input = this.$('attachInput');
      this.$('attachBtn')?.addEventListener('click', () => input?.click());
      input?.addEventListener('change', async () => {
        for (const file of Array.from(input.files || [])) await this.uploadDocument(file);
        input.value = '';   // so the same file can be picked twice
      });

      this.$('attachRail')?.addEventListener('click', async (event) => {
        const close = event.target.closest('[data-close-doc]');
        if (close) {
          await this.closeDocument(close.dataset.closeDoc);
          return;
        }
        const chip = event.target.closest('[data-inspect-doc]');
        if (chip) await this.inspectDocument(chip.dataset.inspectDoc);
      });
    }

    syncFromState(state) {
      this.renderAttachments(state?.documents || []);
    }

    renderAttachments(docs) {
      const rail = this.$('attachRail');
      if (!rail) return;
      this.documents = docs || [];
      rail.hidden = this.documents.length === 0;
      rail.innerHTML = this.documents
        .map((d) => {
          const detail = d.kind === 'image' ? 'image' : `${d.pages}p`;
          return `<span class="attach-chip" data-inspect-doc="${escapeHtml(d.doc_id)}"
                        title="${escapeHtml(d.name)} — click to inspect">
            <b>${d.kind === 'image' ? '▣' : '▤'}</b>
            <span class="attach-name">${escapeHtml(truncate(d.name, 26))}</span>
            <i>${detail}</i>
            <button data-close-doc="${escapeHtml(d.doc_id)}" title="Close">✕</button>
          </span>`;
        })
        .join('');
    }

    /* ─────────────────────── the conversation record ────────────────────── */
    async loadRecordState() {
      const box = this.$('insightEnabled');
      if (!box) return;
      const on = this.settings.insight?.enabled !== false && this.settings.insight?.enabled;
      box.checked = !!on;

      const data = await api('/api/conversations');
      const count = (data.conversations || []).length;
      this.$('insightHint').textContent = box.checked
        ? `Recording. ${count} conversation${count === 1 ? '' : 's'} kept in data/conversations.db.`
        : `Not recording — nothing said is written down. ${count} earlier conversation${count === 1 ? '' : 's'} still stored.`;
    }

    bindRecordToggle() {
      this.$('insightEnabled')?.addEventListener('change', async (event) => {
        // Applied straight away rather than on Apply: a switch about whether
        // you are being recorded should take effect when you flick it.
        await api('/api/settings', { patch: { 'insight.enabled': event.target.checked } });
        await this.loadRecordState();
        this.toast(event.target.checked ? 'Recording conversations.' : 'Recording stopped.');
      });

      this.$('insightWipe')?.addEventListener('click', async () => {
        await fetch('/api/conversations/0', { method: 'DELETE' });
        await this.loadRecordState();
        if (!this.$('chatsDrawer')?.hidden) await this.loadConversations();
        this.toast('Everything recorded has been erased.');
      });
    }

    /* ──────────────────────── conversations drawer ──────────────────────── */
    async loadConversations() {
      const list = this.$('chatList');
      if (!list) return;
      const data = await api('/api/conversations');
      this.conversations = data.conversations || [];

      if (!this.conversations.length) {
        list.innerHTML = '<div class="sph-chat-empty">Nothing recorded yet.</div>';
        this.$('chatCount').textContent = '—';
        return;
      }

      // Grouped by the day they happened on, because that is how anyone
      // actually looks for an old conversation.
      let html = '';
      let day = null;
      for (const c of this.conversations) {
        if (c.day !== day) {
          day = c.day;
          html += `<div class="sph-chat-day">${escapeHtml(dayLabel(day))}</div>`;
        }
        html += `<div class="sph-chat${c.active ? ' active' : ''}" data-chat="${c.id}">
          <div class="sph-chat-title">${escapeHtml(c.title || 'Untitled')}</div>
          <div class="sph-chat-meta">${c.turns} turns · ${clockOf(c.updated_at)}</div>
          <button class="sph-chat-drop" data-drop="${c.id}" title="Delete">✕</button>
        </div>`;
      }
      list.innerHTML = html;
      this.$('chatCount').textContent = `${this.conversations.length} CONVERSATIONS`;
    }

    bindConversations() {
      const drawer = this.$('chatsDrawer');
      if (!drawer) return;

      const toggle = async () => {
        drawer.hidden = !drawer.hidden;
        if (!drawer.hidden) await this.loadConversations();
      };
      this.$('chatsBtn')?.addEventListener('click', toggle);
      this.$('chatsClose')?.addEventListener('click', () => (drawer.hidden = true));

      this.$('chatNew')?.addEventListener('click', async () => {
        await api('/api/conversations/new', {});
        await this.loadConversations();
        this.toast('New conversation.');
      });

      this.$('chatList')?.addEventListener('click', async (event) => {
        const drop = event.target.closest('[data-drop]');
        if (drop) {
          event.stopPropagation();
          await fetch(`/api/conversations/${drop.dataset.drop}`, { method: 'DELETE' });
          await this.loadConversations();
          return;
        }
        const row = event.target.closest('[data-chat]');
        if (!row) return;
        const result = await api('/api/conversations/open', { id: Number(row.dataset.chat) });
        if (!result.ok) return;
        await this.loadConversations();
        this.toast(`Resumed "${result.conversation.title || 'untitled'}".`);
      });
    }

    /* ────────────────────────── phone pairing ───────────────────────────── */
    async loadPairedDevices() {
      const data = await api('/api/pairing/devices');
      this.$('lanAccess').checked = !!data.lan_enabled;
      this.$('lanAddress').textContent = data.lan_enabled
        ? `This machine is at ${data.address}. Restart JARVIS after changing this.`
        : 'Currently off — only this window can talk to JARVIS.';

      const list = this.$('deviceList');
      if (!data.devices.length) {
        list.innerHTML = '<div class="device-empty">Nothing is paired yet.</div>';
        return;
      }
      list.innerHTML = data.devices
        .map((d) => `<div class="device-row">
          <span class="device-name">${escapeHtml(d.name)}
            <em>${escapeHtml(d.profile)}</em></span>
          <span class="device-seen">${lastSeen(d.last_seen)}</span>
          <button class="ghost-btn danger" data-revoke="${escapeHtml(d.device_id)}">Revoke</button>
        </div>`)
        .join('');
    }

    async startPairing() {
      const result = await api('/api/pairing/start', {});
      if (!result.ok) return;
      this.$('pairQr').innerHTML = `<img src="${result.qr}" alt="Pairing code">`;
      this.$('pairCode').textContent = result.code.replace(/(\d{4})(\d{4})/, '$1 $2');
      this.$('pairHint').textContent =
        `Scan with the JARVIS app, or type the code. Valid for ${Math.round(result.expires_in / 60)} minutes.`;
      clearInterval(this.pairTimer);
      // The code dies on its own; the panel should not keep showing a dead one.
      this.pairTimer = setTimeout(() => this.clearPairing('That code has expired.'), result.expires_in * 1000);
    }

    clearPairing(message) {
      clearInterval(this.pairTimer);
      this.$('pairQr').innerHTML = `<span class="pair-idle">No code showing</span>`;
      this.$('pairCode').textContent = '— — — —';
      this.$('pairHint').textContent =
        message || 'Scan this with the JARVIS app. The code works once and expires after five minutes.';
    }

    bindPhoneTab() {
      this.$('pairStart')?.addEventListener('click', () => this.startPairing());
      this.$('pairCancel')?.addEventListener('click', async () => {
        await api('/api/pairing/cancel', {});
        this.clearPairing('Cancelled.');
      });

      this.$('lanAccess')?.addEventListener('change', async (event) => {
        await api('/api/settings', { patch: { 'server.lan_access': event.target.checked } });
        await this.loadPairedDevices();
        this.toast(event.target.checked
          ? 'Network access on — restart JARVIS for it to take effect.'
          : 'Network access off — restart JARVIS for it to take effect.');
      });

      this.$('deviceList')?.addEventListener('click', async (event) => {
        const button = event.target.closest('[data-revoke]');
        if (!button) return;
        await fetch(`/api/pairing/devices/${button.dataset.revoke}`, { method: 'DELETE' });
        await this.loadPairedDevices();
        this.toast('Device revoked.');
      });

      this.$('revokeAll')?.addEventListener('click', async () => {
        await fetch('/api/pairing/devices/all', { method: 'DELETE' });
        await this.loadPairedDevices();
        this.toast('Every device revoked.');
      });
    }

    /* ──────────────────────────── inspector ─────────────────────────────── */
    /* One window for everything worth looking at closely: schematics the model
       drew, images that were dropped in, and PDF pages that are drawings
       rather than text. */

    showCircuit(message) {
      this.inspect({
        kind: 'svg',
        title: message.title || 'Schematic',
        svg: message.svg,
        path: message.path,
      });
    }

    async inspectDocument(docId) {
      const doc = (this.documents || []).find((d) => d.doc_id === docId);
      if (!doc) return;
      if (doc.kind === 'image') {
        this.inspect({ kind: 'image', title: doc.name, url: `/api/documents/${docId}/file` });
        return;
      }
      // A PDF opens at its first drawing page if it has one, since a page of
      // text is better read than looked at.
      const page = (doc.image_pages && doc.image_pages[0]) || 1;
      this.inspect({
        kind: 'image',
        title: `${doc.name} — page ${page}`,
        url: `/api/documents/${docId}/page/${page}`,
        doc: docId,
        page,
        pageCount: doc.pages,
      });
    }

    inspect(item) {
      this.gallery = this.gallery || [];
      this.gallery.push(item);
      if (this.gallery.length > 20) this.gallery.shift();
      this.galleryAt = this.gallery.length - 1;
      this.$('inspectorOverlay').hidden = false;
      this.renderInspected();
    }

    renderInspected() {
      const item = this.gallery?.[this.galleryAt];
      const pan = this.$('inspPan');
      if (!item || !pan) return;

      this.$('inspTitle').textContent = item.title;
      this.$('inspCount').textContent = `${this.galleryAt + 1} / ${this.gallery.length}`;
      this.$('inspOpen').disabled = !item.path;

      // A rendered page or a photograph brings its own white background, so the
      // blueprint grid only makes sense behind line art the ink can be flipped on.
      const raster = item.kind !== 'svg';
      this.$('inspStage').classList.toggle('paper', raster || this.paperInk);
      this.$('inspInk').disabled = raster;

      if (raster) {
        pan.innerHTML = `<img src="${item.url}" alt="${escapeHtml(item.title)}">`;
      } else {
        pan.innerHTML = this.inkedSvg(item.svg);
      }
      this.fitInspected();
    }

    /** schemdraw writes its ink as inline styles, which CSS cannot override, so
        the colour is swapped in the markup itself. `fill:none` is left alone —
        recolouring it would flood every outline. */
    inkedSvg(svg) {
      if (!svg) return '';
      if (this.paperInk) return svg;
      const ink = getComputedStyle(document.body).getPropertyValue('--insp-ink').trim() || '#ffc46b';
      return svg
        .replace(/stroke:black/g, `stroke:${ink}`)
        .replace(/fill:black/g, `fill:${ink}`)
        .replace(/fill="black"/g, `fill="${ink}"`);
    }

    setZoom(value, origin) {
      this.zoom = Math.min(8, Math.max(0.1, value));
      const pan = this.$('inspPan');
      if (!pan) return;
      pan.style.transform = `translate(${this.panX || 0}px, ${this.panY || 0}px) scale(${this.zoom})`;
      this.$('inspZoom').textContent = `${Math.round(this.zoom * 100)}%`;
    }

    fitInspected() {
      this.panX = 0;
      this.panY = 0;
      this.setZoom(1);
    }

    bindInspector() {
      const overlay = this.$('inspectorOverlay');
      const stage = this.$('inspStage');
      if (!overlay || !stage) return;

      this.zoom = 1;
      this.panX = 0;
      this.panY = 0;
      this.paperInk = false;

      this.$('inspClose').addEventListener('click', () => (overlay.hidden = true));
      overlay.addEventListener('click', (e) => { if (e.target === overlay) overlay.hidden = true; });

      this.$('inspIn').addEventListener('click', () => this.setZoom(this.zoom * 1.25));
      this.$('inspOut').addEventListener('click', () => this.setZoom(this.zoom / 1.25));
      this.$('inspFit').addEventListener('click', () => this.fitInspected());

      this.$('inspInk').addEventListener('click', () => {
        this.paperInk = !this.paperInk;
        this.renderInspected();
      });

      this.$('inspOpen').addEventListener('click', () => {
        const item = this.gallery?.[this.galleryAt];
        if (!item?.path) return;
        if (window.pywebview?.api?.open_path) window.pywebview.api.open_path(item.path);
        else this.toast('Opening files needs the desktop window.', 'warn');
      });

      this.$('inspPrev').addEventListener('click', () => {
        if (this.galleryAt > 0) { this.galleryAt -= 1; this.renderInspected(); }
      });
      this.$('inspNext').addEventListener('click', () => {
        if (this.galleryAt < this.gallery.length - 1) { this.galleryAt += 1; this.renderInspected(); }
      });

      stage.addEventListener('wheel', (event) => {
        event.preventDefault();
        this.setZoom(this.zoom * (event.deltaY < 0 ? 1.12 : 1 / 1.12));
      }, { passive: false });

      let dragging = false;
      let originX = 0;
      let originY = 0;
      stage.addEventListener('pointerdown', (event) => {
        dragging = true;
        originX = event.clientX - (this.panX || 0);
        originY = event.clientY - (this.panY || 0);
        stage.setPointerCapture(event.pointerId);
        stage.classList.add('grabbing');
      });
      stage.addEventListener('pointermove', (event) => {
        if (!dragging) return;
        this.panX = event.clientX - originX;
        this.panY = event.clientY - originY;
        this.setZoom(this.zoom);
      });
      const release = () => { dragging = false; stage.classList.remove('grabbing'); };
      stage.addEventListener('pointerup', release);
      stage.addEventListener('pointercancel', release);

      document.addEventListener('keydown', (event) => {
        if (overlay.hidden) return;
        if (event.key === 'Escape') overlay.hidden = true;
        if (event.key === '+' || event.key === '=') this.setZoom(this.zoom * 1.25);
        if (event.key === '-') this.setZoom(this.zoom / 1.25);
        if (event.key === '0') this.fitInspected();
        if (event.key === 'ArrowLeft') this.$('inspPrev').click();
        if (event.key === 'ArrowRight') this.$('inspNext').click();
      });
    }

    /* ───────────────────────── the model picker ─────────────────────────── */
    async openModelPicker() {
      const overlay = this.$('modelOverlay');
      const list = this.$('modelList');
      if (!overlay || !list) return;
      overlay.hidden = false;
      list.innerHTML = '<div class="model-row muted">Checking what is ready…</div>';

      const { models = [] } = await api('/api/llm/roster');
      list.innerHTML = models
        .map(
          (m) => `<button class="model-row${m.active ? ' active' : ''}${m.available ? '' : ' unavailable'}"
              data-model="${escapeHtml(m.model)}" ${m.available ? '' : 'disabled'}>
            <span class="model-name">${escapeHtml(m.label)}
              <em>${m.local ? 'local' : 'cloud'}</em></span>
            <span class="model-note">${escapeHtml(m.available ? m.note : m.reason)}</span>
          </button>`
        )
        .join('');
    }

    bindModelPicker() {
      this.$('modelClose')?.addEventListener('click', () => (this.$('modelOverlay').hidden = true));
      this.$('modelOverlay')?.addEventListener('click', (event) => {
        if (event.target === this.$('modelOverlay')) this.$('modelOverlay').hidden = true;
      });
      this.$('modelList')?.addEventListener('click', async (event) => {
        const row = event.target.closest('[data-model]');
        if (!row || row.disabled) return;
        this.$('modelOverlay').hidden = true;
        const result = await api('/api/llm/select_model', { model: row.dataset.model });
        this.toast(result.ok ? `Model: ${result.label}` : `Cannot switch — ${result.reason}`,
                   result.ok ? '' : 'warn');
      });
    }

    async closeDocument(ref) {
      const response = await fetch(`/api/documents/${encodeURIComponent(ref)}`, { method: 'DELETE' });
      return response.json();
    }

    /** Step to the next interface. The three are ordered so the button walks
        from the sphere to the denser Arc cockpit, which is the one to work in. */
    async nextSkin() {
      const current = this.settings.ui?.skin || 'sphere';
      const order = ['sphere', 'arc', 'mesh'];
      const next = order[(order.indexOf(current) + 1) % order.length];
      await this.switchSkin(next);
    }

    bindSkinButton() {
      this.$('skinBtn')?.addEventListener('click', () => this.nextSkin());
    }

    bindWindowControls(container) {
      container?.addEventListener('click', (event) => {
        const button = event.target.closest('[data-window]');
        if (!button || !window.pywebview?.api) return;
        const action = button.dataset.window;
        if (action === 'minimize') window.pywebview.api.minimize();
        if (action === 'maximize') window.pywebview.api.toggle_maximize();
        if (action === 'close') window.pywebview.api.close();
      });
    }
  }

  window.Shell = Shell;
  window.jarvisApi = api;
  window.shellHelpers = {
    escapeHtml, truncate, shortModel, formatArgs, lastSeen, dayLabel, clockOf,
    formatUptime, formatDuration, clockString, fillOptions, fillDeviceSelect,
  };
})();
