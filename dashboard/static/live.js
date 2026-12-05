/* Live adapter between the design (index.html, window.ClusterDashboard) and the
   phone-cluster backend. Three jobs:
     1. poll GET /api/ui/snapshot and hand it to the page,
     2. carry actions out: chat as a token stream, console, everything else as POST,
     3. replace values the design would derive on its own (sample shares, assumed
        timings, estimated power) with what the backend actually reported, or
        with a dash where nothing was measured.
   The design file itself is not edited for any of this. */
(function () {
  'use strict';
  var api = window.ClusterDashboard;
  if (!api || !api._ui) return;
  var ui = api._ui;
  var POLL_MS = 5000;
  var last = null;          // last backend snapshot, as received
  var lastOk = '';
  var chatAbort = null;
  var pollTimer = null;
  var notice = '';
  var noticeUntil = 0;

  var de = function (v, digits) {
    return Number(v).toLocaleString('de-DE', { minimumFractionDigits: digits || 0, maximumFractionDigits: digits || 0 });
  };
  var gib = function (bytes) { return bytes / 1073741824; };
  var STRATEGY = { least: 'schnellste freie Kopie', rr: 'reihum', eco: 'Akku schonen' };
  var stamp = function () { return new Date().toLocaleTimeString('de-DE'); };
  var rawNode = function (id) {
    return last && (last.nodes || []).filter(function (n) { return n.id === id; })[0];
  };
  /* Names. The backend keys every phone by its registry id ("Phone06"); the operator may give
     each one a name ("Galaxy M13"). The page shows the name everywhere, and anything the page
     sends back is translated to the registry id again. */
  var toLabel = {};
  var toId = {};
  function relabel(data) {
    toLabel = {};
    toId = {};
    (data.nodes || []).forEach(function (n) { if (n.label && n.label !== n.id) { toLabel[n.id] = n.label; toId[n.label] = n.id; } });
    var ids = Object.keys(toLabel).sort(function (a, b) { return b.length - a.length; });
    if (!ids.length) return data;
    var pattern = new RegExp('(^|[^A-Za-z0-9_])(' + ids.map(function (x) { return x.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }).join('|') + ')(?![A-Za-z0-9_])', 'g');
    var name = function (id) { return toLabel[id] || id; };
    var text = function (s) { return typeof s === 'string' ? s.replace(pattern, function (m, before, id) { return before + toLabel[id]; }) : s; };
    var keys = function (o) { var out = {}; Object.keys(o || {}).forEach(function (k) { out[name(k)] = o[k]; }); return out; };
    data.nodes.forEach(function (n) { n.id = name(n.id); });
    (data.models || []).forEach(function (m) {
      m.hosts = (m.hosts || []).map(name);
      (m.split || []).forEach(function (part) { part.id = name(part.id); });
      if (m.copyRates) m.copyRates = keys(m.copyRates);
    });
    var llm = data.llm || {};
    (llm.requests || []).forEach(function (q) { q.route = (q.route || []).map(name); });
    (llm.library || []).forEach(function (b) { b.fit = text(b.fit); });
    if (data.lb) {
      if (data.lb.shares) data.lb.shares = keys(data.lb.shares);
      (data.lb.copies || []).forEach(function (c) { c.id = name(c.id); });
    }
    if (data.mesh && data.mesh.latency) {
      var latency = {};
      Object.keys(data.mesh.latency).forEach(function (k) { latency[k.split('|').map(name).join('|')] = data.mesh.latency[k]; });
      data.mesh.latency = latency;
    }
    (data.programs || []).forEach(function (p) { p.hosts = (p.hosts || []).map(name); });
    (data.containers || []).forEach(function (c) { c.hosts = (c.hosts || []).map(name); c.logs = (c.logs || []).map(text); });
    (data.tasks || []).forEach(function (t) { t.title = text(t.title); t.target = text(t.target); });
    (data.alerts || []).forEach(function (a) { a.text = text(a.text); });
    if (data.live && data.live.copies) (data.live.copies.members || []).forEach(function (m) { m.id = name(m.id); });
    return data;
  }

  var footer = function () {
    if (notice && Date.now() < noticeUntil) return notice;
    var live = (last && last.live) || {};
    if (live.collector && live.collector !== 'ok') return 'Datensammler meldet „' + live.collector + '“ · letzter Abruf ' + lastOk;
    return 'Live-Daten vom Cluster · letzter Abruf ' + lastOk;
  };
  var say = function (text) {
    notice = text;
    noticeUntil = Date.now() + 12000;
    api.setStatus(text);
  };

  /* ---------- 1  Daten holen ---------- */
  function poll() {
    if (api.isPaused() || document.hidden) return;
    fetch('/api/ui/snapshot', { headers: { Accept: 'application/json' }, cache: 'no-store' })
      .then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
      .then(function (data) {
        last = relabel(data);
        lastOk = stamp();
        api.replace(data);
        api.setStatus(footer());
      })
      .catch(function (e) {
        api.setStatus('Keine Verbindung zum Cluster (' + e.message + ')' + (lastOk ? ' · Stand von ' + lastOk : '') + ' · neuer Versuch läuft');
      });
  }

  /* ---------- 2  Aktionen ---------- */
  function clusterFacts() {
    if (!last) return '';
    var nodes = last.nodes || [];
    var up = nodes.filter(function (n) { return !n.down; });
    var lines = ['Stand ' + stamp() + '. ' + up.length + ' von ' + nodes.length + ' Handys erreichbar.'];
    nodes.forEach(function (n) {
      lines.push(n.id + ' (' + n.model + '): ' + (n.down ? 'offline' : 'CPU ' + Math.round(n.cpu || 0) + ' %, ' + (n.ramGb || '?') + ' GB RAM, ' +
        (n.tempC != null ? Math.round(n.tempC) + ' °C, ' : '') + (n.battery != null ? 'Akku ' + Math.round(n.battery) + ' %' : '') +
        (n.roles && n.roles.length ? ', ' + n.roles.join('/') : '')));
    });
    var copies = false;
    (last.models || []).forEach(function (m) {
      var where = m.kind === 'copies' ? 'je eine ganze Kopie auf ' + m.hosts.join(', ') : m.mode === 'shared' ? 'Schichten verteilt über ' + m.hosts.join(', ') : 'einzeln auf ' + m.hosts[0];
      var speed = !m.tokPerSec ? '' : m.rateKind === 'copies_sum' ? ', alle Kopien zusammen ' + de(m.tokPerSec, 1) + ' Tokens/s' : ', zuletzt ' + de(m.tokPerSec, 1) + ' Tokens/s';
      lines.push('Geladenes Modell: ' + m.name + ' (' + m.meta + '), ' + where + speed + '.');
      if (m.kind === 'copies') copies = true;
    });
    var lb = last.lb || {};
    lines.push(copies
      ? 'Anfragen werden auf die Kopien verteilt, Strategie „' + (STRATEGY[lb.strategy] || lb.strategy) + '“; jede Kopie bearbeitet eine Anfrage zur Zeit' + (lb.queue ? ', ' + lb.queue + ' warten' : '') + '.'
      : 'Verteilt wird erst, wenn ein Modell als Kopien auf mehreren Handys läuft („Geteilt“); bis dahin gehen alle Anfragen an ein Handy.');
    return lines.join('\n');
  }

  function chat(p) {
    var model = last && (last.models || []).filter(function (m) { return m.id === p.model; })[0];
    var fail = function (text) {
      setTimeout(function () { api.pushToken(text, false); api.pushToken('', true, 'error'); }, 0);
    };
    if (!model || !model.hosts || !model.hosts[0]) { fail('Kein Modell geladen.'); return; }
    var limit = Math.min(512, Math.max(1, Math.round(Number(p.maxTokens) || 256)));
    if (model.context) limit = Math.min(limit, Math.max(64, Math.floor(model.context / 2)));
    var messages = [];
    if (p.preset === 'status' || p.preset === 'lb') {
      messages.push({ role: 'system', content: 'Du bist der Assistent eines Clusters aus Smartphones. Antworte auf Deutsch und nur anhand dieser Messdaten, erfinde nichts dazu.\n' + clusterFacts() });
    }
    messages.push({ role: 'user', content: String(p.text || '').slice(0, 8000) });
    var body = { device_id: toId[model.hosts[0]] || model.hosts[0], messages: messages, max_tokens: limit };
    if (typeof p.temperature === 'number' && isFinite(p.temperature)) body.temperature = Math.min(2, Math.max(0, p.temperature));
    var ctl = new AbortController();
    chatAbort = ctl;
    var finished = false;
    var finish = function (status) {
      if (finished) return;
      finished = true;
      if (chatAbort === ctl) chatAbort = null;
      api.pushToken('', true, status);
      setTimeout(poll, 400);
    };
    fetch('/api/chat', { method: 'POST', headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' }, body: JSON.stringify(body), signal: ctl.signal })
      .then(function (r) {
        if (!r.ok) {
          var why = { 409: 'Das Modell ist gerade belegt oder nicht bereit.', 400: 'Die Anfrage wurde abgelehnt.', 502: 'Das Handy hat nicht geantwortet.', 503: 'Keine Modellkopie ist frei oder erreichbar.', 504: 'Zeitüberschreitung beim Handy.' }[r.status] || ('Fehler ' + r.status);
          api.pushToken(why, false);
          finish('error');
          return null;
        }
        // The rule "Schnelle Weiche" may have sent the question to the other running model; say so in the answer.
        var routed = r.headers.get('X-Cluster-Route');
        var answered = r.headers.get('X-Cluster-Model');
        if (routed && answered && answered !== p.model) {
          api.pushToken('[Schnelle Weiche: ' + (routed.indexOf('simple') === 0 ? 'einfache Frage, es antwortet das kleine Modell ' : 'es antwortet das große Modell ') + answered.replace(/\.gguf$/, '') + ']\n\n', false);
        }
        var reader = r.body.getReader();
        var decoder = new TextDecoder();
        var buffer = '';
        var pump = function () {
          return reader.read().then(function (step) {
            if (step.done) { finish('error'); return null; }
            buffer += decoder.decode(step.value, { stream: true });
            var parts = buffer.split('\n\n');
            buffer = parts.pop();
            for (var i = 0; i < parts.length; i++) {
              var line = parts[i].trim();
              if (line.indexOf('data: ') !== 0) continue;
              var event;
              try { event = JSON.parse(line.slice(6)); } catch (e) { continue; }
              if (typeof event.delta === 'string') api.pushToken(event.delta, false);
              else if (event.done) { finish('done'); return null; }
              else if (event.error) { api.pushToken('\n[Abbruch: ' + event.error + ']', false); finish('error'); return null; }
            }
            return pump();
          });
        };
        return pump();
      })
      .catch(function (e) {
        if (e && e.name === 'AbortError') finish('stopped');
        else { api.pushToken('\n[Verbindung getrennt]', false); finish('error'); }
      });
  }

  function post(type, payload) {
    if (/^device\./.test(type) && toId[payload.id]) payload = Object.assign({}, payload, { id: toId[payload.id] });
    if (type === 'container.migrate') payload = Object.assign({}, payload, { from: toId[payload.from] || payload.from, to: toId[payload.to] || payload.to });
    if (type === 'app.install' && toId[payload.target]) payload = Object.assign({}, payload, { target: toId[payload.target] });
    if (type === 'shell.run' && Array.isArray(payload.targets)) payload = Object.assign({}, payload, { targets: payload.targets.map(function (t) { return toId[t] || t; }) });
    fetch('/api/ui/action', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ type: type, payload: payload }) })
      .then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
      .then(function (messages) {
        (Array.isArray(messages) ? messages : []).forEach(function (m) {
          if (m && m.type === 'notice') say(String(m.text || ''));
          else {
            if (m && m.type === 'shell.output' && toLabel[m.host]) m.host = toLabel[m.host];
            api.receive(m);
          }
        });
        setTimeout(poll, 300);
      })
      .catch(function (e) {
        if (type === 'shell.run') api.pushShell('', 'Befehl nicht ausgeführt (' + e.message + ')', true);
        say('Aktion nicht ausgeführt (' + e.message + ')');
        setTimeout(poll, 300);
      });
  }

  api.onAction(function (type, payload) {
    if (type === 'llm.prompt') chat(payload || {});
    else if (type === 'llm.stop') { if (chatAbort) chatAbort.abort(); }
    else post(type, payload || {});
  });

  /* ---------- 3  Gemessenes statt Abgeleitetem ---------- */
  var HEAL_STEPS = [
    'Das Handy antwortet nicht mehr auf WLAN-ADB oder die Statusabfrage',
    'Der Planer nimmt es aus neuen Modellverbünden',
    'Der Wiederverbinder sucht den neuen Debugging-Port und startet den Worker',
    'Es meldet sich zurück und steht wieder bereit'
  ];

  function refine(v) {
    var live = last.live || {};
    var nodes = last.nodes || [];
    var models = last.models || [];
    var requests = (last.llm && last.llm.requests) || [];
    var accent = v.accent || '#C5F45A';

    /* Kennzahlen */
    var m0 = models[0];
    if (!models.length) v.kpi.tokFoot = 'kein Modell geladen';
    else if (models.length === 1) {
      v.kpi.tokFoot = m0.name + ' · ' + (m0.rateKind === 'live' ? 'läuft gerade' : m0.rateKind === 'last_request' ? 'letzte Anfrage ' + (m0.rateAt || '') : m0.rateKind === 'copies_sum' ? 'alle Kopien zusammen' : 'noch nicht gemessen');
      if (!m0.tokPerSec) v.kpi.tok = '–';
    }
    var lb = last.lb || {};
    v.kpi.rps = lb.rps ? de(lb.rps, lb.rps < 10 ? 2 : 0) : '0';
    v.kpi.rpsFoot = lb.latencyMs ? 'Ø Antwort ' + de(lb.latencyMs / 1000, 1) + ' s' : requests[0] ? 'letzte Anfrage ' + requests[0].time : 'noch keine Anfrage';

    /* Freier Arbeitsspeicher: Summe über die erreichbaren Handys und der größte einzelne Block,
       denn ein ganzes Modell muss auf ein Handy passen. */
    var freeSum = 0;
    var totalSum = 0;
    var roomiest = null;
    nodes.forEach(function (n) {
      if (n.down || typeof n.ramFreeGb !== 'number') return;
      freeSum += n.ramFreeGb;
      totalSum += n.ramGb || 0;
      if (!roomiest || n.ramFreeGb > roomiest.ramFreeGb) roomiest = n;
    });
    v.kpi.ramFree = roomiest ? de(freeSum, 1) : '–';
    v.kpi.ramTotal = roomiest ? de(totalSum, 0) : '–';
    v.kpi.ramFoot = roomiest ? 'größter Block ' + de(roomiest.ramFreeGb, 1) + ' GB · ' + roomiest.id : 'wird gemessen';
    v.lb.rps = v.kpi.rps;
    v.lb.lat = lb.latencyMs ? de(lb.latencyMs, 0) : '–';

    /* Anteile je Gerät: wer die Anfragen tatsächlich angenommen hat. Laufen Kopien,
       zählt der Verteiler selbst (letzte Minute); sonst die letzten Anfragen. */
    var served = {};
    var total = 0;
    if (lb.shares) Object.keys(lb.shares).forEach(function (id) { served[id] = lb.shares[id]; total += lb.shares[id]; });
    else requests.forEach(function (q) { var head = (q.route || [])[0]; if (head) { served[head] = (served[head] || 0) + 1; total += 1; } });
    v.lbRows = nodes.map(function (n) {
      var count = served[n.id] || 0;
      if (n.down) return { id: n.id, w: '0%', c: accent, share: 'offline', fg: '#FFB15C' };
      if (!total) return { id: n.id, w: '0%', c: accent, share: '–', fg: '#8E9AB0' };
      return { id: n.id, w: Math.round(count / total * 100) + '%', c: accent, share: Math.round(count / total * 100) + ' %', fg: count ? '#EEF2F8' : '#8E9AB0' };
    });

    /* Ausgewähltes Gerät */
    var raw = rawNode(v.sel.id);
    if (raw) {
      if (!Array.isArray(raw.cores)) v.sel.cores = [];
      var power = raw.charging === true ? 'am Netz' : raw.charging === false ? 'Akku' : 'Stromquelle unbekannt';
      v.sel.batText = raw.battery == null ? 'unbekannt' : Math.round(raw.battery) + ' % · ' + power + (typeof raw.watt === 'number' && !raw.down ? ' · ' + de(raw.watt, 1) + ' W' : '');
      if (raw.battery == null) v.sel.batW = '0%';
      if (raw.tempC == null) { v.sel.tempText = 'unbekannt'; v.sel.tempW = '0%'; }
      v.sel.roles = (raw.roles || []).map(function (t) { return { t: t }; }).concat(raw.shareGb ? [{ t: 'Interner Speicher ' + raw.shareGb + ' GB' }] : []);
      var failover = (last.rules || []).filter(function (r) { return r.id === 'failover'; })[0];
      v.sel.healNote = failover && failover.on ? 'Bei Ausfall wird neu verbunden und der Worker wieder gestartet' : 'Selbstheilung ist aus – ein ausgefallenes Handy bleibt weg';
    }
    v.nodes.forEach(function (n) {
      var r = rawNode(n.id);
      if (!r) return;
      if (r.tempC == null) n.temp = '–';
      if (r.battery == null) n.bat = '–';
      if (r.cpu == null && !r.down) { n.cpuText = '–'; n.fillH = '0%'; }
    });
    if (raw && raw.cpu == null) v.sel.cpu = '–';
    var measured = nodes.filter(function (n) { return !n.down && n.cpu != null; });
    if (!measured.length) { v.kpi.cpu = '–'; v.kpi.cpuFoot = 'erste Messung läuft'; }
    else if (measured.length < nodes.filter(function (n) { return !n.down; }).length) {
      v.kpi.cpu = Math.round(measured.reduce(function (a, n) { return a + n.cpu; }, 0) / measured.length);
    }

    /* Modelle */
    v.models.forEach(function (m, i) {
      var r = models[i];
      if (!r) return;
      if (!r.tokPerSec) m.tok = '–';
      if (r.ramGb == null) m.ram = '–';
      if (r.kind === 'copies') m.place = r.hosts.length + (r.hosts.length === 1 ? ' Kopie: ' : ' Kopien: ') + r.hosts.join(', ');
      if (!r.confirmed) m.place = m.place + (r.kind === 'copies' ? ' · wird geprüft' : ' · zuletzt bestätigt');
    });
    var mem = live.modelMemory || {};
    v.llmSub = typeof mem.usable_bytes === 'number'
      ? de(gib(mem.usable_bytes), 1) + ' GB RAM frei für Modelle' + (typeof mem.total_bytes === 'number' ? ' von ' + de(gib(mem.total_bytes), 0) + ' GB im Verbund' : '') +
        (typeof mem.used_bytes === 'number' ? ' · ' + de(gib(mem.used_bytes), 1) + ' GB von Modellprozessen belegt' : '') + (mem.partial ? ' · Teilpool' : '')
      : 'Freier Arbeitsspeicher für Modelle wird ermittelt';

    /* Speicher */
    (v.store.vols || []).forEach(function (vol, i) {
      var r = (last.volumes || [])[i];
      if (r) vol.info = de(r.gb, 0) + ' GB' + (/^Modelle/.test(r.name) ? ' · auf ' + r.copies + (r.copies === 1 ? ' Gerät' : ' Geräten') : '');
    });

    /* Kommunikation */
    var mesh = last.mesh || {};
    v.comm.rate = typeof mesh.msgRate === 'number' ? de(mesh.msgRate, 0) : '–';
    v.comm.mbit = typeof mesh.mbit === 'number' ? de(mesh.mbit, mesh.mbit < 10 ? 1 : 0) : '–';
    v.busRate = v.comm.rate;
    v.comm.rows = (mesh.rows || []).map(function (k) { return { name: k.name, role: k.role, value: k.value, fg: k.on ? '#C9D1DE' : '#8E9AB0' }; });
    v.meshCols.forEach(function (c, i) { c.n = String(i + 1); });
    v.meshRows.forEach(function (r, i) { r.n = String(i + 1); });

    /* Meldungen: beschreiben, was der Betrieb wirklich tut */
    v.health.items.forEach(function (item) {
      var id = String(item.text).split(' ')[0];
      var r = rawNode(id);
      if (!r) return;
      if (/schont den Akku$/.test(item.text)) {
        item.text = id + ': Akku schwach';
        item.sub = Math.round(r.battery) + ' % · ' + (r.charging === true ? 'lädt' : r.charging === false ? 'hängt nicht am Strom' : 'Stromquelle unbekannt') +
          ((r.roles || []).indexOf('Akkuschutz') >= 0 ? ' · bekommt keinen Modellanteil, bis es wieder lädt' : '');
      } else if (/ist heiß und gedrosselt$/.test(item.text)) {
        item.text = id + ' ist zu warm';
        item.sub = (r.tempC != null ? Math.round(r.tempC) + ' °C · ' : '') + 'bekommt keinen Modellanteil, bis es abgekühlt ist';
      }
    });

    /* LLM-Studio: der tatsächliche Weg einer Anfrage */
    var st = v.studio;
    var picked = models.filter(function (m) { return st.pipeSub && st.pipeSub.indexOf(m.name) === 0; })[0] || m0;
    if (picked) {
      var keep = st.stages;
      var mark = function (i, row) {
        var old = keep[Math.min(i, keep.length - 1)] || {};
        return { n: i + 1, title: row.title, sub: row.sub, ms: row.ms || '', bg: old.bg, ring: old.ring, dot: old.dot, dotFg: old.dotFg };
      };
      var whole = picked.kind === 'copies';
      var rows = [
        { title: 'Eingang', sub: whole ? 'Dashboard auf dem Steuerrechner nimmt die Anfrage an' : 'Dashboard auf dem Steuerrechner prüft Gerät und Reservierung' },
        whole ? { title: 'Verteiler', sub: 'wählt eine Kopie: ' + (STRATEGY[lb.strategy] || lb.strategy || '–') + (lb.queue ? ' · ' + lb.queue + ' warten' : '') }
          : { title: 'Koordinator', sub: picked.hosts[0] + ' nimmt die Anfrage an' }
      ];
      var split = whole ? [] : picked.split || [];
      var rates = picked.copyRates || {};
      picked.hosts.forEach(function (id) {
        var part = split.filter(function (s) { return s.id === id; })[0];
        var node = rawNode(id);
        var what = whole ? 'ganze Kopie · ' + (rates[id] ? de(rates[id], 1) + ' Tok/s gemessen' : 'noch nicht gemessen') : part ? 'Schichten ' + part.from + '–' + part.to : 'Schichtaufteilung nicht bestätigt';
        rows.push({ title: id + (node ? ' · ' + node.model : ''), sub: node && node.down ? 'offline' : what });
      });
      rows.push({ title: 'Antwort', sub: 'Token-Strom zurück an den Leitstand', ms: picked.tokPerSec && !whole ? Math.round(1000 / picked.tokPerSec) + ' ms/Tok' : '' });
      /* Farbzustände der Vorlage beibehalten: gleiche Zahl an Stufen (2 + Geräte + 1) */
      st.stages = rows.map(function (row, i) { return mark(i, row); });
      st.split = split.length
        ? split.map(function (s, i) { return { grow: Math.max(1, s.count), c: 'rgba(134,182,255,' + (i % 2 ? 0.55 : 0.9) + ')', label: s.id + ' · ' + s.count }; })
        : picked.hosts.map(function (id, i) { return whole ? { grow: 1, c: 'rgba(134,182,255,' + (i % 2 ? 0.55 : 0.9) + ')', label: id + ' · alle' } : { grow: 1, c: 'rgba(134,182,255,0.35)', label: id + ' · ?' }; });
    }
    st.lib.forEach(function (b, i) {
      var r = ((last.llm && last.llm.library) || [])[i];
      if (r && r.state === 'loading') b.chip = r.phase === 'stopping' ? 'wird entladen' : 'lädt';
      if (r && r.fit && r.state !== 'loaded') b.meta = r.fit;
    });

    /* Automatik */
    var allWatt = nodes.length && nodes.every(function (n) { return typeof n.watt === 'number'; });
    if (!allWatt) v.auto.heat.watt = '–';
    v.auto.heat.rows.forEach(function (row) {
      var r = rawNode(row.id);
      if (!r || r.down) return;
      if (r.tempC == null) row.temp = '–';
      row.batText = r.battery == null ? 'unbekannt' : Math.round(r.battery) + ' % · ' + (r.charging === true ? 'Netz' : r.charging === false ? 'Akku' : '?');
      if (r.battery == null) row.batW = '0%';
    });
    v.auto.sched.jobs.forEach(function (job, i) {
      var r = (last.schedule || [])[i];
      if (r) job.next = (r.on ? (r.nextText || 'geplant') : 'pausiert') + (r.target ? ' · ' + r.target : '');
    });
    if (!last.heal) v.auto.heal.steps.forEach(function (step, i) { step.sub = HEAL_STEPS[i] || step.sub; });
  }

  var original = ui.renderVals.bind(ui);
  ui.renderVals = function () {
    var v = original();
    if (!last) { v.llmSub = 'Warte auf Daten vom Cluster …'; if (v.comm) v.comm.rows = []; v.kpi.ramFree = '–'; v.kpi.ramTotal = '–'; v.kpi.ramFoot = 'wird gemessen'; return v; }
    try { refine(v); } catch (e) { if (window.console) console.warn('[live] Aufbereitung übersprungen', e); }
    return v;
  };

  api.setMock(false);
  api.setStatus('Warte auf Daten vom Cluster …');
  poll();
  pollTimer = setInterval(poll, POLL_MS);
  document.addEventListener('visibilitychange', function () { if (!document.hidden) poll(); });
})();
