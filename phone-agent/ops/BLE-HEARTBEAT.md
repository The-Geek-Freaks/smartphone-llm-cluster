# BLE-Lebenszeichen für Herd Phone Agent (v7.0-ble, versionCode 7)

Zweiter, vom WLAN unabhängiger Weg: jedes Handy sendet per BLE-Advertising ein 8-Byte-Lebenszeichen, ausgewählte Handys hören mit und schreiben die letzte Sichtung je Kennung in eine Datei. Nur Senden und Hören. Keine Verbindungen (GATT), keine Befehle über Bluetooth.

Stand: gebaut und per Unit-Test geprüft (15 Tests grün). Auf keinem Gerät ausgeführt. Ob Senden und Hören bei dunklem Display auf den echten Geräten funktioniert, ist offen.

## Paketaufbau

Klassisches (legacy) Advertising, nicht verbindbar. Ein AD-Element "Service Data - 128-bit UUID" (Typ 0x21):

- Service-UUID: `6b1f7a52-3c0e-4d8a-9f21-5e4a8c7d1b03` (frei gewählt, kein SIG-Wert; 16-Bit-UUIDs gehören der SIG)
- AD-Länge: 1 (Länge) + 1 (Typ) + 16 (UUID) + 8 (Nutzdaten) = 26 Byte von 31. Kein Gerätename, kein TX-Power-Feld, keine Flags (nicht verbindbar).

Nutzdaten (8 Byte, Mehrbytewerte big endian):

| Byte | Inhalt |
|---|---|
| 0 | Version, derzeit `0x01` |
| 1-2 | Kennung des Handys: FNV-1a (32 Bit) über die ASCII-Bytes des Slot-Namens, obere xor untere 16 Bit |
| 3 | Flags: Bit0 WLAN verbunden, Bit1 drahtloses Debugging an (`adb_wifi_enabled`, nur API 30+, sonst 0), Bit2 lädt (angesteckt oder Status Laden/Voll). Bits 3-7 reserviert, werden als 0 gesendet, beim Empfang ignoriert |
| 4 | Akku in Prozent 0-100, `0xFF` = unbekannt |
| 5-6 | Zähler uint16, +1 je Tick (10 s), läuft über 65535 auf 0 über; Startwert zufällig |
| 7 | CRC-8 (Polynom 0x07, Startwert 0) über Byte 0-6 |

Slot-Name: 1-32 Zeichen aus `A-Z a-z 0-9 _ -`. Alles andere wird abgelehnt (kein Senden, Fehler `slot_invalid_or_missing`). Kollisionen: 16 Bit bei 9 Handys, Wahrscheinlichkeit gering, aber nicht null; die Slot-Namen Phone01..Phone09 ergeben `4efb 78a2 49d5 5434 54a7 4d6e 4b81 5ee0 5313` (mit Python nachgerechnet, ohne Kollision).

Verworfen werden beim Empfang: falsche Länge, falsche Version, falsche CRC, Akku 101-254. Die Zahl der verworfenen Pakete steht als `rejected_packets` in der Sichtungsdatei.

Kennung berechnen (Leitrechner):

```
python -c "n='Phone08';h=0x811C9DC5
for c in n.encode(): h=((h^c)*0x01000193)&0xFFFFFFFF
print('%04x'%(((h>>16)^h)&0xFFFF))"
```

## Sendeparameter (Begründung)

- Modus `ADVERTISE_MODE_LOW_POWER` (Intervall etwa 1 s): die Handys hängen am Ladegerät, ein Lebenszeichen pro Sekunde genügt, der Funkverbrauch bleibt minimal.
- Sendeleistung `MEDIUM` (etwa -7 dBm) als Vorgabe: Reichweite ist hier wichtiger als die letzten Mikroampere, weil ein "falsch tot" teurer ist als ein stärkerer Beacon. Änderbar mit `--es tx ultralow|low|medium|high`. Die echte Reichweite im Aufbau ist nicht gemessen.
- Zähler und Zustandsbits ändern sich nur im 10-s-Takt; Advertising-Daten lassen sich nicht im Betrieb ändern, daher wird bei jedem Tick gestoppt und neu gestartet (Lücke im Millisekundenbereich, nicht gemessen).
- Hörer: `SCAN_MODE_BALANCED`, Filter auf Service-Data der UUID mit Versionsbyte 1 (ohne Filter liefert Android bei dunklem Display nichts). Der Scan wird alle 10 min neu gestartet, weil Android lang laufende Scans (nach AOSP-Wissen ab etwa 30 min) auf Opportunistik herabstufen kann. Das ist Annahme aus dem Plattformverhalten, nicht auf Gerät belegt.

## Einschalten, Abfragen, Abschalten

Dienst `com.herd.phoneagent/.BleHeartbeatService` (exportiert, nur Aufrufer mit `android.permission.DUMP`, also adb-shell). Rollen sind unabhängig; Zustand wird gespeichert und nach Neustart sowie nach `adb install -r` wieder aufgenommen, wenn eine Rolle zuvor eingeschaltet war (eigener Empfänger `BleBootReceiver`).

```
# Sender an (Slot-Name Pflicht beim ersten Mal, danach gemerkt)
adb shell am start-foreground-service -n com.herd.phoneagent/.BleHeartbeatService -a com.herd.phoneagent.ble.SEND_ON --es slot Phone08
# optional: --es tx low   und/oder   --ez wakelock true

# Hörer an
adb shell am start-foreground-service -n com.herd.phoneagent/.BleHeartbeatService -a com.herd.phoneagent.ble.LISTEN_ON

# Eigener Zustand
adb exec-out run-as com.herd.phoneagent cat files/herd/ble-state.json
# Sichtungen (nur auf Hörern)
adb exec-out run-as com.herd.phoneagent cat files/herd/ble-sightings.json

# Abschalten
adb shell am start-foreground-service -n com.herd.phoneagent/.BleHeartbeatService -a com.herd.phoneagent.ble.SEND_OFF
adb shell am start-foreground-service -n com.herd.phoneagent/.BleHeartbeatService -a com.herd.phoneagent.ble.LISTEN_OFF
adb shell am start-foreground-service -n com.herd.phoneagent/.BleHeartbeatService -a com.herd.phoneagent.ble.STOP   # beides aus
```

Wenn keine Rolle mehr aktiv ist, beendet sich der Dienst und schreibt `ble-state.json` mit `service_running:false`. `--ez wakelock true` hält einen Partial-Wakelock (in 30-s-Stücken erneuert), damit der Zähler auch bei schlafender CPU weiterläuft; Vorgabe aus (Strom). Ohne Wakelock kann ein im Tiefschlaf stehender Takt den Zähler anhalten, dann sieht der Hörer "eingefroren", obwohl das Funkteil sendet. Ob das auf den Handys auftritt, ist offen.

### ble-state.json (je Handy)

`schema, time_ms, service_running, send_requested, sending, listen_requested, listening, slot, slot_id, tx, wakelock, bluetooth ("on"|"off"|"unsupported"), sdk, counter, send_error, listen_error, last_error, last_error_ms`. `sending` wird erst `true`, wenn Android den Start bestätigt hat. `listening` wird `true`, sobald `startScan` ohne Ausnahme zurückkam (Android bestätigt Scans nur im Fehlerfall). Datei veraltet, wenn `time_ms` älter als etwa 30 s ist und `service_running` noch `true` meldet (Prozess tot).

Fehlerwerte: `bluetooth_off, no_bluetooth, permission_missing_bluetooth_advertise, permission_missing_bluetooth_scan, permission_missing_location, location_off (API<31), permission_denied_advertise, permission_denied_scan, slot_invalid_or_missing, tx_invalid, advertiser_unavailable, scanner_unavailable, advertise_feature_unsupported ("Gerät kann nicht senden"), advertise_too_many_advertisers, advertise_data_too_large, advertise_internal_error, advertise_already_started, scan_registration_failed, scan_feature_unsupported, scan_out_of_hardware_resources, scan_too_frequent, scan_internal_error`. Enthält kein Passwort, keinen WLAN-Namen, keine Bluetooth-Adresse; nur Slot-Name (von Ihnen vergeben) und Technikwerte.

### ble-sightings.json (nur Hörer)

`{"schema":1,"written_ms":..,"max_entries":64,"rejected_packets":n,"count":n,"sightings":[{id, version, rssi_dbm, age_ms, last_seen_ms, counter, counter_age_ms, seen_count, first_seen_age_ms, wifi, wireless_debugging, charging, battery_pct}]}`

- Höchstens 64 Einträge (bei Überlauf fliegt der mit der ältesten Sichtung raus), ein Eintrag je Kennung, Dateigröße unter 32 KB (getestet), atomar geschrieben (AtomicFile). Geschrieben bei neuer Sichtung (höchstens alle 2 s) und bei jedem Tick (10 s), `written_ms` zeigt die Frische der Datei selbst.
- `age_ms` = Zeit seit der letzten Sichtung bei Schreibzeit (monotone Uhr, unabhängig von Uhrsprüngen). `counter_age_ms` = Zeit seit der letzten Zähleränderung. Frisch = `counter_age_ms` klein (Richtwert unter 40 s bei 10-s-Takt und Sichtungsverlusten); eingefroren = Sichtungen laufen weiter (`age_ms` klein), aber `counter_age_ms` wächst; tot oder außer Reichweite = `age_ms` wächst. Die Schwellen sind Vorschläge, nicht im Feld erprobt.
- Eigene Sendungen sieht ein Handy nicht (Android liefert sie nicht an den eigenen Scanner).

## Berechtigungen und Voraussetzungen je API-Stufe

Manifest: `BLUETOOTH`, `BLUETOOTH_ADMIN`, `ACCESS_FINE_LOCATION`, `ACCESS_COARSE_LOCATION`, `ACCESS_BACKGROUND_LOCATION` jeweils `maxSdkVersion=30`; `BLUETOOTH_ADVERTISE`, `BLUETOOTH_SCAN` (mit `usesPermissionFlags="neverForLocation"`), `BLUETOOTH_CONNECT` ohne Begrenzung; `uses-feature bluetooth_le required=false`. `aapt2 dump badging` leitet aus `BLUETOOTH` zusätzlich ein als erforderlich markiertes `android.hardware.bluetooth` ab (alle Zielhandys haben Bluetooth).

Begründung `neverForLocation` (developer.android.com/develop/connectivity/bluetooth/bt-permissions): ab Android 12 braucht der Hörer dann keine Standortberechtigung; als Nebenwirkung "werden einige BLE-Beacons aus den Scan-Ergebnissen gefiltert" (Doku). Unser Paket ist ein Service-Data-Paket, kein iBeacon/Eddystone-Format, sollte also nicht betroffen sein. Das ist aus der Doku abgeleitet, nicht auf Gerät belegt. Falls ein Android-12+-Handy trotz Berechtigung nichts sieht, ist das Flag der erste Verdächtige (Gegenprobe: Version ohne Flag mit `ACCESS_FINE_LOCATION` bauen). `BLUETOOTH_CONNECT` wird vom Code nicht gebraucht; es ist wie gefordert deklariert.

Hinweis zu API 29-30: Die Doku verlangt für einen Dienst auf Android 10 und 11 zusätzlich `ACCESS_BACKGROUND_LOCATION` zum Entdecken von Bluetooth-Geräten. Deshalb ist es deklariert und unten mit zu erteilen.

| API (Android) | Sender | Hörer | zusätzlich einzuschalten |
|---|---|---|---|
| 28 (9) | nichts zu erteilen (`BLUETOOTH`, `BLUETOOTH_ADMIN` sind Installationsrechte); Flag "drahtloses Debugging" immer 0 | `pm grant com.herd.phoneagent android.permission.ACCESS_FINE_LOCATION` | Bluetooth an; Standortdienst an |
| 29-30 (10-11) | wie 28 (Bit "drahtloses Debugging" ab 30 gefüllt) | `pm grant ... ACCESS_FINE_LOCATION` und `pm grant ... ACCESS_BACKGROUND_LOCATION` | Bluetooth an; Standortdienst an |
| 31-32 (12-12L) | `pm grant ... BLUETOOTH_ADVERTISE` | `pm grant ... BLUETOOTH_SCAN` | Bluetooth an; Standort nicht nötig |
| 33-37 (13-17) | wie 31 | wie 31 | Bluetooth an; optional `pm grant ... POST_NOTIFICATIONS` (nur damit die Benachrichtigung sichtbar ist; der Dienst läuft auch ohne) |

Auf 31+ zusätzlich `pm grant com.herd.phoneagent android.permission.BLUETOOTH_CONNECT` (deklariert, vom Code nicht benutzt).

Vollständige Befehle (ersetze `<S>` durch die Seriennummer):

```
# API 28
adb -s <S> shell pm grant com.herd.phoneagent android.permission.ACCESS_FINE_LOCATION
# API 29-30
adb -s <S> shell pm grant com.herd.phoneagent android.permission.ACCESS_FINE_LOCATION
adb -s <S> shell pm grant com.herd.phoneagent android.permission.ACCESS_BACKGROUND_LOCATION
# API 31+
adb -s <S> shell pm grant com.herd.phoneagent android.permission.BLUETOOTH_ADVERTISE
adb -s <S> shell pm grant com.herd.phoneagent android.permission.BLUETOOTH_SCAN
adb -s <S> shell pm grant com.herd.phoneagent android.permission.BLUETOOTH_CONNECT
# API 33+ optional
adb -s <S> shell pm grant com.herd.phoneagent android.permission.POST_NOTIFICATIONS
```

Bluetooth und Standort einschalten (Displays sind aus; beide Befehle sind NICHT auf den Geräten geprüft und können je Hersteller scheitern): `adb shell svc bluetooth enable` (alternativ ab Android 13 `adb shell cmd bluetooth_manager enable`), `adb shell settings put secure location_mode 3` (API 28-30). Zustand prüfen mit `adb shell settings get global bluetooth_on` und `ble-state.json` (`bluetooth`). Ist Bluetooth aus, meldet die App `bluetooth_off` und nimmt den Betrieb selbst wieder auf, sobald Bluetooth angeht.

## Bekannte Grenzen

- Nicht auf Geräten getestet: Senden/Hören bei dunklem Display, Reichweite, Zuverlässigkeit des 10-s-Neustarts, Verhalten von Android 9 bis 17 und OEM-Energiesparer.
- Android 17 (API 37) und Android 16 sind nur über das SDK 36 kompiliert; Verhalten von 37 ist unbekannt.
- Nicht jede Hardware kann senden (Multi-Advertising); dann `advertise_feature_unsupported`.
- Scan bei dunklem Display liefert nur mit Filter; Filter ist gesetzt. Ob der Filter auf Service-Data mit 128-Bit-UUID auf jedem Chip in Hardware läuft, ist offen.
- Vordergrunddienst-Start per `am start-foreground-service` aus der adb-Shell: vom bestehenden `WifiAdbGuard` übernommenes Muster, auf Android 12+ aus dem Hintergrund nicht pro Gerät geprüft. Typ `specialUse` wie beim Guard.
- Kein Schutz gegen Fälschung: jeder in Reichweite kann ein Paket mit beliebiger Kennung senden (CRC ist kein Schutz). Für ein Lebenszeichen im eigenen Heimnetz-Umfeld hingenommen; es werden keine Befehle ausgeführt.
- Ein Handy ohne Hörer-Nachbarn in Reichweite bleibt unsichtbar; Hörer mindestens 2-3, verteilt.
- Dienst bleibt nach `adb install -r` nicht laufen, wird aber durch `MY_PACKAGE_REPLACED` wieder gestartet, falls zuvor eingeschaltet.
- Die Kotlin-Standardbibliothek (Voraussetzung für die reinen Kotlin-Funktionen) liegt im APK: Größe 35.768 Byte (v6) auf 899.355 Byte; keine weiteren Bibliotheken.

## Version 8 (8.0-ble, versionCode 8): Bluetooth schaltet sich selbst ein

- Ist ein Sender- oder Hörer-Auftrag aktiv und der Bluetooth-Adapter aus, ruft der Dienst selbst `BluetoothAdapter.enable()` auf. Das geschieht beim Start/Wiederaufnehmen (`applyDevices()`) und alle 10 s im Takt, aber höchstens einmal je 60 Sekunden (Uhr: `SystemClock.elapsedRealtime()`). Sobald Android `STATE_ON` meldet, nimmt der Dienst den Betrieb wie bisher selbst auf.
- Nur bis Android 12 (API 32). Auf API 31 und 32 nur, wenn `BLUETOOTH_CONNECT` erteilt ist. Ab Android 13 (API 33) ruft die App `enable()` nicht auf (dort wird der Aufruf für Apps abgelehnt); es bleibt bei `bluetooth_off`.
- Keine neue Berechtigung: `BLUETOOTH_ADMIN` (bis API 30) und `BLUETOOTH_CONNECT` (ab API 31) waren schon im Manifest.
- Zwei neue Felder in `ble-state.json`, alle bisherigen Felder unverändert:
  - `bt_enable_attempts` (Zahl): Anzahl der `enable()`-Versuche seit Dienststart.
  - `bt_enable_result` (Text): `""` = nie versucht, `"requested"` = `enable()` gab true zurück (Anfrage angenommen; der echte Stand steht in `bluetooth`), `"refused"` = gab false zurück, `"denied"` = `SecurityException`, `"error"` = andere Ausnahme.
- Paketformat, UUID und Aktionen sind unverändert. Auf Geräten nicht geprüft; manche Hersteller zeigen bei `enable()` einen Dialog, dann steht `requested`, aber Bluetooth bleibt aus.