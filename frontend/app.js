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
  const st = { latest: null, online: false, ws: false, range: 60, cfgFilled: false, device: null, devices: [], apiBase: '' };
  const dbs = { data: null, timer: null, interval: 3000, loading: false, device: null, deviceIds: '', lastFetch: 0 };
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
        } else {
          const norm = normalizeApiBase(qp);
          if (norm) {
            localStorage.setItem(API_STORAGE_KEY, norm);
            st.apiBase = norm;
          }
        }
      }
      if (!st.apiBase) {
        const saved = localStorage.getItem(API_STORAGE_KEY) || window.SMARTROOM_API_BASE || '';
        st.apiBase = normalizeApiBase(saved);
      }
    } catch (e) {}
  })();
  const apiUrl = path => (st.apiBase ? st.apiBase + path : path);
  const wsUrl = path => {
    if (st.apiBase) {
      const u = new URL(st.apiBase);
      return (u.protocol === 'https:' ? 'wss://' : 'ws://') + u.host + path;
    }
    return (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + path;
  };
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
  const deviceOf = id => st.devices.find(d => d.device_id === id);
  const deviceName = id => (deviceOf(id) || {}).name || id || 'perangkat';
  const pickDevice = (rows, preferred, fallback) => {
    if (preferred && rows.some(d => d.device_id === preferred)) return preferred;
    const online = rows.find(d => d.online);
    if (online) return online.device_id;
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
    if (name === 'database') loadDatabase(true);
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
    { label: 'Gas (MQ-2)', color: '--c3', axis: 'y1' },
    { label: 'Cahaya (LDR)', color: '--c4', axis: 'y1' },
    { label: 'Suara (CZN-15E)', color: '--c5', axis: 'y1' },
  ], {
    y: yAx('left', { min: 0, suggestedMax: 100 }),
    y1: yAx('right', { min: 0, suggestedMax: 4095 }),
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
    } catch (e) { /* server belum siap */ }
  }

  function resetView() {
    ['temp', 'hum', 'gas', 'ldr', 'snd'].forEach(id => {
      const el = $('#tile-' + id);
      if (!el) return;
      $('[data-v]', el).textContent = '–';
      const c = $('[data-chip]', el); c.textContent = '–'; c.className = 'chip off';
      const su = $('#tile-snd [data-u]');
      if (su) su.hidden = false;
      $('[data-bar]', el).style.width = '0%';
      el.classList.remove('is-warn');
    });
    ['m1', 'm2', 'r1', 'r2'].forEach(id => setAct(id, false, '–'));
    const dm = $('#dashMode');
    if (dm) { dm.textContent = 'Mode: –'; dm.className = 'chip off'; }
    $('#comfortVal').textContent = '–';
    $('#ringFg').style.strokeDashoffset = 326.7;
    $('#comfortLabel').textContent = 'Perangkat Offline (Nihil)';
    $('#comfortHint').textContent = 'Belum ada hardware ESP32 yang terhubung. Server aktif menunggu koneksi Wi-Fi alat.';
    $('#factors').innerHTML = '';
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
    st.latest = null; st.online = false; st.cfgFilled = false;
    fillDeviceSelect();
    resetView();
    setConn();
    updateExport();
    loadHistory();
    fetchLatest();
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
      set(charts.sensors, 't', 'h', 'gas', 'ldr', 'snd'); set(charts.c, 'comfort');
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
    add(charts.sensors, d.temperature, d.humidity, d.gas, d.light, d.sound_value ?? (d.sound ? 2500 : 0)); add(charts.c, d.comfort);
  }

  /* ------------------------------------------------------------ render */
  function setTile(id, val, chip, warn, pct, unit) {
    const el = $('#tile-' + id);
    $('[data-v]', el).textContent = val;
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
    const hasSndVal = d.sound_value != null;
    const sndUnit = $('#tile-snd [data-u]');
    if (sndUnit) sndUnit.hidden = !hasSndVal;
    setTile(
      'snd',
      hasSndVal ? d.sound_value : (d.sound ? 'Terdeteksi' : 'Normal'),
      d.sound ? 'Ada suara (Ya)' : 'Hening (Tidak)',
      d.sound,
      hasSndVal ? (d.sound_value / 4095) * 100 : (d.sound ? 100 : 0)
    );

    const pct = v => Math.round((v / 255) * 100);
    setAct('m1', d.motor1 > 0, d.motor1 > 0 ? `Hidup · ${pct(d.motor1)}%` : 'Mati');
    setAct('m2', d.motor2 > 0, d.motor2 > 0 ? `Hidup · ${pct(d.motor2)}%` : 'Mati');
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
        if (st.online && dev && dev.latest) {
          st.latest = dev.latest;
          render(dev.latest);
          fillControls(true);
        } else {
          st.latest = null;
          resetView();
        }
        setConn(); loadHistory(); updateExport();
        if (!$('#v-riwayat').hidden) loadTable();
        if (!$('#v-database').hidden) loadDatabase(true);
      }
      else if (m.type === 'data') onData(m.data);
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
        if (r.sound_value != null) {
          return `<td class="${r.sound ? 'on' : ''}">${r.sound_value} <span class="chip ${r.sound ? 'warn' : 'off'}">${r.sound ? 'Ya' : 'Tidak'}</span></td>`;
        }
        return r.sound ? '<td class="on">Ya</td>' : '<td>Tidak</td>';
      };
      $('#tbl tbody').innerHTML = rows.map(r =>
        `<tr><td>${timeOf(r.ts)}</td><td><span class="chip ${r.mode === 'manual' ? 'warn' : 'off'}">${r.mode === 'manual' ? 'MAN' : 'AUTO'}</span></td>` +
        `<td>${f(r.temperature)}</td><td>${f(r.humidity, 0)}</td><td>${r.gas ?? '–'}</td><td>${r.light ?? '–'}</td>${sndCell(r)}` +
        `<td>${r.motor1 || '–'}</td><td>${r.motor2 || '–'}</td>${yn(r.relay1)}${yn(r.relay2)}<td>${r.comfort ?? '–'}</td></tr>`).join('');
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

  function fillDbDeviceSelect(devices) {
    const sel = $('#dbDevSel');
    if (!sel) return;
    const ids = devices.map(d => `${d.device_id}:${d.name || ''}`).join('|');
    if (ids !== dbs.deviceIds) {
      sel.innerHTML = devices.length
        ? devices.map(d => `<option value="${esc(d.device_id)}">${esc(d.name || d.device_id)} (${esc(d.device_id)})</option>`).join('')
        : '<option value="">Belum ada perangkat</option>';
      dbs.deviceIds = ids;
    }
    const preferred = dbs.device || st.device;
    const chosen = devices.some(d => d.device_id === preferred)
      ? preferred
      : (devices[0] ? devices[0].device_id : '');
    if ([...sel.options].some(o => o.value === chosen)) sel.value = chosen;
    dbs.device = chosen;
    renderDbSnippet();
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
// device_id, key/token, t, h, gas, ldr, snd, snd_val, m1, m2, r1, r2,
// mode, cfg, up, rssi`;
  }

  function renderDatabase(data) {
    const c = data.counts || {};
    const db = data.db || {};
    const topics = data.topics || {};
    const tables = data.tables || [];
    const devices = data.devices || [];

    $('#dbStats').innerHTML = [
      dbStat('Database', esc(db.name || '–'),
        `PostgreSQL ${esc(String(db.version || '').split(' ')[0] || '–')} · port ${esc(db.port || '–')}`),
      dbStat('Ukuran DB', esc(db.size || '–'), `Zona waktu ${esc(db.timezone || '–')}`),
      dbStat('Total Baris', num(c.rows_total), `${num(c.tables)} tabel publik`),
      dbStat('Readings', num(c.readings), 'tabel readings'),
      dbStat('Perangkat', `${num(c.devices_online)} / ${num(c.devices)}`, 'online / total'),
      dbStat('Events', num(c.events), 'tabel events'),
    ].join('');

    $('#dbTableCount').textContent = `${tables.length} tabel · ${num(c.rows_total)} baris`;
    const sheetSupported = new Set(['readings', 'events', 'devices', 'device_settings']);
    $('#dbTables tbody').innerHTML = tables.length
      ? tables.map(t => `<tr${sheetSupported.has(t.name) ? ` data-sheet-table="${esc(t.name)}" style="cursor:pointer" title="Klik untuk buka ${esc(t.name)} di Mode Sheet"` : ''}>
          <td><b>${esc(t.name)}</b></td>
          <td>${num(t.rows)}</td>
          <td>${esc(t.size)}</td>
          <td>${num((t.columns || []).length)}</td>
        </tr>`).join('')
      : '<tr><td colspan="4" class="muted">Belum ada tabel publik.</td></tr>';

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
      ? rows.map(r => `<tr>
          <td>${dbClock(r.ts)}</td>
          <td><b>${esc(r.device_id)}</b><div class="muted" style="font-size:10px;">${esc(r.device_name || '')}</div></td>
          <td>${f(r.temperature)}</td>
          <td>${f(r.humidity, 0)}</td>
          <td>${r.gas ?? '–'}</td>
          <td>${r.light ?? '–'}</td>
          <td>${r.sound_value != null ? `${r.sound_value} ` : ''}${r.sound ? '<span class="chip warn">Ya</span>' : '<span class="chip off">Tidak</span>'}</td>
          <td>${r.motor1 || '–'}</td>
          <td>${r.motor2 || '–'}</td>
          <td>${r.relay1 ? '<b style="color:var(--ok)">ON</b>' : 'OFF'}</td>
          <td>${r.relay2 ? '<b style="color:var(--ok)">ON</b>' : 'OFF'}</td>
          <td><span class="chip ${r.mode === 'manual' ? 'warn' : 'off'}">${r.mode === 'manual' ? 'MAN' : 'AUTO'}</span></td>
          <td>${r.comfort ?? '–'}</td>
        </tr>`).join('')
      : '<tr><td colspan="13" class="muted">Belum ada data readings tersimpan.</td></tr>';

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
    if (dbs.loading || sheet.open) return;
    if (!force && $('#v-database').hidden) return;
    dbs.loading = true;
    try {
      const r = await fetch(apiUrl('/api/db/overview?limit=15'), { cache: 'no-store' });
      if (!r.ok) throw new Error('HTTP ' + r.status);
      const data = await r.json();
      dbs.data = data;
      dbs.lastFetch = Date.now();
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
    if ($('#v-database').hidden || sheet.open) return;
    clearTimeout(dbRefreshT);
    dbRefreshT = setTimeout(() => loadDatabase(), 900);
  }

  function setupDbAutoRefresh() {
    if (dbs.timer) clearInterval(dbs.timer);
    dbs.timer = null;
    if (dbs.interval > 0) {
      dbs.timer = setInterval(() => {
        if (!$('#v-database').hidden && !sheet.open) loadDatabase();
      }, dbs.interval);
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
  if ($('#dbRefreshBtn')) {
    $('#dbRefreshBtn').addEventListener('click', () => loadDatabase(true));
  }
  if ($('#dbDevSel')) {
    $('#dbDevSel').addEventListener('change', e => {
      dbs.device = e.target.value;
      renderDbSnippet();
    });
  }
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
    device: 'all',
    start: '',
    end: '',
    q: '',
    sortBy: '',
    sortDir: 'desc',
    limit: 250,
    offset: 0,
    total: 0,
    filteredTotal: 0,
    columns: [],
    pkFields: [],
    rows: [],
    activeRow: -1,
    activeCol: -1,
    editingRowIdx: -1,
    loading: false,
    searchTimer: null,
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
    const hasDates = sheet.table === 'readings' || sheet.table === 'events';
    ['#sheetStart', '#sheetEnd'].forEach(sel => {
      const el = $(sel);
      if (!el) return;
      el.disabled = !hasDates;
      el.title = hasDates ? '' : 'Filter tanggal berlaku untuk tabel readings dan events';
    });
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

  function renderSheet(data) {
    const tbl = $('#sheetTable');
    if (!tbl) return;
    sheet.columns = data.columns || [];
    sheet.pkFields = data.pk_fields || [];
    sheet.rows = data.rows || [];
    sheet.total = data.total || 0;
    sheet.filteredTotal = data.filtered_total || 0;
    sheet.sortBy = data.sort_by || '';
    sheet.sortDir = data.sort_dir || 'desc';

    const counts = data.table_counts || {};
    $$('#sheetTabs .sheet-tab').forEach(btn => {
      const t = btn.dataset.table;
      btn.classList.toggle('on', t === sheet.table);
      const sm = $('small', btn);
      if (sm && counts[t] != null) sm.textContent = `(${num(counts[t])})`;
    });

    const sub = $('#sheetSubtitle');
    if (sub) {
      sub.textContent = `Tabel ${sheet.table} · ${num(sheet.filteredTotal)} baris cocok dari total ${num(sheet.total)} baris tersimpan`;
    }

    const lettersHtml = `<tr class="sheet-letters"><th class="sheet-rn-col">#</th>${
      sheet.columns.map((_, i) => `<th>${colLetter(i)}</th>`).join('')
    }</tr>`;

    const colsHtml = `<tr class="sheet-cols"><th class="sheet-rn-col">No</th>${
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
      tbody.innerHTML = sheet.rows.map((row, rIdx) => {
        const rn = sheet.offset + rIdx + 1;
        const cells = sheet.columns.map((c, cIdx) => {
          const isNum = c.type === 'int' || c.type === 'num';
          const raw = row[c.key];
          const disp = raw === null || raw === undefined || raw === '' ? '–' : String(raw);
          return `<td data-c="${cIdx}" class="${isNum ? 'num' : ''}" title="${esc(disp)}">${esc(disp)}</td>`;
        }).join('');
        return `<tr data-r="${rIdx}"><td class="sheet-rn"><div class="sheet-rn-inner"><span>${rn}</span><button type="button" class="sheet-row-edit-btn" data-edit-row="${rIdx}" title="Edit baris ${rn}">✏️</button></div></td>${cells}</tr>`;
      }).join('');
    }

    const totalPages = Math.max(1, Math.ceil(sheet.filteredTotal / sheet.limit));
    const curPage = Math.min(totalPages, Math.floor(sheet.offset / sheet.limit) + 1);
    const startRow = sheet.filteredTotal === 0 ? 0 : sheet.offset + 1;
    const endRow = Math.min(sheet.filteredTotal, sheet.offset + sheet.rows.length);

    if ($('#sheetInfo')) {
      const filtNote = sheet.filteredTotal !== sheet.total ? ` (dari ${num(sheet.total)} total)` : '';
      $('#sheetInfo').textContent = `Menampilkan ${num(startRow)}–${num(endRow)} dari ${num(sheet.filteredTotal)} baris${filtNote}`;
    }
    if ($('#sheetPageLabel')) $('#sheetPageLabel').textContent = `Hal ${num(curPage)} / ${num(totalPages)}`;
    if ($('#sheetFirstBtn')) $('#sheetFirstBtn').disabled = sheet.offset <= 0;
    if ($('#sheetPrevBtn')) $('#sheetPrevBtn').disabled = sheet.offset <= 0;
    if ($('#sheetNextBtn')) $('#sheetNextBtn').disabled = sheet.offset + sheet.limit >= sheet.filteredTotal;
    if ($('#sheetLastBtn')) $('#sheetLastBtn').disabled = sheet.offset + sheet.limit >= sheet.filteredTotal;

    updateSheetCsvLink();
    syncSheetDateInputs();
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
      if (sheet.device && sheet.device !== 'all') p.set('device_id', sheet.device);
      if (sheet.start && (sheet.table === 'readings' || sheet.table === 'events')) p.set('start_date', sheet.start);
      if (sheet.end && (sheet.table === 'readings' || sheet.table === 'events')) p.set('end_date', sheet.end);
      if (sheet.q) p.set('q', sheet.q);
      if (sheet.sortBy) {
        p.set('sort_by', sheet.sortBy);
        p.set('sort_dir', sheet.sortDir || 'desc');
      }
      const res = await fetch(apiUrl('/api/db/sheet?' + p.toString()), { cache: 'no-store' });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const data = await res.json();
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
    if (tableName && ['readings', 'events', 'devices', 'device_settings'].includes(tableName)) {
      sheet.table = tableName;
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
      sheet.limit = Math.max(1, parseInt(e.target.value, 10) || 250);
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
      if (sheet.offset + sheet.limit < sheet.filteredTotal) {
        sheet.offset += sheet.limit;
        loadSheet(true);
      }
    });
  }
  if ($('#sheetLastBtn')) {
    $('#sheetLastBtn').addEventListener('click', () => {
      const lastOff = Math.max(0, Math.floor((Math.max(1, sheet.filteredTotal) - 1) / sheet.limit) * sheet.limit);
      if (lastOff !== sheet.offset) {
        sheet.offset = lastOff;
        loadSheet(true);
      }
    });
  }

  if ($('#sheetTable')) {
    $('#sheetTable').addEventListener('click', e => {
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

  function fillControls(force) {
    const d = st.latest; if (!d || $('#v-kontrol').hidden) return;
    const manual = d.mode === 'manual';
    $$('#modeSeg button').forEach(b => b.classList.toggle('on', b.dataset.m === d.mode));
    $('#manual').disabled = !manual;
    if (!active($('#m1'))) { $('#m1').value = d.motor1; $('#o1').textContent = d.motor1; }
    if (!active($('#m2'))) { $('#m2').value = d.motor2; $('#o2').textContent = d.motor2; }
    if (!active($('#r1'))) $('#r1').checked = d.relay1;
    if (!active($('#r2'))) $('#r2').checked = d.relay2;
    if (force || !st.cfgFilled) {
      const c = cfgOf(d);
      Object.keys(DEF).forEach(k => { if (!active($('#c-' + k))) $('#c-' + k).value = c[k]; });
      st.cfgFilled = true;
    }
  }

  $('#modeSeg').addEventListener('click', e => {
    const b = e.target.closest('button'); if (!b) return;
    const m = b.dataset.m;
    $$('#modeSeg button').forEach(x => x.classList.toggle('on', x === b));
    $('#manual').disabled = (m !== 'manual');
    const dm = $('#dashMode');
    if (dm) {
      dm.textContent = 'Mode: ' + (m === 'manual' ? 'Manual' : 'Otomatis');
      dm.className = 'chip' + (m === 'manual' ? ' warn' : '');
    }
    if (m === 'manual') sendCmd({ mode: 'manual', m1: +$('#m1').value, m2: +$('#m2').value, r1: +$('#r1').checked, r2: +$('#r2').checked }, 'Mode manual aktif');
    else sendCmd({ mode: 'auto' }, 'Mode otomatis aktif');
  });
  let deb = {};
  const debounce = (k, fn) => { clearTimeout(deb[k]); deb[k] = setTimeout(fn, 250); };
  ['m1', 'm2'].forEach((id, i) => $('#' + id).addEventListener('input', e => {
    $('#o' + (i + 1)).textContent = e.target.value;
    debounce(id, () => sendCmd({ [id]: +e.target.value }, 'Kecepatan diubah'));
  }));
  ['r1', 'r2'].forEach(id => $('#' + id).addEventListener('change', e => sendCmd({ [id]: +e.target.checked }, 'Relay diubah')));
  $('#cfgForm').addEventListener('submit', e => {
    e.preventDefault();
    const cfg = {};
    for (const k of Object.keys(DEF)) { const v = parseFloat($('#c-' + k).value); if (!isNaN(v)) cfg[k] = v; }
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
      const sStr = isOnline ? (d.sound_value != null ? `${d.sound_value} (${d.sound ? 'Ya' : 'Tidak'})` : (d.sound ? 'Ya' : 'Tidak')) : '–';
      const m1Str = isOnline && (d.motor1 || 0) > 0 ? `${d.motor1} PWM` : 'Mati';
      const m2Str = isOnline && (d.motor2 || 0) > 0 ? `${d.motor2} PWM` : 'Mati';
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
              <span class="dev-m-label">⚠️ Gas MQ-2</span>
              <span class="dev-m-val">${gStr}</span>
            </div>
            <div class="dev-metric-item">
              <span class="dev-m-label">💡 Cahaya LDR</span>
              <span class="dev-m-val">${lStr}</span>
            </div>
          </div>

          <div class="dev-acts">
            <span class="dev-act-pill ${(d.motor1 || 0) > 0 ? 'pwm-on' : ''}">🌀 Kipas 1: ${m1Str}</span>
            <span class="dev-act-pill ${(d.motor2 || 0) > 0 ? 'pwm-on' : ''}">🌀 Kipas 2: ${m2Str}</span>
            <span class="dev-act-pill ${d.relay1 ? 'on' : ''}">⚡ Relay 1: ${r1Str}</span>
            <span class="dev-act-pill ${d.relay2 ? 'on' : ''}">💡 Relay 2: ${r2Str}</span>
            <span class="dev-act-pill ${d.sound ? 'on' : ''}">🔊 Suara: ${sStr}</span>
          </div>

          <div class="dev-card-foot">
            <div class="dev-card-actions">
              <button type="button" class="btn primary" style="flex:1;" data-action="inspect" data-id="${esc(r.device_id)}">Pantau Detail ➔</button>
              <button type="button" class="btn" data-action="ctrl" data-id="${esc(r.device_id)}" title="Buka Kontrol Aktuator">⚙️ Kontrol</button>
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
      if (!res.ok) throw new Error((await res.json()).detail || res.status);
      toast(`Perangkat ${id} dihapus`);
      await loadDevices();
      await loadPairingTable();
    } catch (err) {
      toast('Gagal menghapus: ' + err.message, true);
    }
  }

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

      try {
        const resp = await fetch(apiUrl('/api/devices'), {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ device_id: devId, name: devName, location: devLoc, token: devToken })
        });
        if (!resp.ok) {
          const j = await resp.json();
          throw new Error(j.detail || resp.status);
        }
        const data = await resp.json();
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
    if (cur) cur.textContent = st.apiBase || 'Origin lokal (relatif /api)';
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
      if ($('#serverTestMsg')) $('#serverTestMsg').textContent = 'Kembali memakai origin lokal.';
      toast('Backend diarahkan ke origin lokal');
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
  setupDbAutoRefresh();
  route(); setConn(); setupExportEvents(); updateExport(); loadDevices(); connect(); loadNetwork();
  if (isExternalStaticHost() && !st.apiBase) {
    setTimeout(() => {
      toast('Atur URL Backend Cloudflare Tunnel lewat tombol 🌐 di kanan atas', true);
    }, 600);
  }
})();
