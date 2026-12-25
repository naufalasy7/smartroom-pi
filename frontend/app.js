(() => {
  'use strict';
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const css = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
  const f = (v, d = 1) => (v == null || isNaN(v) ? '–' : Number(v).toFixed(d));
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const DEF = { temp: 30, hum: 75, gas: 1800, ldr: 1500, snd: 1800, sp1: 180, sp2: 180 };
  const ZONE = { t: [23, 27], h: [40, 60] };
  const FACTORS = [['temp', 'Suhu'], ['hum', 'Kelembapan'], ['gas', 'Udara'], ['ldr', 'Cahaya'], ['snd', 'Suara']];
  const st = { latest: null, analysis: null, analysisLoading: false, controlMode: null, online: false, ws: false, range: 60, cfgFilled: false, device: null, devices: [], apiBase: '', apiBaseSource: '', apiBaseLocked: false };
  const dbs = {
    data: null, timer: null, interval: 3000, loading: false, device: null,
    deviceIds: '', lastFetch: 0, frozen: false, frozenAt: '', customOpen: false,
    limit: 50,
  };
  const API_STORAGE_KEY = 'smartroom_api_base';
  function normalizeApiBase(raw) {
    const s = String(raw || '').trim().replace(/\/+$/, '');
    if (!s) return '';
    try {
      const u = new URL(s);
      if (u.protocol === 'http:' || u.protocol === 'https:') return u.origin + (u.pathname === '/' ? '' : u.pathname.replace(/\/+$/, ''));
    } catch (e) {}
    return '';
  }
  (function initApiBase() {
    try {
      const qp = new URLSearchParams(location.search).get('api');
      if (qp !== null) {
        if (['local', 'reset', 'clear', 'none', ''].includes(qp.trim().toLowerCase())) {
          localStorage.removeItem(API_STORAGE_KEY);
          st.apiBase = '';
          st.apiBaseSource = '';
        } else {
          const norm = normalizeApiBase(qp);
          if (norm) {
            localStorage.setItem(API_STORAGE_KEY, norm);
            st.apiBase = norm;
            st.apiBaseSource = 'query';
            st.apiBaseLocked = true;
          }
        }
      }
      if (!st.apiBase) {
        const saved = localStorage.getItem(API_STORAGE_KEY);
        if (saved) {
          st.apiBase = normalizeApiBase(saved);
          st.apiBaseSource = 'browser';
        } else if (window.SMARTROOM_API_BASE && isExternalStaticHost()) {
          st.apiBase = normalizeApiBase(window.SMARTROOM_API_BASE);
          st.apiBaseSource = 'config-file';
        }
      }
    } catch (e) {}
  })();
  const apiUrl = path => (st.apiBase ? st.apiBase + path : path);
  async function readJsonResponse(resp) {
    const raw = await resp.text();
    let data = {};
    if (raw) {
      try {
        data = JSON.parse(raw);
      } catch (e) {
        const hint = (isExternalStaticHost() && !st.apiBase)
          ? ' Situs ini dibuka dari hosting statis (Vercel) tanpa URL backend Raspberry Pi. Klik tombol 🌐 Server Backend lalu isi URL Cloudflare Tunnel.'
          : '';
        throw new Error(`Respons server bukan JSON (HTTP ${resp.status}).${hint}`);
      }
    }
    if (!resp.ok) {
      const detail = data && data.detail;
      const msg = Array.isArray(detail)
        ? detail.map(x => x.msg || JSON.stringify(x)).join(', ')
        : detail;
      throw new Error(msg || `HTTP ${resp.status}`);
    }
    return data;
  }
  const wsUrl = path => {
    if (st.apiBase) {
      const u = new URL(st.apiBase);
      return (u.protocol === 'https:' ? 'wss://' : 'ws://') + u.host + path;
    }
    return (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + path;
  };
  function apiBaseSourceLabel() {
    switch (st.apiBaseSource) {
      case 'vercel-env': return 'Otomatis dari environment Vercel (SMARTROOM_API_BASE)';
      case 'config-file': return 'Dari file frontend/backend-config.js';
      case 'query': return 'Dari parameter URL ?api=';
      case 'browser': return 'Tersimpan di browser (localStorage)';
      case 'manual': return 'Diisi manual lewat modal ini';
      default: return st.apiBase ? 'Tidak diketahui' : 'Origin halaman (relatif /api)';
    }
  }
  /* Di Vercel: baca URL backend dari serverless /api/config (env var).
     Nilai dari environment sengaja diprioritaskan agar semua browser dan
     perangkat memakai backend Raspberry Pi yang sama (sinkron). */
  async function autoDiscoverBackend() {
    if (st.apiBaseLocked || !isExternalStaticHost()) return false;
    try {
      const res = await fetch('/api/config', { cache: 'no-store', headers: { Accept: 'application/json' } });
      if (!res.ok) return false;
      const cfg = await res.json();
      const norm = normalizeApiBase(cfg && (cfg.backend || cfg.api_base));
      if (!norm) return false;
      const changed = norm !== st.apiBase;
      st.apiBase = norm;
      st.apiBaseSource = 'vercel-env';
      try { localStorage.setItem(API_STORAGE_KEY, norm); } catch (e) {}
      if (changed) toast('Backend Vercel otomatis terhubung ke ' + norm);
      return true;
    } catch (e) {
      return false;
    }
  }
  const numFmt = new Intl.NumberFormat('id-ID');
  const num = v => (v == null || isNaN(v)) ? '–' : numFmt.format(Number(v));
  const dbClock = ts => {
    const d = new Date(ts * 1000);
    return d.toLocaleString('en-GB', {
      day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
    }).replace(',', '');
  };

  const timeOf = (ts, long) => {
    const d = new Date(ts * 1000);
    if (long) return d.toLocaleString('en-GB', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }).replace(',', '');
    return d.toLocaleTimeString('en-GB');
  };
  const cfgOf = d => ({ ...DEF, ...((d && d.cfg) || {}) });
  // Level suara dB relatif dari ADC sensor suara. Backend sudah mengirim sound_db;
  // fallback rumus yang sama dipakai jika payload lama belum punya field itu.
  const soundDbOf = d => {
    if (!d) return null;
    const db = d.sound_db != null ? d.sound_db : d.snd_db;
    if (db != null && !isNaN(db)) return Number(db);
    if (d.sound_value != null && !isNaN(d.sound_value)) {
      const adc = Math.max(1, Math.min(4095, Number(d.sound_value)));
      return Math.round((20 * Math.log10(adc)) * 10) / 10;
    }
    return null;
  };
  const deviceOf = id => st.devices.find(d => d.device_id === id);
  const deviceName = id => (deviceOf(id) || {}).name || id || 'perangkat';
  const pickDevice = (rows, preferred, fallback) => {
    if (preferred && rows.some(d => d.device_id === preferred && d.online)) return preferred;
    const online = rows.find(d => d.online);
    if (online) return online.device_id;
    if (preferred && rows.some(d => d.device_id === preferred)) return preferred;
    if (fallback && rows.some(d => d.device_id === fallback)) return fallback;
    return rows[0] ? rows[0].device_id : null;
  };
  const withDevice = url => {
    const u = apiUrl(url);
    if (!st.device) return u;
    return u + (u.includes('?') ? '&' : '?') + 'device_id=' + encodeURIComponent(st.device);
  };

  let toastT;
  function toast(msg, err) {
    const t = $('#toast');
    t.textContent = msg; t.className = 'show' + (err ? ' err' : '');
    clearTimeout(toastT); toastT = setTimeout(() => (t.className = ''), 2600);
  }

  /* ------------------------------------------------------------ tema */
  $('#themeBtn').addEventListener('click', () => {
    const n = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    document.documentElement.dataset.theme = n;
    try { localStorage.setItem('theme', n); } catch (e) {}
    Object.values(charts).forEach(c => c.update('none'));
  });

  /* ------------------------------------------------------------ routing */
  function route() {
    const h = (location.hash || '#dashboard').slice(1);
    const name = ['dashboard', 'riwayat', 'kontrol', 'pairing', 'database'].includes(h) ? h : 'dashboard';
    ['dashboard', 'riwayat', 'kontrol', 'pairing', 'database'].forEach(n => ($('#v-' + n).hidden = n !== name));
    $$('.tabs a').forEach(a => a.classList.toggle('on', a.dataset.tab === name));
    if (name === 'riwayat') loadTable();
    if (name === 'dashboard') Object.values(charts).forEach(c => c.resize());
    if (name === 'kontrol') fillControls(true);
    if (name === 'database') {
      loadDatabase(true);
    }
    if (name === 'pairing') {
      loadPairingTable();
      if ($('#p-id') && !$('#p-id').value) $('#p-id').value = generateDeviceId();
      if ($('#p-key') && !$('#p-key').value) $('#p-key').value = generateToken();
      updatePairSnippet();
    }
  }
  addEventListener('hashchange', route);

  /* ------------------------------------------------------------ charts */
  const charts = {};
  const tick = () => ({ color: () => css('--muted'), font: { size: 11 } });
  const baseOpts = () => ({
    animation: false, responsive: true, maintainAspectRatio: false,
    interaction: { mode: 'index', intersect: false },
    plugins: { legend: { labels: { color: () => css('--muted'), usePointStyle: true, boxWidth: 7, font: { size: 12 } } } },
  });

  function mkLine(id, sets, scales) {
    const o = baseOpts();
    o.scales = {
      x: { ticks: { ...tick(), maxTicksLimit: 6, maxRotation: 0 }, grid: { display: false } },
      ...scales,
    };
    return new Chart($('#' + id), {
      type: 'line',
      data: {
        labels: [], datasets: sets.map(s => ({
          label: s.label, data: [], yAxisID: s.axis || 'y', borderWidth: 2, pointRadius: 0, tension: .3, spanGaps: true,
          borderColor: () => css(s.color), backgroundColor: () => css(s.color), fill: false,
        }))
      },
      options: o,
    });
  }
  const yAx = (pos, extra = {}) => ({
    position: pos, ticks: tick(), grid: pos === 'left' ? { color: () => css('--grid') } : { drawOnChartArea: false }, ...extra,
  });

  charts.sensors = mkLine('chSensors', [
    { label: 'Suhu (°C)', color: '--c1' },
    { label: 'Kelembapan (%)', color: '--c2' },
    { label: 'Gas (MQ-135) ADC', color: '--c3', axis: 'y1' },
    { label: 'Cahaya', color: '--c4', axis: 'y1' },
    { label: 'Suara (dB relatif)', color: '--c5', axis: 'y2' },
  ], {
    y: yAx('left', { min: 0, suggestedMax: 100 }),
    y1: yAx('right', { min: 0, suggestedMax: 4095 }),
    y2: yAx('right', { min: 0, suggestedMax: 90, offset: true }),
  });
  charts.c = mkLine('chC', [{ label: 'Skor kenyamanan', color: '--c1' }], { y: yAx('left', { min: 0, max: 100 }) });
  charts.c.data.datasets[0].fill = true;
  charts.c.data.datasets[0].backgroundColor = () => css('--c1') + '22';

  const zonePlugin = {
    id: 'zone',
    beforeDatasetsDraw(c) {
      const { ctx, scales: { x, y } } = c;
      const x1 = x.getPixelForValue(ZONE.t[0]), x2 = x.getPixelForValue(ZONE.t[1]);
      const y1 = y.getPixelForValue(ZONE.h[1]), y2 = y.getPixelForValue(ZONE.h[0]);
      ctx.save();
      ctx.fillStyle = css('--ok-soft'); ctx.strokeStyle = css('--ok'); ctx.lineWidth = 1.5; ctx.setLineDash([6, 4]);
      ctx.fillRect(x1, y1, x2 - x1, y2 - y1); ctx.strokeRect(x1, y1, x2 - x1, y2 - y1);
      ctx.setLineDash([]); ctx.fillStyle = css('--ok'); ctx.font = '600 12px "Plus Jakarta Sans Variable", sans-serif';
      ctx.fillText('Zona nyaman', x1 + 8, y1 + 18);
      ctx.restore();
    },
  };
  const axT = { type: 'linear', min: 18, max: 38, title: { display: true, text: 'Suhu (°C)', color: () => css('--muted') }, ticks: tick(), grid: { color: () => css('--grid') } };
  const axH = { type: 'linear', min: 20, max: 95, title: { display: true, text: 'Kelembapan (%)', color: () => css('--muted') }, ticks: tick(), grid: { color: () => css('--grid') } };
  charts.map = new Chart($('#mapChart'), {
    type: 'scatter',
    data: {
      datasets: [
        { label: 'Riwayat', data: [], pointRadius: 2.5, borderWidth: 0, backgroundColor: () => css('--c1') + '55' },
        { label: 'Sekarang', data: [], pointRadius: 9, pointHoverRadius: 10, borderWidth: 3, borderColor: () => css('--surface'), backgroundColor: () => css('--c1') },
      ]
    },
    options: {
      animation: false, responsive: true, maintainAspectRatio: false,
      scales: { x: axT, y: axH },
      plugins: {
        legend: { display: false },
        tooltip: { callbacks: { label: c => `${c.parsed.x.toFixed(1)} °C · ${c.parsed.y.toFixed(0)} %` } },
      },
    },
    plugins: [zonePlugin],
  });

  /* ------------------------------------------------------------ perangkat */
  function fillDeviceSelect() {
    const sel = $('#deviceSel');
    if (!sel) return;
    sel.innerHTML = st.devices.map(d => {
      const label = (d.name || d.device_id) + (d.online ? ' · online' : '') + (d.enabled === false ? ' · nonaktif' : '');
      return `<option value="${esc(d.device_id)}">${esc(label)}</option>`;
    }).join('');
    if (st.device) sel.value = st.device;
    const d = deviceOf(st.device);
    const meta = $('#deviceMeta');
    if (meta) meta.textContent = d ? `${d.device_id}${d.location ? ' · ' + d.location : ''}` : '';
  }

  async function loadDevices() {
    try {
      const rows = await (await fetch(apiUrl('/api/devices'))).json();
      if (!Array.isArray(rows)) return;
      st.devices = rows;
      if (!st.device || !rows.some(d => d.device_id === st.device)) {
        let saved = null;
        try { saved = localStorage.getItem('device'); } catch (e) {}
        st.device = pickDevice(rows, saved);
      }
      fillDeviceSelect();
      updateExport();
      if (st.device && !st.latest) fetchLatest();
      if (!$('#v-pairing').hidden) renderDeviceGrid();
      // Tabel Database mengikuti ruangan yang sedang dipilih, bukan mencampur
      // semua perangkat. Muat ulang jika pilihan ruangan baru berubah.
      const prevDbDevice = dbs.device;
      if (!dbs.device && st.device) dbs.device = st.device;
      if (!$('#v-database').hidden && !dbs.frozen && dbs.device !== prevDbDevice) loadDatabase(true);
    } catch (e) { /* server belum siap */ }
  }

  function resetView() {
    st.analysis = null;
    ['temp', 'hum', 'gas', 'ldr', 'snd'].forEach(id => {
      const el = $('#tile-' + id);
      if (!el) return;
      $('[data-v]', el).textContent = '–';
      const c = $('[data-chip]', el); c.textContent = '–'; c.className = 'chip off';
      const su = $('#tile-snd [data-u]');
      if (su) { su.hidden = false; su.textContent = 'dB'; }
      $('[data-bar]', el).style.width = '0%';
      el.classList.remove('is-warn');
    });
    ['m1', 'r1', 'r2'].forEach(id => setAct(id, false, '–'));
    const dm = $('#dashMode');
    if (dm) { dm.textContent = 'Mode: –'; dm.className = 'chip off'; }
    $('#comfortVal').textContent = '–';
    $('#ringFg').style.strokeDashoffset = 326.7;
    $('#comfortLabel').textContent = 'Perangkat Offline (Nihil)';
    $('#comfortHint').textContent = 'Belum ada hardware ESP32 yang terhubung. Server aktif menunggu koneksi Wi-Fi alat.';
    $('#factors').innerHTML = '';
    renderAnalysis(null);
    Object.values(charts).forEach(c => {
      if (c.data.labels) c.data.labels = [];
      c.data.datasets.forEach(s => (s.data = []));
      c.update('none');
    });
  }

  function selectDevice(id) {
    if (!id) return;
    if (id === st.device) { fillDeviceSelect(); return; }
    st.device = id;
    try { localStorage.setItem('device', id); } catch (e) {}
    st.latest = null; st.analysis = null; st.controlMode = null; st.online = false; st.cfgFilled = false;
    fillDeviceSelect();
    resetView();
    setConn();
    updateExport();
    loadHistory();
    fetchLatest();
    loadAnalysis();
    if (!$('#v-riwayat').hidden) loadTable();
  }
  $('#deviceSel').addEventListener('change', e => selectDevice(e.target.value));

  /* ------------------------------------------------------------ data riwayat grafik */
  async function loadHistory() {
    if (!st.device) return;
    try {
      const rows = await (await fetch(withDevice('/api/history?minutes=' + st.range))).json();
      const long = st.range > 1440;
      const lab = rows.map(r => timeOf(r.ts, long));
      const set = (c, ...cols) => { c.data.labels = lab; cols.forEach((k, i) => (c.data.datasets[i].data = rows.map(r => r[k]))); c.update('none'); };
      set(charts.sensors, 't', 'h', 'gas', 'ldr', 'snd_db'); set(charts.c, 'comfort');
      charts.map.data.datasets[0].data = rows.filter(r => r.t != null && r.h != null).slice(-300).map(r => ({ x: r.t, y: r.h }));
      charts.map.update('none');
    } catch (e) { /* server belum siap */ }
  }
  $('#rangeSeg').addEventListener('click', e => {
    const b = e.target.closest('button'); if (!b) return;
    st.range = +b.dataset.r;
    $$('#rangeSeg button').forEach(x => x.classList.toggle('on', x === b));
    loadHistory();
  });
  setInterval(() => { if (st.range > 60 && !$('#v-dashboard').hidden) loadHistory(); }, 60000);

  function pushLive(d) {
    if (st.range > 60) return;
    const max = 600;
    const add = (c, ...vals) => {
      c.data.labels.push(timeOf(d.ts));
      vals.forEach((v, i) => c.data.datasets[i].data.push(v));
      if (c.data.labels.length > max) { c.data.labels.shift(); c.data.datasets.forEach(s => s.data.shift()); }
      c.update('none');
    };
    add(charts.sensors, d.temperature, d.humidity, d.gas, d.light, soundDbOf(d)); add(charts.c, d.comfort);
  }

  /* ------------------------------------------------------------ render */
  function setTile(id, val, chip, warn, pct, unit) {
    const el = $('#tile-' + id);
    $('[data-v]', el).textContent = val;
    const uEl = $('[data-u]', el);
    if (uEl && unit !== undefined) {
      if (unit) {
        uEl.textContent = unit;
        uEl.hidden = false;
      } else {
        uEl.textContent = '';
        uEl.hidden = true;
      }
    }
    const c = $('[data-chip]', el); c.textContent = chip; c.className = 'chip' + (warn === null ? ' off' : warn ? ' warn' : '');
    $('[data-bar]', el).style.width = Math.max(0, Math.min(100, pct || 0)) + '%';
    el.classList.toggle('is-warn', warn === true);
  }
  function setAct(id, on, text) {
    const el = $('#act-' + id); el.classList.toggle('on', on); $('[data-s]', el).textContent = text;
  }

  function render(d) {
    const c = cfgOf(d);
    const hasT = d.temperature != null;
    setTile('temp', f(d.temperature), hasT ? (d.temperature > c.temp ? 'Di atas ambang' : 'Normal') : 'Sensor error', hasT ? d.temperature > c.temp : null, ((d.temperature - 15) / 25) * 100);
    setTile('hum', f(d.humidity, 0), hasT ? (d.humidity > c.hum ? 'Di atas ambang' : 'Normal') : 'Sensor error', hasT ? d.humidity > c.hum : null, d.humidity);
    setTile('gas', d.gas ?? '–', d.gas > c.gas ? 'Tinggi' : 'Aman', d.gas > c.gas, (d.gas / 4095) * 100);
    setTile('ldr', d.light ?? '–', d.light < c.ldr ? 'Gelap' : 'Terang', false, (d.light / 4095) * 100);
    const sndDb = soundDbOf(d);
    const sndAdc = d.sound_value != null ? d.sound_value : null;
    setTile(
      'snd',
      sndDb != null ? sndDb.toFixed(1) : (d.sound ? 'Terdeteksi' : 'Hening'),
      sndAdc != null ? `${sndAdc} ADC · ${d.sound ? 'Ada suara' : 'Hening'}` : (d.sound ? 'Ada suara' : 'Hening'),
      d.sound,
      sndDb != null ? (sndDb / 120) * 100 : (d.sound ? 100 : 0),
      sndDb != null ? 'dB' : null
    );

    const pct = v => Math.round((v / 255) * 100);
    setAct('m1', d.motor1 > 0, d.motor1 > 0 ? `Hidup · ${pct(d.motor1)}%` : 'Mati');
    setAct('r1', d.relay1, d.relay1 ? 'Menyala' : 'Mati');
    setAct('r2', d.relay2, d.relay2 ? 'Menyala' : 'Mati');

    const dm = $('#dashMode');
    if (dm) {
      const isMan = d.mode === 'manual';
      dm.textContent = 'Mode: ' + (isMan ? 'Manual' : 'Otomatis');
      dm.className = 'chip' + (isMan ? ' warn' : '');
    }

    // skor kenyamanan
    const s = d.comfort;
    $('#comfortVal').textContent = s;
    $('#ringFg').style.strokeDashoffset = 326.7 * (1 - s / 100);
    $('#comfortLabel').textContent = s >= 80 ? 'Nyaman' : s >= 60 ? 'Cukup nyaman' : 'Kurang nyaman';
    const low = FACTORS.filter(([k]) => (d.factors[k] ?? 100) < 70).map(([, n]) => n.toLowerCase());
    $('#comfortHint').textContent = low.length ? 'Perlu perhatian: ' + low.join(', ') + '.' : 'Semua faktor dalam batas nyaman.';
    $('#factors').innerHTML = FACTORS.filter(([k]) => d.factors[k] != null).map(([k, n]) =>
      `<li class="${d.factors[k] < 70 ? 'low' : ''}"><span>${n}</span><span class="bar"><i style="width:${d.factors[k]}%"></i></span><b>${d.factors[k]}</b></li>`).join('');

    // peta
    if (hasT) {
      charts.map.data.datasets[1].data = [{ x: d.temperature, y: d.humidity }];
      const tr = charts.map.data.datasets[0].data; tr.push({ x: d.temperature, y: d.humidity }); if (tr.length > 300) tr.shift();
      charts.map.update('none');
    }
  }

  function setConn() {
    const el = $('#conn'); const t = $('span', el);
    const name = deviceName(st.device);
    if (!st.ws) {
      el.className = 'pill down';
      t.textContent = 'Server terputus';
    } else if (st.online) {
      el.className = 'pill live';
      t.textContent = `${name} online`;
    } else {
      el.className = 'pill wait';
      t.textContent = `${name} offline (nihil)`;
    }
    document.body.classList.toggle('offline', !st.online);
  }

  function renderAnalysis(a) {
    const status = $('#aiStatus');
    const summary = $('#aiSummary');
    const assessment = $('#aiAssessment');
    const recommendations = $('#aiRecommendations');
    const safety = $('#aiSafety');
    const meta = $('#aiMeta');
    if (!status || !summary || !assessment || !recommendations || !safety || !meta) return;
    recommendations.innerHTML = '';
    safety.textContent = '';
    meta.textContent = '';
    if (!a) {
      status.textContent = 'Menunggu data';
      status.className = 'chip off';
      summary.textContent = 'Nyalakan perangkat atau simulator untuk mendapatkan analisis.';
      assessment.textContent = '';
      return;
    }
    if (a.enabled === false) {
      status.textContent = 'Nonaktif';
      status.className = 'chip off';
      summary.textContent = a.message || 'Analisis LLM dinonaktifkan.';
      assessment.textContent = '';
      return;
    }
    if (!a.available) {
      status.textContent = a.pending ? 'Menganalisis…' : 'LLM offline';
      status.className = 'chip ' + (a.pending ? '' : 'warn');
      summary.textContent = a.pending
        ? 'Data sensor diterima. LLM sedang menyusun saran…'
        : (a.message || 'LLM belum siap atau model belum diunduh.');
      assessment.textContent = '';
      meta.textContent = a.model ? `Model: ${a.model}` : '';
      return;
    }
    const priority = String(a.priority || 'normal').toLowerCase();
    status.textContent = 'Prioritas: ' + priority;
    status.className = 'chip' + (priority === 'normal' ? '' : ' warn');
    summary.textContent = a.summary || 'Tidak ada ringkasan.';
    assessment.textContent = a.assessment || '';
    const actions = Array.isArray(a.recommendations) ? a.recommendations : [];
    recommendations.innerHTML = actions.map(x => `<li>${esc(x)}</li>`).join('');
    safety.textContent = a.safety ? 'Catatan aman: ' + a.safety : '';
    meta.textContent = `${a.model || 'LLM lokal'} · ${a.generated_at ? timeOf(a.generated_at, true) : 'baru saja'}`;
  }

  async function loadAnalysis() {
    if (!st.device || st.analysisLoading) return;
    st.analysisLoading = true;
    try {
      const a = await (await fetch(withDevice('/api/analysis'), { cache: 'no-store' })).json();
      st.analysis = a;
      renderAnalysis(a);
    } catch (e) {
      renderAnalysis({ available: false, message: 'Analisis belum dapat dimuat.' });
    } finally {
      st.analysisLoading = false;
    }
  }

  function onData(d) {
    scheduleDbRefresh();
    if (d.device_id) {
      const dev = deviceOf(d.device_id);
      if (dev) {
        dev.online = true;
        dev.latest = d;
        dev.last_seen = d.ts || (Date.now() / 1000);
        if (!$('#v-pairing').hidden) renderDeviceGrid();
      }
    }
    if (d.device_id && d.device_id !== st.device) return;
    st.latest = d; st.online = true;
    if (!st.analysis || st.analysis.pending || st.analysis.message === 'Menunggu data sensor.') {
      renderAnalysis({ enabled: true, pending: true, available: false });
      loadAnalysis();
    }
    const dev = deviceOf(d.device_id); if (dev) dev.online = true;
    setConn(); render(d); pushLive(d); fillControls(false);
    if (!$('#v-riwayat').hidden) scheduleTable();
  }

  async function fetchLatest() {
    if (!st.device) return;
    try {
      const dev = deviceOf(st.device);
      st.online = !!(dev && dev.online);
      if (st.online) {
        const d = await (await fetch(withDevice('/api/latest'))).json();
        if (d && d.device_id === st.device) {
          st.latest = d;
          render(d);
          fillControls(true);
        }
      } else {
        st.latest = null;
        resetView();
      }
      setConn();
    } catch (e) { /* server belum siap */ }
  }

  /* ------------------------------------------------------------ websocket */
  let activeWs = null;
  let wsReconnectT = null;
  function connect() {
    clearTimeout(wsReconnectT);
    if (activeWs) {
      try { activeWs.onclose = null; activeWs.close(); } catch (e) {}
      activeWs = null;
    }
    const ws = new WebSocket(wsUrl('/ws'));
    activeWs = ws;
    ws.onopen = () => { st.ws = true; setConn(); loadDevices(); };
    ws.onclose = () => {
      if (activeWs !== ws) return;
      st.ws = false; setConn();
      wsReconnectT = setTimeout(connect, 2000);
    };
    ws.onmessage = e => {
      const m = JSON.parse(e.data);
      if (m.type === 'hello') {
        st.devices = m.devices || [];
        if (!st.device) {
          let saved = null;
          try { saved = localStorage.getItem('device'); } catch (e) {}
          st.device = pickDevice(st.devices, saved, m.default_device);
        }
        if (st.device && !st.devices.some(d => d.device_id === st.device)) {
          st.device = pickDevice(st.devices, null, m.default_device);
        }
        fillDeviceSelect();
        updateExport();
        const dev = deviceOf(st.device);
        st.online = !!(dev && dev.online);
        st.analysis = dev && dev.analysis ? dev.analysis : null;
        renderAnalysis(st.analysis);
        if (st.online && dev && dev.latest) {
          st.latest = dev.latest;
          render(dev.latest);
          fillControls(true);
        } else {
          st.latest = null;
          resetView();
        }
        setConn(); loadHistory(); updateExport(); loadAnalysis();
        if (!$('#v-riwayat').hidden) loadTable();
        if (!$('#v-database').hidden) loadDatabase(true);
      }
      else if (m.type === 'data') onData(m.data);
      else if (m.type === 'analysis') {
        const dev = deviceOf(m.device_id);
        if (dev) dev.analysis = m.analysis;
        if (!m.device_id || m.device_id === st.device) {
          st.analysis = m.analysis;
          renderAnalysis(m.analysis);
        }
      }
      else if (m.type === 'presence') {
        scheduleDbRefresh();
        const dev = deviceOf(m.device_id); if (dev) dev.online = m.online;
        if (m.device_id === st.device) {
          st.online = m.online;
          if (!st.online) {
            st.latest = null;
            resetView();
          }
          setConn();
        }
        fillDeviceSelect();
        updateExport();
        if (!$('#v-pairing').hidden) renderDeviceGrid();
      }
      else if (m.type === 'device') { loadDevices(); scheduleDbRefresh(); }
      else if (m.type === 'event') {
        scheduleDbRefresh();
        if (!m.device_id || m.device_id === st.device) {
          if (!$('#v-riwayat').hidden) loadEvents();
        }
      }
    };
  }

  /* ------------------------------------------------------------ riwayat */
  let tblT;
  function scheduleTable() { clearTimeout(tblT); tblT = setTimeout(loadTable, 3000); }
  async function loadTable() {
    if (!st.device) return;
    try {
      const [rows] = await Promise.all([
        fetch(withDevice('/api/readings?limit=100')).then(r => r.json()),
        loadEvents(),
      ]);
      const yn = v => (v ? '<td class="on">ON</td>' : '<td>–</td>');
      const sndCell = r => {
        const db = soundDbOf(r);
        if (db != null) {
          const adc = r.sound_value != null ? `<div class="muted" style="font-size:10px;">${r.sound_value} ADC</div>` : '';
          return `<td class="${r.sound ? 'on' : ''}"><b>${db.toFixed(1)} dB</b> <span class="chip ${r.sound ? 'warn' : 'off'}">${r.sound ? 'Ya' : 'Tidak'}</span>${adc}</td>`;
        }
        return r.sound ? '<td class="on">Ya</td>' : '<td>Tidak</td>';
      };
      $('#tbl tbody').innerHTML = rows.map(r =>
        `<tr><td>${timeOf(r.ts)}</td><td><span class="chip ${r.mode === 'manual' ? 'warn' : 'off'}">${r.mode === 'manual' ? 'MAN' : 'AUTO'}</span></td>` +
        `<td>${f(r.temperature)}</td><td>${f(r.humidity, 0)}</td><td>${r.gas ?? '–'}</td><td>${r.light ?? '–'}</td>${sndCell(r)}` +
        `<td>${r.motor1 || '–'}</td>${yn(r.relay1)}${yn(r.relay2)}<td>${r.comfort ?? '–'}</td></tr>`).join('');
    } catch (e) { /* abaikan */ }
  }
  async function loadEvents() {
    if (!st.device) return;
    try {
      const evs = await (await fetch(withDevice('/api/events?limit=60'))).json();
      const esc2 = s => s.replace(/[&<>]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[c]));
      $('#events').innerHTML = evs.length
        ? evs.map(e => `<li class="k-${e.kind}"><time>${timeOf(e.ts)}</time><b>${esc2(e.message)}</b></li>`).join('')
        : '<li class="muted">Belum ada kejadian.</li>';
    } catch (e) { /* abaikan */ }
  }
  /* ------------------------------------------------------------ export laporan csv */
  function formatDateInput(d) {
    if (!d || isNaN(d.getTime())) return '';
    const pad = n => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  }

  function fillExportDeviceSelect() {
    const sel = $('#expDevice');
    if (!sel) return;
    const curr = sel.value || 'all';
    let opts = '<option value="all">🌐 Semua Perangkat (Semua Data Mentah)</option>';
    if (Array.isArray(st.devices)) {
      opts += st.devices.map(d => {
        const name = d.name || d.device_id;
        const loc = d.location ? ` - ${d.location}` : '';
        return `<option value="${esc(d.device_id)}">📱 ${esc(name)} (${esc(d.device_id)}${esc(loc)})</option>`;
      }).join('');
    }
    sel.innerHTML = opts;
    if ([...sel.options].some(o => o.value === curr)) {
      sel.value = curr;
    } else {
      sel.value = 'all';
    }
  }

  function applyExportPreset(preset) {
    const startInp = $('#expStartDate');
    const endInp = $('#expEndDate');
    if (!startInp || !endInp) return;

    const now = new Date();
    if (preset === 'today') {
      startInp.value = formatDateInput(now);
      endInp.value = formatDateInput(now);
    } else if (preset === 'yesterday') {
      const y = new Date();
      y.setDate(y.getDate() - 1);
      startInp.value = formatDateInput(y);
      endInp.value = formatDateInput(y);
    } else if (preset === '24h') {
      const y = new Date();
      y.setDate(y.getDate() - 1);
      startInp.value = formatDateInput(y);
      endInp.value = formatDateInput(now);
    } else if (preset === '7d') {
      const d7 = new Date();
      d7.setDate(d7.getDate() - 7);
      startInp.value = formatDateInput(d7);
      endInp.value = formatDateInput(now);
    } else if (preset === '30d') {
      const d30 = new Date();
      d30.setDate(d30.getDate() - 30);
      startInp.value = formatDateInput(d30);
      endInp.value = formatDateInput(now);
    } else if (preset === 'all') {
      startInp.value = '';
      endInp.value = '';
    }
  }

  function updateExport() {
    fillExportDeviceSelect();
    const devSel = $('#expDevice');
    const presetSel = $('#expPreset');
    const startInp = $('#expStartDate');
    const endInp = $('#expEndDate');
    const btn = $('#expBtn');
    const summaryEl = $('#expSummary');
    const badgeEl = $('#expBadge');
    if (!btn) return;

    const devId = devSel ? devSel.value : 'all';
    const preset = presetSel ? presetSel.value : '24h';
    const startDate = startInp ? startInp.value.trim() : '';
    const endDate = endInp ? endInp.value.trim() : '';

    const params = new URLSearchParams();
    if (devId && devId !== 'all') {
      params.set('device_id', devId);
    }

    if (startDate) params.set('start_date', startDate);
    if (endDate) params.set('end_date', endDate);

    // Fallback jika tanpa tanggal
    if (!startDate && !endDate) {
      if (preset === '24h') params.set('hours', '24');
      else if (preset === 'all') params.set('hours', '0');
      else if (preset === '7d') params.set('hours', '168');
      else if (preset === '30d') params.set('hours', '720');
      else params.set('hours', '24');
    }

    const finalUrl = apiUrl('/api/export.csv?' + params.toString());
    btn.href = finalUrl;

    // Ringkasan Teks
    let devLabel = 'Semua Perangkat';
    if (devId && devId !== 'all') {
      const d = deviceOf(devId);
      devLabel = d ? `${d.name || d.device_id} (${d.device_id})` : devId;
    }

    let rangeLabel = '';
    if (startDate && endDate) {
      rangeLabel = startDate === endDate ? `Tanggal ${startDate}` : `${startDate} s/d ${endDate}`;
    } else if (startDate) {
      rangeLabel = `Sejak ${startDate}`;
    } else if (endDate) {
      rangeLabel = `Sampai ${endDate}`;
    } else if (preset === 'all') {
      rangeLabel = 'Semua Riwayat (Full)';
    } else if (preset === 'today') {
      rangeLabel = 'Hari Ini';
    } else {
      rangeLabel = '24 Jam Terakhir';
    }

    if (summaryEl) {
      summaryEl.innerHTML = `Perangkat: <b>${esc(devLabel)}</b> · Rentang: <b>${esc(rangeLabel)}</b>`;
    }
    if (badgeEl) {
      badgeEl.textContent = devId === 'all' ? '🌐 Multi-Perangkat CSV' : `📱 ${devId} CSV`;
    }
  }

  function setupExportEvents() {
    const devSel = $('#expDevice');
    const presetSel = $('#expPreset');
    const startInp = $('#expStartDate');
    const endInp = $('#expEndDate');
    const btn = $('#expBtn');

    if (presetSel) {
      presetSel.addEventListener('change', () => {
        applyExportPreset(presetSel.value);
        updateExport();
      });
      applyExportPreset(presetSel.value);
    }

    if (devSel) devSel.addEventListener('change', updateExport);

    if (startInp) {
      startInp.addEventListener('change', () => {
        if (presetSel && presetSel.value !== 'custom') presetSel.value = 'custom';
        updateExport();
      });
    }

    if (endInp) {
      endInp.addEventListener('change', () => {
        if (presetSel && presetSel.value !== 'custom') presetSel.value = 'custom';
        updateExport();
      });
    }

    if (btn) {
      btn.addEventListener('click', () => {
        toast('Sedang mengunduh file CSV laporan lengkap...', false);
      });
    }
  }

  /* ------------------------------------------------------------ database & topik realtime */
  const dbStat = (label, value, sub) =>
    `<article class="db-stat"><span>${esc(label)}</span><strong>${value}</strong><small>${sub || ''}</small></article>`;

  function setDbLive(ok) {
    const el = $('#dbLivePill');
    if (!el) return;
    el.className = 'pill ' + (ok ? 'live' : 'down');
    const txt = $('span', el);
    if (txt) {
      txt.textContent = ok
        ? `DB Live · ${dbClock(dbs.lastFetch / 1000)}`
        : 'Database terputus';
    }
  }

  function renderDbLogging(rec) {
    const input = $('#dbLoggingInterval');
    const status = $('#dbLoggingStatus');
    if (input && document.activeElement !== input && rec.interval_sec != null) {
      input.value = Number(rec.interval_sec);
    }
    if (status) {
      const active = !!rec.enabled && rec.mode !== 'paused';
      const interval = Number(rec.interval_sec || 2);
      const saved = Number(rec.saved_count || 0);
      status.textContent = active
        ? `● Logging aktif untuk semua perangkat · 1 data/${interval} detik · ${saved} data tersimpan pada sesi ini`
        : `○ Logging dijeda · interval tersimpan ${interval} detik · ${saved} data pada sesi terakhir`;
    }
  }

  async function saveDbLogging(action) {
    const input = $('#dbLoggingInterval');
    const seconds = Number(input && input.value);
    if (!Number.isFinite(seconds) || seconds < 0.5 || seconds > 86400) {
      toast('Masukkan interval antara 0,5 sampai 86400 detik.', true);
      if (input) input.focus();
      return;
    }
    const buttons = ['#dbLoggingStart', '#dbLoggingPause'].map(s => $(s)).filter(Boolean);
    buttons.forEach(b => { b.disabled = true; });
    try {
      // Pakai endpoint overview yang sudah tersedia di backend lama/hosting.
      // Ini menghindari 404 bila route khusus /api/db/recording belum dipasang.
      const params = new URLSearchParams({
        limit: '1', recording_action: action, interval_sec: String(seconds),
      });
      const res = await fetch(apiUrl('/api/db/overview?' + params.toString()), {
        method: 'GET', headers: { Accept: 'application/json' }, cache: 'no-store',
      });
      const result = await readJsonResponse(res);
      const rec = result.recording || {};
      const applied = Math.abs(Number(rec.interval_sec) - seconds) < 0.005 && rec.device_id === 'all' &&
        (action === 'pause' ? (!rec.enabled || rec.mode === 'paused') : (rec.enabled && rec.mode === 'continuous'));
      renderDbLogging(rec);
      if (!applied) throw new Error('Backend aktif belum mendukung pengaturan logging. Perbarui/restart backend SmartRoom lalu muat ulang halaman.');
      toast(action === 'pause'
        ? 'Logging database dijeda.'
        : `Logging semua perangkat aktif setiap ${seconds} detik.`);
    } catch (err) {
      toast('Gagal mengatur logging database: ' + err.message, true);
    } finally {
      buttons.forEach(b => { b.disabled = false; });
    }
  }

  function fillDbDeviceSelect(devices) {
    const sel = $('#dbDevSel');
    const rsel = $('#dbReadingsDev');
    const ids = devices.map(d => `${d.device_id}:${d.name || ''}`).join('|');
    if (ids !== dbs.deviceIds) {
      const opts = devices.length
        ? devices.map(d => `<option value="${esc(d.device_id)}">${esc(d.name || d.device_id)} (${esc(d.device_id)})</option>`).join('')
        : '<option value="">Belum ada perangkat</option>';
      if (sel) sel.innerHTML = opts;
      if (rsel) rsel.innerHTML = opts;
      dbs.deviceIds = ids;
    }
    const preferred = dbs.device || st.device;
    const chosen = devices.some(d => d.device_id === preferred)
      ? preferred
      : (devices[0] ? devices[0].device_id : '');
    const previous = dbs.device;
    [sel, rsel].forEach(s => {
      if (s && [...s.options].some(o => o.value === chosen)) s.value = chosen;
    });
    dbs.device = chosen;
    const roomEl = $('#dbReadingsRoom');
    if (roomEl) {
      const d = devices.find(x => x.device_id === chosen);
      roomEl.textContent = d ? (d.name || d.device_id) : '–';
    }
    renderDbSnippet();
    // Jika pilihan ruangan baru ditentukan dari daftar perangkat, ambil ulang
    // tabel readings agar tidak sempat menampilkan campuran semua perangkat.
    if (chosen && chosen !== previous && !dbs.frozen) {
      setTimeout(() => loadDatabase(true), 80);
    }
  }

  function renderDbSnippet() {
    const el = $('#dbSnippet');
    if (!el) return;
    const data = dbs.data || {};
    const dev = (data.devices || []).find(d => d.device_id === dbs.device);
    const topics = data.topics || {};
    const id = dev ? dev.device_id : '<device_id>';
    const token = dev && dev.auth_token ? dev.auth_token : 'sr_tok_xxxxxxxxxxxxxxxx';
    const locator = topics.locator_local || 'tcp/10.219.1.244:7447';
    const prefix = topics.prefix || 'smartroom';
    el.textContent =
`// =========================================================
//  SmartRoom ESP32 - Database & Topik
//  Tempel di firmware/src/config.h lalu sesuaikan WiFi.
// =========================================================
#define DEVICE_ID     "${id}"
#define AUTH_TOKEN    "${token}"
#define ZENOH_LOCATOR "${locator}"
#define TOPIC_PREFIX  "${prefix}"

// Dibentuk otomatis oleh main.cpp:
//   Data (ESP -> server) : ${prefix}/${id}/data
//   Cmd  (server -> ESP) : ${prefix}/${id}/cmd

// Field payload data yang dibaca backend:
// device_id, key/token, t, h, gas, ldr, snd, snd_val, snd_db, m1, m2, r1, r2,
// mode, cfg, up, rssi`;
  }

  function renderDatabase(data) {
    const c = data.counts || {};
    const db = data.db || {};
    const topics = data.topics || {};
    const tables = data.tables || [];
    const devices = data.devices || [];

    const missingCore = data.missing_core_tables || [];
    const missBar = $('#dbMissingCoreBar');
    if (missBar) {
      missBar.hidden = !missingCore.length;
      if (missingCore.length && $('#dbMissingCoreList')) {
        $('#dbMissingCoreList').textContent = `Tabel belum ada: ${missingCore.join(', ')}. Klik tombol di samping untuk membuatnya ulang.`;
      }
    }

    const retDays = data.retention_days != null ? Number(data.retention_days) : 30;
    const retNote = retDays > 0 ? `retensi ${retDays} hari` : 'simpan tanpa batas';
    $('#dbStats').innerHTML = [
      dbStat('Database', esc(db.name || '–'),
        `PostgreSQL ${esc(String(db.version || '').split(' ')[0] || '–')} · port ${esc(db.port || '–')}`),
      dbStat('Ukuran DB', esc(db.size || '–'), `Zona waktu ${esc(db.timezone || '–')}`),
      dbStat('Total Baris', num(c.rows_total), `${num(c.tables)} tabel publik`),
      dbStat('Readings', num(c.readings), `tabel readings · ${retNote}`),
      dbStat('Perangkat', `${num(c.devices_online)} / ${num(c.devices)}`, 'online / total'),
      dbStat('Events', num(c.events), 'tabel events'),
    ].join('');

    $('#dbTableCount').textContent = `${tables.length} tabel · ${num(c.rows_total)} baris`;
    $('#dbTables tbody').innerHTML = tables.length
      ? tables.map(t => `<tr data-sheet-table="${esc(t.name)}" style="cursor:pointer" title="Klik untuk buka ${esc(t.name)} di Mode Sheet">
          <td><b>${esc(t.name)}</b><span class="db-table-badge${t.is_core ? '' : ' custom'}">${t.is_core ? 'inti' : 'kustom'}</span></td>
          <td>${num(t.rows)}</td>
          <td>${esc(t.size)}</td>
          <td>${num((t.columns || []).length)}</td>
          <td>
            <div class="db-table-actions">
              <button type="button" class="btn db-mini-btn" data-db-action="open" data-table="${esc(t.name)}" title="Buka di Mode Sheet">📊 Buka</button>
              <button type="button" class="btn db-mini-btn danger-outline" data-db-action="truncate" data-table="${esc(t.name)}" data-rows="${Number(t.rows || 0)}" data-core="${t.is_core ? '1' : '0'}" title="Kosongkan isi tabel">🧹</button>
              <button type="button" class="btn db-mini-btn danger-outline" data-db-action="drop" data-table="${esc(t.name)}" data-rows="${Number(t.rows || 0)}" data-core="${t.is_core ? '1' : '0'}" title="Hapus tabel permanen (DROP TABLE)">🗑️</button>
            </div>
          </td>
        </tr>`).join('')
      : '<tr><td colspan="5" class="muted">Belum ada tabel publik.</td></tr>';

    const topicRows = [
      ['Zenoh Locator', topics.locator_local],
      ['Tailscale', topics.locator_tailscale || 'tidak aktif'],
      ['Prefix topik', topics.prefix],
      ['Pola subscribe', topics.data_pattern],
      ['Data per alat', (topics.data_template || '').replace('{device_id}', '<device_id>')],
      ['Cmd per alat', (topics.cmd_template || '').replace('{device_id}', '<device_id>')],
      ['Topik legacy', `${topics.legacy_data || '–'} · ${topics.legacy_cmd || '–'}`],
      ['Backend → Zenoh', topics.backend_endpoint],
    ];
    $('#dbTopics').innerHTML = topicRows.map(([k, v]) =>
      `<div class="db-topic-row"><span>${esc(k)}</span><code>${esc(v || '–')}</code></div>`).join('');
    const zc = $('#dbZenohChip');
    if (zc) {
      zc.textContent = topics.zenoh_connected ? 'Zenoh terhubung' : 'Zenoh terputus';
      zc.className = 'chip' + (topics.zenoh_connected ? '' : ' warn');
    }

    const rows = data.readings || [];
    $('#dbReadings tbody').innerHTML = rows.length
      ? rows.map(r => {
          const sndDb = soundDbOf(r);
          const sndCell = sndDb != null
            ? `<b>${sndDb.toFixed(1)} dB</b><div class="muted" style="font-size:10px;">${r.sound_value != null ? r.sound_value + ' ADC · ' : ''}${r.sound ? 'Ya' : 'Tidak'}</div>`
            : (r.sound ? 'Ya' : 'Tidak');
          return `<tr>
          <td>${dbClock(r.ts)}</td>
          <td><b>${esc(r.device_id)}</b><div class="muted" style="font-size:10px;">${esc(r.device_name || '')}</div></td>
          <td>${f(r.temperature)}</td>
          <td>${f(r.humidity, 0)}</td>
          <td>${r.gas ?? '–'}</td>
          <td>${r.light ?? '–'}</td>
          <td class="${r.sound ? 'on' : ''}">${sndCell}</td>
          <td>${r.motor1 || '–'}</td>
          <td>${r.relay1 ? '<b style="color:var(--ok)">ON</b>' : 'OFF'}</td>
          <td>${r.relay2 ? '<b style="color:var(--ok)">ON</b>' : 'OFF'}</td>
          <td><span class="chip ${r.mode === 'manual' ? 'warn' : 'off'}">${r.mode === 'manual' ? 'MAN' : 'AUTO'}</span></td>
          <td>${r.comfort ?? '–'}</td>
        </tr>`;
        }).join('')
      : '<tr><td colspan="12" class="muted">Belum ada data readings untuk ruangan ini.</td></tr>';

    fillDbDeviceSelect(devices);
    $('#dbDevices tbody').innerHTML = devices.length
      ? devices.map(d => `<tr>
          <td><b>${esc(d.device_id)}</b><div class="muted" style="font-size:10px;">${esc(d.name || '')}${d.location ? ' · ' + esc(d.location) : ''}</div></td>
          <td>${d.online ? '<span class="chip">Online</span>' : '<span class="chip off">Offline</span>'}</td>
          <td>${num(d.readings_count || 0)}</td>
          <td><code>${esc(d.topic_data || '–')}</code></td>
          <td><code>${esc(d.topic_cmd || '–')}</code></td>
          <td><code>${esc(d.auth_token || '–')}</code></td>
        </tr>`).join('')
      : '<tr><td colspan="6" class="muted">Belum ada perangkat terdaftar.</td></tr>';

    const evs = data.events || [];
    $('#dbEvents').innerHTML = evs.length
      ? evs.map(e => `<li class="k-${esc(e.kind || '')}"><time>${dbClock(e.ts)}</time><b>${esc(e.message || '')}</b></li>`).join('')
      : '<li class="muted">Belum ada kejadian tersimpan.</li>';

    const settings = data.settings || [];
    $('#dbSettings tbody').innerHTML = settings.length
      ? settings.map(s => `<tr>
          <td><b>${esc(s.device_id)}</b></td>
          <td><code>${esc(s.key)}</code></td>
          <td><code>${esc(JSON.stringify(s.value))}</code></td>
          <td>${s.updated_at ? dbClock(s.updated_at) : '–'}</td>
        </tr>`).join('')
      : '<tr><td colspan="4" class="muted">Belum ada pengaturan tersimpan.</td></tr>';

    const payload = data.payload || {};
    const fields = payload.fields || [];
    $('#dbPayload tbody').innerHTML = fields.length
      ? fields.map(p => `<tr>
          <td><code>${esc(p.esp)}</code></td>
          <td>${esc(p.tipe)}</td>
          <td><code>${esc(p.db)}</code></td>
          <td>${esc(p.keterangan)}</td>
        </tr>`).join('')
      : '<tr><td colspan="4" class="muted">Pemetaan payload belum tersedia.</td></tr>';
    const exampleData = $('#dbExampleData');
    const exampleCmd = $('#dbExampleCmd');
    if (exampleData) exampleData.textContent = JSON.stringify(payload.example_data || {}, null, 2);
    if (exampleCmd) exampleCmd.textContent = JSON.stringify(payload.example_cmd || {}, null, 2);

    $('#dbSchema').innerHTML = tables.length
      ? tables.map(t => `<div class="db-schema-table">
          <h3><span>${esc(t.name)}</span><span class="chip off">${num(t.rows)} baris</span></h3>
          <div class="db-cols">${(t.columns || []).map(col =>
            `<code>${esc(col.name)} <small>${esc(col.type)}</small></code>`).join('')}</div>
        </div>`).join('')
      : '<p class="muted">Belum ada struktur tabel.</p>';

    const upd = $('#dbUpdatedAt');
    if (upd) upd.textContent = `Diperbarui ${dbClock(data.generated_at || (dbs.lastFetch / 1000))}`;
    setDbLive(true);
  }

  async function loadDatabase(force) {
    if (dbs.loading || sheet.open || dbs.frozen) return;
    if (!force && $('#v-database').hidden) return;
    dbs.loading = true;
    try {
      const p = new URLSearchParams({ limit: String(dbs.limit || 50) });
      if (dbs.device) p.set('device_id', dbs.device);
      const r = await fetch(apiUrl('/api/db/overview?' + p.toString()), { cache: 'no-store' });
      if (!r.ok) throw new Error('HTTP ' + r.status);
      const data = await r.json();
      dbs.data = data;
      dbs.lastFetch = Date.now();
      if (data.recording) renderDbLogging(data.recording);
      renderDatabase(data);
    } catch (e) {
      setDbLive(false);
      const upd = $('#dbUpdatedAt');
      if (upd) upd.textContent = 'Gagal memperbarui database';
      if (force) toast('Gagal memuat database: ' + e.message, true);
    } finally {
      dbs.loading = false;
    }
  }

  let dbRefreshT;
  function scheduleDbRefresh() {
    if (dbs.frozen || $('#v-database').hidden || sheet.open) return;
    clearTimeout(dbRefreshT);
    dbRefreshT = setTimeout(() => loadDatabase(), 900);
  }

  function setupDbAutoRefresh() {
    if (dbs.timer) clearInterval(dbs.timer);
    dbs.timer = null;
    if (dbs.interval > 0) {
      dbs.timer = setInterval(() => {
        if (!dbs.frozen && !$('#v-database').hidden && !sheet.open) loadDatabase();
      }, dbs.interval);
    }
  }

  /* ---- filter ruangan untuk tabel live + freeze snapshot ---- */
  function dbDeviceName(id) {
    const devs = (dbs.data && dbs.data.devices) || st.devices || [];
    const d = devs.find(x => x.device_id === id);
    return d ? (d.name || d.device_id) : (id || 'ruangan');
  }

  function selectDbDevice(value) {
    dbs.device = value || null;
    ['#dbDevSel', '#dbReadingsDev'].forEach(sel => {
      const el = $(sel);
      if (el && [...el.options].some(o => o.value === value)) el.value = value;
    });
    const roomEl = $('#dbReadingsRoom');
    if (roomEl) roomEl.textContent = dbDeviceName(dbs.device);
    renderDbSnippet();
    if (!dbs.frozen) loadDatabase(true);
  }

  function setDbFrozen(frozen, note) {
    dbs.frozen = !!frozen;
    if (frozen) {
      dbs.frozenAt = dbClock(Date.now() / 1000);
      if (dbs.timer) clearInterval(dbs.timer);
      dbs.timer = null;
      clearTimeout(dbRefreshT);
    } else {
      dbs.frozenAt = '';
    }
    const bar = $('#dbFrozenBar');
    if (bar) bar.hidden = !frozen;
    if (frozen && $('#dbFrozenAt')) {
      $('#dbFrozenAt').textContent = note
        || `Auto refresh dihentikan ${dbs.frozenAt}. Data yang tampil adalah snapshot, bukan data live.`;
    }
    const btn = $('#dbFreezeBtn');
    if (btn) btn.textContent = frozen ? '▶ Lanjutkan Live' : '⏸ Bekukan Live';
    const pill = $('#dbLivePill');
    if (pill) {
      if (frozen) {
        pill.className = 'pill wait';
        const t = $('span', pill);
        if (t) t.textContent = `Snapshot · ${dbs.frozenAt}`;
      } else {
        setDbLive(true);
      }
    }
    if (!frozen) setupDbAutoRefresh();
  }

  function hideDbCustom() {
    const card = $('#dbCustomCard');
    if (card) card.hidden = true;
  }

  function resumeDbLive(silent) {
    const wasFrozen = dbs.frozen;
    setDbFrozen(false);
    hideDbCustom();
    loadDatabase(true);
    if (wasFrozen && !silent) toast('Live database dilanjutkan');
  }

  /* ---- lihat data khusus (snapshot historis, bukan data live) ---- */
  const localInputValue = d => {
    const pad = n => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
  };

  function fillDbQueryDeviceSelect() {
    const sel = $('#qDevice');
    if (!sel) return;
    const devs = (dbs.data && dbs.data.devices) || st.devices || [];
    const curr = dbs.device || 'all';
    sel.innerHTML = '<option value="all">Semua Perangkat</option>' + devs.map(d =>
      `<option value="${esc(d.device_id)}">${esc(d.name || d.device_id)} (${esc(d.device_id)})</option>`).join('');
    sel.value = [...sel.options].some(o => o.value === curr) ? curr : 'all';
  }

  function applyDbQueryPreset(hours) {
    const end = new Date();
    const start = hours > 0 ? new Date(end.getTime() - hours * 3600 * 1000) : null;
    if ($('#qStart')) $('#qStart').value = start ? localInputValue(start) : '';
    if ($('#qEnd')) $('#qEnd').value = localInputValue(end);
    $$('#qPresets .q-preset').forEach(b => b.classList.toggle('on', +b.dataset.hours === hours));
  }

  function fillDbQueryTableSelect() {
    const sel = $('#qTable');
    if (!sel) return;
    const tables = (dbs.data && dbs.data.tables) || [];
    if (!tables.length) return;
    const prev = sel.value || 'readings';
    const descMap = {
      readings: '📄 readings — sensor & aktuator',
      events: '🔔 events — kejadian / log',
      devices: '🛰️ devices — daftar perangkat',
      device_settings: '⚙️ device_settings — konfigurasi per alat',
      settings: '🧩 settings — pengaturan legacy',
    };
    sel.innerHTML = tables.map(t =>
      `<option value="${esc(t.name)}">${esc(descMap[t.name] || `📋 ${t.name}`)} (${num(t.rows)})</option>`
    ).join('');
    sel.value = [...sel.options].some(o => o.value === prev) ? prev : tables[0].name;
  }

  function openDbQuery() {
    fillDbQueryTableSelect();
    fillDbQueryDeviceSelect();
    if ($('#qSearch')) $('#qSearch').value = '';
    if ($('#qLimit')) $('#qLimit').value = '500';
    applyDbQueryPreset(24);
    const modal = $('#dbQueryModal');
    if (modal) modal.hidden = false;
  }

  function closeDbQuery() {
    const modal = $('#dbQueryModal');
    if (modal) modal.hidden = true;
  }

  function dbQueryParams() {
    const table = $('#qTable') ? $('#qTable').value : 'readings';
    const p = new URLSearchParams({
      table,
      limit: ($('#qLimit') && $('#qLimit').value) || '250',
      offset: '0',
    });
    const dev = $('#qDevice') ? $('#qDevice').value : 'all';
    if (dev && dev !== 'all') p.set('device_id', dev);
    const start = $('#qStart') ? $('#qStart').value : '';
    const end = $('#qEnd') ? $('#qEnd').value : '';
    if (start) p.set('start_date', start);
    if (end) p.set('end_date', end);
    const q = $('#qSearch') ? $('#qSearch').value.trim() : '';
    if (q) p.set('q', q);
    return p;
  }

  function renderDbCustom(data, params) {
    const tableEl = $('#dbCustomTable');
    if (!tableEl) return;
    const cols = data.columns || [];
    const rows = data.rows || [];
    tableEl.querySelector('thead').innerHTML = cols.length
      ? `<tr>${cols.map(c => `<th>${esc(c.label)}</th>`).join('')}</tr>`
      : '';
    tableEl.querySelector('tbody').innerHTML = rows.length
      ? rows.map(row => `<tr>${cols.map(c => {
          const raw = row[c.key];
          const disp = raw === null || raw === undefined || raw === '' ? '–' : String(raw);
          const isNum = c.type === 'int' || c.type === 'num';
          return `<td class="${isNum ? 'num' : ''}" title="${esc(disp)}">${esc(disp)}</td>`;
        }).join('')}</tr>`).join('')
      : `<tr><td colspan="${Math.max(1, cols.length)}" class="muted">Tidak ada data yang cocok dengan filter.</td></tr>`;

    const tableName = params.get('table') || 'readings';
    const dev = params.get('device_id');
    const meta = [tableName];
    meta.push(dev ? dbDeviceName(dev) : 'semua perangkat');
    if (params.get('start_date') || params.get('end_date')) meta.push('rentang waktu khusus');
    if (params.get('q')) meta.push(`cari "${params.get('q')}"`);
    if ($('#dbCustomMeta')) {
      const match = data.filtered_total != null ? `${num(data.filtered_total)} baris cocok · ` : '';
      $('#dbCustomMeta').textContent = `${match}${rows.length} baris ditampilkan · ${meta.join(' · ')}`;
    }

    const csv = new URLSearchParams();
    ['table', 'device_id', 'start_date', 'end_date', 'q', 'sort_by', 'sort_dir'].forEach(k => {
      if (params.get(k)) csv.set(k, params.get(k));
    });
    if ($('#dbCustomCsvBtn')) $('#dbCustomCsvBtn').href = apiUrl('/api/db/sheet.csv?' + csv.toString());

    const card = $('#dbCustomCard');
    if (card) {
      card.hidden = false;
      if (card.scrollIntoView) card.scrollIntoView({ block: 'start', behavior: 'smooth' });
    }
  }

  async function runDbQuery(e) {
    if (e) e.preventDefault();
    const btn = $('#runDbQueryBtn');
    if (btn) { btn.disabled = true; btn.textContent = '⏳ Memuat…'; }
    try {
      const params = dbQueryParams();
      const res = await fetch(apiUrl('/api/db/sheet?' + params.toString()), { cache: 'no-store' });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const data = await res.json();
      closeDbQuery();
      // Bekukan live SEBELUM menampilkan hasil agar data baru tidak menimpa snapshot.
      setDbFrozen(true, `Snapshot diambil ${dbClock(Date.now() / 1000)}. Auto refresh dihentikan agar hasil filter tidak tertimpa data live.`);
      renderDbCustom(data, params);
      toast(`Data khusus dimuat: ${data.rows ? data.rows.length : 0} baris`);
    } catch (err) {
      toast('Gagal memuat data khusus: ' + err.message, true);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '🔍 Tampilkan Data'; }
    }
  }

  if ($('#dbRefresh')) {
    $('#dbRefresh').addEventListener('change', e => {
      dbs.interval = +e.target.value || 0;
      setupDbAutoRefresh();
      if (dbs.interval > 0) loadDatabase(true);
      else toast('Auto refresh database dimatikan');
    });
  }
  if ($('#dbLoggingStart')) $('#dbLoggingStart').addEventListener('click', () => saveDbLogging('continuous'));
  if ($('#dbLoggingPause')) $('#dbLoggingPause').addEventListener('click', () => saveDbLogging('pause'));
  if ($('#dbRefreshBtn')) {
    $('#dbRefreshBtn').addEventListener('click', () => {
      if (dbs.frozen) {
        toast('Live sedang dibekukan. Klik "Lanjutkan Live" dulu.', true);
        return;
      }
      loadDatabase(true);
    });
  }
  if ($('#dbDevSel')) $('#dbDevSel').addEventListener('change', e => selectDbDevice(e.target.value));
  if ($('#dbReadingsDev')) $('#dbReadingsDev').addEventListener('change', e => selectDbDevice(e.target.value));
  if ($('#dbOverviewLimit')) {
    $('#dbOverviewLimit').addEventListener('change', e => {
      dbs.limit = Math.max(1, parseInt(e.target.value, 10) || 50);
      if (!dbs.frozen) loadDatabase(true);
    });
  }
  if ($('#dbRestoreCoreBtn')) {
    $('#dbRestoreCoreBtn').addEventListener('click', async () => {
      const btn = $('#dbRestoreCoreBtn');
      btn.disabled = true;
      btn.textContent = '⏳ Membuat ulang…';
      try {
        const res = await fetch(apiUrl('/api/db/tables/restore-core'), { method: 'POST' });
        await readJsonResponse(res);
        toast('Tabel inti sistem berhasil dibuat ulang!');
        await loadDevices();
        await loadDatabase(true);
      } catch (err) {
        toast('Gagal membuat ulang tabel: ' + err.message, true);
      } finally {
        btn.disabled = false;
        btn.textContent = '🔧 Buat Ulang Tabel Sistem';
      }
    });
  }
  if ($('#dbFreezeBtn')) {
    $('#dbFreezeBtn').addEventListener('click', () => {
      if (dbs.frozen) resumeDbLive();
      else {
        setDbFrozen(true, `Auto refresh dibekukan manual pada ${dbClock(Date.now() / 1000)}.`);
        toast('Live database dibekukan. Data tidak akan tertimpa.');
      }
    });
  }
  if ($('#dbResumeBtn')) $('#dbResumeBtn').addEventListener('click', () => resumeDbLive());
  if ($('#dbCustomBtn')) $('#dbCustomBtn').addEventListener('click', openDbQuery);
  if ($('#dbCustomCloseBtn')) $('#dbCustomCloseBtn').addEventListener('click', () => resumeDbLive());
  if ($('#closeDbQueryBtn')) $('#closeDbQueryBtn').addEventListener('click', closeDbQuery);
  if ($('#cancelDbQueryBtn')) $('#cancelDbQueryBtn').addEventListener('click', closeDbQuery);
  if ($('#dbQueryModal')) {
    $('#dbQueryModal').addEventListener('click', e => {
      if (e.target === $('#dbQueryModal')) closeDbQuery();
    });
  }
  if ($('#qPresets')) {
    $('#qPresets').addEventListener('click', e => {
      const b = e.target.closest('.q-preset');
      if (b) applyDbQueryPreset(+b.dataset.hours);
    });
  }
  if ($('#dbQueryForm')) $('#dbQueryForm').addEventListener('submit', runDbQuery);
  if ($('#dbCopyBtn')) {
    $('#dbCopyBtn').addEventListener('click', () => {
      const snip = $('#dbSnippet') ? $('#dbSnippet').textContent : '';
      if (snip && navigator.clipboard) {
        navigator.clipboard.writeText(snip).then(() => toast('Konfigurasi ESP32 disalin!'));
      }
    });
  }

  /* ------------------------------------------------------------ database spreadsheet / google sheets mode */
  const sheet = {
    open: false,
    table: 'readings',
    isCore: true,
    hasDeviceCol: true,
    hasDateCol: true,
    device: 'all',
    start: '',
    end: '',
    q: '',
    sortBy: '',
    sortDir: 'desc',
    limit: 500,
    offset: 0,
    total: 0,
    filteredTotal: 0,
    columns: [],
    pkFields: [],
    tables: [],
    rows: [],
    selected: new Set(),
    lastCheckedIdx: -1,
    activeRow: -1,
    activeCol: -1,
    editingRowIdx: -1,
    loading: false,
    searchTimer: null,
    renderToken: 0,
  };

  function colLetter(idx) {
    let n = idx + 1;
    let out = '';
    while (n > 0) {
      const r = (n - 1) % 26;
      out = String.fromCharCode(65 + r) + out;
      n = Math.floor((n - 1) / 26);
    }
    return out;
  }

  function fillSheetDeviceSelect() {
    const sel = $('#sheetDev');
    if (!sel) return;
    const devs = (st.devices && st.devices.length) ? st.devices : ((dbs.data && dbs.data.devices) || []);
    const curr = sheet.device || 'all';
    let html = '<option value="all">Semua Perangkat</option>';
    html += devs.map(d => {
      const lbl = d.name ? `${d.name} (${d.device_id})` : d.device_id;
      return `<option value="${esc(d.device_id)}">${esc(lbl)}</option>`;
    }).join('');
    sel.innerHTML = html;
    sel.value = [...sel.options].some(o => o.value === curr) ? curr : 'all';
    sheet.device = sel.value;
  }

  function updateSheetCsvLink() {
    const btn = $('#sheetCsvBtn');
    if (!btn) return;
    if (sheet.table === 'readings') {
      const p = new URLSearchParams();
      if (sheet.device && sheet.device !== 'all') p.set('device_id', sheet.device);
      if (sheet.start) p.set('start_date', sheet.start);
      if (sheet.end) p.set('end_date', sheet.end);
      if (!sheet.start && !sheet.end) p.set('hours', '0');
      btn.href = apiUrl('/api/export.csv?' + p.toString());
    } else {
      const p = new URLSearchParams({ table: sheet.table });
      if (sheet.device && sheet.device !== 'all') p.set('device_id', sheet.device);
      if (sheet.start) p.set('start_date', sheet.start);
      if (sheet.end) p.set('end_date', sheet.end);
      if (sheet.q) p.set('q', sheet.q);
      if (sheet.sortBy) p.set('sort_by', sheet.sortBy);
      if (sheet.sortDir) p.set('sort_dir', sheet.sortDir);
      btn.href = apiUrl('/api/db/sheet.csv?' + p.toString());
    }
  }

  function syncSheetDateInputs() {
    const hasDates = !!sheet.hasDateCol;
    ['#sheetStart', '#sheetEnd'].forEach(sel => {
      const el = $(sel);
      if (!el) return;
      el.disabled = !hasDates;
      el.title = hasDates ? '' : 'Tabel ini tidak memiliki kolom tanggal/waktu';
    });
    const devEl = $('#sheetDev');
    if (devEl) {
      devEl.disabled = !sheet.hasDeviceCol;
      devEl.title = sheet.hasDeviceCol ? '' : 'Tabel ini tidak memiliki kolom device_id';
    }
  }

  function updateSheetSelectionUi() {
    const cnt = sheet.selected.size;
    const delSelBtn = $('#sheetDeleteSelBtn');
    if (delSelBtn) {
      delSelBtn.disabled = cnt === 0;
      delSelBtn.textContent = `🗑️ Hapus Terpilih (${num(cnt)})`;
    }
    const allChk = $('#sheetSelectAll');
    if (allChk) {
      const totalVisible = sheet.rows.length;
      allChk.disabled = totalVisible === 0;
      allChk.checked = totalVisible > 0 && cnt === totalVisible;
      allChk.indeterminate = cnt > 0 && cnt < totalVisible;
    }
  }

  function setRowChecked(rIdx, checked) {
    if (checked) sheet.selected.add(rIdx);
    else sheet.selected.delete(rIdx);
    const tbl = $('#sheetTable');
    if (!tbl) return;
    const tr = tbl.querySelector(`tbody tr[data-r="${rIdx}"]`);
    if (tr) {
      tr.classList.toggle('row-selected', checked);
      const chk = tr.querySelector('.sheet-row-chk');
      if (chk) chk.checked = checked;
    }
  }

  function selectSheetCell(rIdx, cIdx, scrollIntoView) {
    const tbl = $('#sheetTable');
    if (!tbl) return;
    const prev = tbl.querySelector('tbody td.cell-active');
    if (prev) prev.classList.remove('cell-active');

    if (rIdx < 0 || rIdx >= sheet.rows.length || cIdx < 0 || cIdx >= sheet.columns.length) {
      sheet.activeRow = -1;
      sheet.activeCol = -1;
      if ($('#sheetCellRef')) $('#sheetCellRef').textContent = 'A1';
      if ($('#sheetCellVal')) {
        $('#sheetCellVal').value = '';
        $('#sheetCellVal').readOnly = true;
      }
      if ($('#sheetSaveCellBtn')) $('#sheetSaveCellBtn').disabled = true;
      if ($('#sheetEditRowBtn')) $('#sheetEditRowBtn').disabled = true;
      if ($('#sheetDeleteRowBtn')) $('#sheetDeleteRowBtn').disabled = true;
      return;
    }

    sheet.activeRow = rIdx;
    sheet.activeCol = cIdx;
    const col = sheet.columns[cIdx];
    const row = sheet.rows[rIdx];
    const rawVal = row[col.key];
    const ref = `${colLetter(cIdx)}${sheet.offset + rIdx + 1}`;
    if ($('#sheetCellRef')) $('#sheetCellRef').textContent = ref;
    if ($('#sheetCellVal')) {
      $('#sheetCellVal').value = rawVal == null ? '' : String(rawVal);
      $('#sheetCellVal').readOnly = !col.editable;
      $('#sheetCellVal').title = col.editable ? 'Edit isi lalu tekan Enter atau klik Simpan Sel' : 'Kolom ini bersifat read-only';
    }
    if ($('#sheetSaveCellBtn')) $('#sheetSaveCellBtn').disabled = !col.editable;
    if ($('#sheetEditRowBtn')) $('#sheetEditRowBtn').disabled = false;
    if ($('#sheetDeleteRowBtn')) $('#sheetDeleteRowBtn').disabled = false;

    const td = tbl.querySelector(`tbody tr[data-r="${rIdx}"] td[data-c="${cIdx}"]`);
    if (td) {
      td.classList.add('cell-active');
      if (scrollIntoView && td.scrollIntoView) {
        td.scrollIntoView({ block: 'nearest', inline: 'nearest' });
      }
    }
  }

  function copyActiveSheetCell() {
    const valEl = $('#sheetCellVal');
    const val = valEl ? valEl.value : '';
    const ref = $('#sheetCellRef') ? $('#sheetCellRef').textContent : 'sel';
    if (sheet.activeRow < 0) {
      toast('Klik salah satu sel terlebih dahulu', true);
      return;
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(val).then(() => toast(`Isi sel ${ref} disalin!`)).catch(() => {
        if (valEl) { valEl.select(); document.execCommand('copy'); toast(`Isi sel ${ref} disalin!`); }
      });
    } else if (valEl) {
      valEl.select();
      document.execCommand('copy');
      toast(`Isi sel ${ref} disalin!`);
    }
  }

  const SHEET_TAB_ICONS = {
    readings: '📄',
    events: '🔔',
    devices: '🛰️',
    device_settings: '⚙️',
    settings: '🧩',
  };

  function buildSheetRowHtml(row, rIdx) {
    const rn = sheet.offset + rIdx + 1;
    const isSel = sheet.selected.has(rIdx);
    const cells = sheet.columns.map((c, cIdx) => {
      const isNum = c.type === 'int' || c.type === 'num';
      const raw = row[c.key];
      const disp = raw === null || raw === undefined || raw === '' ? '–' : String(raw);
      return `<td data-c="${cIdx}" class="${isNum ? 'num' : ''}" title="${esc(disp)}">${esc(disp)}</td>`;
    }).join('');
    return `<tr data-r="${rIdx}" class="${isSel ? 'row-selected' : ''}"><td class="sheet-rn"><div class="sheet-rn-inner"><input type="checkbox" class="sheet-row-chk" data-r="${rIdx}" ${isSel ? 'checked' : ''} aria-label="Pilih baris ${rn}"><span>${rn}</span><button type="button" class="sheet-row-edit-btn" data-edit-row="${rIdx}" title="Edit baris ${rn}">✏️</button><button type="button" class="sheet-row-del-btn" data-del-row="${rIdx}" title="Hapus baris ${rn}">🗑️</button></div></td>${cells}</tr>`;
  }

  function renderSheet(data) {
    const tbl = $('#sheetTable');
    if (!tbl) return;
    const renderJob = ++sheet.renderToken;
    sheet.isCore = data.is_core !== false;
    sheet.hasDeviceCol = data.has_device_col !== false;
    sheet.hasDateCol = data.has_date_col !== false;
    sheet.columns = data.columns || [];
    sheet.pkFields = data.pk_fields || [];
    sheet.rows = data.rows || [];
    sheet.total = data.total || 0;
    sheet.filteredTotal = data.filtered_total || 0;
    sheet.sortBy = data.sort_by || '';
    sheet.sortDir = data.sort_dir || 'desc';
    sheet.tables = data.tables || sheet.tables || [];
    sheet.selected.clear();
    sheet.lastCheckedIdx = -1;

    const counts = data.table_counts || {};
    const tabsEl = $('#sheetTabs');
    if (tabsEl && sheet.tables.length) {
      tabsEl.innerHTML = sheet.tables.map(t => {
        const icon = SHEET_TAB_ICONS[t.name] || '📋';
        const cnt = counts[t.name] != null ? counts[t.name] : t.rows;
        return `<button type="button" class="sheet-tab${t.name === sheet.table ? ' on' : ''}" data-table="${esc(t.name)}">${icon} ${esc(t.name)} <small>(${num(cnt)})</small></button>`;
      }).join('');
    } else if (tabsEl) {
      $$('#sheetTabs .sheet-tab').forEach(btn => {
        const t = btn.dataset.table;
        btn.classList.toggle('on', t === sheet.table);
        const sm = $('small', btn);
        if (sm && counts[t] != null) sm.textContent = `(${num(counts[t])})`;
      });
    }

    const sub = $('#sheetSubtitle');
    if (sub) {
      const truncNote = data.truncated ? ` · dibatasi ${num(data.max_rows || 50000)} baris pertama` : '';
      sub.textContent = `Tabel ${sheet.table} · ${num(sheet.filteredTotal)} baris cocok dari total ${num(sheet.total)} baris tersimpan${truncNote}`;
    }

    const lettersHtml = `<tr class="sheet-letters"><th class="sheet-rn-col">#</th>${
      sheet.columns.map((_, i) => `<th>${colLetter(i)}</th>`).join('')
    }</tr>`;

    const colsHtml = `<tr class="sheet-cols"><th class="sheet-rn-col"><div class="sheet-rn-inner"><input type="checkbox" id="sheetSelectAll" class="sheet-all-chk" title="Pilih semua baris di halaman ini"><span>No</span></div></th>${
      sheet.columns.map(c => {
        const isNum = c.type === 'int' || c.type === 'num';
        const isSorted = sheet.sortBy === c.key;
        const ind = isSorted ? `<span class="sheet-sort-ind">${sheet.sortDir === 'asc' ? '▲' : '▼'}</span>` : '';
        return `<th class="${isNum ? 'num' : ''}" data-sort="${esc(c.key)}" title="Klik untuk urutkan berdasarkan ${esc(c.label)}">${esc(c.label)}${ind}</th>`;
      }).join('')
    }</tr>`;

    tbl.querySelector('thead').innerHTML = lettersHtml + colsHtml;

    const tbody = tbl.querySelector('tbody');
    if (!sheet.rows.length) {
      tbody.innerHTML = `<tr><td class="sheet-loading" colspan="${sheet.columns.length + 1}">Tidak ada data yang cocok dengan filter saat ini.</td></tr>`;
    } else {
      const FIRST_BATCH = 400;
      const CHUNK_SIZE = 700;
      const initialSlice = sheet.rows.slice(0, FIRST_BATCH);
      tbody.innerHTML = initialSlice.map((row, idx) => buildSheetRowHtml(row, idx)).join('');
      if (sheet.rows.length > FIRST_BATCH) {
        let pos = FIRST_BATCH;
        const appendNext = () => {
          if (renderJob !== sheet.renderToken || !sheet.open) return;
          const end = Math.min(sheet.rows.length, pos + CHUNK_SIZE);
          let html = '';
          for (let i = pos; i < end; i++) html += buildSheetRowHtml(sheet.rows[i], i);
          tbody.insertAdjacentHTML('beforeend', html);
          pos = end;
          if (pos < sheet.rows.length) requestAnimationFrame(appendNext);
        };
        requestAnimationFrame(appendNext);
      }
    }

    const perPage = sheet.limit > 0 ? sheet.limit : Math.max(1, sheet.filteredTotal);
    const totalPages = sheet.limit > 0 ? Math.max(1, Math.ceil(sheet.filteredTotal / perPage)) : 1;
    const curPage = sheet.limit > 0 ? Math.min(totalPages, Math.floor(sheet.offset / perPage) + 1) : 1;
    const startRow = sheet.filteredTotal === 0 ? 0 : sheet.offset + 1;
    const endRow = Math.min(sheet.filteredTotal, sheet.offset + sheet.rows.length);

    if ($('#sheetInfo')) {
      const filtNote = sheet.filteredTotal !== sheet.total ? ` (dari ${num(sheet.total)} total)` : '';
      $('#sheetInfo').textContent = `Menampilkan ${num(startRow)}–${num(endRow)} dari ${num(sheet.filteredTotal)} baris${filtNote}`;
    }
    if ($('#sheetPageLabel')) $('#sheetPageLabel').textContent = `Hal ${num(curPage)} / ${num(totalPages)}`;
    if ($('#sheetFirstBtn')) $('#sheetFirstBtn').disabled = sheet.offset <= 0;
    if ($('#sheetPrevBtn')) $('#sheetPrevBtn').disabled = sheet.offset <= 0;
    if ($('#sheetNextBtn')) $('#sheetNextBtn').disabled = sheet.limit <= 0 || (sheet.offset + perPage >= sheet.filteredTotal);
    if ($('#sheetLastBtn')) $('#sheetLastBtn').disabled = sheet.limit <= 0 || (sheet.offset + perPage >= sheet.filteredTotal);

    updateSheetCsvLink();
    syncSheetDateInputs();
    updateSheetSelectionUi();
    if (sheet.rows.length > 0) selectSheetCell(0, 0, false);
    else selectSheetCell(-1, -1, false);
  }

  async function loadSheet(resetScroll) {
    if (sheet.loading) return;
    sheet.loading = true;
    const tbl = $('#sheetTable');
    if (tbl && !sheet.rows.length) {
      tbl.querySelector('tbody').innerHTML = `<tr><td class="sheet-loading" colspan="${Math.max(2, sheet.columns.length + 1)}">Memuat data lengkap…</td></tr>`;
    }
    try {
      const p = new URLSearchParams({
        table: sheet.table,
        limit: String(sheet.limit),
        offset: String(sheet.offset),
      });
      if (sheet.device && sheet.device !== 'all' && sheet.hasDeviceCol) p.set('device_id', sheet.device);
      if (sheet.start && sheet.hasDateCol) p.set('start_date', sheet.start);
      if (sheet.end && sheet.hasDateCol) p.set('end_date', sheet.end);
      if (sheet.q) p.set('q', sheet.q);
      if (sheet.sortBy) {
        p.set('sort_by', sheet.sortBy);
        p.set('sort_dir', sheet.sortDir || 'desc');
      }
      const res = await fetch(apiUrl('/api/db/sheet?' + p.toString()), { cache: 'no-store' });
      const data = await readJsonResponse(res);
      renderSheet(data);
      if (resetScroll && $('#sheetGridBox')) {
        $('#sheetGridBox').scrollTop = 0;
        $('#sheetGridBox').scrollLeft = 0;
      }
    } catch (e) {
      toast('Gagal memuat data lengkap: ' + e.message, true);
    } finally {
      sheet.loading = false;
    }
  }

  function openSheet(tableName) {
    sheet.open = true;
    if (tableName) {
      sheet.table = String(tableName);
      sheet.offset = 0;
      sheet.sortBy = '';
    }
    if ($('#dbSummaryView')) $('#dbSummaryView').hidden = true;
    if ($('#dbSheetView')) $('#dbSheetView').hidden = false;
    fillSheetDeviceSelect();
    syncSheetDateInputs();
    updateSheetCsvLink();
    loadSheet(true);
  }

  function closeSheet() {
    sheet.open = false;
    sheet.renderToken++;
    if ($('#dbSheetView')) $('#dbSheetView').hidden = true;
    if ($('#dbSummaryView')) $('#dbSummaryView').hidden = false;
    loadDatabase(true);
  }

  if ($('#openSheetBtn')) $('#openSheetBtn').addEventListener('click', () => openSheet());
  if ($('#openSheetReadingsBtn')) $('#openSheetReadingsBtn').addEventListener('click', () => openSheet('readings'));
  if ($('#sheetBackBtn')) $('#sheetBackBtn').addEventListener('click', closeSheet);
  if ($('#sheetReloadBtn')) $('#sheetReloadBtn').addEventListener('click', () => loadSheet(false));
  if ($('#dbTables')) {
    $('#dbTables').addEventListener('click', e => {
      const actBtn = e.target.closest('button[data-db-action]');
      if (actBtn) {
        e.stopPropagation();
        const tbl = actBtn.dataset.table;
        const action = actBtn.dataset.dbAction;
        if (action === 'open') {
          openSheet(tbl);
        } else if (action === 'truncate' || action === 'drop') {
          openDbDeleteModal({
            table: tbl,
            mode: action,
            totalRows: Number(actBtn.dataset.rows || 0),
            filteredRows: 0,
            isCore: actBtn.dataset.core === '1',
            pks: [],
            fromSheet: false,
          });
        }
        return;
      }
      const tr = e.target.closest('tr[data-sheet-table]');
      if (tr) openSheet(tr.dataset.sheetTable);
    });
  }

  if ($('#sheetDev')) {
    $('#sheetDev').addEventListener('change', e => {
      sheet.device = e.target.value || 'all';
      sheet.offset = 0;
      loadSheet(true);
    });
  }
  if ($('#sheetStart')) {
    $('#sheetStart').addEventListener('change', e => {
      sheet.start = e.target.value || '';
      sheet.offset = 0;
      loadSheet(true);
    });
  }
  if ($('#sheetEnd')) {
    $('#sheetEnd').addEventListener('change', e => {
      sheet.end = e.target.value || '';
      sheet.offset = 0;
      loadSheet(true);
    });
  }
  if ($('#sheetSearch')) {
    $('#sheetSearch').addEventListener('input', e => {
      sheet.q = e.target.value.trim();
      clearTimeout(sheet.searchTimer);
      sheet.searchTimer = setTimeout(() => {
        sheet.offset = 0;
        loadSheet(true);
      }, 280);
    });
    $('#sheetSearch').addEventListener('keydown', e => {
      if (e.key === 'Enter') {
        clearTimeout(sheet.searchTimer);
        sheet.q = e.target.value.trim();
        sheet.offset = 0;
        loadSheet(true);
      }
    });
  }
  if ($('#sheetLimit')) {
    $('#sheetLimit').addEventListener('change', e => {
      const parsed = parseInt(e.target.value, 10);
      sheet.limit = parsed === 0 ? 0 : Math.max(1, parsed || 500);
      sheet.offset = 0;
      loadSheet(true);
    });
  }
  if ($('#sheetResetBtn')) {
    $('#sheetResetBtn').addEventListener('click', () => {
      sheet.device = 'all';
      sheet.start = '';
      sheet.end = '';
      sheet.q = '';
      sheet.sortBy = '';
      sheet.offset = 0;
      if ($('#sheetDev')) $('#sheetDev').value = 'all';
      if ($('#sheetStart')) $('#sheetStart').value = '';
      if ($('#sheetEnd')) $('#sheetEnd').value = '';
      if ($('#sheetSearch')) $('#sheetSearch').value = '';
      loadSheet(true);
    });
  }

  if ($('#sheetTabs')) {
    $('#sheetTabs').addEventListener('click', e => {
      const btn = e.target.closest('.sheet-tab');
      if (!btn || !btn.dataset.table) return;
      if (btn.dataset.table === sheet.table) return;
      sheet.table = btn.dataset.table;
      sheet.offset = 0;
      sheet.sortBy = '';
      loadSheet(true);
    });
  }

  if ($('#sheetFirstBtn')) {
    $('#sheetFirstBtn').addEventListener('click', () => {
      if (sheet.offset > 0) { sheet.offset = 0; loadSheet(true); }
    });
  }
  if ($('#sheetPrevBtn')) {
    $('#sheetPrevBtn').addEventListener('click', () => {
      if (sheet.offset > 0) {
        sheet.offset = Math.max(0, sheet.offset - sheet.limit);
        loadSheet(true);
      }
    });
  }
  if ($('#sheetNextBtn')) {
    $('#sheetNextBtn').addEventListener('click', () => {
      if (sheet.limit > 0 && sheet.offset + sheet.limit < sheet.filteredTotal) {
        sheet.offset += sheet.limit;
        loadSheet(true);
      }
    });
  }
  if ($('#sheetLastBtn')) {
    $('#sheetLastBtn').addEventListener('click', () => {
      if (sheet.limit <= 0) return;
      const lastOff = Math.max(0, Math.floor((Math.max(1, sheet.filteredTotal) - 1) / sheet.limit) * sheet.limit);
      if (lastOff !== sheet.offset) {
        sheet.offset = lastOff;
        loadSheet(true);
      }
    });
  }

  if ($('#sheetTable')) {
    $('#sheetTable').addEventListener('click', e => {
      const allChk = e.target.closest('#sheetSelectAll');
      if (allChk) {
        const checked = !!allChk.checked;
        for (let i = 0; i < sheet.rows.length; i++) setRowChecked(i, checked);
        sheet.lastCheckedIdx = -1;
        updateSheetSelectionUi();
        return;
      }
      const rowChk = e.target.closest('input.sheet-row-chk');
      if (rowChk) {
        const rIdx = +rowChk.dataset.r;
        const checked = !!rowChk.checked;
        if (e.shiftKey && sheet.lastCheckedIdx >= 0 && sheet.lastCheckedIdx < sheet.rows.length) {
          const lo = Math.min(sheet.lastCheckedIdx, rIdx);
          const hi = Math.max(sheet.lastCheckedIdx, rIdx);
          for (let i = lo; i <= hi; i++) setRowChecked(i, checked);
        } else {
          setRowChecked(rIdx, checked);
        }
        sheet.lastCheckedIdx = rIdx;
        updateSheetSelectionUi();
        return;
      }
      const delBtn = e.target.closest('button[data-del-row]');
      if (delBtn) {
        const rIdx = +delBtn.dataset.delRow;
        if (rIdx >= 0 && rIdx < sheet.rows.length) {
          openDbDeleteModal({
            table: sheet.table,
            mode: 'pks',
            totalRows: sheet.total,
            filteredRows: sheet.filteredTotal,
            isCore: sheet.isCore,
            pks: [rowPrimaryKey(sheet.rows[rIdx])],
            fromSheet: true,
            singleLabel: `baris #${sheet.offset + rIdx + 1}`,
          });
        }
        return;
      }
      const editBtn = e.target.closest('button[data-edit-row]');
      if (editBtn) {
        openSheetEditModal(+editBtn.dataset.editRow);
        return;
      }
      const th = e.target.closest('thead tr.sheet-cols th[data-sort]');
      if (th) {
        const key = th.dataset.sort;
        if (sheet.sortBy === key) {
          sheet.sortDir = sheet.sortDir === 'asc' ? 'desc' : 'asc';
        } else {
          sheet.sortBy = key;
          sheet.sortDir = 'desc';
        }
        sheet.offset = 0;
        loadSheet(true);
        return;
      }
      const td = e.target.closest('tbody td[data-c]');
      if (td) {
        const tr = td.closest('tr[data-r]');
        if (tr) selectSheetCell(+tr.dataset.r, +td.dataset.c, false);
      }
    });
    $('#sheetTable').addEventListener('dblclick', e => {
      if (e.target.closest('input.sheet-row-chk, button')) return;
      const td = e.target.closest('tbody td[data-c]');
      if (td) {
        const tr = td.closest('tr[data-r]');
        if (tr) {
          selectSheetCell(+tr.dataset.r, +td.dataset.c, false);
          openSheetEditModal(+tr.dataset.r);
        }
      }
    });
  }

  function rowPrimaryKey(row) {
    const pk = {};
    const fields = sheet.pkFields && sheet.pkFields.length
      ? sheet.pkFields
      : (sheet.table === 'devices' ? ['device_id'] : sheet.table === 'device_settings' ? ['device_id', 'key'] : ['id']);
    fields.forEach(k => { pk[k] = row[k]; });
    return pk;
  }

  async function patchSheetRow(table, pk, updates) {
    const res = await fetch(apiUrl('/api/db/sheet/row'), {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ table, pk, updates }),
    });
    const j = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(j.detail || 'HTTP ' + res.status);
    return j;
  }

  async function saveSingleSheetCell() {
    if (sheet.activeRow < 0 || sheet.activeCol < 0) return;
    const col = sheet.columns[sheet.activeCol];
    const row = sheet.rows[sheet.activeRow];
    if (!col || !row || !col.editable) {
      toast('Kolom ini bersifat read-only', true);
      return;
    }
    const val = $('#sheetCellVal') ? $('#sheetCellVal').value : '';
    const rIdx = sheet.activeRow;
    const cIdx = sheet.activeCol;
    try {
      await patchSheetRow(sheet.table, rowPrimaryKey(row), { [col.key]: val });
      toast(`Sel ${colLetter(cIdx)}${sheet.offset + rIdx + 1} (${col.label}) diperbarui!`);
      await loadSheet(false);
      if (rIdx < sheet.rows.length && cIdx < sheet.columns.length) {
        selectSheetCell(rIdx, cIdx, false);
      }
      if (sheet.table === 'devices') await loadDevices();
    } catch (err) {
      toast('Gagal menyimpan sel: ' + err.message, true);
    }
  }

  const SHEET_SELECT_OPTIONS = {
    mode: [['Otomatis', 'Otomatis (auto)'], ['Manual', 'Manual']],
    relay1: [['ON', 'ON'], ['OFF', 'OFF']],
    relay2: [['ON', 'ON'], ['OFF', 'OFF']],
    sound: [['Ya', 'Ya'], ['Tidak', 'Tidak']],
    dht_ok: [['Normal', 'Normal'], ['Error', 'Error']],
    enabled: [['Ya', 'Ya (Aktif)'], ['Tidak', 'Tidak (Nonaktif)']],
  };

  function openSheetEditModal(rIdx) {
    const modal = $('#sheetEditModal');
    const fieldsEl = $('#sheetEditFields');
    if (!modal || !fieldsEl || rIdx < 0 || rIdx >= sheet.rows.length) return;
    sheet.editingRowIdx = rIdx;
    const row = sheet.rows[rIdx];
    const pk = rowPrimaryKey(row);
    const pkText = Object.entries(pk).map(([k, v]) => `${k}=${v}`).join(', ');
    if ($('#sheetEditTitle')) $('#sheetEditTitle').textContent = `✏️ Edit Baris · ${sheet.table}`;
    if ($('#sheetEditSub')) $('#sheetEditSub').textContent = `Primary Key: ${pkText}`;

    fieldsEl.innerHTML = sheet.columns.map(c => {
      // Pada readings/events, ts_iso & ts_wib mengarah ke kolom ts yang sama; tampilkan ts_wib saja sebagai input waktu di modal
      if ((sheet.table === 'readings' || sheet.table === 'events') && c.key === 'ts_iso') return '';
      const rawVal = row[c.key];
      let valStr = rawVal == null ? '' : String(rawVal);
      if (sheet.table === 'devices' && (c.key === 'location' || c.key === 'auth_token') && valStr === '-') {
        valStr = '';
      }
      const isFull = c.key === 'message' || c.key === 'value' || c.key === 'auth_token';
      const ro = !c.editable;
      let ctrl = '';
      if (!ro && SHEET_SELECT_OPTIONS[c.key]) {
        const opts = SHEET_SELECT_OPTIONS[c.key].map(([v, lbl]) =>
          `<option value="${esc(v)}" ${v === valStr ? 'selected' : ''}>${esc(lbl)}</option>`
        ).join('');
        ctrl = `<select data-field="${esc(c.key)}">${opts}</select>`;
      } else if (!ro && (c.key === 'value' || c.key === 'message')) {
        let formatted = valStr;
        if (c.key === 'value') {
          try { formatted = JSON.stringify(JSON.parse(valStr), null, 2); } catch (e) {}
        }
        ctrl = `<textarea data-field="${esc(c.key)}">${esc(formatted)}</textarea>`;
      } else {
        const inputType = !ro && (c.type === 'int' || c.type === 'num') ? 'number' : 'text';
        const stepAttr = !ro && c.type === 'num' ? 'step="0.1"' : (!ro && c.type === 'int' ? 'step="1"' : '');
        ctrl = `<input type="${inputType}" ${stepAttr} data-field="${esc(c.key)}" value="${esc(valStr)}" ${ro ? 'disabled' : ''}>`;
      }
      return `<div class="sheet-edit-field${isFull ? ' full' : ''}">
        <label>${esc(c.label)}${ro ? ' (read-only)' : ''}</label>
        ${ctrl}
      </div>`;
    }).join('');

    modal.hidden = false;
  }

  function closeSheetEditModal() {
    if ($('#sheetEditModal')) $('#sheetEditModal').hidden = true;
    sheet.editingRowIdx = -1;
  }

  if ($('#sheetSaveCellBtn')) $('#sheetSaveCellBtn').addEventListener('click', saveSingleSheetCell);
  if ($('#sheetEditRowBtn')) {
    $('#sheetEditRowBtn').addEventListener('click', () => {
      if (sheet.activeRow >= 0) openSheetEditModal(sheet.activeRow);
    });
  }
  if ($('#sheetDeleteRowBtn')) {
    $('#sheetDeleteRowBtn').addEventListener('click', () => {
      const rIdx = sheet.activeRow;
      if (rIdx < 0 || rIdx >= sheet.rows.length) return;
      openDbDeleteModal({
        table: sheet.table,
        mode: 'pks',
        totalRows: sheet.total,
        filteredRows: sheet.filteredTotal,
        isCore: sheet.isCore,
        pks: [rowPrimaryKey(sheet.rows[rIdx])],
        fromSheet: true,
        singleLabel: `baris #${sheet.offset + rIdx + 1}`,
      });
    });
  }
  if ($('#deleteRowFromModalBtn')) {
    $('#deleteRowFromModalBtn').addEventListener('click', () => {
      const rIdx = sheet.editingRowIdx;
      if (rIdx < 0 || rIdx >= sheet.rows.length) return;
      const pk = rowPrimaryKey(sheet.rows[rIdx]);
      closeSheetEditModal();
      openDbDeleteModal({
        table: sheet.table,
        mode: 'pks',
        totalRows: sheet.total,
        filteredRows: sheet.filteredTotal,
        isCore: sheet.isCore,
        pks: [pk],
        fromSheet: true,
        singleLabel: `baris #${sheet.offset + rIdx + 1}`,
      });
    });
  }
  if ($('#sheetDeleteSelBtn')) {
    $('#sheetDeleteSelBtn').addEventListener('click', () => {
      const pks = [...sheet.selected]
        .filter(i => i >= 0 && i < sheet.rows.length)
        .map(i => rowPrimaryKey(sheet.rows[i]));
      if (!pks.length) {
        toast('Centang minimal 1 baris dulu', true);
        return;
      }
      openDbDeleteModal({
        table: sheet.table,
        mode: 'pks',
        totalRows: sheet.total,
        filteredRows: sheet.filteredTotal,
        isCore: sheet.isCore,
        pks,
        fromSheet: true,
      });
    });
  }
  if ($('#sheetDeleteMenuBtn')) {
    $('#sheetDeleteMenuBtn').addEventListener('click', () => {
      const pks = [...sheet.selected]
        .filter(i => i >= 0 && i < sheet.rows.length)
        .map(i => rowPrimaryKey(sheet.rows[i]));
      const defaultMode = pks.length
        ? 'pks'
        : (sheet.filteredTotal > 0 && sheet.filteredTotal < sheet.total ? 'filtered' : (sheet.total > 0 ? 'truncate' : 'drop'));
      openDbDeleteModal({
        table: sheet.table,
        mode: defaultMode,
        totalRows: sheet.total,
        filteredRows: sheet.filteredTotal,
        isCore: sheet.isCore,
        pks,
        fromSheet: true,
      });
    });
  }

  /* ---- modal hapus data & hapus tabel fleksibel ---- */
  const dbDelCtx = {
    table: '',
    mode: 'pks',
    totalRows: 0,
    filteredRows: 0,
    isCore: true,
    pks: [],
    fromSheet: false,
    singleLabel: '',
  };

  function selectedDbDelMode() {
    const chk = $('input[name="dbDelMode"]:checked');
    return chk ? chk.value : dbDelCtx.mode;
  }

  function syncDbDeleteModalUi() {
    const mode = selectedDbDelMode();
    dbDelCtx.mode = mode;
    const warnBox = $('#dbDeleteWarnBox');
    const warnText = $('#dbDeleteWarnText');
    const confirmWrap = $('#dbDeleteConfirmWrap');
    const confirmInp = $('#dbDeleteConfirmInput');
    const confirmBtn = $('#confirmDbDeleteBtn');

    let warnMsg = '';
    if (mode === 'drop') {
      warnMsg = dbDelCtx.isCore
        ? `Tabel "${dbDelCtx.table}" adalah tabel inti sistem. Setelah dihapus, strukturnya bisa dibuat ulang kapan saja lewat tombol "Buat Ulang Tabel Sistem" di halaman Ringkasan Database.`
        : `Tabel "${dbDelCtx.table}" beserta seluruh ${num(dbDelCtx.totalRows)} baris dan strukturnya akan dihapus permanen (DROP TABLE).`;
    } else if (mode === 'truncate') {
      warnMsg = `Seluruh ${num(dbDelCtx.totalRows)} baris di tabel "${dbDelCtx.table}" akan dikosongkan dan nomor urut ID di-reset ke 1.`;
    } else if (mode === 'filtered') {
      warnMsg = `Sebanyak ${num(dbDelCtx.filteredRows)} baris yang cocok dengan filter aktif di tabel "${dbDelCtx.table}" akan dihapus permanen.`;
    } else if (dbDelCtx.table === 'devices') {
      warnMsg = `Menghapus baris di tabel "devices" akan mencabut pendaftaran perangkat tersebut dari dashboard.`;
    }

    if (warnBox && warnText) {
      warnBox.hidden = !warnMsg;
      warnText.textContent = warnMsg;
    }

    const needTypedConfirm = mode === 'drop';
    if (confirmWrap) confirmWrap.hidden = !needTypedConfirm;
    if ($('#dbDeleteConfirmExpected')) $('#dbDeleteConfirmExpected').textContent = dbDelCtx.table;
    if (confirmBtn) {
      if (needTypedConfirm && confirmInp) {
        confirmBtn.disabled = confirmInp.value.trim() !== dbDelCtx.table;
      } else {
        confirmBtn.disabled = false;
      }
      const labelMap = {
        pks: `🗑️ Hapus ${num(dbDelCtx.pks.length)} Baris`,
        filtered: `🗑️ Hapus ${num(dbDelCtx.filteredRows)} Baris Filter`,
        truncate: `🧹 Kosongkan Tabel`,
        drop: `💥 Hapus Tabel Permanen`,
      };
      confirmBtn.textContent = labelMap[mode] || '🗑️ Hapus Sekarang';
    }
  }

  function openDbDeleteModal(opts) {
    const modal = $('#dbDeleteModal');
    if (!modal) return;
    dbDelCtx.table = opts.table || sheet.table;
    dbDelCtx.mode = opts.mode || 'pks';
    dbDelCtx.totalRows = Number(opts.totalRows || 0);
    dbDelCtx.filteredRows = Number(opts.filteredRows || 0);
    dbDelCtx.isCore = !!opts.isCore;
    dbDelCtx.pks = Array.isArray(opts.pks) ? opts.pks : [];
    dbDelCtx.fromSheet = !!opts.fromSheet;
    dbDelCtx.singleLabel = opts.singleLabel || '';

    if ($('#dbDeleteTableName')) $('#dbDeleteTableName').textContent = dbDelCtx.table;
    const typeEl = $('#dbDeleteTableType');
    if (typeEl) {
      typeEl.textContent = dbDelCtx.isCore ? 'Tabel Inti' : 'Tabel Kustom';
      typeEl.className = 'chip ' + (dbDelCtx.isCore ? 'warn' : 'off');
    }
    if ($('#dbDeleteSub')) {
      $('#dbDeleteSub').textContent = dbDelCtx.singleLabel
        ? `Konfirmasi penghapusan ${dbDelCtx.singleLabel} pada tabel ${dbDelCtx.table}.`
        : `Pilih cakupan penghapusan data atau hapus tabel ${dbDelCtx.table}.`;
    }
    if ($('#dbDelSelCount')) $('#dbDelSelCount').textContent = num(dbDelCtx.pks.length);
    if ($('#dbDelFiltCount')) $('#dbDelFiltCount').textContent = num(dbDelCtx.filteredRows);
    if ($('#dbDelTotalCount')) $('#dbDelTotalCount').textContent = num(dbDelCtx.totalRows);
    if ($('#dbDelFiltHint')) {
      const parts = [];
      if (dbDelCtx.fromSheet) {
        if (sheet.device && sheet.device !== 'all' && sheet.hasDeviceCol) parts.push(`perangkat=${sheet.device}`);
        if (sheet.start && sheet.hasDateCol) parts.push(`dari=${sheet.start}`);
        if (sheet.end && sheet.hasDateCol) parts.push(`sampai=${sheet.end}`);
        if (sheet.q) parts.push(`cari="${sheet.q}"`);
      }
      $('#dbDelFiltHint').textContent = parts.length
        ? `Filter aktif: ${parts.join(' · ')}`
        : 'Menghapus semua data yang cocok dengan filter perangkat/tanggal/pencarian.';
    }

    const enabledMap = {
      pks: dbDelCtx.pks.length > 0,
      filtered: dbDelCtx.fromSheet && dbDelCtx.filteredRows > 0,
      truncate: dbDelCtx.totalRows > 0,
      drop: true,
    };
    $$('#dbDeleteModes .db-del-opt').forEach(lbl => {
      const m = lbl.dataset.modeWrap;
      const ok = !!enabledMap[m];
      const inp = $('input[type="radio"]', lbl);
      lbl.classList.toggle('is-disabled', !ok);
      if (inp) {
        inp.disabled = !ok;
        inp.checked = ok && m === dbDelCtx.mode;
      }
    });
    if (!enabledMap[dbDelCtx.mode]) {
      const fallback = Object.keys(enabledMap).find(k => enabledMap[k]) || 'drop';
      const inp = $(`#dbDeleteModes input[value="${fallback}"]`);
      if (inp) inp.checked = true;
      dbDelCtx.mode = fallback;
    }

    if ($('#dbDeleteConfirmInput')) $('#dbDeleteConfirmInput').value = '';
    syncDbDeleteModalUi();
    modal.hidden = false;
  }

  function closeDbDeleteModal() {
    if ($('#dbDeleteModal')) $('#dbDeleteModal').hidden = true;
  }

  $$('#dbDeleteModes input[name="dbDelMode"]').forEach(inp => {
    inp.addEventListener('change', syncDbDeleteModalUi);
  });
  if ($('#dbDeleteConfirmInput')) {
    $('#dbDeleteConfirmInput').addEventListener('input', syncDbDeleteModalUi);
  }
  if ($('#closeDbDeleteBtn')) $('#closeDbDeleteBtn').addEventListener('click', closeDbDeleteModal);
  if ($('#cancelDbDeleteBtn')) $('#cancelDbDeleteBtn').addEventListener('click', closeDbDeleteModal);
  if ($('#dbDeleteModal')) {
    $('#dbDeleteModal').addEventListener('click', e => {
      if (e.target === $('#dbDeleteModal')) closeDbDeleteModal();
    });
  }
  if ($('#dbDeleteForm')) {
    $('#dbDeleteForm').addEventListener('submit', async e => {
      e.preventDefault();
      const mode = selectedDbDelMode();
      const table = dbDelCtx.table;
      const btn = $('#confirmDbDeleteBtn');
      if (mode === 'drop') {
        const typed = $('#dbDeleteConfirmInput') ? $('#dbDeleteConfirmInput').value.trim() : '';
        if (typed !== table) {
          toast(`Ketik "${table}" persis untuk mengonfirmasi hapus tabel`, true);
          return;
        }
      }
      if (btn) { btn.disabled = true; btn.textContent = '⏳ Memproses…'; }
      try {
        if (mode === 'drop') {
          const res = await fetch(apiUrl(`/api/db/tables/${encodeURIComponent(table)}`), { method: 'DELETE' });
          await readJsonResponse(res);
          toast(`Tabel "${table}" berhasil dihapus permanen`);
        } else {
          const payload = { table, mode, reset_identity: true };
          if (mode === 'pks') payload.pks = dbDelCtx.pks;
          if (mode === 'filtered' && dbDelCtx.fromSheet) {
            if (sheet.device && sheet.device !== 'all' && sheet.hasDeviceCol) payload.device_id = sheet.device;
            if (sheet.start && sheet.hasDateCol) payload.start_date = sheet.start;
            if (sheet.end && sheet.hasDateCol) payload.end_date = sheet.end;
            if (sheet.q) payload.q = sheet.q;
          }
          const res = await fetch(apiUrl('/api/db/sheet/delete'), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
          });
          const out = await readJsonResponse(res);
          if (mode === 'truncate') {
            toast(`Tabel "${table}" berhasil dikosongkan`);
          } else {
            toast(`${num(out.deleted || 0)} baris dari "${table}" dihapus`);
          }
        }
        closeDbDeleteModal();
        if (table === 'devices') await loadDevices();
        if (sheet.open) {
          if (mode === 'drop' && table === sheet.table) {
            const remaining = (sheet.tables || []).filter(t => t.name !== table);
            if (remaining.length) {
              sheet.table = remaining[0].name;
              sheet.offset = 0;
              sheet.sortBy = '';
              await loadSheet(true);
            } else {
              closeSheet();
            }
          } else {
            if (mode === 'truncate') sheet.offset = 0;
            else if (sheet.limit > 0 && sheet.offset > 0 && sheet.rows.length <= dbDelCtx.pks.length) {
              sheet.offset = Math.max(0, sheet.offset - sheet.limit);
            }
            await loadSheet(false);
          }
        } else {
          await loadDatabase(true);
        }
      } catch (err) {
        toast('Gagal menghapus: ' + err.message, true);
      } finally {
        syncDbDeleteModalUi();
      }
    });
  }
  if ($('#sheetCellVal')) {
    $('#sheetCellVal').addEventListener('keydown', e => {
      if (e.key === 'Enter' && !$('#sheetCellVal').readOnly) {
        e.preventDefault();
        saveSingleSheetCell();
      }
    });
  }
  if ($('#closeSheetEditBtn')) $('#closeSheetEditBtn').addEventListener('click', closeSheetEditModal);
  if ($('#cancelSheetEditBtn')) $('#cancelSheetEditBtn').addEventListener('click', closeSheetEditModal);
  if ($('#sheetEditModal')) {
    $('#sheetEditModal').addEventListener('click', e => {
      if (e.target === $('#sheetEditModal')) closeSheetEditModal();
    });
  }
  if ($('#sheetEditForm')) {
    $('#sheetEditForm').addEventListener('submit', async e => {
      e.preventDefault();
      const rIdx = sheet.editingRowIdx;
      if (rIdx < 0 || rIdx >= sheet.rows.length) return;
      const row = sheet.rows[rIdx];
      const updates = {};
      $$('#sheetEditFields [data-field]').forEach(el => {
        if (el.disabled) return;
        const key = el.dataset.field;
        const nextVal = el.value;
        let origVal = row[key] == null ? '' : String(row[key]);
        if (sheet.table === 'devices' && (key === 'location' || key === 'auth_token') && origVal === '-') {
          origVal = '';
        }
        if (key === 'value') {
          try {
            if (JSON.stringify(JSON.parse(nextVal)) === JSON.stringify(JSON.parse(origVal))) return;
          } catch (err) {}
        }
        if (nextVal !== origVal) updates[key] = nextVal;
      });
      if (!Object.keys(updates).length) {
        toast('Tidak ada perubahan nilai');
        closeSheetEditModal();
        return;
      }
      try {
        await patchSheetRow(sheet.table, rowPrimaryKey(row), updates);
        toast(`Baris ${sheet.table} berhasil diperbarui!`);
        closeSheetEditModal();
        await loadSheet(false);
        if (rIdx < sheet.rows.length) selectSheetCell(rIdx, Math.max(0, sheet.activeCol), false);
        if (sheet.table === 'devices') await loadDevices();
      } catch (err) {
        toast('Gagal menyimpan perubahan: ' + err.message, true);
      }
    });
  }

  if ($('#sheetCopyCellBtn')) {
    $('#sheetCopyCellBtn').addEventListener('click', copyActiveSheetCell);
  }

  document.addEventListener('keydown', e => {
    if (!sheet.open || $('#v-database').hidden) return;
    const tag = (document.activeElement && document.activeElement.tagName) || '';
    if (tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA') return;
    if (sheet.rows.length === 0 || sheet.columns.length === 0) return;

    if (e.key === 'ArrowDown') {
      e.preventDefault();
      selectSheetCell(Math.min(sheet.rows.length - 1, Math.max(0, sheet.activeRow + 1)), Math.max(0, sheet.activeCol), true);
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      selectSheetCell(Math.max(0, sheet.activeRow - 1), Math.max(0, sheet.activeCol), true);
    } else if (e.key === 'ArrowRight') {
      e.preventDefault();
      selectSheetCell(Math.max(0, sheet.activeRow), Math.min(sheet.columns.length - 1, Math.max(0, sheet.activeCol + 1)), true);
    } else if (e.key === 'ArrowLeft') {
      e.preventDefault();
      selectSheetCell(Math.max(0, sheet.activeRow), Math.max(0, sheet.activeCol - 1), true);
    } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'c') {
      const sel = window.getSelection ? String(window.getSelection()) : '';
      if (!sel && sheet.activeRow >= 0) {
        e.preventDefault();
        copyActiveSheetCell();
      }
    }
  });

  /* ------------------------------------------------------------ kontrol */
  async function sendCmd(body, okMsg) {
    if (!st.device) { toast('Pilih perangkat dulu', true); return; }
    try {
      const r = await fetch(withDevice('/api/cmd'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      if (!r.ok) throw new Error((await r.json()).detail || r.status);
      const j = await r.json();
      toast(j.online ? (okMsg || `Terkirim ke ${deviceName(st.device)}`) : `${deviceName(st.device)} offline – perintah mungkin tidak diterima`, !j.online);
    } catch (e) { toast('Gagal mengirim: ' + e.message, true); }
  }
  const active = el => document.activeElement === el;
  const withControlMode = payload => st.controlMode === 'manual' ? { mode: 'manual', ...payload } : payload;

  function fillControls(force) {
    const d = st.latest; if (!d || $('#v-kontrol').hidden) return;
    const manual = d.mode === 'manual';
    if (d.mode === 'manual' || d.mode === 'auto') st.controlMode = d.mode;
    $$('#modeSeg button').forEach(b => b.classList.toggle('on', b.dataset.m === d.mode));
    $('#manual').disabled = !manual;
    if (!active($('#m1'))) { $('#m1').value = d.motor1; $('#o1').textContent = d.motor1; }
    if (!active($('#r1'))) $('#r1').checked = d.relay1;
    if (!active($('#r2'))) $('#r2').checked = d.relay2;
    if (force || !st.cfgFilled) {
      const c = cfgOf(d);
      Object.keys(DEF).forEach(k => {
        const el = $('#c-' + k);
        if (el && !active(el)) el.value = c[k];
      });
      st.cfgFilled = true;
    }
  }

  $('#modeSeg').addEventListener('click', e => {
    const b = e.target.closest('button'); if (!b) return;
    const m = b.dataset.m;
    st.controlMode = m;
    $$('#modeSeg button').forEach(x => x.classList.toggle('on', x === b));
    $('#manual').disabled = (m !== 'manual');
    const dm = $('#dashMode');
    if (dm) {
      dm.textContent = 'Mode: ' + (m === 'manual' ? 'Manual' : 'Otomatis');
      dm.className = 'chip' + (m === 'manual' ? ' warn' : '');
    }
    if (m === 'manual') sendCmd({ mode: 'manual', m1: +$('#m1').value, r1: +$('#r1').checked, r2: +$('#r2').checked }, 'Mode manual aktif');
    else sendCmd({ mode: 'auto' }, 'Mode otomatis aktif');
  });
  let deb = {};
  const debounce = (k, fn) => { clearTimeout(deb[k]); deb[k] = setTimeout(fn, 250); };
  $('#m1').addEventListener('input', e => {
    $('#o1').textContent = e.target.value;
    debounce('m1', () => sendCmd(withControlMode({ m1: +e.target.value }), 'Kecepatan diubah'));
  });
  ['r1', 'r2'].forEach(id => $('#' + id).addEventListener('change', e => sendCmd(withControlMode({ [id]: +e.target.checked }), 'Relay diubah')));
  $('#cfgForm').addEventListener('submit', e => {
    e.preventDefault();
    const cfg = {};
    for (const k of Object.keys(DEF)) {
      const el = $('#c-' + k);
      if (!el) continue;
      const v = parseFloat(el.value);
      if (!isNaN(v)) cfg[k] = v;
    }
    sendCmd({ cfg }, 'Ambang batas tersimpan');
  });

  /* ------------------------------------------------------------ multi-device & pairing (ala blynk) */
  const DEFAULT_LAN_IP = '10.219.1.244';
  const isTailscaleHost = location.hostname && location.hostname.startsWith('100.');
  const isLanHost = location.hostname && location.hostname.startsWith('10.');
  let netInfo = {
    local_ip: isLanHost ? location.hostname : DEFAULT_LAN_IP,
    tailscale_ip: isTailscaleHost ? location.hostname : '100.94.76.81',
    zenoh_port: 7447
  };

  async function loadNetwork() {
    try {
      const res = await (await fetch(apiUrl('/api/network'))).json();
      if (res) {
        if (res.local_ip && res.local_ip.startsWith('100.')) {
          if (!res.tailscale_ip) res.tailscale_ip = res.local_ip;
          res.local_ip = DEFAULT_LAN_IP;
        }
        netInfo = Object.assign(netInfo, res);
        const port = netInfo.zenoh_port || 7447;
        const locIp = $('#netLocalIp');
        if (locIp) locIp.textContent = `tcp/${netInfo.local_ip}:${port}`;
        const tailIp = $('#netTailscaleIp');
        if (tailIp) tailIp.textContent = netInfo.tailscale_ip ? `tcp/${netInfo.tailscale_ip}:${port}` : 'Tailscale belum aktif';
      }
      updatePairSnippet();
      if (typeof renderDevices === 'function') renderDevices();
    } catch (e) {}
  }

  function getLocator() {
    const net = $('#p-network') ? $('#p-network').value : 'local';
    const port = netInfo.zenoh_port || 7447;
    if (net === 'tailscale') {
      const tsIp = netInfo.tailscale_ip || (isTailscaleHost ? location.hostname : '100.94.76.81');
      return `tcp/${tsIp}:${port}`;
    }
    const ip = (netInfo.local_ip && !netInfo.local_ip.startsWith('100.')) ? netInfo.local_ip : DEFAULT_LAN_IP;
    return `tcp/${ip}:${port}`;
  }

  function generateToken() {
    const hex = '0123456789abcdef';
    let res = 'sr_tok_';
    for (let i = 0; i < 16; i++) res += hex[Math.floor(Math.random() * hex.length)];
    return res;
  }

  function generateDeviceId() {
    const used = new Set((st.devices || []).map(d => d.device_id.toLowerCase()));
    let idx = 1;
    let nextId = `smartroom-${idx.toString().padStart(2, '0')}`;
    while (used.has(nextId)) {
      idx++;
      nextId = `smartroom-${idx.toString().padStart(2, '0')}`;
    }
    return nextId;
  }

  let currentFormDeviceId = '';

  function onDeviceIdInput(forced) {
    const raw = ($('#p-id') ? $('#p-id').value : '').trim().toLowerCase();
    if (!forced && raw === currentFormDeviceId) return;
    currentFormDeviceId = raw;

    const devId = raw || generateDeviceId();
    const existing = (st.devices || []).find(d => d.device_id.toLowerCase() === devId);
    if (existing && existing.auth_token) {
      if ($('#p-key')) $('#p-key').value = existing.auth_token;
      if ($('#p-name') && !$('#p-name').value) $('#p-name').value = existing.name || '';
      if ($('#p-loc') && !$('#p-loc').value) $('#p-loc').value = existing.location || '';
      updatePairSnippet(devId, existing.auth_token);
    } else {
      const usedTokens = new Set((st.devices || []).map(d => d.auth_token).filter(Boolean));
      let newTok = generateToken();
      while (usedTokens.has(newTok)) newTok = generateToken();
      if ($('#p-key')) $('#p-key').value = newTok;
      updatePairSnippet(devId, newTok);
    }
  }

  function updatePairSnippet(id, token) {
    const devId = (id || ($('#p-id') && $('#p-id').value) || generateDeviceId()).trim();
    let devToken = (token || ($('#p-key') && $('#p-key').value) || '').trim();
    if (!devToken) {
      devToken = generateToken();
      if ($('#p-key')) $('#p-key').value = devToken;
    }
    const locator = getLocator();
    if ($('#p-locator')) $('#p-locator').value = locator;

    const snippetEl = $('#pairSnippet');
    if (snippetEl) {
      snippetEl.textContent =
`// =========================================================
//  SmartRoom Device Configuration (ala Blynk Auth Token)
//  Tempel kode ini di firmware/src/config.h:
// =========================================================
#define DEVICE_ID     "${devId}"
#define AUTH_TOKEN    "${devToken}"
#define ZENOH_LOCATOR "${locator}"
#define TOPIC_PREFIX  "smartroom"`;
    }
  }

  function renderDeviceGrid() {
    const grid = $('#deviceGrid');
    if (!grid) return;
    const rows = st.devices || [];

    const onlineCount = rows.filter(r => r.online).length;
    const statEl = $('#deviceSummaryStat');
    if (statEl) {
      statEl.textContent = `${onlineCount} dari ${rows.length} Alat Online`;
      statEl.className = 'chip ' + (onlineCount > 0 ? '' : 'off');
      if (onlineCount > 0) statEl.style.background = 'var(--ok-soft)';
      if (onlineCount > 0) statEl.style.color = 'var(--ok)';
    }
    const countEl = $('#deviceCountLabel');
    if (countEl) countEl.textContent = `Total ${rows.length} alat (${onlineCount} online)`;

    if (rows.length === 0) {
      grid.innerHTML = `
        <div class="dev-empty-box">
          <div style="font-size:36px; margin-bottom:10px;">📡</div>
          <h3 style="margin:0 0 8px; font-size:18px;">Belum Ada Perangkat Terdaftar</h3>
          <p class="muted" style="margin:0 auto 20px; max-width:44ch;">Daftarkan perangkat baru untuk mendapatkan Token Autentikasi dan kode firmware ESP32 siap pakai.</p>
          <button type="button" class="btn primary add-btn" id="emptyAddBtn">+ Tambah Perangkat Sekarang</button>
        </div>`;
      const emptyBtn = $('#emptyAddBtn');
      if (emptyBtn) emptyBtn.addEventListener('click', () => toggleAddBox(true));
      renderPairingTableRows([]);
      return;
    }

    grid.innerHTML = rows.map(r => {
      const isOnline = !!r.online;
      const isCur = r.device_id === st.device;
      const d = isOnline ? (r.latest || {}) : {};
      const score = isOnline && d.comfort != null ? d.comfort : '–';
      const scoreNum = typeof score === 'number' ? score : 0;
      const scoreLabel = isOnline ? (scoreNum >= 80 ? 'Sangat Nyaman' : scoreNum >= 60 ? 'Cukup Nyaman' : 'Kurang Nyaman') : 'Menunggu ESP32 Fisik';
      const isMan = isOnline && d.mode === 'manual';
      const tStr = isOnline && d.temperature != null ? f(d.temperature) + ' °C' : '–';
      const hStr = isOnline && d.humidity != null ? f(d.humidity, 0) + ' %' : '–';
      const gStr = isOnline && d.gas != null ? d.gas : '–';
      const lStr = isOnline && d.light != null ? d.light : '–';
      const sndDb = soundDbOf(d);
      const sStr = isOnline
        ? (sndDb != null
            ? `${sndDb.toFixed(1)} dB${d.sound_value != null ? ` (${d.sound_value} ADC)` : ''}`
            : (d.sound ? 'Ya' : 'Tidak'))
        : '–';
      const m1Str = isOnline && (d.motor1 || 0) > 0 ? `${d.motor1} PWM` : 'Mati';
      const r1Str = isOnline && d.relay1 ? 'ON' : 'OFF';
      const r2Str = isOnline && d.relay2 ? 'ON' : 'OFF';
      const lastStr = isOnline && r.last_seen ? timeOf(r.last_seen, true) : 'Belum pernah';

      return `
        <article class="dev-card ${isCur ? 'active-target' : ''}" data-dev="${esc(r.device_id)}" title="Klik untuk memantau detail perangkat ini">
          <div class="dev-card-head">
            <div>
              <div class="dev-card-title">${esc(r.name || r.device_id)}</div>
              <div class="dev-card-meta">
                <code>${esc(r.device_id)}</code>
                ${r.location ? `<span>· 📍 ${esc(r.location)}</span>` : ''}
              </div>
              <div style="margin-top:4px; display:flex; flex-wrap:wrap; gap:6px;">
                <span class="chip" style="font-family:monospace; font-size:11px; padding:2px 7px; background:var(--surface-2); font-weight:700;" title="Auth Token unik untuk Arduino IDE">🔑 ${esc(r.auth_token || 'sr_tok_...')}</span>
                <span class="chip" style="font-family:monospace; font-size:11px; padding:2px 7px; background:var(--surface-2); font-weight:700;" title="Zenoh Locator router untuk Arduino IDE">🌐 ${esc(getLocator())}</span>
              </div>
            </div>
            <div style="display:flex; flex-direction:column; align-items:flex-end; gap:5px;">
              <span class="pill ${isOnline ? 'live' : 'wait'}" style="padding:4px 10px; font-size:11px;">
                <i></i><span>${isOnline ? 'ONLINE' : 'OFFLINE'}</span>
              </span>
              <span class="chip ${isMan ? 'warn' : 'off'}" style="font-size:10px; padding:2px 7px;">
                ${isMan ? 'MANUAL' : 'AUTO'}
              </span>
            </div>
          </div>

          <div class="dev-score-box">
            <div class="dev-score-left">
              <span class="dev-score-num" style="color:${scoreNum >= 80 ? 'var(--ok)' : scoreNum >= 60 ? 'var(--warn)' : 'var(--muted)'};">${score}</span>
              <div>
                <div class="dev-score-label">${scoreLabel}</div>
                <small class="muted" style="font-size:10px;">Skor Kenyamanan</small>
              </div>
            </div>
            <div class="dev-score-bar">
              <i style="width:${scoreNum}%; background:${scoreNum >= 80 ? 'var(--ok)' : scoreNum >= 60 ? 'var(--warn)' : 'var(--red)'};"></i>
            </div>
          </div>

          <div class="dev-metrics">
            <div class="dev-metric-item">
              <span class="dev-m-label">🌡️ Suhu</span>
              <span class="dev-m-val">${tStr}</span>
            </div>
            <div class="dev-metric-item">
              <span class="dev-m-label">💧 Lembap</span>
              <span class="dev-m-val">${hStr}</span>
            </div>
            <div class="dev-metric-item">
              <span class="dev-m-label">⚠️ Gas MQ-135</span>
              <span class="dev-m-val">${gStr}</span>
            </div>
            <div class="dev-metric-item">
              <span class="dev-m-label">💡 Cahaya</span>
              <span class="dev-m-val">${lStr}</span>
            </div>
          </div>

          <div class="dev-acts">
            <span class="dev-act-pill ${(d.motor1 || 0) > 0 ? 'pwm-on' : ''}">🌀 Kipas: ${m1Str}</span>
            <span class="dev-act-pill ${d.relay1 ? 'on' : ''}">⚡ Relay 1: ${r1Str}</span>
            <span class="dev-act-pill ${d.relay2 ? 'on' : ''}">💡 Relay 2: ${r2Str}</span>
            <span class="dev-act-pill ${d.sound ? 'on' : ''}">🔊 Suara: ${sStr}</span>
          </div>

          <div class="dev-card-foot">
            <div class="dev-card-actions">
              <button type="button" class="btn primary" style="flex:1;" data-action="inspect" data-id="${esc(r.device_id)}">Pantau Detail ➔</button>
              <button type="button" class="btn" data-action="ctrl" data-id="${esc(r.device_id)}" title="Buka Kontrol Aktuator">⚙️ Kontrol</button>
              <button type="button" class="btn" data-action="room" data-id="${esc(r.device_id)}" title="Edit nama ruangan, lokasi & status">✏️ Edit</button>
              <button type="button" class="btn" data-action="token" data-id="${esc(r.device_id)}" title="Lihat Auth Token">🔑 Token</button>
              <button type="button" class="btn" style="color:var(--red); padding:8px 10px;" data-action="del" data-id="${esc(r.device_id)}" title="Hapus Perangkat">✕</button>
            </div>
          </div>
        </article>
      `;
    }).join('');

    $$('#deviceGrid .dev-card').forEach(card => {
      card.addEventListener('click', e => {
        const btn = e.target.closest('button');
        if (btn) {
          const action = btn.dataset.action;
          const id = btn.dataset.id;
          if (action === 'inspect') {
            selectDevice(id);
            location.hash = '#dashboard';
          } else if (action === 'ctrl') {
            selectDevice(id);
            location.hash = '#kontrol';
          } else if (action === 'room') {
            openRoomModal(id);
          } else if (action === 'token') {
            openTokenModal(id);
          } else if (action === 'del') {
            deleteDevice(id);
          }
          return;
        }
        const id = card.dataset.dev;
        selectDevice(id);
        location.hash = '#dashboard';
      });
    });

    renderPairingTableRows(rows);
  }

  function renderPairingTableRows(rows) {
    const tbody = $('#pairTable tbody');
    if (!tbody) return;
    if (rows.length === 0) {
      tbody.innerHTML = '<tr><td colspan="7" class="muted" style="text-align:center; padding:16px;">Belum ada perangkat terdaftar.</td></tr>';
      return;
    }
    tbody.innerHTML = rows.map(r => {
      const status = r.online
        ? '<span class="chip" style="background:var(--ok-soft); color:var(--ok);">Online</span>'
        : '<span class="chip off">Menunggu Alat (Offline)</span>';
      const last = r.last_seen ? timeOf(r.last_seen, true) : 'Belum pernah';
      return `<tr>
        <td><b>${esc(r.device_id)}</b></td>
        <td>${esc(r.name || r.device_id)}</td>
        <td>${esc(r.location || '–')}</td>
        <td>${status}</td>
        <td>${last}</td>
        <td><code>${esc(r.topic_data)}</code></td>
        <td>
          <button class="btn" style="padding:4px 8px; font-size:12px; margin-right:4px;" data-pick="${esc(r.device_id)}">Pilih</button>
          <button class="btn" style="padding:4px 8px; font-size:12px; margin-right:4px;" data-room="${esc(r.device_id)}" title="Edit nama ruangan & lokasi">✏️ Edit</button>
          <button class="btn" style="padding:4px 8px; font-size:12px; margin-right:4px;" data-tok="${esc(r.device_id)}" title="Lihat Auth Token">🔑 Token</button>
          <button class="btn" style="padding:4px 8px; font-size:12px; color:var(--red);" data-del="${esc(r.device_id)}">Hapus</button>
        </td>
      </tr>`;
    }).join('');

    $$('#pairTable [data-pick]').forEach(btn => {
      btn.addEventListener('click', () => {
        selectDevice(btn.dataset.pick);
        location.hash = '#dashboard';
      });
    });

    $$('#pairTable [data-room]').forEach(btn => {
      btn.addEventListener('click', () => openRoomModal(btn.dataset.room));
    });

    $$('#pairTable [data-tok]').forEach(btn => {
      btn.addEventListener('click', () => openTokenModal(btn.dataset.tok));
    });

    $$('#pairTable [data-del]').forEach(btn => {
      btn.addEventListener('click', () => deleteDevice(btn.dataset.del));
    });
  }

  async function loadPairingTable() {
    try {
      const rows = await (await fetch(apiUrl('/api/devices'))).json();
      if (!Array.isArray(rows)) return;
      st.devices = rows;
      fillDeviceSelect();
      updateExport();
      renderDeviceGrid();
    } catch (e) {}
  }

  async function deleteDevice(id) {
    if (!confirm(`Hapus / batalkan pairing perangkat "${id}"?`)) return;
    try {
      const res = await fetch(apiUrl(`/api/devices/${encodeURIComponent(id)}?purge=true`), { method: 'DELETE' });
      await readJsonResponse(res);
      toast(`Perangkat ${id} dihapus`);
      await loadDevices();
      await loadPairingTable();
    } catch (err) {
      toast('Gagal menghapus: ' + err.message, true);
    }
  }

  /* ------------------------------------------------------------ edit ruangan / perangkat */
  let roomEditingId = '';

  function openRoomModal(devId) {
    const modal = $('#roomModal');
    if (!modal) return;
    const dev = deviceOf(devId);
    if (!dev) {
      toast('Perangkat tidak ditemukan. Muat ulang daftar perangkat.', true);
      return;
    }
    roomEditingId = dev.device_id;
    $('#roomDeviceId').textContent = dev.device_id;
    const statusEl = $('#roomDeviceStatus');
    if (statusEl) {
      statusEl.textContent = dev.online ? 'Online' : 'Offline';
      statusEl.className = 'chip' + (dev.online ? '' : ' off');
      if (dev.online) {
        statusEl.style.background = 'var(--ok-soft)';
        statusEl.style.color = 'var(--ok)';
      } else {
        statusEl.style.background = '';
        statusEl.style.color = '';
      }
    }
    $('#roomName').value = dev.name || dev.device_id;
    $('#roomLocation').value = dev.location || '';
    $('#roomEnabled').checked = dev.enabled !== false;
    modal.hidden = false;
    setTimeout(() => { try { $('#roomName').focus(); $('#roomName').select(); } catch (e) {} }, 60);
  }

  function closeRoomModal() {
    if ($('#roomModal')) $('#roomModal').hidden = true;
    roomEditingId = '';
  }

  async function saveRoom(e) {
    if (e) e.preventDefault();
    const id = roomEditingId;
    if (!id) return;
    const name = ($('#roomName').value || '').trim();
    const location = ($('#roomLocation').value || '').trim();
    const enabled = !!$('#roomEnabled').checked;
    if (!name) {
      toast('Nama ruangan wajib diisi', true);
      $('#roomName').focus();
      return;
    }

    const btn = $('#saveRoomBtn');
    if (btn) { btn.disabled = true; btn.textContent = '⏳ Menyimpan…'; }
    try {
      const res = await fetch(apiUrl(`/api/devices/${encodeURIComponent(id)}`), {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, location, enabled }),
      });
      const data = await readJsonResponse(res);
      const dev = deviceOf(id);
      if (dev) Object.assign(dev, {
        name: data.name,
        location: data.location,
        enabled: data.enabled,
        auth_token: data.auth_token || dev.auth_token,
        device_key: data.device_key || dev.device_key,
      });
      fillDeviceSelect();
      if (!$('#v-pairing').hidden) renderDeviceGrid();
      if (!$('#v-database').hidden) loadDatabase(true);
      closeRoomModal();
      toast(`Ruangan ${data.name || id} berhasil diperbarui dan tersinkron`);
      await loadDevices();
      if (!$('#v-pairing').hidden) await loadPairingTable();
    } catch (err) {
      toast('Gagal menyimpan ruangan: ' + err.message, true);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '💾 Simpan Ruangan'; }
    }
  }

  if ($('#editRoomBtn')) {
    $('#editRoomBtn').addEventListener('click', () => {
      if (!st.device) { toast('Pilih perangkat terlebih dahulu', true); return; }
      openRoomModal(st.device);
    });
  }
  if ($('#roomForm')) $('#roomForm').addEventListener('submit', saveRoom);
  if ($('#closeRoomModalBtn')) $('#closeRoomModalBtn').addEventListener('click', closeRoomModal);
  if ($('#cancelRoomBtn')) $('#cancelRoomBtn').addEventListener('click', closeRoomModal);
  if ($('#roomModal')) {
    $('#roomModal').addEventListener('click', e => {
      if (e.target === $('#roomModal')) closeRoomModal();
    });
  }
  addEventListener('keydown', e => {
    if (e.key !== 'Escape') return;
    if ($('#dbQueryModal') && !$('#dbQueryModal').hidden) { closeDbQuery(); return; }
    if ($('#roomModal') && !$('#roomModal').hidden) closeRoomModal();
  });

  // Toggle kotak Add Device
  const addBox = $('#addDeviceBox');
  const toggleBtn = $('#toggleAddDevBtn');
  const toggleText = $('#toggleAddDevText');
  const closeBtn = $('#closeAddDevBtn');

  function toggleAddBox(open) {
    if (!addBox) return;
    const shouldOpen = open !== undefined ? open : addBox.hidden;
    addBox.hidden = !shouldOpen;
    if (toggleText) toggleText.textContent = shouldOpen ? 'Tutup Form ✕' : '+ Tambah Perangkat Baru';
    if (shouldOpen) {
      if ($('#p-id') && !$('#p-id').value) $('#p-id').value = generateDeviceId();
      onDeviceIdInput(true);
      if ($('#p-id')) $('#p-id').focus();
    }
  }

  if (toggleBtn) toggleBtn.addEventListener('click', () => toggleAddBox());
  if (closeBtn) closeBtn.addEventListener('click', () => toggleAddBox(false));

  // Network segmented buttons
  $$('#netSeg .net-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      $$('#netSeg .net-btn').forEach(b => b.classList.toggle('on', b === btn));
      const net = btn.dataset.net;
      if ($('#p-network')) $('#p-network').value = net;
      updatePairSnippet();
    });
  });

  // Event listener input Device ID (otomatis sinkronkan token unik per perangkat)
  if ($('#p-id')) {
    $('#p-id').addEventListener('input', () => onDeviceIdInput());
    $('#p-id').addEventListener('change', () => onDeviceIdInput(true));
  }

  // Tombol acak ID
  if ($('#genIdBtn')) {
    $('#genIdBtn').addEventListener('click', () => {
      if ($('#p-id')) $('#p-id').value = generateDeviceId();
      onDeviceIdInput(true);
      toast('ID perangkat baru dibuat');
    });
  }

  // Tombol acak key (ala Blynk token)
  if ($('#genKeyBtn')) {
    $('#genKeyBtn').addEventListener('click', () => {
      const tok = generateToken();
      if ($('#p-key')) $('#p-key').value = tok;
      const devId = ($('#p-id') ? $('#p-id').value : '').trim() || generateDeviceId();
      updatePairSnippet(devId, tok);
      toast('Token autentikasi baru dibuat');
    });
  }

  // Tombol salin token saja
  if ($('#copyTokenOnlyBtn')) {
    $('#copyTokenOnlyBtn').addEventListener('click', () => {
      const tok = $('#p-key') ? $('#p-key').value : '';
      if (tok && navigator.clipboard) {
        navigator.clipboard.writeText(tok).then(() => toast(`Auth Token "${tok}" disalin!`));
      }
    });
  }

  // Tombol salin Zenoh Locator saja
  if ($('#copyLocatorOnlyBtn')) {
    $('#copyLocatorOnlyBtn').addEventListener('click', () => {
      const loc = $('#p-locator') ? $('#p-locator').value : getLocator();
      if (loc && navigator.clipboard) {
        navigator.clipboard.writeText(loc).then(() => toast(`Zenoh Locator "${loc}" disalin!`));
      }
    });
  }

  // Tombol salin snippet kode lengkap
  if ($('#copySnippetBtn')) {
    $('#copySnippetBtn').addEventListener('click', () => {
      const snip = $('#pairSnippet') ? $('#pairSnippet').textContent : '';
      if (snip && navigator.clipboard) {
        navigator.clipboard.writeText(snip).then(() => {
          const btnText = $('#copySnippetText');
          if (btnText) {
            const orig = btnText.textContent;
            btnText.textContent = '✓ Tersalin!';
            setTimeout(() => (btnText.textContent = orig), 2000);
          }
          toast('Konfigurasi C++ disalin ke clipboard!');
        });
      }
    });
  }

  // Modal Auth Token (menampilkan token unik perangkat + cuplikan kode C++)
  function openTokenModal(devId) {
    const modal = $('#tokenModal');
    if (!modal) return;
    const dev = deviceOf(devId) || {};
    $('#modalDevId').textContent = devId + (dev && dev.name ? ` (${dev.name})` : '');
    const currentToken = dev.auth_token || dev.device_key || '';
    $('#modalTokenVal').value = currentToken || 'Memuat...';

    const locator = getLocator();
    if ($('#modalLocatorVal')) $('#modalLocatorVal').value = locator;

    const updateModalSnippet = (tok) => {
      const snip = $('#modalCodeSnippet');
      if (snip) {
        snip.textContent =
`// =========================================================
//  Konfigurasi ESP32 Khusus Perangkat: ${devId}
//  Tempel di firmware/src/config.h:
// =========================================================
#define DEVICE_ID     "${devId}"
#define AUTH_TOKEN    "${tok}"
#define ZENOH_LOCATOR "${locator}"
#define TOPIC_PREFIX  "smartroom"`;
      }
    };
    if (currentToken) updateModalSnippet(currentToken);

    fetch(apiUrl(`/api/devices/${encodeURIComponent(devId)}`))
      .then(r => r.json())
      .then(d => {
        const tok = d.auth_token || d.device_key || currentToken;
        if (tok) {
          $('#modalTokenVal').value = tok;
          if (dev) { dev.auth_token = tok; dev.device_key = tok; }
          updateModalSnippet(tok);
        }
      })
      .catch(() => {
        if (!currentToken) {
          const fallback = 'sr_tok_' + devId;
          $('#modalTokenVal').value = fallback;
          updateModalSnippet(fallback);
        }
      });
    modal.hidden = false;
  }
  const closeTokenModal = () => { if ($('#tokenModal')) $('#tokenModal').hidden = true; };
  if ($('#closeTokenModalBtn')) $('#closeTokenModalBtn').addEventListener('click', closeTokenModal);
  if ($('#okTokenModalBtn')) $('#okTokenModalBtn').addEventListener('click', closeTokenModal);
  if ($('#copyModalTokenBtn')) {
    $('#copyModalTokenBtn').addEventListener('click', () => {
      const v = $('#modalTokenVal').value;
      if (v && navigator.clipboard) {
        navigator.clipboard.writeText(v).then(() => toast('Auth Token disalin!'));
      }
    });
  }
  if ($('#copyModalLocatorBtn')) {
    $('#copyModalLocatorBtn').addEventListener('click', () => {
      const v = $('#modalLocatorVal') ? $('#modalLocatorVal').value : getLocator();
      if (v && navigator.clipboard) {
        navigator.clipboard.writeText(v).then(() => toast(`Zenoh Locator "${v}" disalin!`));
      }
    });
  }
  if ($('#copyModalSnippetBtn')) {
    $('#copyModalSnippetBtn').addEventListener('click', () => {
      const snip = $('#modalCodeSnippet') ? $('#modalCodeSnippet').textContent : '';
      if (snip && navigator.clipboard) {
        navigator.clipboard.writeText(snip).then(() => toast('Konfigurasi C++ disalin ke clipboard!'));
      }
    });
  }

  // Form submit pairing
  if ($('#pairForm')) {
    $('#pairForm').addEventListener('submit', async e => {
      e.preventDefault();
      const devId = $('#p-id').value.trim().toLowerCase();
      const devName = $('#p-name').value.trim();
      const devLoc = $('#p-loc').value.trim();
      const devToken = $('#p-key').value.trim();

      if (!devId) { toast('Device ID wajib diisi', true); return; }

      if (isExternalStaticHost() && !st.apiBase) {
        toast('Atur URL backend Raspberry Pi dulu lewat tombol 🌐 Server Backend.', true);
        openServerModal();
        return;
      }

      try {
        const resp = await fetch(apiUrl('/api/devices'), {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ device_id: devId, name: devName, location: devLoc, token: devToken })
        });
        const data = await readJsonResponse(resp);
        const activeToken = data.auth_token || data.device_key || devToken;
        if ($('#p-key')) $('#p-key').value = activeToken;
        updatePairSnippet(data.device_id, activeToken);
        toast(`Perangkat ${data.device_id} berhasil didaftarkan!`);
        await loadDevices();
        await loadPairingTable();
        selectDevice(data.device_id);
      } catch (err) {
        toast('Gagal mendaftarkan: ' + err.message, true);
      }
    });
  }

  /* ------------------------------------------------------------ server backend modal (Vercel / Tunnel) */
  function isExternalStaticHost() {
    const h = location.hostname || '';
    if (!h || h === 'localhost' || h === '127.0.0.1' || h.endsWith('.local')) return false;
    if (h.startsWith('10.') || h.startsWith('192.168.') || h.startsWith('100.')) return false;
    if (h.endsWith('.trycloudflare.com')) return false;
    return true;
  }

  function updateServerModalUi() {
    const cur = $('#serverCurrentUrl');
    const inp = $('#serverUrlInput');
    const src = $('#serverSourceInfo');
    if (cur) cur.textContent = st.apiBase || 'Origin lokal (relatif /api)';
    if (src) src.textContent = 'Sumber: ' + apiBaseSourceLabel();
    if (inp) inp.value = st.apiBase || '';
  }

  function openServerModal() {
    const modal = $('#serverModal');
    if (!modal) return;
    updateServerModalUi();
    if ($('#serverTestMsg')) $('#serverTestMsg').textContent = '';
    modal.hidden = false;
  }

  function closeServerModal() {
    if ($('#serverModal')) $('#serverModal').hidden = true;
  }

  async function applyApiBase(nextBase) {
    st.apiBase = nextBase || '';
    st.apiBaseSource = st.apiBase ? 'manual' : '';
    st.apiBaseLocked = !!st.apiBase;
    try {
      if (st.apiBase) localStorage.setItem(API_STORAGE_KEY, st.apiBase);
      else localStorage.removeItem(API_STORAGE_KEY);
    } catch (e) {}
    updateServerModalUi();
    updateExport();
    updateSheetCsvLink();
    connect();
    await loadDevices();
    await loadNetwork();
    if (!$('#v-database').hidden) loadDatabase(true);
    if (!$('#v-riwayat').hidden) loadTable();
  }

  if ($('#serverBtn')) $('#serverBtn').addEventListener('click', openServerModal);
  if ($('#closeServerModalBtn')) $('#closeServerModalBtn').addEventListener('click', closeServerModal);
  if ($('#okServerModalBtn')) $('#okServerModalBtn').addEventListener('click', closeServerModal);
  if ($('#serverModal')) {
    $('#serverModal').addEventListener('click', e => {
      if (e.target === $('#serverModal')) closeServerModal();
    });
  }
  if ($('#resetServerBtn')) {
    $('#resetServerBtn').addEventListener('click', async () => {
      await applyApiBase('');
      const auto = await autoDiscoverBackend();
      if (auto) {
        connect();
        await loadDevices();
        await loadNetwork();
        updateServerModalUi();
        if ($('#serverTestMsg')) $('#serverTestMsg').textContent = 'Otomatis memakai backend dari environment Vercel: ' + st.apiBase;
        toast('Backend otomatis: ' + st.apiBase);
      } else {
        if ($('#serverTestMsg')) $('#serverTestMsg').textContent = 'Kembali memakai origin lokal.';
        toast('Backend diarahkan ke origin lokal');
      }
      closeServerModal();
    });
  }
  if ($('#saveServerBtn')) {
    $('#saveServerBtn').addEventListener('click', async () => {
      const raw = $('#serverUrlInput') ? $('#serverUrlInput').value : '';
      const norm = normalizeApiBase(raw);
      const msgEl = $('#serverTestMsg');
      if (!norm) {
        if (msgEl) msgEl.textContent = 'URL tidak valid. Contoh: https://nama-tunnel.trycloudflare.com';
        toast('Masukkan URL HTTP/HTTPS yang valid', true);
        return;
      }
      if (msgEl) msgEl.textContent = 'Menguji koneksi ke ' + norm + '/api/status ...';
      try {
        const res = await fetch(norm + '/api/status', { cache: 'no-store' });
        if (!res.ok) throw new Error('HTTP ' + res.status);
        await res.json();
        await applyApiBase(norm);
        if (msgEl) msgEl.textContent = 'Terhubung ke ' + norm;
        toast('Terhubung ke backend: ' + norm);
        closeServerModal();
      } catch (err) {
        if (msgEl) msgEl.textContent = 'Gagal terhubung: ' + err.message;
        toast('Gagal menghubungi server backend: ' + err.message, true);
      }
    });
  }

  /* ------------------------------------------------------------ start */
  (async function start() {
    // Di Vercel, cari URL backend dari /api/config (environment variable)
    // sebelum membuka WebSocket dan memuat data.
    await autoDiscoverBackend();
    setupDbAutoRefresh();
    route(); setConn(); setupExportEvents(); updateExport(); loadDevices(); connect(); loadNetwork();
    // Sinkronisasi ringan: jika WebSocket terputus (mis. tunnel restart),
    // daftar ruangan/perangkat tetap diperbarui secara berkala.
    setInterval(() => { if (!document.hidden) loadDevices(); }, 15000);
    setInterval(() => {
      if (st.device && st.online && !document.hidden && (!st.analysis || !st.analysis.available)) loadAnalysis();
    }, 10000);
    addEventListener('visibilitychange', () => {
      if (!document.hidden) { loadDevices(); loadNetwork(); }
    });
    if (isExternalStaticHost() && !st.apiBase) {
      setTimeout(() => {
        toast('Atur URL Backend Cloudflare Tunnel lewat tombol 🌐 di kanan atas', true);
      }, 600);
    }
  })();
})();
