// Beispiel-Backend für das Smartphone-Cluster-Dashboard.
// Zeigt den Vertrag zwischen Oberfläche und Server an einem lauffähigen Minimalfall:
// Snapshot liefern, Aktionen annehmen, Aufgaben fortschreiben, Konsolen-Ausgabe zurückgeben.
// Keine Abhängigkeiten, Node 18 oder neuer.
//
//   node server.example.mjs          ->  http://localhost:8787
//
// Die Geräte-Werte hier sind gewürfelt. Im echten Projekt kommen an genau
// diesen Stellen die Daten aus dem Cluster (Agent auf jedem Gerät, Docker-API,
// LLM-Server, herdr …).
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const PORT = Number(process.env.PORT) || 8787;
const state = JSON.parse(fs.readFileSync(path.join(here, 'snapshot.example.json'), 'utf8'));
const clock = () => new Date().toLocaleTimeString('de-DE');
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

// Die Seite mit eingeschalteter Anbindung ausliefern (mock: false).
const page = fs.readFileSync(path.join(here, 'index.html'), 'utf8').replace(
  '<body>',
  "<body>\n<script>window.CLUSTER_DASHBOARD = { mock: false, snapshotUrl: '/api/snapshot', actionUrl: '/api/action', pollMs: 1000 };</script>"
);

// Messwerte fortschreiben – hier stünde die echte Abfrage der Geräte.
setInterval(() => {
  state.tick += 1;
  state.nodes.forEach((n) => {
    if (n.down) { n.cpu = 0; return; }
    n.cpu = clamp(n.cpu + (Math.random() - 0.5) * 16, 3, 97);
    n.cores = n.cores.map((c) => clamp(c + (n.cpu - c) * 0.4 + (Math.random() - 0.5) * 30, 2, 100));
    n.tempC = n.tempC + (29 + n.cpu * 0.2 - n.tempC) * 0.3;
    n.watt = 1.2 + n.cpu * 0.055;
  });
  state.lb.rps = clamp(state.lb.rps + (Math.random() - 0.5) * 8, 10, 90);
  state.containers.forEach((c) => { if (c.running) c.cpu = clamp(c.cpu + (Math.random() - 0.5) * 6, 1, 70); });
  const up = state.nodes.filter((n) => !n.down && !n.solo);
  if (up.length > 1) {
    const a = up[Math.floor(Math.random() * up.length)];
    const b = up.filter((n) => n !== a)[Math.floor(Math.random() * (up.length - 1))];
    state.mesh.flights = [[a.id, b.id]];
    state.mesh.recent = [{ from: a.id, to: b.id, what: 'Heartbeat', time: clock() }, ...state.mesh.recent].slice(0, 6);
  }
}, 1000);

const herdr = (dir, text) => {
  state.herdr.feed = [{ dir, text, time: clock() }, ...state.herdr.feed].slice(0, 5);
};

// --- Aufgaben: alles, was länger dauert, steht als Eintrag in state.tasks -----------------
let taskNo = 100;
const addTask = (t) => {
  const task = { id: 't-' + (++taskNo), time: clock().slice(0, 5), title: '', target: '', status: 'ok', progress: 100, step: '', ref: '', ...t };
  state.tasks = [task, ...state.tasks].slice(0, 12);
  return task;
};
// Lässt eine Aufgabe in Schritten laufen und ruft am Ende done() auf – hier stünde die echte Arbeit.
const runTask = (task, steps, done) => {
  const timer = setInterval(() => {
    if (task.status !== 'running') { clearInterval(timer); return; } // abgebrochen
    task.progress = Math.min(100, task.progress + 10);
    task.step = steps[Math.min(steps.length - 1, Math.floor(task.progress / 100 * steps.length))];
    if (task.progress >= 100) { clearInterval(timer); task.status = 'ok'; task.step = ''; done(); }
  }, 400);
};
const pool = () => state.nodes.filter((n) => !n.down && !n.solo);
const ctrLog = (c, text) => { c.logs = [...(c.logs || []), clock() + ' ' + text].slice(-8); };

// Jede Bedienhandlung der Oberfläche kommt hier an: { type, payload }.
// Die Rückgabe (optional) ist eine Server-Nachricht, die die Oberfläche sofort verarbeitet.
function handleAction(type, p) {
  const node = state.nodes.find((n) => n.id === p.id);
  switch (type) {
    case 'lb.setStrategy': state.lb.strategy = p.strategy; break;
    case 'rule.toggle': { const r = state.rules.find((x) => x.id === p.id); if (r) r.on = p.on; break; }
    case 'schedule.toggle': { const j = state.schedule.find((x) => x.id === p.id); if (j) j.on = p.on; break; }
    case 'container.toggle': { const c = state.containers.find((x) => x.id === p.id); if (c) { c.running = p.on; c.cpu = p.on ? 8 : 0; } break; }
    case 'device.setMode': if (node) node.solo = p.mode === 'solo'; break;
    case 'model.setMode': {
      const m = state.models.find((x) => x.id === p.id);
      if (m) { m.mode = p.mode; m.hosts = p.mode === 'shared' ? m.alt.sharedHosts : [m.alt.soloHost]; m.tokPerSec = p.mode === 'shared' ? m.alt.tokShared : m.alt.tokSolo; }
      break;
    }
    case 'model.load': { const b = state.llm.library.find((x) => x.id === p.id); if (b) { b.state = 'loading'; b.progress = 50; setTimeout(() => { b.state = 'loaded'; b.progress = 100; }, 3000); } break; }
    case 'model.unload': {
      const b = state.llm.library.find((x) => x.id === p.id);
      if (b) b.state = 'available';
      state.models = state.models.filter((x) => x.id !== p.id);
      break;
    }
    case 'discovery.accept': {
      const d = state.discovery.pending;
      if (d) {
        state.nodes.push({ id: d.id, model: d.model, ramGb: d.ramGb, ramUsed: 0.2, cpu: 10, cores: [10, 10, 10, 10, 10, 10, 10, 10], tempC: 31, battery: 80, charging: true, shareGb: d.shareGb, shareUsed: 0.02, roles: ['Neu dabei'], solo: p.mode === 'solo', down: false, throttled: false, lowPower: false, watt: 1.8 });
        state.discovery = { pending: null, note: d.id + ' ist dabei · Suche läuft weiter', canRescan: false };
        herdr('out', d.id + ' (' + d.model + ') aufgenommen');
      }
      break;
    }
    case 'discovery.dismiss': state.discovery = { pending: null, note: 'Gerät ignoriert · Suche läuft weiter', canRescan: true }; break;
    case 'discovery.rescan': state.discovery = { pending: null, note: 'Suche läuft …', canRescan: false }; break;
    case 'herdr.send':
      herdr('out', p.text);
      setTimeout(() => herdr('in', 'Empfangen: ' + p.text), 800);
      break;
    case 'device.failTest':
      if (node) {
        // Ablauf der Selbstheilung: phase 1–4, danach 5 = fertig. notes[] sind die Texte der vier Schritte.
        node.down = true;
        state.heal = { id: node.id, phase: 1, auto: true, notes: [node.id + ' antwortet nicht mehr · ' + clock(), '', '', ''] };
        setTimeout(() => { state.heal.phase = 2; state.heal.notes[1] = 'Anfragen laufen über die übrigen Geräte'; }, 1500);
        setTimeout(() => { state.heal.phase = 3; state.heal.notes[2] = 'Dienste auf einem freien Gerät neu gestartet'; }, 3000);
        setTimeout(() => { state.heal.phase = 4; node.down = false; state.heal.notes[3] = node.id + ' ist wieder da'; }, 5000);
        setTimeout(() => { state.heal.phase = 5; }, 6500);
      }
      break;
    case 'llm.prompt':
      // Hier das echte Modell fragen. Für Token-für-Token-Ausgabe einen WebSocket nehmen und
      // je Stück { type: 'llm.token', text } senden, am Ende { type: 'llm.token', done: true }.
      return { type: 'llm.token', text: 'Antwort vom Beispiel-Server auf: „' + p.text + '“ (Modell ' + p.model + ', Temperatur ' + p.temperature + ').', done: true };
    case 'llm.stop': break;

    // ---------- Apps: Dienste und Programme wie auf einem PC-Cluster ----------
    case 'app.install': {
      const app = state.catalog.find((x) => x.id === p.id);
      if (!app || app.state !== 'available') break;
      app.state = 'installing';
      const program = app.kind === 'program';
      const task = addTask({ title: app.name + (program ? ' installieren' : ' einrichten'), target: program ? 'alle Geräte' : p.target, status: 'running', progress: 0, ref: app.id });
      runTask(task, program ? ['Pakete laden', 'installieren'] : ['Image laden', 'Container anlegen', 'Dienst starten'], () => {
        app.state = 'installed';
        if (program) return;
        // Ziel: das gewünschte Gerät oder die Geräte mit dem meisten freien Arbeitsspeicher
        const free = (n) => n.ramGb * (1 - n.ramUsed);
        const hosts = p.target && p.target !== 'auto' ? [p.target] : [];
        pool().sort((a, b) => free(b) - free(a)).forEach((n) => { if (hosts.length < (p.replicas || 1) && !hosts.includes(n.id)) hosts.push(n.id); });
        state.containers.push({ id: app.id, name: app.id, image: app.source, hosts, running: true, cpu: 5, ramMb: app.ramMb, port: app.port, replicas: hosts.length, autostart: true, update: false, appId: app.id, busy: '', logs: [clock() + ' gestartet auf ' + hosts.join(', ')] });
        task.target = hosts.join(' · ');
        task.ref = app.id;
        herdr('out', app.name + ' eingerichtet auf ' + hosts.join(', '));
      });
      break;
    }
    case 'app.remove': {
      const app = state.catalog.find((x) => x.id === p.id);
      if (!app) break;
      app.state = 'available';
      state.containers = state.containers.filter((c) => c.appId !== app.id);
      addTask({ title: app.name + ' entfernt', target: 'alle Geräte', ref: app.id });
      break;
    }
    case 'container.remove': {
      const c = state.containers.find((x) => x.id === p.id);
      if (!c) break;
      state.containers = state.containers.filter((x) => x !== c);
      const app = state.catalog.find((x) => x.id === c.appId);
      if (app) app.state = 'available';
      addTask({ title: c.name + ' entfernt', target: c.hosts.join(' · ') });
      break;
    }
    case 'container.restart': {
      const c = state.containers.find((x) => x.id === p.id);
      if (!c || c.busy) break;
      c.busy = 'startet neu';
      runTask(addTask({ title: c.name + ' neu starten', target: c.hosts.join(' · '), status: 'running', progress: 0, ref: c.id }), ['anhalten', 'starten'], () => { c.busy = ''; c.running = true; ctrLog(c, 'neu gestartet'); });
      break;
    }
    case 'container.scale': {
      const c = state.containers.find((x) => x.id === p.id);
      if (!c) break;
      const want = clamp(Number(p.replicas) || 1, 1, 8);
      pool().forEach((n) => { if (c.hosts.length < want && !c.hosts.includes(n.id)) c.hosts.push(n.id); });
      c.hosts = c.hosts.slice(0, want);
      c.replicas = c.hosts.length;
      ctrLog(c, 'skaliert auf ' + c.hosts.length + ' Replikate');
      addTask({ title: c.name + ' auf ' + c.hosts.length + ' Replikate skaliert', target: c.hosts.join(' · '), ref: c.id });
      break;
    }
    case 'container.migrate': {
      const c = state.containers.find((x) => x.id === p.id);
      if (!c || c.busy || !c.hosts.includes(p.from) || c.hosts.includes(p.to)) break;
      c.busy = 'zieht um';
      runTask(addTask({ title: c.name + ' umziehen', target: p.from + ' → ' + p.to, status: 'running', progress: 0, ref: c.id }), ['Abbild übertragen', 'auf ' + p.to + ' starten', 'Verkehr umschalten'], () => {
        c.hosts = c.hosts.map((h) => (h === p.from ? p.to : h));
        c.busy = '';
        ctrLog(c, 'läuft jetzt auf ' + p.to);
      });
      break;
    }
    case 'container.update': {
      const c = state.containers.find((x) => x.id === p.id);
      if (!c || c.busy) break;
      c.busy = 'Update';
      // Rollend: ein Replikat nach dem anderen, damit der Dienst erreichbar bleibt.
      runTask(addTask({ title: c.name + ' aktualisieren', target: c.hosts.join(' · '), status: 'running', progress: 0, ref: c.id }), c.hosts.map((h, i) => 'Replikat ' + (i + 1) + ' von ' + c.hosts.length), () => { c.busy = ''; c.update = false; ctrLog(c, 'Update fertig'); });
      break;
    }
    case 'container.autostart': { const c = state.containers.find((x) => x.id === p.id); if (c) c.autostart = !!p.on; break; }
    case 'task.abort': {
      const t = state.tasks.find((x) => x.id === p.id);
      if (!t || t.status !== 'running') break;
      t.status = 'aborted';
      t.step = '';
      const app = state.catalog.find((x) => x.id === t.ref);
      if (app && app.state === 'installing') app.state = 'available';
      const c = state.containers.find((x) => x.id === t.ref);
      if (c) c.busy = '';
      break;
    }
    case 'shell.run': {
      // ACHTUNG: Im echten Projekt ist das die heikelste Stelle. Befehle nur aus einer
      // festen Erlaubt-Liste zulassen, den Aufrufer prüfen und nie ungeprüft an eine Shell geben.
      // Dieses Beispiel führt nichts aus, es antwortet nur auf zwei harmlose Befehle.
      const out = [];
      const targets = Array.isArray(p.targets) ? p.targets : [];
      targets.forEach((id) => {
        const n = state.nodes.find((x) => x.id === id);
        if (!n) return;
        if (n.down) out.push({ type: 'shell.output', host: id, text: 'nicht erreichbar' });
        else if (p.cmd === 'hostname') out.push({ type: 'shell.output', host: id, text: id + '.cluster.local' });
        else if (p.cmd === 'uptime') out.push({ type: 'shell.output', host: id, text: clock() + ' up, load average: ' + (n.cpu / 100 * 8).toFixed(2) });
      });
      if (!out.length) out.push({ type: 'shell.output', host: '', text: 'Das Beispiel-Backend kennt nur „uptime“ und „hostname“.' });
      out.push({ type: 'shell.output', done: true }); // gibt die Eingabe in der Oberfläche wieder frei
      return out; // eine Liste von Nachrichten ist als Antwort erlaubt
    }
    default: console.log('unbekannte Aktion', type, p);
  }
  return null;
}

http.createServer((req, res) => {
  if (req.method === 'GET' && req.url === '/api/snapshot') {
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
    res.end(JSON.stringify(state));
  } else if (req.method === 'POST' && req.url === '/api/action') {
    let body = '';
    req.on('data', (c) => { body += c; if (body.length > 1e6) req.destroy(); });
    req.on('end', () => {
      let reply = null;
      try {
        const msg = JSON.parse(body);
        console.log(clock(), msg.type, JSON.stringify(msg.payload));
        reply = handleAction(String(msg.type), msg.payload || {});
      } catch (e) {
        res.writeHead(400, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ error: 'ungültige Anfrage' }));
        return;
      }
      res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
      res.end(reply ? JSON.stringify(reply) : '');
    });
  } else if (req.method === 'GET' && (req.url === '/' || req.url === '/index.html')) {
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
    res.end(page);
  } else {
    res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
    res.end('nicht gefunden');
  }
}).listen(PORT, () => console.log('Dashboard mit Beispiel-Backend: http://localhost:' + PORT));
