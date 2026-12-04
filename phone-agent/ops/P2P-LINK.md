# Wi-Fi-Direct-Verbindung für Herd Phone Agent (v9.0-p2p, versionCode 9)

Die Handys sprechen heute über den Router miteinander (zwei Funkstrecken, 7 bis 12 ms je Hin und Zurück, gemessen). Ein Handy (Koordinator) öffnet eine Wi-Fi-Direct-Gruppe, die anderen treten mit bekannten Zugangsdaten bei und erreichen den Koordinator in einer Funkstrecke; die normale WLAN-Verbindung (sie trägt adb) bleibt daneben bestehen.

Stand: gebaut und die reine Logik per Unit-Test geprüft. Auf keinem Gerät ausgeführt (siehe unten "Nicht getestet").

## Befehle (adb-Shell, kein Dialog)

Dienst `com.herd.phoneagent/.P2pLinkService` (exportiert, nur Aufrufer mit `android.permission.DUMP`, also adb-Shell). Ab Android 10 (API 29), darunter nur Fehler `api_too_old`.

```
# Koordinator: Gruppe öffnen (band optional: 2 | 5 | auto, Vorgabe 2)
adb shell am start-foreground-service -n com.herd.phoneagent/.P2pLinkService -a com.herd.phoneagent.p2p.GROUP_ON --es name DIRECT-hd --es pass geheimes-passwort-1 --es band 2

# Mitglied: Gruppe beitreten (gleiche Angaben)
adb shell am start-foreground-service -n com.herd.phoneagent/.P2pLinkService -a com.herd.phoneagent.p2p.JOIN --es name DIRECT-hd --es pass geheimes-passwort-1 --es band 2

# Aus: Gruppe verlassen/entfernen (removeGroup, cancelConnect), Dienst beenden
adb shell am start-foreground-service -n com.herd.phoneagent/.P2pLinkService -a com.herd.phoneagent.p2p.OFF

# Zustand lesen
adb exec-out run-as com.herd.phoneagent cat files/herd/p2p-state.json
```

Regeln für die Angaben: `name` muss `DIRECT-` plus 2 Zeichen `A-Za-z0-9` plus bis zu 22 Zeichen `A-Za-z0-9_-` sein; `pass` 8 bis 63 druckbare ASCII-Zeichen (Leerzeichen bis Tilde); `band` nur `2`, `5` oder `auto`. Ungültige Angaben: Fehler wird eingetragen, die Wi-Fi-API wird nicht aufgerufen, die bisherige Rolle bleibt unverändert.

Gewünschte Rolle, Name, Passwort und Band stehen in den SharedPreferences `p2p_link` (das Passwort muss dort stehen, sonst wäre kein Wiederaufnehmen möglich; es steht nie in der Zustandsdatei und nie im Log). Nach Neustart und nach `adb install -r` nimmt `BleBootReceiver` (erweitert) die Rolle wieder auf. Ist die Rolle nicht hergestellt, versucht der Dienst es alle 30 Sekunden erneut (Koordinator: `createGroup`, Mitglied: `connect`), solange die Rolle gewünscht ist. Besteht eine Gruppe in der falschen Rolle oder mit anderem Namen, wird sie erst entfernt.

## Berechtigungen

Neu im Manifest: `CHANGE_WIFI_STATE`, `CHANGE_NETWORK_STATE`, `NEARBY_WIFI_DEVICES` (mit `neverForLocation`). `ACCESS_FINE_LOCATION` gilt jetzt bis API 32 (vorher 30). Der Dienst prüft vor dem Aufruf: ab API 33 `NEARBY_WIFI_DEVICES`, darunter `ACCESS_FINE_LOCATION`; fehlt sie, steht der Fehler in der Datei und es wird erneut versucht.

```
# API 33 und höher
adb shell pm grant com.herd.phoneagent android.permission.NEARBY_WIFI_DEVICES
# API 29 bis 32
adb shell pm grant com.herd.phoneagent android.permission.ACCESS_FINE_LOCATION
```

## Felder von `files/herd/p2p-state.json`

Atomar geschrieben bei jeder Änderung und alle 10 s, solange eine Rolle gewünscht ist.

| Feld | Inhalt |
|---|---|
| `schema` | 1 |
| `time_ms` | Schreibzeit (Unix-Millisekunden) |
| `service_running` | Dienst läuft |
| `wanted` | `"owner"`, `"client"` oder `"none"` |
| `group_formed` | Android meldet eine bestehende Gruppe |
| `is_owner` | dieses Handy ist Gruppenbesitzer |
| `network_name` | Name der Gruppe (WifiP2pGroup) |
| `interface` | z. B. `p2p-wlan0-0` (WifiP2pGroup.getInterface) |
| `own_address` | IPv4 dieser Schnittstelle (java.net.NetworkInterface), `""` wenn unbekannt |
| `owner_address` | WifiP2pInfo.groupOwnerAddress |
| `frequency_mhz` | WifiP2pGroup.getFrequency, 0 wenn unbekannt |
| `clients` | Zahl der Mitglieder, nur beim Besitzer |
| `attempts` | Zahl der `createGroup`/`connect`-Aufrufe seit Dienststart |
| `last_error`, `last_error_ms` | letzter Fehler (bleibt als Verlauf stehen, auch nach Erfolg) |
| `sdk` | Android-API-Stufe |

Ein Dienststart nach `OFF` oder mit ungültigen Angaben schreibt die Datei mit `service_running:false`.

## Fehlerwerte (`last_error`)

- `api_too_old`: API unter 29.
- `name_invalid`, `pass_invalid`, `band_invalid`: Angaben ungültig (Reihenfolge der Prüfung: name, pass, band).
- `permission_missing_nearby_wifi` (API 33+), `permission_missing_location` (API 29 bis 32), `permission_denied_p2p` (SecurityException trotz Prüfung).
- `p2p_unavailable` (kein WifiP2pManager oder kein Channel), `p2p_init_<Ausnahme>`.
- `create_group_failed_<grund>`, `connect_failed_<grund>`, `remove_group_failed_<grund>`; Gründe: `error`, `p2p_unsupported`, `busy`, `no_service_requests`, `code_<n>`.
- `create_group_<Ausnahme>`, `connect_<Ausnahme>`, `remove_group_<Ausnahme>`, `request_info_<Ausnahme>`, `config_<Ausnahme>` (z. B. IllegalArgumentException aus dem Builder), `tick_<Ausnahme>`, `prefs_commit_failed`.

## Nicht getestet

- Alles auf Geräten: kein Gruppenaufbau, kein Beitritt, keine Messung der Latenz, keine Prüfung, ob wirklich kein Dialog erscheint (nach Android-Doku braucht `connect` mit Name und Passwort keine Einladung; nicht belegt).
- Ob der Besitzer-Handy-WLAN gleichzeitig hält (STA plus P2P-Gleichzeitigkeit ist Chipsatz-abhängig; auf manchen Geräten bricht WLAN oder die Gruppe ab oder die Gruppe läuft auf dem Kanal des WLAN, `band` kann dann ignoriert werden).
- Start des Vordergrunddienstes aus der Shell auf Android 12 bis 17 und Wiederaufnahme nach Neustart.
- Verhalten, wenn Android die gespeicherte Gruppe selbst entfernt (Bildschirm aus, Energiesparen): der 30-s-Retry ist dafür gedacht, aber nicht beobachtet.
- Ob `requestGroupInfo` ab Android 13 ohne `NEARBY_WIFI_DEVICES` ablehnt (der Dienst prüft vorab und meldet den Fehler).
- Keine Prüfung, ob Handys im Router-Netz und in der Gruppe die gleichen Adressbereiche (192.168.49.x ist üblich, aber nicht festgelegt) kollisionsfrei nutzen.
- Der Gruppenbesitzer vergibt Adressen selbst (DHCP-Server von Android); Weiterleitung zwischen Gruppe und Router findet nicht statt.
- `WifiP2pConfig.GROUP_OWNER_BAND_*` und `enablePersistentMode(false)` sind nach Android-Doku API 29; auf Geräten nicht probiert.
