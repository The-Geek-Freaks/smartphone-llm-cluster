# WLAN-Stromsparen, Wachhalten und Schichtverteilung – Messungen vom 4. Dezember 2026

Alle Messungen vom Steuerrechner aus gegen die echte Flotte, Displays aus. Jede Zahl ist eine Beobachtung zu ihrem Zeitpunkt, kein Dauerwert.

## 1. Befund: Die WLAN-Sperre von DistAI wirkt bei dunklem Display nicht

- Quelltext: `DistAi/app/src/main/java/com/distai/app/NodeService.kt` wählte ab API 29 `WIFI_MODE_FULL_LOW_LATENCY`, darunter `WIFI_MODE_FULL_HIGH_PERF`.
- Android-Doku (developer.android.com, WifiManager): LOW_LATENCY ist nur aktiv, wenn das Display an ist und die App im Vordergrund läuft. HIGH_PERF hält das Stromsparen auch bei dunklem Display aus, ist ab API 34 aber veraltet und wird dort durch LOW_LATENCY ersetzt.
- `dumpsys wifi` zeigte die gehaltene Sperre: Typ 4 (LOW_LATENCY) auf Blackview, OnePlus, Pixel, REDMAGIC; Typ 3 (HIGH_PERF) auf dem LG V30.

## 2. Leerlauf-Latenz je Handy (Echo vom LG V30, je 6 Echos im Sekundentakt)

| Ziel | API | ohne Wachhalten (Median, mehrere Reihen) | mit 20 Paketen/s vom Steuerrechner | mit 5 Paketen/s |
|---|---|---|---|---|
| Blackview | 30 | 77–268 ms, max 295 | 7,8 ms, max 9 | 7,4 ms, max 213 |
| REDMAGIC | 30 | 31–74 ms, max 222 | 10,1 ms, max 43 | 11,2 ms, max 131 |
| Flip4 | 35 | 41–68 ms, max 111 | 10,5 ms, max 34 | 27,4 ms, max 77 |
| Pixel, OnePlus, M13, POCO, ZTE | 28–37 | 6–10 ms | nicht gemessen | nicht gemessen |

Ein Echo alle 200 ms reicht nicht; die Ausreißer bleiben.

## 3. Wirkung auf verteilte Inferenz

Mistral 7B Q4_K_M, Kontext 2048, Pixel (Koordinator, 1 Schicht) + Blackview (6) + REDMAGIC (25), Benchmark-Endpunkt mit 128 Tokens, zwei Runden im Wechsel:

| | gültige Läufe | Tokens/s |
|---|---|---|
| ohne Wachhalten | 4 | 1,012 · 0,995 · 1,020 · 0,996 |
| mit Wachhalten (`ping -q -i 0.05` je Teilnehmer) | 4 | 1,438 · 1,412 · 1,413 · 1,418 |

Mittel 1,006 gegen 1,420, also +41 %. Ein fünfter Lauf mit Wachhalten brach nach 77 s ab: Der llama-Server auf dem Pixel beendete sich mit SIGABRT (10:34:26), die RPC-Server der Worker liefen weiter. Ursache nicht geklärt; in drei weiteren Läufen trat es nicht wieder auf.

Folge: Im Dashboard-Backend läuft die Regel „Funk wachhalten" (`keepalive_step` in `dashboard/backend/server.py`). Live gesehen bei einem verteilten SmolLM2-Chat: zwei Echo-Prozesse 0,5 s nach Beginn, keine mehr nach dem Ende.

## 4. Was ein früherer Versuch dazu sagt

Im Quelltext stand: „The screen-off HIGH_PERF trial on Android 10–13 showed no robust throughput gain." Ein Beleg dazu liegt nicht bei. Vermutung, ungeprüft: Der Versuch lief mit einem kleinen, schnellen Modell, dessen dichter Paketverkehr die Funkteile ohnehin wach hält; die Wartezeiten entstehen erst bei wenigen Tokens pro Sekunde.

## 5. Vorbereitet, nicht ausgerollt: DistAI mit zusätzlicher HIGH_PERF-Sperre

`apk-wifilock-20261204/` enthält ein gebautes APK (SHA-256 `17ea1a6d…`), das auf API 29–33 beide Sperren hält. Ein Neubau der unveränderten Quelle war bytegleich zum installierten `57ae0f0f…`. Nicht installiert, weil das Wachhalten vom Steuerrechner aus dasselbe ohne App-Tausch erreicht und auch Flip4 und Pixel abdeckt. Die Quelländerung liegt uncommittet in `DistAi/`; der Ordner ist damit einen Schritt weiter als das, was auf den Handys läuft.

## 6. Schichtverteilung: Gewichtung auf den schnellen Koordinator war langsamer

Gleiche drei Handys, Pixel 30 / Blackview 1 / REDMAGIC 1 statt 1 / 6 / 25, Wachhalten aktiv: drei Benchmark-Läufe, alle `completion_timeout` nach 180 s, also unter 0,71 Tokens/s gegenüber 1,41. Nicht untersucht, warum. Der verteilte Start lief ohne die CPU-Einstellung (4 Threads, Batch 4, Poll 100), die das Pixel im Einzelbetrieb hat; ob das die Ursache ist, ist offen. Der Berechner erzwingt deshalb keine Schichtzahlen.

Zum Vergleich: Mistral allein auf dem Pixel läuft mit rund 4,5 Tokens/s. Keine heute gemessene verteilte Variante kam über 1,44.

## 7. Was zusätzliche Funkwege noch bringen könnten

Rechnung aus den Messwerten, keine eigene Messung: Mit Wachhalten liegt eine Strecke bei 8–10 ms. Bei zwei entfernten Workern sind das etwa 20–40 ms von rund 700 ms je Token, also um 5 %. Mehr kann eine bessere Direktverbindung (Wi-Fi Direct, Hotspot auf dem Koordinator) in dieser Anordnung nicht holen. Bluetooth und NFC tragen keine Modelldaten (`multipath-links-research-20261204.md`). Hardware laut `pm list features`: Wi-Fi Direct und Bluetooth LE auf allen neun, NFC auf acht (nicht ZTE).

## Nicht übersehen

- Alle Latenzen sind ICMP-Echos, keine TCP-Messungen und kein Durchsatz.
- Die +41 % gelten für diese eine Anordnung und dieses Modell.
- Das Wachhalten erhöht Stromaufnahme und Wärme der beteiligten Handys, ungemessen.
- Der Geschwindigkeitswert des Berechners ist DistAIs Eigenmessung (Speicherdurchsatz). Sie sieht das Flip4 vor dem Pixel; eine frühere Messung mit SmolLM2 sah es umgekehrt. Echte Token-Messungen je Handy fehlen als Grundlage.
