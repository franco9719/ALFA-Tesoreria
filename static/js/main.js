/* =============================================================================
 * ALFA-Tesorería · main.js
 * JavaScript compartido (antes duplicado/embebido en cada plantilla):
 *   1. Formateadores (Alfa.eur / Alfa.k / Alfa.esc) + alias legacy.
 *   2. Helpers de Fetch API (Alfa.postJSON / Alfa.getJSON).
 *   3. Selector de emojis global (EmojiPicker).
 *   4. Renderizadores de gráficos SVG (cashflow de barras + columnas de gasto).
 * Las plantillas lo cargan vía <script src> en base.html; las macros Jinja sólo
 * inyectan los datos y llaman a estas funciones globales.
 * ========================================================================== */
(function () {
  "use strict";

  /* ---------- 1. Formateadores ---------- */
  function eur(v) {
    return (v || 0).toLocaleString('es-ES', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + ' €';
  }
  function k(v) {
    if (Math.abs(v) >= 1000) return (v / 1000).toFixed(1).replace('.', ',') + 'k';
    return Math.round(v).toString();
  }
  function esc(s) {
    return (s == null ? '' : String(s)).replace(/[&<>"']/g,
      c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }
  function trunc(s, n) { s = String(s); return s.length > n ? s.slice(0, n - 1) + '…' : s; }

  /* ---------- 2. Fetch API ---------- */
  function postJSON(url, body) {
    return fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {})
    }).then(r => r.json());
  }
  function getJSON(url) { return fetch(url).then(r => r.json()); }

  const Alfa = { eur, k, esc, trunc, postJSON, getJSON };
  window.Alfa = Alfa;

  /* Alias legacy usados por scripts inline aún no migrados (modal drill / conciliación). */
  window._eur = eur;
  window._esc = esc;

  /* ---------- 3. Selector de emojis (popover global, sin dependencias) ---------- */
  window.EmojiPicker = (function () {
    const CATS = {
      'Caritas':  '😀 😃 😄 😁 😆 😅 😂 🤣 🙂 🙃 😉 😊 😇 🥰 😍 😘 😗 😋 😛 😜 🤪 🤨 🧐 🤓 😎 🥳 🤩 😏 😌 😔 😪 🤤 😴 😷 🤒 🤕 🤢 🤮 🥵 🥶 😶 😐 😑 😬 🙄 😯 😦 😮 😲 🥱 😵 🤐 🥴 🤥 🤫 🤭 😳 🥺 😢 😭 😤 😠 😡 🤬 🤯 😱 😨 😰 😥 😓 🤗 🤔'.split(/\s+/),
      'Gestos':   '👍 👎 👌 🤌 🤏 ✌️ 🤞 🤟 🤘 🤙 👈 👉 👆 👇 ☝️ ✋ 🤚 🖐️ 🖖 👋 🤝 🙏 ✍️ 💪 🦾 👏 🙌 👐 🤲 🫶 🫰 👀 🧠 🫀 👶 🧒 👦 👧 🧑 👨 👩 🧓 👴 👵 👮 🕵️ 💂 👷 🤴 👸 🦸 🦹 🧙 🧚 🧛 🧜 🧝 🎅 🤶'.split(/\s+/),
      'Finanzas': '💰 💵 💴 💶 💷 💸 💳 🪙 🏦 🏧 💹 📈 📉 📊 🧾 💲 ⚖️ 🤑 💎 🔑 🗝️ 📝 📅 🎯 🏷️ 🧮 💼 📁 📂 🗂️ 📌 📎 🔒 🔓 🔐 ✅ ❌ ⭐'.split(/\s+/),
      'Viajes':   '🚗 🚕 🚙 🚌 🚎 🏎️ 🚓 🚑 🚒 🚐 🛻 🚚 🚛 🚜 🏍️ 🛵 🚲 🛴 🛺 🚍 ✈️ 🛫 🚀 🚁 🛸 ⛵ 🚤 🛥️ 🚢 ⛴️ 🚆 🚄 🚅 🚉 🚇 🗺️ 🧳 🏖️ 🏝️ 🏜️ ⛰️ 🏔️ 🗻 🌋 🏕️ ⛺ 🏞️ 🛣️ 🛤️ ⛽ 🚦 🚥 🗽 🗼 🏰 ⛲'.split(/\s+/),
      'Casa':     '🏠 🏡 🏢 🏬 🏭 🏗️ 🏨 🏪 🏫 🏥 🏦 🛋️ 🛏️ 🚪 🪑 🚿 🛁 🧹 🧺 🧼 🧽 🪣 💡 🔌 🔋 🪫 📱 💻 ⌨️ 🖥️ 🖨️ 🖱️ 📷 📸 📺 📻 ☎️ 📞 🎮 🕹️ 📦 📚 📖 📓 ✏️ 🖊️ 🖋️ ✂️ 📐 📏 🔧 🔨 🪛 🪚 ⚙️ 🧰 🔩 🧲 🧴 🪥 🧯 🛒 🎁 🧸 🪟 🪞 🕯️ 🛗'.split(/\s+/),
      'Comida':   '🍏 🍎 🍐 🍊 🍋 🍌 🍉 🍇 🍓 🫐 🍒 🍑 🥭 🍍 🥥 🥝 🍅 🥑 🥦 🥕 🌽 🌶️ 🥔 🍠 🥐 🍞 🥖 🥨 🧀 🥚 🍳 🥞 🧇 🥓 🥩 🍗 🍖 🌭 🍔 🍟 🍕 🥪 🌮 🌯 🥗 🍝 🍜 🍲 🍣 🍱 🍛 🍚 🍙 🍢 🍡 🍧 🍨 🍦 🥧 🧁 🍰 🎂 🍮 🍭 🍬 🍫 🍿 🍩 🍪 🌰 🥜 🍯 🥛 ☕ 🍵 🧃 🥤 🧋 🍺 🍻 🍷 🥂 🥃 🍸 🍹 🍾'.split(/\s+/),
      'Actividad':'⚽ 🏀 🏈 ⚾ 🥎 🎾 🏐 🏉 🥏 🎱 🏓 🏸 🥅 🏒 🏑 🏏 ⛳ 🏹 🎣 🥊 🥋 ⛸️ 🥌 🎿 ⛷️ 🏂 🏋️ 🤼 🤸 ⛹️ 🤺 🤾 🏌️ 🏇 🧘 🏄 🏊 🚣 🧗 🚵 🚴 🏆 🥇 🥈 🥉 🏅 🎖️ 🎫 🎪 🎭 🎨 🎬 🎤 🎧 🎼 🎹 🥁 🎷 🎺 🎸 🎻 🎲 ♟️ 🎯 🎳 🎰 🧩 🎮'.split(/\s+/),
      'Símbolos': '❤️ 🧡 💛 💚 💙 💜 🖤 🤍 🤎 💔 ❣️ 💕 💞 💓 💗 💖 💘 💝 ✨ ⭐ 🌟 💫 ⚡ 🔥 💥 ☀️ 🌤️ ⛅ ☁️ 🌧️ ⛈️ 🌈 ❄️ ⛄ 💧 🌊 🎉 🎊 🎈 🔔 📣 ✅ ❌ ⭕ ❗ ❓ 💯 🆕 🔝 ♻️ ⚠️ 🚫 ✔️ ➕ ➖ ✖️ 💲 🔆 🌐'.split(/\s+/),
    };
    const TAB_ICON = { 'Caritas':'😀','Gestos':'👍','Finanzas':'💰','Viajes':'🚗','Casa':'🏠','Comida':'🍔','Actividad':'⚽','Símbolos':'❤️' };
    let pop, grid, tabsEl, input, trigger, curCat;

    function build() {
      pop = document.createElement('div');
      pop.id = 'emojiPop'; pop.className = 'emoji-pop'; pop.hidden = true;
      pop.innerHTML = '<div class="emoji-tabs"></div><div class="emoji-grid"></div>' +
        '<div class="emoji-foot"><button type="button" class="emoji-none">🚫 Sin emoji</button></div>';
      document.body.appendChild(pop);
      grid = pop.querySelector('.emoji-grid');
      tabsEl = pop.querySelector('.emoji-tabs');
      pop.querySelector('.emoji-none').addEventListener('click', () => pick(''));
      Object.keys(CATS).forEach(c => {
        const b = document.createElement('button');
        b.type = 'button'; b.className = 'emoji-tab'; b.textContent = TAB_ICON[c] || '•'; b.title = c;
        b.addEventListener('click', () => { curCat = c; setTab(); renderCat(c); });
        tabsEl.appendChild(b);
      });
    }
    function setTab() { [...tabsEl.children].forEach(b => b.classList.toggle('active', b.title === curCat)); }
    function renderCat(c) {
      grid.innerHTML = CATS[c].map(e => '<button type="button" class="emoji-cell" title="' + e + '">' + e + '</button>').join('');
      grid.querySelectorAll('.emoji-cell').forEach(b => b.addEventListener('click', () => pick(b.textContent)));
      grid.scrollTop = 0;
    }
    function position(btn) {
      const r = btn.getBoundingClientRect();
      const w = 300, h = 332;
      let left = r.left, top = r.bottom + 6;
      if (left + w > window.innerWidth - 8) left = window.innerWidth - w - 8;
      if (left < 8) left = 8;
      if (top + h > window.innerHeight - 8) top = r.top - h - 6;
      if (top < 8) top = 8;
      pop.style.left = left + 'px'; pop.style.top = top + 'px';
    }
    function open(btn) {
      if (!pop) build();
      trigger = btn;
      input = btn.closest('.emoji-field').querySelector('.emoji-input');
      if (!curCat) curCat = Object.keys(CATS)[0];
      position(btn);
      pop.hidden = false;
      requestAnimationFrame(() => pop.classList.add('open'));
      setTab(); renderCat(curCat);
    }
    function pick(emoji) {
      if (input) input.value = emoji;
      if (trigger) { const cur = trigger.querySelector('.emoji-current'); if (cur) cur.textContent = emoji; }
      close();
    }
    function close() { if (!pop) return; pop.classList.remove('open'); setTimeout(() => { if (pop) pop.hidden = true; }, 140); }

    document.addEventListener('click', e => {
      if (pop && !pop.hidden && !pop.contains(e.target) && !e.target.closest('.emoji-field')) close();
    });
    document.addEventListener('keydown', e => { if (e.key === 'Escape' && pop && !pop.hidden) close(); });
    return { open, close };
  })();

  /* ---------- 4a. Gráfico de barras agrupadas (flujo de caja, Cuentas) ---------- */
  function _cfBar(x, base, w, h, fill, op, title) {
    if (h < 0) h = 0;
    return '<rect x="' + x + '" y="' + (base - h).toFixed(1) + '" width="' + w.toFixed(1) +
      '" height="' + h.toFixed(1) + '" rx="2" fill="' + fill + '" opacity="' + op + '">' +
      '<title>' + title + '</title></rect>';
  }
  window.renderCashflowChart = function (d) {
    const svg = document.getElementById('cfChart');
    if (!svg) return;
    const W = 760, H = 300, padL = 54, padR = 16, padT = 18, padB = 36;
    const pw = W - padL - padR, ph = H - padT - padB, base = padT + ph;
    const serie = d.serie, comp = d.serie_compare;
    let maxV = 0;
    serie.forEach(m => { maxV = Math.max(maxV, m.ingresos, m.gastos); });
    if (comp) comp.forEach(m => { maxV = Math.max(maxV, m.ingresos, m.gastos); });
    if (maxV <= 0) maxV = 1000;
    maxV *= 1.1;
    const slot = pw / 12, bw = slot * 0.30, ig = slot * 0.07;
    const hy = v => v / maxV * ph;

    let s = '<defs>' +
      '<pattern id="hatchIng" patternUnits="userSpaceOnUse" width="6" height="6" patternTransform="rotate(45)">' +
        '<rect width="6" height="6" fill="#bbf7d0"/><line x1="0" y1="0" x2="0" y2="6" stroke="#16a34a" stroke-width="2.5"/></pattern>' +
      '<pattern id="hatchGas" patternUnits="userSpaceOnUse" width="6" height="6" patternTransform="rotate(45)">' +
        '<rect width="6" height="6" fill="#fecaca"/><line x1="0" y1="0" x2="0" y2="6" stroke="#dc2626" stroke-width="2.5"/></pattern>' +
      '</defs>';
    for (let g = 0; g <= 4; g++) {
      const val = maxV * g / 4, yy = base - hy(val);
      s += '<line x1="' + padL + '" y1="' + yy + '" x2="' + (W - padR) + '" y2="' + yy + '" stroke="#eef2f7"/>';
      s += '<text x="' + (padL - 8) + '" y="' + (yy + 3) + '" text-anchor="end" class="cf-axis">' + Alfa.k(val) + '</text>';
    }
    const firstFut = serie.findIndex(m => m.es_futuro);
    if (firstFut > 0) {
      const fx = padL + slot * firstFut;
      s += '<line x1="' + fx + '" y1="' + padT + '" x2="' + fx + '" y2="' + base + '" stroke="#cbd5e1" stroke-dasharray="3 3"/>';
      s += '<text x="' + (fx + 4) + '" y="' + (padT + 10) + '" class="cf-axis" fill="#94a3b8">previsto →</text>';
    }
    serie.forEach((m, i) => {
      const gc = padL + slot * (i + 0.5);
      const ingX = gc - bw - ig / 2, gasX = gc + ig / 2;
      const sel = d.mes && m.mes === d.mes;
      const dim = d.mes && m.mes !== d.mes;
      const opMain = dim ? 0.22 : 1, opComp = dim ? 0.15 : 0.45;
      if (sel) s += '<rect x="' + (padL + slot * i).toFixed(1) + '" y="' + padT + '" width="' + slot.toFixed(1) + '" height="' + ph + '" fill="#eff6ff"/>';
      if (comp) {
        const cm = comp[i];
        s += _cfBar(ingX - 3, base, bw + 6, hy(cm.ingresos), '#cbd5e1', opComp, d.compare + ' · ' + cm.nombre + ' · Ingresos ' + Alfa.eur(cm.ingresos));
        s += _cfBar(gasX - 3, base, bw + 6, hy(cm.gastos), '#cbd5e1', opComp, d.compare + ' · ' + cm.nombre + ' · Gastos ' + Alfa.eur(cm.gastos));
      }
      const fut = m.es_futuro, tag = fut ? ' (previsto)' : '';
      s += _cfBar(ingX, base, bw, hy(m.ingresos), fut ? 'url(#hatchIng)' : '#16a34a', opMain, d.year + ' · ' + m.nombre + ' · Ingresos ' + Alfa.eur(m.ingresos) + tag);
      s += _cfBar(gasX, base, bw, hy(m.gastos), fut ? 'url(#hatchGas)' : '#dc2626', opMain, d.year + ' · ' + m.nombre + ' · Gastos ' + Alfa.eur(m.gastos) + tag);
      s += '<text x="' + gc + '" y="' + (H - 12) + '" text-anchor="middle" class="cf-axis' + (sel ? ' cf-axis-sel' : '') + '">' + m.nombre + '</text>';
    });
    s += '<line x1="' + padL + '" y1="' + base + '" x2="' + (W - padR) + '" y2="' + base + '" stroke="#e2e8f0"/>';
    svg.innerHTML = s;

    const leg = document.getElementById('cfLegend');
    if (leg) {
      let lh = '<span class="cf-leg-item"><span class="cf-leg-sw" style="background:#16a34a"></span>Ingresos</span>' +
               '<span class="cf-leg-item"><span class="cf-leg-sw" style="background:#dc2626"></span>Gastos</span>' +
               '<span class="cf-leg-item"><span class="cf-leg-sw hatch"></span>Previsto</span>';
      if (comp) lh += '<span class="cf-leg-item"><span class="cf-leg-sw" style="background:#cbd5e1"></span>' + d.compare + ' (comparativa)</span>';
      leg.innerHTML = lh;
    }
  };

  /* ---------- 4b. Gasto por tag (Forecast) — adaptativo ----------
     En contenedores anchos pinta un RANKING de barras horizontales (nombres
     completos a la izquierda, aprovecha el ancho); en estrechos mantiene las
     columnas verticales clásicas. Reusa clases .fc-col + data-tag + onclick
     para que el filtrado de tabla siga funcionando igual. */
  let __fcFilter = null;
  let __fcLastSegs = null;
  function _fcPrep(segmentos) {
    let data = (segmentos || []).filter(d => d.amount > 0);
    if (!data.length) return { data: [], total: 0 };
    const TOPN = 8;
    if (data.length > TOPN) {
      const rest = data.slice(TOPN);
      data = data.slice(0, TOPN).concat([{ tag_id: null, name: 'Otros', color: '#cbd5e1', amount: rest.reduce((s, d) => s + d.amount, 0) }]);
    }
    const total = (segmentos || []).reduce((s, d) => s + d.amount, 0) || 1;
    return { data, total };
  }
  function _fcColRect(d, attrs) {
    const click = d.tag_id != null ? ' onclick="fcFilterByTag(' + d.tag_id + ')"' : '';
    return '<rect class="fc-col' + (d.tag_id != null ? ' clickable' : '') + '" data-tag="'
      + (d.tag_id == null ? '' : d.tag_id) + '" ' + attrs + ' fill="' + d.color + '"' + click + '></rect>';
  }
  function _fcRenderVertical(svg, data, total) {
    const W = 540, H = 210, padT = 16, padB = 46, padL = 8, padR = 8;
    const ph = H - padT - padB, base = padT + ph, pw = W - padL - padR;
    const maxV = Math.max(...data.map(d => d.amount)) * 1.16;
    const n = data.length, slot = pw / n, bw = Math.min(slot * 0.6, 50);
    svg.setAttribute('viewBox', '0 0 ' + W + ' ' + H);
    let s = '';
    data.forEach((d, i) => {
      const x = padL + slot * i + (slot - bw) / 2, h = d.amount / maxV * ph, pct = (d.amount / total * 100).toFixed(0);
      s += _fcColRect(d, 'x="' + x.toFixed(1) + '" y="' + (base - h).toFixed(1) + '" width="' + bw.toFixed(1)
        + '" height="' + Math.max(h, 1).toFixed(1) + '" rx="4"').replace('></rect>',
        '><title>' + Alfa.esc(d.name) + ' · ' + Alfa.eur(d.amount) + ' · ' + pct + '%</title></rect>');
      s += '<text x="' + (x + bw / 2).toFixed(1) + '" y="' + (base - h - 5).toFixed(1) + '" text-anchor="middle" class="fc-col-val">' + Alfa.k(d.amount) + '</text>';
      s += '<text x="' + (x + bw / 2).toFixed(1) + '" y="' + (base + 15) + '" text-anchor="middle" class="fc-col-lbl">' + Alfa.esc(Alfa.trunc(d.name, 9)) + '</text>';
      s += '<text x="' + (x + bw / 2).toFixed(1) + '" y="' + (base + 28) + '" text-anchor="middle" class="fc-col-pct">' + pct + '%</text>';
    });
    s += '<line x1="' + padL + '" y1="' + base + '" x2="' + (W - padR) + '" y2="' + base + '" stroke="#e2e8f0"/>';
    svg.innerHTML = s;
  }
  function _fcRenderHorizontal(svg, data, total) {
    const W = 540, padT = 8, padR = 8, labelW = 132, valueW = 58, rowH = 30, barH = 15;
    const trackX0 = labelW, trackX1 = W - padR - valueW, trackW = trackX1 - trackX0;
    const n = data.length, H = padT * 2 + n * rowH;
    const maxV = Math.max(...data.map(d => d.amount)) || 1;
    svg.setAttribute('viewBox', '0 0 ' + W + ' ' + H);
    let s = '';
    data.forEach((d, i) => {
      const cy = padT + i * rowH + rowH / 2;
      const pct = (d.amount / total * 100).toFixed(0);
      const barW = Math.max(d.amount / maxV * trackW, 2);
      // pista de fondo
      s += '<rect x="' + trackX0 + '" y="' + (cy - barH / 2).toFixed(1) + '" width="' + trackW
        + '" height="' + barH + '" rx="4" fill="#f1f5f9"/>';
      // nombre completo a la izquierda
      s += '<text x="' + (labelW - 8) + '" y="' + cy.toFixed(1) + '" text-anchor="end" dominant-baseline="middle" class="fc-col-lbl">'
        + Alfa.esc(Alfa.trunc(d.name, 18)) + '</text>';
      // barra
      s += _fcColRect(d, 'x="' + trackX0 + '" y="' + (cy - barH / 2).toFixed(1) + '" width="' + barW.toFixed(1)
        + '" height="' + barH + '" rx="4"').replace('></rect>',
        '><title>' + Alfa.esc(d.name) + ' · ' + Alfa.eur(d.amount) + ' · ' + pct + '%</title></rect>');
      // importe al final de la fila + pct
      s += '<text x="' + (W - padR) + '" y="' + (cy - 1).toFixed(1) + '" text-anchor="end" dominant-baseline="middle" class="fc-col-val">' + Alfa.k(d.amount) + '</text>';
      s += '<text x="' + (W - padR) + '" y="' + (cy + 10).toFixed(1) + '" text-anchor="end" dominant-baseline="middle" class="fc-col-pct">' + pct + '%</text>';
    });
    svg.innerHTML = s;
  }
  window.fcRenderCols = function (segmentos) {
    const svg = document.getElementById('fcColsSvg');
    if (!svg) return;
    if (segmentos) __fcLastSegs = segmentos;
    const { data, total } = _fcPrep(__fcLastSegs);
    if (!data.length) {
      svg.setAttribute('viewBox', '0 0 540 210');
      svg.innerHTML = '<text x="270" y="105" text-anchor="middle" class="cf-axis">Sin gastos este mes</text>';
      return;
    }
    // Ancho real renderizado: si el contenedor es ancho, ranking horizontal.
    const wpx = svg.clientWidth || svg.parentElement.clientWidth || 0;
    if (wpx === 0) {
      // Aún sin layout (render inline): reintenta tras el primer frame.
      requestAnimationFrame(function () { window.fcRenderCols(null); });
      _fcRenderVertical(svg, data, total);
      return;
    }
    if (wpx >= 520) _fcRenderHorizontal(svg, data, total);
    else _fcRenderVertical(svg, data, total);
  };
  // Re-render adaptativo al cambiar el tamaño de ventana (debounced).
  let __fcResizeT = null;
  window.addEventListener('resize', function () {
    if (!__fcLastSegs) return;
    clearTimeout(__fcResizeT);
    __fcResizeT = setTimeout(function () { window.fcRenderCols(null); }, 180);
  });
  window.fcFilterByTag = function (tagId) {
    const table = document.querySelector('.fc-table-readonly');
    if (!table) return;
    if (__fcFilter === tagId) { window.fcClearFilter(); return; }
    __fcFilter = tagId;
    table.classList.add('fc-dim-mode');
    table.querySelectorAll('tbody tr.fc-row-hl').forEach(tr => tr.classList.remove('fc-row-hl'));
    table.querySelectorAll('[data-acordeon="gas-' + tagId + '"],[data-parent="gas-' + tagId + '"]').forEach(tr => {
      tr.classList.add('fc-row-hl'); tr.classList.remove('fc-collapsed');
    });
    document.querySelectorAll('.fc-col').forEach(el => {
      const on = el.dataset.tag == tagId;
      el.classList.toggle('active', on); el.classList.toggle('dim', !on);
    });
    const hint = document.getElementById('fcDonutHint');
    const segs = window.__FC_DONUT__ || [];
    const name = (segs.find(d => d.tag_id == tagId) || {}).name || '';
    if (hint) { document.getElementById('fcDonutHintName').textContent = name; hint.hidden = false; }
    const target = table.querySelector('[data-acordeon="gas-' + tagId + '"]');
    if (target) target.scrollIntoView({ behavior: 'smooth', block: 'center' });
  };
  window.fcClearFilter = function () {
    __fcFilter = null;
    const table = document.querySelector('.fc-table-readonly');
    if (table) {
      table.classList.remove('fc-dim-mode');
      table.querySelectorAll('tbody tr.fc-row-hl').forEach(tr => tr.classList.remove('fc-row-hl'));
    }
    document.querySelectorAll('.fc-col').forEach(el => el.classList.remove('active', 'dim'));
    const hint = document.getElementById('fcDonutHint');
    if (hint) hint.hidden = true;
  };
})();
