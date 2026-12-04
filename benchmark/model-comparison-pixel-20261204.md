# Modellvergleich auf dem Pixel 9 Pro, 04.12.2026

Zwölf prüfbare Aufgaben (`benchmark/model_eval.py`: Fakt, Rechnen, Textaufgabe, Logik, JSON, Werkzeugaufruf, Code lesen, Code schreiben, Extraktion, Übersetzen, Suche in langem Text, genaue Anweisung). Jede Antwort wird von einer festen Regel geprüft, nicht von einem Modell.

Bedingungen für alle Läufe: Modell-Server von der adb-Shell gestartet (llama.cpp master, Build 12984, aus App-Stufe B), vier Threads auf den Kernen 4 bis 7, Kontext 2048, Temperatur 0, Bildschirm aus, Start erst bei höchstens 36,2 °C Akkutemperatur, Wärmeprotokoll alle 15 Sekunden. Rohdaten: `benchmark/results/series-*.json`, `benchmark/results/series-*.thermal.log`, `benchmark/results/model-series-20261204.log`, `benchmark/results/model-series-rerun-20261204.log`.

## Ergebnis

| | Mistral 7B Q4_K_M | Qwythos 9B Q4_K | Qwythos ohne Nachdenken | Inkling-2-Mini Mix-12G |
|---|---|---|---|---|
| richtig, Grenze 400 Tokens | 9 von 12 | 10 von 12 | 11 von 12 | 10 von 12 |
| richtig, abgeschnittene Aufgaben mit 1500 Tokens wiederholt | 9 von 12 | 12 von 12 | (nicht nötig) | 11 von 12 |
| falsch | Logik, Werkzeugaufruf, Code lesen | keine | Code lesen | genaue Anweisung (kein Ende gefunden) |
| Tempo kühl | 5,7 Tok/s | 4,3 Tok/s | (Lauf begann warm) | 3,1 Tok/s |
| Tempo bei rund 40 °C | 1,7 bis 2,3 Tok/s | 1,6 bis 2,2 Tok/s | 2,6 Tok/s | 2,1 bis 2,2 Tok/s |
| Dauer, alle 12 | 4,5 min | 31 min, mit Wiederholung 38 min | 3,4 min | 25 min, mit Wiederholung 44 min |
| erzeugte Tokens | 534 | 3219, mit Wiederholung 4127 | 190 | 2440, mit Wiederholung 4467 |
| Datei | 4,4 GB | 5,8 GB | 5,8 GB | 11,6 GB |
| Arbeitsspeicher nach dem Laden | 4,5 GB | 5,0 GB | 5,0 GB | 5,2 bis 5,5 GB |

## Was die Zahlen sagen

- Qwythos und Inkling haben in der ersten Runde keine Aufgabe falsch beantwortet. Ihre Fehlpunkte dort waren Antworten, die an der 400-Token-Grenze abgeschnitten wurden, weil beide vor der Antwort nachdenken.
- Inkling hat bei der Wiederholung der Aufgabe "nenne genau drei Wochentage" 1500 Tokens lang nachgedacht und nie geantwortet (15 Minuten). Das ist ein echter Fehler.
- Qwythos ohne Nachdenken (`chat_template_kwargs: {"enable_thinking": false}`) löst 11 von 12 in 3,4 Minuten. Es scheitert nur an der Aufgabe, bei der Code im Kopf durchgerechnet werden muss. Damit ist es genauer als Mistral und nicht langsamer. Der Dashboard-Chat fragt deshalb standardmäßig ohne Nachdenken, die Regel "Gründlich nachdenken" schaltet es ein.
- Nach wenigen Minuten Dauerlast laufen alle Modelle auf dem Pixel mit rund 2 Tok/s. Der Akku geht in zwei Minuten von 36 auf 40 °C, das Telefon deckelt den Takt der mittleren Kerne von 2,6 auf bis zu 0,65 GHz. Im Dauerbetrieb bestimmt die Hitze das Tempo, nicht das Modell.
- Mistral mit drei statt vier Threads (`series-mistral-370.json`): gleiche 9 von 12, kühl langsamer (4,9 statt 5,7 Tok/s), am Ende schneller (2,4 bis 2,7 statt 1,7 bis 2,3) und rund zwei Grad kühler.
- Inkling ist ein Mixture-of-Experts-Modell (128 Experten, 8 je Token aktiv, Schichten 6 bis 18 dreimal durchlaufen). Deshalb belegt die 11,6-GB-Datei nur gut 5 GB Arbeitsspeicher.

## Nicht gemessen

- Jeder Lauf ist ein einzelner Durchgang. Die Tempozahlen hängen von der Reihenfolge ab, weil das Telefon während des Laufs wärmer wird.
- Qwythos ohne Nachdenken begann bei etwa 40 °C, nicht kühl. Kühl wäre es schneller.
- Inkling und Mistral ohne Nachdenken sind nicht gemessen (Mistral hat keine Denkphase).
- Längere Kontexte als 2048 Tokens.
