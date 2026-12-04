'use strict';

/* Progressive dashboard layer: it consumes the snapshot already fetched by app.js. */
(() => {
  const $ = (selector, root = document) => root.querySelector(selector);
  const escapeHtml = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
  const bytes = (value) => Number.isFinite(value) ? `${(value / 1073741824).toLocaleString('de-DE', {maximumFractionDigits: 1})} GiB` : 'unbekannt';
  const stamp = (value) => value ? new Date(value).toLocaleString('de-DE', {day:'2-digit', month:'2-digit', hour:'2-digit', minute:'2-digit'}) : 'Zeitpunkt unbekannt';
  const metric = (device, name) => device.metrics?.[name] || {value:null, stale:false, observed_at:null, source:null};
  const valueText = (entry, unit = '', digits = 1) => entry.value == null ? 'unbekannt' : `${Number(entry.value).toLocaleString('de-DE', {maximumFractionDigits:digits})}${unit}${entry.stale ? ' · veraltet' : ''}`;
  const stateName = {online:'Online', offline:'Offline', pending:'Wartet auf Bindung', thermal_hold:'Thermischer Halt', unknown:'Ungeprüft', suspended:'Abfrage pausiert'};
  let snapshot = null;
  let selectedIds = [];
  let historyAbort = null;
  let historyGeneration = 0;
  let pickerQueued = false;
  let pickerSignature = '';

  function ensureSurface() {
    if ($('#telemetry-lens')) return;
    const anchor = $('.fleet');
    const surface = document.createElement('section');
    surface.id = 'telemetry-lens';
    surface.className = 'telemetry-lens';
    surface.setAttribute('aria-labelledby', 'telemetry-title');
    surface.innerHTML = `<div class="lens-heading"><div><h2 id="telemetry-title">Fleet-Status</h2><p>Zustand und Leistung deiner Flotte</p></div><button type="button" class="secondary snapshot-button" id="snapshot-download">Snapshot sichern</button></div><div class="signal-grid" id="signal-grid"></div><details class="global-details"><summary>Modell- und Speicherstand einordnen</summary><p id="global-details-copy">Unbestätigte globale Modellwerte werden erst nach einer aktuellen Verwaltungsmeldung eingeordnet.</p></details><details class="history-shell"><summary>Verlauf vergleichen <span>bis zu drei Geräte</span></summary><div class="history-inner"><div class="history-heading"><div><h3>Verlauf vergleichen</h3><p id="history-note">Leere Abschnitte sind fehlende oder veraltete Messwerte, keine Nullwerte.</p></div><div class="history-controls"><label>Messwert <select id="history-metric"><option value="temperature_c">Temperatur</option><option value="cpu_percent">CPU</option><option value="memory_used_bytes">RAM belegt</option><option value="battery_percent">Akku</option><option value="live_tokens_per_second">Live Token/s</option><option value="last_request_tokens_per_second">Letzte Anfrage Token/s</option></select></label><label>Zeitraum <select id="history-hours"><option value="1">1 Stunde</option><option value="6">6 Stunden</option><option value="24" selected>24 Stunden</option></select></label><button type="button" class="secondary" id="history-load">Verlauf laden</button></div></div><div class="history-picker" id="history-picker"></div><div class="history-stage" id="history-stage" aria-live="polite">Wähle ein verfügbares Gerät und lade einen Verlauf.</div></div></details>`;
    anchor.before(surface);
    $('#snapshot-download').addEventListener('click', downloadSnapshot);
    $('#history-load').addEventListener('click', loadHistory);
    $('#history-metric').addEventListener('change', () => invalidateHistory('Messwert geändert. Verlauf erneut laden.'));
    $('#history-hours').addEventListener('change', () => invalidateHistory('Zeitraum geändert. Verlauf erneut laden.'));
  }

  function managerLabel() {
    const state = $('#manage-state')?.textContent?.trim();
    return state === 'Gestoppt' ? 'Verwalteter Verbund gestoppt' : state || 'Verwaltung wird geprüft';
  }

  function renderSignals() {
    const devices = snapshot?.devices || [];
    const enrolled = devices.filter((device) => device.state !== 'pending');
    const bound = enrolled.length;
    const online = enrolled.filter((device) => device.state === 'online').length;
    const reserved = enrolled.filter((device) => device.reservation?.state && device.reservation.state !== 'none').length;
    const collector = snapshot?.collector?.state === 'ok' ? 'Daten aktuell' : snapshot?.collector?.state === 'degraded' ? 'Daten eingeschränkt' : 'Daten werden aufgebaut';
    const memory = snapshot?.model_memory || {};
    const memoryState = memory.planner_policy_budget_bytes == null ? 'Planungsrahmen unbekannt' : `${bytes(memory.planner_policy_budget_bytes)} vor Modell/KV`;
    const storage = snapshot?.internal_storage || {};
    const storageState = storage.available_bytes == null || storage.total_bytes == null ? 'unbekannt' : `${bytes(storage.available_bytes)} frei / ${bytes(storage.total_bytes)}`;
    $('#signal-grid').innerHTML = [
      ['Geräte eingerichtet', `${bound}`, `${online} online · ${reserved} reserviert`],
      ['Noch einzurichten', `${devices.length - bound}`, 'Platzhalter bleiben eingeklappt'],
      ['Verwaltung', managerLabel(), 'Modellstart bleibt eine bewusste Aktion'],
      ['Planungsrahmen RAM', memoryState, `${memory.planner_policy_basis === 'active_coordinator' ? 'aktuelle Rollen' : 'konservative Worker-Rolle'} · ${(memory.eligible_device_ids || []).length} bestätigt${memory.partial ? ' · Teilpool' : ''}`],
      ['Gerätespeicher', storageState, `${(storage.included_device_ids || []).length} online & frisch${storage.partial ? ' · Teilstand' : ''} · SD: unbekannt`],
      ['Snapshot', collector, `Erzeugt ${stamp(snapshot?.generated_at)}`]
    ].map(([label, strong, note]) => `<article><span>${escapeHtml(label)}</span><strong>${escapeHtml(strong)}</strong><small>${escapeHtml(note)}</small></article>`).join('');
    const detail = $('#global-details-copy');
    if (detail) detail.textContent = `${managerLabel()}. ${memory.usable_bytes == null ? 'Freier System-RAM nach Reserve unbekannt.' : `Teilpool: ${bytes(memory.usable_bytes)} freier System-RAM nach Reserve.`} ${memory.planner_policy_budget_bytes == null ? 'Planungsrahmen unbekannt.' : `Planungsrahmen vor Modell- und KV-Kosten: ${bytes(memory.planner_policy_budget_bytes)}.`} Die konkrete Modellplanung bleibt maßgeblich.`;
  }

  function reservation(device) {
    const r = device.reservation || {};
    if (!r.state || r.state === 'none') return 'Keine Reservierung gemeldet';
    const reason = r.reason ? ` · ${r.reason}` : '';
    return r.state === 'uncertain' ? `Reservierung ungeklärt${reason}` : `Reserviert${reason}`;
  }

  function sourceAge(device) {
    const candidates = Object.values(device.metrics || {}).map((entry) => entry?.observed_at).filter(Boolean).sort();
    return candidates.length ? stamp(candidates.at(-1)) : stamp(device.last_seen_at);
  }

  function ramText(entry) {
    if (entry.value == null) return 'unbekannt';
    return `${bytes(entry.value)}${entry.stale ? ` · veraltet · Stand ${stamp(entry.observed_at)}` : ''}`;
  }

  function storageText(entry) {
    if (entry.value == null) return 'unbekannt';
    return `${bytes(entry.value)}${entry.stale ? ` · veraltet · Stand ${stamp(entry.observed_at)}` : ''}`;
  }

  function renderDeviceFacts() {
    for (const device of snapshot?.devices || []) {
      const card = [...document.querySelectorAll('.device')].find((element) => element.querySelector('.detail-toggle')?.dataset.device === device.id);
      if (!card) continue;
      card.querySelector('.device-facts')?.remove();
      const available = metric(device, 'memory_available_bytes');
      const total = metric(device, 'memory_total_bytes');
      const storageAvailable = metric(device, 'storage_available_bytes');
      const storageTotal = metric(device, 'storage_total_bytes');
      const storageUsed = metric(device, 'storage_used_bytes');
      const cpu = metric(device, 'cpu_percent');
      const temp = metric(device, 'temperature_c');
      const battery = metric(device, 'battery_percent');
      const model = metric(device, 'loaded_model');
      const knownRam = Number.isFinite(available.value) && Number.isFinite(total.value) && total.value > 0 && !available.stale && !total.stale;
      const fill = knownRam ? Math.max(0, Math.min(100, available.value / total.value * 100)) : 0;
      const knownStorage = Number.isFinite(storageAvailable.value) && Number.isFinite(storageTotal.value) && Number.isFinite(storageUsed.value) && storageTotal.value > 0 && !storageAvailable.stale && !storageTotal.stale && !storageUsed.stale;
      const storageFill = knownStorage ? Math.max(0, Math.min(100, storageUsed.value / storageTotal.value * 100)) : 0;
      const fact = document.createElement('div');
      fact.className = 'device-facts';
      fact.innerHTML = `<div class="capacity-facts"><div class="ram-fact"><span>RAM verfügbar</span><strong>${escapeHtml(ramText(available))} <small>/ ${escapeHtml(ramText(total))}</small></strong><div class="mini-meter ${knownRam ? '' : 'unknown'}" role="img" aria-label="${knownRam ? `${bytes(available.value)} von ${bytes(total.value)} System-RAM verfügbar` : 'Verfügbarer System-RAM unbekannt'}"><i style="inline-size:${fill}%"></i></div></div><div class="ram-fact storage-fact"><span>Interner Speicher frei</span><strong>${escapeHtml(storageText(storageAvailable))} <small>/ ${escapeHtml(storageText(storageTotal))}</small></strong><div class="mini-meter ${knownStorage ? '' : 'unknown'}" role="img" aria-label="${knownStorage ? `${bytes(storageUsed.value)} von ${bytes(storageTotal.value)} internem Speicher belegt` : 'Interner Speicher unbekannt'}"><i style="inline-size:${storageFill}%"></i></div><small>Belegt: ${escapeHtml(storageText(storageUsed))} · SD: unbekannt</small></div></div><dl><div><dt>CPU</dt><dd>${escapeHtml(valueText(cpu, ' %'))}</dd></div><div><dt>Temp.</dt><dd>${escapeHtml(valueText(temp, ' °C'))}</dd></div><div><dt>Akku</dt><dd>${escapeHtml(valueText(battery, ' %'))}</dd></div><div><dt>Quelle</dt><dd>${escapeHtml(sourceAge(device))}</dd></div></dl><p><b>${escapeHtml(stateName[device.state] || 'Unbekannt')}</b> · ${escapeHtml(reservation(device))}<br><span>Modell: ${escapeHtml(model.value || (device.runtime?.inference_state === 'idle' ? 'bekannt im Leerlauf, nicht bestätigt' : 'nicht bestätigt'))}</span></p>`;
      card.querySelector('.device-summary')?.after(fact);
    }
  }

  function renderPicker() {
    const picker = $('#history-picker');
    const devices = (snapshot?.devices || []).filter((device) => device.state !== 'pending');
    selectedIds = selectedIds.filter((id) => devices.some((device) => device.id === id));
    const signature = JSON.stringify(devices.map((device) => [device.id, device.display_name, device.state, selectedIds.includes(device.id)]));
    if (signature === pickerSignature) return;
    if (picker.contains(document.activeElement)) {
      pickerQueued = true;
      return;
    }
    pickerQueued = false;
    pickerSignature = signature;
    picker.innerHTML = devices.length ? devices.map((device) => `<label><input type="checkbox" value="${escapeHtml(device.id)}" ${selectedIds.includes(device.id) ? 'checked' : ''}> <span>${escapeHtml(device.display_name || device.id)}</span><small>${escapeHtml(stateName[device.state] || 'Unbekannt')}</small></label>`).join('') : '<span class="empty">Keine eingeschriebenen Geräte im Snapshot.</span>';
    picker.querySelectorAll('input').forEach((input) => input.addEventListener('change', () => {
      const values = [...picker.querySelectorAll('input:checked')].map((box) => box.value);
      if (values.length > 3) { input.checked = false; $('#history-note').textContent = 'Es können höchstens drei Geräte gleichzeitig verglichen werden.'; return; }
      selectedIds = values;
      pickerSignature = '';
      invalidateHistory();
      $('#history-note').textContent = values.length ? `${values.length} Gerät${values.length === 1 ? '' : 'e'} ausgewählt. Abruf bleibt auf diese Auswahl begrenzt.` : 'Bis zu drei Geräte auswählen. Leere Abschnitte sind fehlende oder veraltete Messwerte, keine Nullwerte.';
    }));
    picker.addEventListener('focusout', () => {
      if (!pickerQueued) return;
      setTimeout(() => { if (!picker.contains(document.activeElement)) renderPicker(); }, 0);
    });
  }

  function invalidateHistory(message = '') {
    historyGeneration += 1;
    historyAbort?.abort();
    if (message) $('#history-stage').textContent = message;
  }

  function safeSnapshot(data) {
    const cleanMetric = (entry) => ({value:entry?.value ?? null, observed_at:entry?.observed_at ?? null, source:entry?.source ?? null, stale:Boolean(entry?.stale)});
    return {schema_version:data?.schema_version ?? null, generated_at:data?.generated_at ?? null, collector:{state:data?.collector?.state ?? null,last_success_at:data?.collector?.last_success_at ?? null}, devices:(data?.devices || []).map((device) => ({id:device.id,display_name:device.display_name,hardware_model:device.hardware_model,state:device.state,last_seen_at:device.last_seen_at,reservation:{state:device.reservation?.state ?? null,reason:device.reservation?.reason ?? null},connectivity:device.connectivity || {},metrics:Object.fromEntries(Object.entries(device.metrics || {}).map(([name, entry]) => [name, cleanMetric(entry)]))})),model_memory:data?.model_memory || null};
  }

  function downloadSnapshot() {
    if (!snapshot) return;
    const payload = JSON.stringify(safeSnapshot(snapshot), null, 2);
    const blob = new Blob([payload], {type:'application/json'});
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = `phone-cluster-snapshot-${(snapshot.generated_at || 'unknown').replace(/[:.]/g, '-')}.json`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 0);
  }

  function path(points, width, height) {
    const known = points.filter((point) => Number.isFinite(point.value) && point.observed_at);
    if (!known.length) return {d:'', min:null, max:null};
    const times = known.map((point) => Date.parse(point.observed_at));
    const values = known.map((point) => point.value);
    const min = Math.min(...values), max = Math.max(...values), span = max - min || 1;
    const first = Math.min(...times), duration = Math.max(...times) - first || 1;
    let d = '', active = false;
    points.forEach((point) => {
      if (!Number.isFinite(point.value) || !point.observed_at) { active = false; return; }
      const x = ((Date.parse(point.observed_at) - first) / duration) * width;
      const y = height - ((point.value - min) / span) * height;
      d += `${active ? ' L' : 'M'}${x.toFixed(1)} ${y.toFixed(1)}`;
      active = true;
    });
    return {d, min, max};
  }

  function unitLabel(unit) {
    return ({celsius:'°C', percent:'%', bytes:'GiB', tokens_per_second:'Token/s'})[unit] || unit || 'Einheit unbekannt';
  }

  async function loadHistory() {
    if (!selectedIds.length) { $('#history-stage').textContent = 'Wähle mindestens ein Gerät für den Vergleich.'; return; }
    historyAbort?.abort();
    historyAbort = new AbortController();
    const generation = ++historyGeneration;
    const requestIds = [...selectedIds];
    const metricName = $('#history-metric').value;
    const hours = $('#history-hours').value;
    const requestNames = new Map((snapshot?.devices || []).map((device) => [device.id, device.display_name || device.id]));
    const stage = $('#history-stage');
    stage.textContent = 'Verläufe werden aus dem gecachten Verlauf geladen …';
    try {
      const series = await Promise.all(requestIds.map(async (id) => {
        const response = await fetch(`/api/history?device=${encodeURIComponent(id)}&metric=${encodeURIComponent(metricName)}&hours=${encodeURIComponent(hours)}`, {cache:'no-store', signal:historyAbort.signal});
        if (!response.ok) throw new Error('history');
        return response.json();
      }));
      if (generation !== historyGeneration) return;
      stage.innerHTML = series.map((history, index) => {
        const line = path(history.points || [], 640, 128);
        const name = requestNames.get(requestIds[index]) || requestIds[index];
        const known = (history.points || []).filter((point) => Number.isFinite(point.value) && point.observed_at);
        if (!line.d) return `<article class="chart-empty"><strong>${escapeHtml(name)}</strong><span>Keine Messpunkte für diesen Zeitraum. Der Zwischenspeicher kann nach einem Neustart leer sein.</span></article>`;
        const first = stamp(known.at(0)?.observed_at), last = stamp(known.at(-1)?.observed_at);
        const unit = unitLabel(history.unit);
        const range = unit === 'GiB' ? `${bytes(line.min)}–${bytes(line.max)}` : `${Number(line.min).toLocaleString('de-DE',{maximumFractionDigits:2})}–${Number(line.max).toLocaleString('de-DE',{maximumFractionDigits:2})} ${unit}`;
        return `<article class="chart"><header><strong>${escapeHtml(name)}</strong><span>${escapeHtml(range)}</span></header><p>Erfasster Ausschnitt ${escapeHtml(first)}–${escapeHtml(last)} · ${escapeHtml(unit)}</p><svg viewBox="0 0 640 128" role="img" aria-label="${escapeHtml(name)} ${escapeHtml(metricName)} Verlauf"><path class="chart-guide" d="M0 64H640"></path><path class="chart-line chart-line-${index}" d="${line.d}"></path></svg></article>`;
      }).join('');
    } catch (error) {
      if (error.name !== 'AbortError' && generation === historyGeneration) stage.textContent = 'Verlauf konnte nicht geladen werden. Die vorhandene Übersicht bleibt unverändert.';
    }
  }

  document.addEventListener('visibilitychange', () => { if (document.hidden) invalidateHistory(); });
  document.addEventListener('phone-cluster:snapshot', (event) => {
    snapshot = event.detail;
    ensureSurface();
    renderSignals();
    renderDeviceFacts();
    renderPicker();
  });
})();
