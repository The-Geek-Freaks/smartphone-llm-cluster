# Smartphone-Cluster-Dashboard – Übergabe für die Einbindung

Dieses Paket enthält ein fertiges Dashboard für einen Cluster aus Smartphones.
Die Oberfläche ist komplett, sie läuft ohne Build-Schritt und ohne Abhängigkeiten.
Offen ist nur die Anbindung an das echte Backend. Dieses Dokument beschreibt alles,
was dafür nötig ist: Konfiguration, Datenformat, Aktionen und Schnittstelle.

## 1. Inhalt des Pakets

| Datei | Zweck |
|---|---|
| `index.html` | Das Dashboard. Eine Datei, alles eingebettet (Markup, Laufzeit, Logik). Öffnet direkt im Browser und zeigt dann Beispieldaten. |
| `snapshot.example.json` | Vollständiges Beispiel für die Daten, die das Backend liefern soll. |
| `server.example.mjs` | Lauffähiges Mini-Backend (Node 18+, keine Pakete). Zeigt den Vertrag in ~260 Zeilen, inklusive Apps, Aufgaben und Konsole. |
| `HANDOFF.md` | Diese Anleitung. |

## 2. Ausprobieren

- **Nur ansehen:** `index.html` im Browser öffnen. Es laufen Beispieldaten (`mock: true`).
- **Mit Beispiel-Backend:** `node server.example.mjs`, dann `http://localhost:8787` öffnen.
  Jetzt kommen die Daten per HTTP vom Server, jede Bedienhandlung landet dort als POST.

## 3. Was die Oberfläche kann

Vier Tabs, oben im Kopf umschaltbar. Der Cluster ist damit nicht nur LLM-Rechner,
sondern lässt sich wie ein kleiner PC-Cluster bedienen (Vorbild: Unraid, Proxmox, Docker Swarm).

- **Übersicht** – Rack mit allen Geräten (Füllstand = CPU-Last), Geräte-Suche mit
  „Aufnehmen / Einzeln / Ignorieren“, Detailkarte je Gerät (Kerne, RAM, Temperatur,
  Akku, Verbund oder Einzelbetrieb), LLMs (geteilt oder einzeln je Modell),
  Loadbalancing (drei Strategien), Docker-Container (Start/Stopp, „Verwalten“ führt
  in den Apps-Tab), Programme, geteilter Speicher, Kommunikation zwischen den
  Geräten (Latenz-Matrix), herdr-Kanal.
- **Apps** – der Cluster als Rechner für beliebige Dienste:
  - *Dienste*: Tabelle aller Container mit Geräten, CPU, RAM, Port, Status, Start/Stopp.
  - *Dienst-Details*: Replikate hoch/runter, Platzierung (freies Gerät antippen =
    Dienst zieht dorthin um), Autostart, Neustart, rollendes Update, Entfernen
    (mit Rückfrage), Protokoll.
  - *App-Katalog*: Docker-Apps und Programme mit Suche und Filter; „Einrichten“
    fragt nach Ziel (automatisch oder festes Gerät) und Zahl der Replikate.
  - *Aufgaben*: Protokoll aller länger laufenden Vorgänge mit Fortschritt und Abbrechen.
  - *Kapazität*: Arbeitsspeicher je Gerät, aufgeteilt in Dienste, Modelle, System, frei.
  - *Cluster-Konsole*: ein Befehl an alle oder ausgewählte Geräte, Ausgabe je Gerät.
- **LLM-Studio** – Prompt an ein Modell schicken, Antwort läuft Token für Token ein,
  Weg der Anfrage über die Geräte, Schichtverteilung nach Arbeitsspeicher,
  Modellbibliothek (Laden/Entladen), Protokoll der letzten Anfragen.
- **Automatik** – Regeln (Hitzeschutz, Akkuschutz, Selbstheilung …) als Schalter,
  Ausfalltest in vier Schritten, Wärme- und Akkuverlauf je Gerät, Zeitplan.

Im Kopf, in jedem Tab sichtbar:

- **Suche** über Geräte, Dienste, Modelle, Katalog-Apps und Bereiche. Enter öffnet
  den ersten Treffer, Esc leert das Feld.
- **Statusanzeige** („Alles gesund“ / „2 Hinweise“). Ein Klick öffnet die *Meldungen*:
  Quorum-Zeile und eine kurze Liste von Hinweisen, jeder mit einem nächsten Schritt.
  Die Oberfläche leitet sie aus den Daten ab (Gerät aus, gedrosselt, Akku geschont,
  herdr getrennt, fehlgeschlagene Aufgabe, Update verfügbar, neues Gerät, kein Quorum);
  das Backend kann eigene über `alerts[]` ergänzen.
- herdr-Status, Live/Pausiert.

## 4. Aufbau von `index.html`

Die Datei hat fünf kommentierte Abschnitte:

1. **Konfiguration** – `window.CLUSTER_DASHBOARD`. Hier wird das Backend eingetragen.
2. **Template** – die Oberfläche als HTML mit `{{ platzhaltern }}`,
   `<sc-for list="{{ liste }}" as="x">` (Wiederholung) und `<sc-if value="{{ flag }}">` (Bedingung).
3. **Laufzeit** („dc-lite“, ~200 Zeilen) – zeichnet das Template. Nicht anfassen.
4. **Logik** – Klasse `Component`: Beispieldaten, Aktionen und `renderVals()`,
   das alle Werte für das Template liefert.
5. **Start + Anbindung** – stellt `window.ClusterDashboard` bereit und enthält den Standard-Adapter.

Für die reine Anbindung genügt Abschnitt 1. Wer die Oberfläche ändern will,
ändert Abschnitt 2 (Markup) und liefert neue Werte in `renderVals()` (Abschnitt 4).

## 5. Konfiguration

```html
<script>
window.CLUSTER_DASHBOARD = {
  mock: false,                               // Beispieldaten aus
  snapshotUrl: '/api/snapshot',              // GET  -> Snapshot (JSON)
  pollMs: 1500,                              // Abfrage-Takt
  wsUrl: 'ws://' + location.host + '/ws',    // optional: Live-Kanal (WebSocket)
  sseUrl: '',                                // optional: Live-Kanal (Server-Sent Events), Alternative zu wsUrl
  actionUrl: '/api/action'                   // POST -> { type, payload }
};
</script>
```

Dieses Skript muss **vor** dem Konfigurations-Abschnitt der Datei stehen (oder man
trägt die Werte dort direkt ein). Weitere Felder: `accent` (Akzentfarbe, Standard
`#C5F45A`), `startTab` (`overview` | `apps` | `llm` | `auto`), `hashRouting`
(Standard `true`: der Tab steht als `#apps` usw. in der Adresse, Neuladen und
Lesezeichen landen im selben Bereich), `taktMs`.

Verhalten des Standard-Adapters:

- `snapshotUrl` gesetzt: alle `pollMs` ein GET, die Antwort ersetzt den kompletten Stand.
- `wsUrl` gesetzt: Server-Nachrichten (Abschnitt 8) werden verarbeitet. Bei Abbruch
  neuer Versuch mit wachsender Pause (1 s, 2 s, 4 s … höchstens 15 s).
- `sseUrl` gesetzt: dieselben Nachrichten als `data: {...}`-Zeilen eines EventSource-Stroms.
  Der Browser verbindet sich bei Abbruch selbst neu. Aktionen gehen dann per POST.
- Aktionen gehen als POST an `actionUrl`. Ist nur `wsUrl` gesetzt, gehen sie als
  JSON `{ type, payload }` über den WebSocket.
- Die Antwort auf den POST darf leer sein, eine Server-Nachricht oder eine Liste
  von Server-Nachrichten enthalten (Abschnitt 8).
- Fällt die Verbindung aus, bleibt der letzte Stand stehen und die Fußzeile nennt
  seine Uhrzeit („Stand von 12:01:22“).
- Steht oben rechts „Pausiert“, werden keine Daten abgerufen oder übernommen.
- `mock: false` ohne URLs: die Oberfläche startet leer und wartet auf `ClusterDashboard.apply(...)`.

## 6. Schnittstelle `window.ClusterDashboard`

| Aufruf | Wirkung |
|---|---|
| `apply(patch)` | Teilstand übernehmen. Nur die mitgeschickten Gruppen ändern sich. |
| `replace(snapshot)` | Kompletten Stand ersetzen. Fehlende Gruppen werden geleert. |
| `getSnapshot()` | Aktuellen Stand lesen (gleiche Form wie `snapshot.example.json`). |
| `onAction(fn)` | `fn(type, payload)` bei jeder Bedienhandlung. Gibt eine Abmelde-Funktion zurück. |
| `pushToken(text, done, status)` | Stück der Modell-Antwort anhängen; `done = true` beendet den Strom. |
| `pushShell(host, text, done)` | Ausgabe eines Geräts in die Cluster-Konsole schreiben; `done = true` gibt die Eingabe wieder frei. |
| `showTab(id)` | Tab wechseln: `overview`, `apps`, `llm`, `auto`. |
| `receive(msg)` | Eine Server-Nachricht oder eine Liste davon verarbeiten (Abschnitt 8). |
| `setStatus(text)` | Text in der Fußzeile, z. B. „Keine Verbindung zum Cluster“. |
| `setMock(bool)` | Beispieldaten ein- oder ausschalten. |
| `isPaused()` | `true`, solange der Nutzer pausiert hat. |
| `connect(adapter)` | Eigenen Adapter einhängen: `{ start(api), stop() }`. |
| `version` | `'3.0'` |

Minimalbeispiel ohne Standard-Adapter:

```js
const cd = window.ClusterDashboard;
cd.setMock(false);
cd.onAction((type, payload) => meinBackend.send(type, payload));
meinBackend.onState((state) => cd.replace(state));
meinBackend.onToken((text, done) => cd.pushToken(text, done));
meinBackend.onShell((host, text, done) => cd.pushShell(host, text, done));
```

## 7. Datenvertrag (Snapshot)

Vollständiges Beispiel: `snapshot.example.json`. Alle Gruppen sind optional;
was fehlt, bleibt leer. Zahlen ohne Einheit im Namen sind Prozent (0–100),
Felder mit `Used` sind Anteile (0–1).

**`nodes[]`** – die Geräte

| Feld | Typ | Bedeutung |
|---|---|---|
| `id` | string | Kennung, z. B. `p-03` |
| `model` | string | Gerätename |
| `ramGb`, `ramUsed` | number | Arbeitsspeicher gesamt, belegter Anteil (0–1) |
| `cpu` | number | Gesamtlast 0–100 |
| `cores` | number[] | Last je Kern 0–100 (angezeigt werden 8; fehlt das Feld, gilt `cpu` für alle) |
| `tempC` | number | Temperatur |
| `battery`, `charging` | number, bool | Akkustand 0–100, am Netz |
| `shareGb`, `shareUsed` | number | Beitrag zum Speicher-Pool, belegter Anteil (0–1) |
| `roles` | string[] | Aufgaben, z. B. `["LLM-Schichten", "Docker"]` |
| `solo` | bool | Einzelbetrieb (nicht im Verbund) |
| `down` | bool | nicht erreichbar |
| `throttled` | bool | wegen Hitze gedrosselt |
| `lowPower` | bool | wegen Akku geschont |
| `watt` | number | Leistungsaufnahme |

Die Verläufe (CPU-Balken im Gerät, Wärme-Streifen, Cluster-Puls) schreibt die
Oberfläche selbst fort – bei jedem Update von `nodes`. Wer eigene Verläufe hat,
schickt optional `hist` (letzte 9 CPU-Werte) und `heat` (letzte 30 Temperaturen)
je Gerät sowie `total` (bis zu 40 Cluster-Mittelwerte).

**Weitere Gruppen**

| Gruppe | Form |
|---|---|
| `discovery` | `{ pending: { id, model, ramGb, shareGb, via } \| null, note, canRescan }` |
| `lb` | `{ strategy: 'least' \| 'rr' \| 'eco', rps, latencyMs, queue }` |
| `models[]` | `{ id, name, meta, layers, mode: 'shared' \| 'solo', hosts: [nodeId], tokPerSec, ramGb, alt? }` |
| `containers[]` | `{ id, name, image, hosts: [nodeId], running, cpu, ramMb, port, replicas, autostart, update, appId, busy, logs: [string], address? }` – siehe unten |
| `programs[]` | `{ id, name, cmd, hosts: [nodeId], progress }` – `progress` 0–100 oder `null` für Dauerläufer |
| `volumes[]` | `{ name, gb, copies }` |
| `mesh` | `{ msgRate, mbit, flights: [[vonId, nachId]], recent: [{ from, to, what, time }], latency: { 'p-01\|p-02': ms }, links?: { wlan, usb, ble } }` |
| `herdr` | `{ connected, latencyMs, feed: [{ dir: 'in' \| 'out', text, time }] }` – neueste zuerst, 5 werden gezeigt |
| `llm.library[]` | `{ id, name, meta, state: 'loaded' \| 'available' \| 'loading', progress }` |
| `llm.requests[]` | `{ time, model, route: [nodeId], tokens, ms, tokPerSec, status: 'done' \| 'stopped' \| 'running' \| 'error' }` – neueste zuerst, 7 werden gezeigt |
| `rules[]` | `{ id, title, when, then, on, fired, lastTime }` |
| `schedule[]` | `{ id, time: 'HH:MM', title, target, on }` |
| `heal` | `null` oder `{ id, phase: 1–5, auto, notes: [4 Texte] }` – siehe Abschnitt 10 |
| `catalog[]` | `{ id, name, kind: 'docker' \| 'program', category, desc, source, ramMb, port, state: 'available' \| 'installing' \| 'installed', progress }` |
| `tasks[]` | `{ id, time, title, target, status: 'running' \| 'ok' \| 'error' \| 'aborted', progress, step, ref }` – neueste zuerst, 6 werden gezeigt |
| `alerts[]` | `{ level: 'warn' \| 'info', text, time }` – eigene Hinweise des Backends für die Meldungen (optional) |

**`containers[]` im Einzelnen** (alles außer `id`, `name`, `image`, `hosts`, `running`, `cpu` ist optional)

| Feld | Bedeutung |
|---|---|
| `ramMb` | Bedarf je Replikat in MB. Daraus rechnet die Oberfläche Kapazität und „passt / zu voll“. |
| `port` | offener Port oder `null` |
| `replicas` | gewünschte Zahl; angezeigt wird `hosts.length` |
| `autostart` | startet nach einem Geräte-Neustart von selbst |
| `update` | `true`, wenn ein neueres Image bereitsteht (ergibt einen Hinweis in den Meldungen) |
| `appId` | `catalog[].id`, aus dem der Dienst stammt; verknüpft Katalog-Kachel und Dienst |
| `busy` | kurzer Text, solange etwas läuft: `'zieht um'`, `'Update 2/3'`, `'startet neu'`; sonst `''`. Sperrt die Bedienung des Dienstes. |
| `logs` | die letzten Protokollzeilen (5 werden gezeigt) |
| `address` | Adresse im Netz; fehlt sie, zeigt die Oberfläche `hosentasche-01.local:<port>` |

**`catalog[]`**: `source` ist bei Docker das Image, bei Programmen der Installationsbefehl.
`ramMb` und `port` gelten für Docker-Apps. Programme (`kind: 'program'`) werden auf
allen Geräten installiert und haben keinen eigenen Dienst.

**`tasks[]`**: `ref` ist die `id` des betroffenen Dienstes oder der App. Darüber führt
ein Hinweis aus den Meldungen direkt zum Dienst. `step` ist der aktuelle Teilschritt
(„Image laden“), `target` das Ziel („p-03 → p-01“).

**Kapazität** rechnet die Oberfläche selbst: je Gerät `ramGb × ramUsed` als belegt,
davon Dienste (`containers[].ramMb` je laufendem Replikat) und Modelle (`models[].ramGb`,
bei geteilten Modellen anteilig nach `ramGb` der beteiligten Geräte), der Rest ist System.
Dieselbe Aufteilung nach Arbeitsspeicher zeigt das LLM-Studio für die Schichten je Gerät.

**Nicht im Snapshot**: die Ausgabe der Cluster-Konsole und die laufende Chat-Unterhaltung.
Beides gehört der Oberfläche und überlebt jeden neuen Snapshot.

`models[].alt` (`{ sharedHosts, soloHost, tokShared, tokSolo }`) ist optional. Ist es
da, zeigt die Oberfläche beim Umschalten „Geteilt / Einzeln“ sofort die neue Verteilung.

Die Anteile je Gerät im Loadbalancing rechnet die Oberfläche selbst aus den
Gerätewerten und der Strategie (Funktion `weight` in `renderVals()`). Hat das
Backend echte Anteile, wird diese Funktion ersetzt.

## 8. Server-Nachrichten

Über WebSocket, als Antwort auf einen Aktions-POST oder direkt per `receive(msg)`:

```json
{ "type": "snapshot", "data": { ...kompletter Stand... } }
{ "type": "patch",    "data": { "lb": { "rps": 41 } } }
{ "type": "node",     "node": { "id": "p-03", "cpu": 91, "tempC": 47 } }
{ "type": "task",     "task": { "id": "t-17", "status": "running", "progress": 55, "step": "Container anlegen" } }
{ "type": "llm.token", "text": "Hallo ", "done": false }
{ "type": "llm.token", "done": true, "status": "done" }
{ "type": "shell.output", "host": "p-02", "text": "12:00:01 up 5 days", "done": false }
{ "type": "shell.output", "done": true }
```

`patch` führt Gruppen wie `lb`, `mesh`, `herdr`, `llm`, `discovery` feldweise zusammen;
Listen (`nodes`, `models`, `containers`, `catalog`, `tasks`, `alerts` …) werden als Ganzes ersetzt.
`node` aktualisiert genau ein Gerät, `task` genau eine Aufgabe (unbekannte `id` = neue Aufgabe oben).
`shell.output` hängt Zeilen an die Konsole an (`text` darf mehrere Zeilen enthalten).
Als Antwort auf einen POST ist auch eine Liste solcher Nachrichten erlaubt: `[ {...}, {...} ]`.

## 9. Aktionen (Oberfläche → Backend)

Format: `{ "type": "...", "payload": { ... } }`

| `type` | `payload` | Erwartung ans Backend |
|---|---|---|
| `device.setMode` | `{ id, mode: 'shared' \| 'solo' }` | Gerät in den Verbund nehmen oder einzeln betreiben |
| `device.failTest` | `{ id }` | Ausfall durchspielen, `heal` fortschreiben (Abschnitt 10) |
| `discovery.accept` | `{ id, mode }` | erkanntes Gerät aufnehmen (im Verbund oder einzeln) |
| `discovery.dismiss` | `{ id }` | erkanntes Gerät ignorieren |
| `discovery.rescan` | `{}` | Suche neu anstoßen |
| `model.setMode` | `{ id, mode }` | Modell über mehrere Geräte teilen oder auf einem betreiben |
| `model.load` / `model.unload` | `{ id }` | Modell laden oder entladen; `llm.library[].state` und `progress` melden |
| `lb.setStrategy` | `{ strategy }` | Strategie wechseln |
| `container.toggle` | `{ id, on }` | Container starten oder stoppen |
| `herdr.send` | `{ text }` | Nachricht an herdr schicken |
| `llm.prompt` | `{ model, text, temperature, maxTokens, preset }` | Anfrage ans Modell; Antwort als `llm.token` |
| `llm.stop` | `{}` | laufende Antwort abbrechen |
| `app.install` | `{ id, target: 'auto' \| nodeId \| 'all', replicas }` | App aus dem Katalog einrichten; Aufgabe anlegen, am Ende Dienst in `containers[]` und `catalog[].state = 'installed'`. Programme kommen mit `target: 'all'`. |
| `app.remove` | `{ id }` | App samt zugehörigen Diensten entfernen |
| `container.remove` | `{ id }` | Dienst entfernen (die Oberfläche fragt vorher nach) |
| `container.restart` | `{ id }` | Dienst neu starten; währenddessen `busy` setzen |
| `container.scale` | `{ id, replicas }` | Replikate hinzufügen oder abbauen; `hosts` anpassen |
| `container.migrate` | `{ id, from, to }` | Replikat von einem Gerät auf ein anderes umziehen |
| `container.update` | `{ id }` | neues Image einspielen, ein Replikat nach dem anderen; danach `update = false` |
| `container.autostart` | `{ id, on }` | Autostart ein- oder ausschalten |
| `task.abort` | `{ id }` | laufende Aufgabe abbrechen |
| `shell.run` | `{ cmd, targets: [nodeId] }` | Befehl auf den Geräten ausführen; Ausgabe als `shell.output`. **Abschnitt 12 beachten.** |
| `rule.toggle` | `{ id, on }` | Regel ein- oder ausschalten |
| `schedule.toggle` | `{ id, on }` | geplante Aufgabe ein- oder ausschalten |

Einfache Umschalter zeigt die Oberfläche sofort an, ohne auf den Server zu warten.
Maßgeblich ist danach der nächste Stand vom Server – lehnt das Backend eine
Aktion ab, springt die Anzeige mit dem nächsten Snapshot zurück.

## 10. Abläufe

**LLM-Anfrage**

1. Nutzer sendet → Aktion `llm.prompt`. Die Oberfläche zeigt den Prompt sofort.
2. Backend schickt je Textstück `{ type: 'llm.token', text }`.
3. Am Ende `{ type: 'llm.token', done: true, status }` mit `status`
   `done`, `stopped`, `limit` oder `error`.
4. Zeit bis zum ersten Token und Tokens pro Sekunde misst die Oberfläche selbst.
5. Der Eintrag in `llm.requests` kommt vom Backend.

**Länger laufende Vorgänge** (Einrichten, Umziehen, Aktualisieren, Neustart)

1. Aktion kommt an, z. B. `app.install`. Die Oberfläche setzt `catalog[].state` sofort auf `installing`.
2. Backend legt einen Eintrag in `tasks[]` an (`status: 'running'`, `progress: 0`, `ref`).
3. Fortschritt melden: per `task`-Nachricht oder einfach im nächsten Snapshot
   (`progress`, `step`). Solange ein Dienst betroffen ist, `containers[].busy` setzen.
4. Am Ende `status: 'ok'` oder `'error'` (dann steht der Grund in `target`), `busy` leeren,
   Ergebnis in `containers[]` / `catalog[]` eintragen.
5. Eine Aufgabe mit `status: 'error'` erscheint als Hinweis in den Meldungen, bis
   der Nutzer sie angesehen hat.

**Cluster-Konsole**

1. Nutzer schickt einen Befehl → Aktion `shell.run`. Die Oberfläche zeigt die
   Befehlszeile und sperrt die Eingabe („Läuft …“).
2. Backend schickt je Gerät `{ type: 'shell.output', host, text }`.
3. Am Ende `{ type: 'shell.output', done: true }`. Bleibt das 15 s lang aus, meldet
   die Oberfläche „Keine Antwort vom Cluster“ und gibt die Eingabe wieder frei.

**Quorum**: Die Oberfläche rechnet „erreichbar“ aus `nodes[].down` und zeigt die
Mehrheit (`floor(n/2) + 1`). Unterhalb der Mehrheit erscheint der Hinweis „Kein Quorum“.
Ob das Backend dann Änderungen ablehnt, entscheidet das Backend – die Oberfläche sperrt nichts.

**Selbstheilung** – `heal.phase`:
1 Ausfall erkannt · 2 Anfragen umgeleitet · 3 Dienste neu gestartet · 4 Gerät zurück · 5 fertig.
`heal.notes[0..3]` sind die Texte unter den vier Schritten. `auto: false` färbt
die Schritte 2 und 3 als nicht ausgeführt. Während des Tests `nodes[].down = true` setzen.

## 11. Was nur der Beispielbetrieb vorspielt

Mit `mock: true` simuliert die Oberfläche selbst: Lastverläufe, Regeln
(Hitzeschutz ab 45 °C, Akkuschutz unter 20 %, automatisches Aufnehmen,
Leerlauf-Entladen), den Ausfalltest, Lade-Fortschritt der Modelle,
Hintergrund-Anfragen und die Chat-Antworten (vorgefertigte Texte, kein Modell).
Im Apps-Tab außerdem: den Ablauf der Aufgaben, die Wahl des Geräts (das mit dem
meisten freien Arbeitsspeicher zuerst, Geräte im Einzelbetrieb nie), die
Arbeitsspeicher-Belegung passend zu Diensten und Modellen, Protokollzeilen der
Dienste und die Konsole. Die Konsole antwortet im Beispielbetrieb nur auf
`uptime`, `free -m`, `df -h /data`, `docker ps` und `hostname` – aus den
Beispieldaten, nichts wird ausgeführt. Jeder andere Befehl wird als „nicht
ausgeführt“ beantwortet. Der Katalog enthält zwölf Beispiel-Apps.
Mit `mock: false` ist all das Aufgabe des Backends; die Oberfläche zeigt nur noch an.

Offene Annahme: **herdr** wird als Nachrichtenkanal nach außen behandelt
(Verlauf ein/aus, Verbindungsstatus, Latenz, Eingabefeld). Falls herdr im
Projekt etwas anderes ist, betrifft das nur die Gruppe `herdr` und die Aktion `herdr.send`.

## 12. Sicherheit

Die Oberfläche selbst kennt keine Anmeldung. Mit dem Apps-Tab kann sie aber
Software installieren, Dienste entfernen und Befehle auf Geräten auslösen.
Deshalb gehört vor die Anbindung:

- **Anmeldung und Rechte im Backend.** `GET /api/snapshot`, `POST /api/action`
  und der Live-Kanal dürfen nur für angemeldete, berechtigte Nutzer erreichbar sein.
- **`shell.run` nie ungeprüft an eine Shell geben.** Befehle gegen eine feste
  Erlaubt-Liste prüfen (oder die Konsole im Backend ganz abschalten), Argumente
  nicht zusammenkleben, jeden Aufruf protokollieren.
- **`app.install` nur aus dem eigenen Katalog.** Das Backend bestimmt Image und
  Parameter anhand der `id`; es übernimmt keine Image-Namen aus der Anfrage.
- **Nicht offen ins Internet stellen.** Im Heimnetz oder hinter VPN/Reverse-Proxy
  mit Anmeldung betreiben; bei Zugriff über das Netz HTTPS und `wss://` verwenden.
- Alle Werte werden als Text eingesetzt, nie als HTML – Zeichenketten vom Backend
  (auch Konsolen-Ausgaben) können kein Markup einschleusen.

## 13. In ein bestehendes Projekt einbauen

- **Als eigene Seite oder im iframe** (empfohlen): `index.html` ausliefern und
  die Konfiguration setzen. Keine Konflikte mit fremdem CSS.
- **In eine bestehende Seite:** die fünf Abschnitte übernehmen, `<div id="app">`
  ist der Container. Achtung: der `<style>`-Block im Kopf setzt globale Regeln
  (`body`, `button`, `input`, `a`, `*` für Scrollbalken, `.tab-ico`, `.apps-col`).
  Bei Bedarf auf `#app` einschränken. `hashRouting: false` setzen, wenn die Seite
  die Adresse selbst verwaltet.
- **Als Vorlage für React/Vue/Svelte:** das Template ist reines HTML mit
  Inline-Styles, `renderVals()` ist das View-Model (je Tab eine Methode:
  `cVmApps`, `cVmStudio`, `cVmAuto`). Platzhalter 1:1 in Props übersetzen.

Hinweise:

- Schriften (Inter, Space Grotesk, JetBrains Mono) kommen von Google Fonts. Ohne
  Internet greifen Systemschriften. Für Offline-Betrieb die Schriften lokal einbinden.
- Die Seite passt sich von Handy-Breite (390 px) bis Desktop an. Unter 1100 px
  stehen die Karten des Apps-Tabs untereinander (Dienste, Details, Katalog,
  Aufgaben, Kapazität, Konsole).

## 14. Gestaltung (für Erweiterungen)

| Rolle | Wert |
|---|---|
| Grund | `#080B11` mit Punktraster `#161C28` |
| Karte / Rand | `#11161F` / `#1E2634`, Radius 20 px (Kacheln 16 px) |
| Vertiefung | `#0A0E15` |
| Akzent | `#C5F45A` (normal, aktiv) |
| Blau | `#86B6FF` (LLM, Nachrichten, neu erkannt, laufende Aufgabe) |
| Orange | `#FFB15C` (ab 80 % Last, heiß, offline, Fehler, Entfernen) |
| Text | `#EEF2F8` · `#C9D1DE` · `#A7B1C2` · Beschriftung `#8E9AB0` |
| Schrift | Space Grotesk (Überschriften, Zahlen), Inter (Text), JetBrains Mono (IDs, Technik) |

Texte der Oberfläche sind deutsch. Keine Emojis, keine Verläufe als Dekoration.

## 15. Geprüft

Mit einem Browser-Test (Chromium) gegen diese `index.html`:

- alle vier Tabs, 35 Prüfungen im Beispielbetrieb, keine Konsolenfehler:
  Gerät aufnehmen, Suche, Meldungen, App einrichten, skalieren, umziehen, Update,
  Autostart, Aufgabe abbrechen, Programm installieren und entfernen, Neustart,
  Dienst entfernen (mit Rückfrage), Konsole, Chat, Modell laden, Regeln, Ausfalltest
- leerer Start ohne Daten (auch Apps-Tab), `apply`, Einzel-Update eines Geräts
- Polling per GET, Aktionen per POST mit Nutzdaten, Chat über `pushToken`, Konsole über `pushShell`
- WebSocket: `snapshot`, `patch`, `node`, `task`, `llm.token`, `shell.output`, `alerts`, Aktionen über den Socket
- Server-Sent Events: `snapshot` und `node`
- Adresse `#apps` öffnet den Apps-Tab, Tab-Wechsel steht in der Adresse
- `server.example.mjs` von Ende zu Ende: einrichten, skalieren, umziehen, Update, Konsole, Programm, Chat
- Breiten 390, 1024 und 1440 px ohne horizontales Scrollen der Seite
  (die Dienste-Tabelle rollt auf dem Handy in sich)

Nicht geprüft: ein echtes Cluster. Alles, was über den Vertrag hinausgeht
(wirkliches Installieren, Umziehen, Ausführen), entsteht erst im Backend.

## 16. Auftrag für ChatGPT (zum Kopieren)

```text
Du bekommst ein fertiges Dashboard für einen Smartphone-Cluster: index.html
(eigenständig, ohne Build), dazu HANDOFF.md (Vertrag), snapshot.example.json
(Datenbeispiel) und server.example.mjs (Mini-Backend als Vorlage).

Aufgabe: Binde das Dashboard an mein bestehendes Projekt an.

1. Lies HANDOFF.md vollständig. Ändere an index.html nur den Konfigurations-
   Abschnitt, solange ich nichts anderes verlange.
2. Sieh dir mein Backend an und liste auf, welche Gruppen aus dem Snapshot
   (nodes, lb, models, containers, programs, volumes, mesh, herdr, llm, rules,
   schedule, discovery, heal, catalog, tasks, alerts) es schon liefern kann
   und welche fehlen.
3. Baue die Endpunkte GET /api/snapshot und POST /api/action nach dem Muster
   von server.example.mjs in mein Backend ein. Halte die Feldnamen exakt ein.
4. Apps-Tab: Setze app.install, app.remove und die container.*-Aktionen gegen
   meine Docker-Umgebung um. Jeder längere Vorgang bekommt einen Eintrag in
   tasks[] mit Fortschritt; betroffene Dienste tragen währenddessen busy.
   Der Katalog (catalog[]) kommt aus einer Liste im Backend, nicht aus der Anfrage.
5. Cluster-Konsole: shell.run nur mit Erlaubt-Liste und Anmeldung umsetzen
   (HANDOFF.md, Abschnitt 12). Wenn das nicht sicher geht, die Aktion ablehnen
   und mit { type: 'shell.output', text: 'Konsole ist abgeschaltet', done: true } antworten.
6. Live-Kanal: WebSocket /ws oder Server-Sent Events mit den Nachrichten aus
   Abschnitt 8 (llm.token für die Antwort Token für Token, task für Fortschritt,
   shell.output für die Konsole).
7. Setze mock: false und trage die URLs ein. Gruppen, die mein Backend noch
   nicht liefert, lässt du weg – die Oberfläche zeigt sie dann leer.
8. Frag mich, was „herdr“ in meinem Projekt genau ist, bevor du die Gruppe
   herdr und die Aktion herdr.send anbindest.

Mein Projekt: <hier Sprache, Framework und vorhandene Endpunkte eintragen>
```
