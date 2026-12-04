# Smartphone-Cluster: Engine- und Tuningplan

Stand 2. Dezember 2026. Dies ist eine Recherche und ein späterer Versuchsplan. **Keines der genannten Telefone wurde für diesen Bericht gemessen oder verändert.** Aussagen aus fremden Benchmarks sind keine Prognose für diesen Cluster.

## Entscheidung vorab

**DistAI zuerst als praktischen Kandidaten prüfen**, weil es Android-Koordinator und Worker, RPC, Geräteauswahl und Splitplanung ausdrücklich integriert. Danach **PrivateLM 1.0.7-cluster als eigenständigen Kandidaten** auf denselben Telefonen und mit identischem Modell messen. **prima.cpp** ist ein eigenständiges Forschungsprojekt und dritter Kandidat, kein nachgewiesener Unterbau von PrivateLM: Sein Repository beschreibt Android über Termux und heterogene Schichtverteilung, aber dessen Ergebnisse sind kein Beleg für die App. Ob das konkrete prima-Build vollständig mit Android-Telefon als Koordinator, den vorgesehenen Modellen und ausgeschaltetem Bildschirm funktioniert, ist offen. Erst nach realem Vergleich einen Gewinner festlegen. Quellen: [DistAI](https://github.com/alex8819/DistAi), [PrivateLM-Release](https://github.com/orailnoor/cross-platform-llm-client/releases/tag/1.0.7-cluster), [prima.cpp](https://github.com/OpenCPIL/prima.cpp).

PrivateLM nennt im Release für vier Geräte und ein 26B-Modell etwa 4–5 Token/s, ohne dort Modellquantisierung oder reproduzierbaren Aufbau anzugeben; das ist eine Autorenangabe, kein vergleichbarer Benchmark. Das Release empfiehlt **Displays an**, während WLAN-Wachhalten als Funktion beschrieben wird. Dauerbetrieb mit Displays aus ist daher ein offener Akzeptanztest, kein zugesichertes Ergebnis. Der Pixel mit defektem Display benötigt vorab einen tatsächlich bedienbaren Zugang; seine Eignung als Head ist nicht allein durch 16 GB belegt.

## Vier verschiedene Ziele

1. **Kapazität:** Passt ein bestimmtes Modell samt KV-Cache, Laufzeitpuffern und Android-Reserve überhaupt? Addierte Nenn-RAM-Größen sind kein verfügbarer Gesamtspeicher. Gewichte, lokale Puffer und KV-Speicher werden je nach Engine und Schichtzuordnung verteilt.
2. **Einzelantwort, Decode:** erzeugte Tokens geteilt durch die tatsächliche Decode-Zeit; zusätzlich Zeitabstand zwischen Tokens und p95 erfassen. Eine Pipeline durchläuft beim einzelnen Token mehrere Geräte nacheinander. Mehr Geräte können eine vorhandene Antwort verlangsamen, selbst wenn sie das Modell überhaupt erst ermöglichen.
3. **Prefill und TTFT:** Prefill-Tokens/s getrennt von TTFT ab Client-Request bis zum ersten empfangenen Token messen. Modellstart und Übertragung als zusätzliche Kaltstartzeit ausweisen. Chat-Template, Tokenisierung, Netzwerk, Queue und Sampling können TTFT beeinflussen; ein warmer Prompt-Cache ist ein eigener Test.
4. **Parallele Nutzer:** Summe erfolgreich ausgegebener Tokens / gemeinsame verstrichene Zeit und abgeschlossene Aufgaben pro Minute; pro Request TTFT und p95-Latenz zusätzlich. Repliken eines passenden Modells auf einzelnen Telefonen können mehrere Anfragen parallel abarbeiten, ohne eine einzelne Antwort zu beschleunigen. Batching kann Durchsatz steigern und Latenz erhöhen.

Upstreams [llama-bench](https://github.com/ggml-org/llama.cpp/blob/master/tools/llama-bench/README.md) unterscheidet pp, tg und pg; seine Werte enthalten ausdrücklich weder Tokenisierung noch Sampling. Daher Engine-Mikrobenchmark und echte Streaming-API-Messung getrennt führen.

## Reale Vergleichspunkte – keine Übertragung auf unsere Geräte

[PhoneBorgs dokumentierter Test](https://github.com/dzaczek/phoneborg/blob/main/docs/BENCHMARKS.md#big-brain-one-model-across-phones) nutzte llama.cpp b11136, einen **externen VM-Koordinator**, USB 2.0 mit ADB-Forwarding, 4.096 Kontext, Q8_0-KV und Flash Attention. Pixel 8 Pro + OnePlus 10 Pro erreichten mit **gpt-oss-20b MXFP4** 2,60–2,80 Decode-Token/s und 10,9–12,2 Prompt-Token/s. Mit Qwen3-30B-A3B UD-Q3_K_XL (nur hier als Quellenbefund genannt) fiel Decode bei denselben zwei Telefonen von 2,57 auf 1,66 Token/s mit fünf Telefonen. Vier Geräte mit dichtem Qwen3-32B Q4_K_M erzielten zuerst 0,89, danach 0,29–0,32 Token/s; die Autoren vermuten Speicherdruck. Ein späterer Test meldete 80 °C und HOT auf Geräten: kurze Spitzenwerte sind keine Dauerrate. USB und externer Head entsprechen ausdrücklich **nicht** unserem WLAN-/Telefon-Head-Aufbau.

DistAI berichtet im [Projekt](https://github.com/alex8819/DistAi) eine Verbesserung von 3,5 auf 5,3 Token/s durch Platzierung des Output-Layers auf dem Koordinator statt Übertragung großer Logits, und höhere Prefill-Leistung durch RPC-Repacking. Diese Angaben sind projektspezifisch; Hardware, Modell, Version und Messmethodik im jeweiligen [NOTES](https://github.com/alex8819/DistAi/blob/main/NOTES.md) vor einer direkten Gegenüberstellung prüfen. Die [ROADMAP](https://github.com/alex8819/DistAi/blob/main/ROADMAP.md) enthält auch unbewiesene Ideen und ist kein Nachweis implementierter Beschleunigung.

Das [prima.cpp-Paper](https://arxiv.org/abs/2504.08791) und [Repository](https://github.com/OpenCPIL/prima.cpp) berichten Ergebnisse heterogener Heimgeräte und eigene Planung; die genannte vielfache Beschleunigung ist relativ zu deren Vergleichsaufbau, nicht ein Faktor für diesen Telefoncluster. CPU, GPU, OS, Speicher, Netz und Spekulation müssen bei jedem Vergleich mitgelesen werden.

## Gerätehypothesen, ausdrücklich ungemessen

| Gerät | Rolle zum Start | Zu prüfen |
|---|---|---|
| Pixel 9 Pro, Tensor G4, 16 GB, Display defekt | Kandidat für Koordinator und größte Gewichtsmenge | Bedienbarkeit, RAM unter Last, funktionierender Headless-Betrieb, tatsächliche CPU/GPU- und Wärmeleistung; keine NPU-Annahme. |
| OnePlus 8 Pro, Snapdragon 865, 8 oder 12 GB | erster Worker; alternativ Head | tatsächliche RAM-Variante, freie Reserve, CPU-Kerne, Durchsatz und WLAN. |
| Galaxy Z Flip4, Snapdragon 8+ Gen 1, 8 GB | zweiter Worker bzw. Head-Vergleich | verfügbares RAM, nachhaltige Wärmeleistung, OS-Hintergrundverhalten; in sicherer, stabiler Position betreiben. |
| LG V30, Snapdragon 835, 4 GB | zunächst ausgeschlossen; später kleiner isolierter A/B-Test | ISA-Unterstützung tatsächlich auslesen, RAM-Reserve und Rechenanteil; nur aufnehmen, wenn nötig oder messbar nützlich. |
| Blackview, Modell unbekannt | zunächst nicht einplanen | exaktes Modell, SoC, RAM, Android, ARM-Funktionen und Zustand inventarisieren. |

Der Head ist nicht automatisch der schnellste oder speichergrößte Kandidat: Er trägt lokale Modellanteile, Scheduling, Tokenisierung und API sowie WLAN-Verkehr. Pixel, OnePlus und Flip4 einzeln und bei Bedarf als Head vergleichen. Erst mit wenigen tragfähigen Geräten beginnen; neue Telefone einzeln hinzufügen. Wenn das Modell auf einem Gerät bei brauchbarer Reserve passt, ist dessen Einzelbetrieb die Pflicht-Baseline.

## Netzwerk und Split

Für Inferenz direkte private LAN-Adressen nutzen; Tailscale dient vorrangig Verwaltung und Zugang, solange ein direkter lokaler Pfad tatsächlich funktioniert. Upstream bezeichnet [llama.cpp RPC](https://github.com/ggml-org/llama.cpp/blob/master/tools/rpc/README.md) ausdrücklich als fragilen, unsicheren Proof of Concept: nur im vertrauenswürdigen privaten Netz betreiben, nicht öffentlich exponieren. Eine API-Absicherung ersetzt keine RPC-Absicherung. PrivateLM und DistAI jeweils auf ihre tatsächliche Architektur und Schnittstellen prüfen.

Bei **Layer-/Pipeline-Split** wandern Aktivierungen zwischen Schichtgruppen; bei einem einzelnen Token summieren sich Rechenzeit, Synchronisation und Übertragungen. Bei **Tensor-Split** werden Operationen verteilt und können häufige Synchronisationen/Reduktionen pro Schicht auslösen. Ob ein bestimmtes Build Tensor-Split über seine konkreten RPC-Backends überhaupt unterstützt, ist offen; nicht aus einem CLI-Flag ableiten. WLAN teilt Airtime zwischen Geräten, kann Pakete wiederholen und Jitter erzeugen; ein sternförmiger RPC-Head kann mehrere Funkübertragungen je Datenpfad verursachen. Entscheidend sind gemessene Nutzdaten, Verbindungswege und Tail-Latenz, nicht die angezeigte WLAN-Linkrate. Layer-Split ist die erste Hypothese, keine allgemeine Garantie.

Reihenfolge: erst unbelastete Erreichbarkeit und RTT-Verteilung sowie Paketverlust messen, anschließend den Ping **beenden**, dann Durchsatz zwischen Head und jedem Worker einzeln in beide Richtungen prüfen. Danach den Durchsatztest beenden und erst den Inferenztest starten. Keine parallelen Ping- und Durchsatztests; kein Mesh-Neustart und keine Router-Änderung. Ohne gleichzeitige Lastmessung lassen sich belastete RTT oder Retransmits nicht direkt daraus ableiten: falls Geräte-/AP-Zähler ohne zusätzlichen Messverkehr verfügbar sind, vorher/nachher lesen und Differenz mit Vorbehalt dokumentieren. Wechsel des Heads und Zahl aktiver Worker als separate Versuche. Kein kabelgebundenes Ergebnis als WLAN-Ergebnis ausgeben.

## Geordnete Versuchsmatrix

Gemeinsame Vorgaben: dieselbe GGUF-Datei mit SHA-256, Engine-/RPC-Builds, Chat-Template, Seed und Sampling, aktive Expertenzahl laut Modellstandard, Kontext, Netz, Leistungs- und Ladezustand erfassen. Modelle nur rechtmäßig verwenden. Für einen nicht Qwen-basierten Start etwa Llama 3.2 1B oder 3B Instruct Q4_K_M als Kleinmodell; für verteilte Kapazität ein auf beiden Engines tatsächlich unterstütztes größeres Llama- oder Mistral-GGUF nach vorherigem Fit-Test wählen. Qwen für diese Versuche nicht als Standard einsetzen. Unterschiedliche Engines nur vergleichen, wenn gleicher Modellinhalt, Quant, Kontext und Semantik unterstützt werden. Unbekannt oder nicht unterstützt explizit markieren.

Jede Zeile verändert **eine** Variable gegenüber der aktuellen Referenz. Aufwärmung getrennt markieren, mindestens drei gültige Wiederholungen, Reihenfolge A–B–B–A oder gegenbalanciert, Starttemperatur und Ladezustand ähnlich halten. 512 Prompt-/128 Output-Tokens als erster reproduzierbarer Punkt; 2.048 Prompt-Tokens und größerer belegter Kontext als eigener Realitätscheck. Tatsächliche Tokenzahlen nach Template protokollieren; EOS-bedingte kurze Antworten nicht als identischen 128-Token-Lauf ausgeben. Kalt- und Warm-Cache getrennt. Bei Temperaturdrift zuerst abkühlen, keine scheinbar vergleichbaren Werte erzeugen.

| Reihenfolge | Eine Änderung / Vergleich | Zweck und Entscheidung |
|---|---|---|
| 0 | Inventar, Zugang, LAN und Screen-off prüfen | Gerät, RAM, ISA, Version, Netz, Akku, Temperatur; kein Gerät mit unbeherrschbarem Bildschirmverlust als Head annehmen. |
| 1 | CPU-Einzelgerät, ein Gerät je Lauf | pp, tg, TTFT und Speicherreserve; für jedes passende Telefon dieselbe Baseline. |
| 2 | Head-Wahl bei gleichem Modell und gleicher Knotenzahl | Pixel/OnePlus/Flip4 als Head, sofern funktionsfähig; vollständigen Pfad vergleichen. |
| 3 | Ein Worker hinzufügen; zunächst Pixel + stärkster gemessener Kandidat | Nur ein Modell verwenden, das mit und ohne Worker passt; Kapazität und Decode getrennt bewerten. |
| 4 | Einen weiteren Worker hinzufügen | Split-Anteile und Reserve festhalten; langsamere Geräte, insbesondere LG, nur einzeln und separat testen. |
| 5 | Schichtanteil eines Knotens ändern | RAM-Reserve respektieren; höhere Anteile für schnellere Geräte als Hypothese, nicht blind proportional zu RAM. Output-Layer wenn unterstützt separat auf Head versus Worker. |
| 6 | Threadzahl variieren | z. B. 2, 4, passende Zahl großer Kerne, alle Kerne; wenn verfügbar Prefill- und Decode-Threads getrennt. Danach Affinität als eigene Variable; keine garantierte Überlegenheit großer Kerne. |
| 7 | Batchgröße, dann separat Microbatch | Prefill und Speicher messen, Decode/TTFT nicht aus pp ableiten. Nur tatsächlich unterstützte Werte setzen; OOM als Ergebnis festhalten. |
| 8 | Kontextlänge, danach separat K/V-Cache-Typ | KV-Speicher, lange-Kontext-Decode und Qualität messen; gleiche tatsächliche Kontexte vergleichen. Quantisierter KV-Cache kann Qualität ändern. |
| 9 | Quantisierung derselben Modellfamilie | Q4_K_M als Ausgangspunkt; höher/niedriger nur getrennt, Qualität und Fit mitprüfen. Andere Quantisierung ist kein reiner Engine-Vergleich. |
| 10 | CPU gegen tatsächlich verfügbares GPU-Backend | Vulkan/OpenCL nur wenn Build und Treiber es wirklich ausweisen; CPU-Offload-Anteil, Speicher, Genauigkeit und Stromverbrauch dokumentieren. |
| 11 | DistAI gegen PrivateLM, danach prima.cpp | Nur gleiche Modell-/Qualitäts-/Kontextbedingungen; Einschränkungen und fehlende Einstellbarkeit dokumentieren. Deren interne Versionen nicht beliebig mischen. |
| 12 | Display aus bei sonst identischem Lauf | Erst mit Display an Baseline, dann Display aus über längere Generierung und Wiederaufnahme; WLAN, Dienste, Latenz und Abbrüche beobachten. |
| 13 | Gleichzeitige Anfragen: 1, 2, 4 | Gleicher Request-Mix und Startzeitpunkt; Repliken gegen verteiltes Modell jeweils getrennt, aggregierten Durchsatz und pro-Request-p95 berichten. |
| 14 | Spekulation aus/an | Nur nach stabiler Baseline; Akzeptanzrate, Draft-Ressourcen, unterschiedlichen Promptarten und kalten Caches erfassen. Ausschalten, wenn zuverlässig langsamer oder Ausgabe-/Verteilungssemantik nicht nachgewiesen. |
| 15 | 30–60 Minuten Dauerlast | Tokens/s pro Zeitfenster, Temperaturen, Taktraten soweit verfügbar, Akku/Ladung, Fehler und Screen-off-Erreichbarkeit; anschließend kalte mit warmen Werten vergleichen. |

Reihenfolge kann bei nicht passender Hardware ausgesetzt werden; fehlende Funktion nie durch eine stillschweigend veränderte andere Variable ersetzen. Praxisrelevanz vor automatischem Vollfaktoriellen: nur vielversprechende Konfigurationen vertiefen.

## Prozessor, Cache, Wärme und Korrektheit

Android-/ARM-Binaries passend zur tatsächlich ausgelesenen ISA einsetzen; ein auf neueres ARM gezieltes Binary auf dem LG kann ungeeignet sein. Thread-Overhead, RAM-Bandbreite und Thermik machen „alle Kerne“ nicht automatisch optimal. [PhoneBorg](https://github.com/dzaczek/phoneborg/blob/main/docs/BENCHMARKS.md#big-brain-one-model-across-phones) berichtet für seinen konkreten Zwei-Telefon-Test 1,8 Token/s mit allen Kernen und 2,5 mit großen Kernen; das ist eine Testhypothese, keine Zusage für andere Telefone.

Gewichtsquantisierung, KV-Quantisierung, Flash Attention, Modellarchitektur, Anzahl aktiver Experten und Kontextlänge verändern Speicher und gegebenenfalls Qualität. MoE kann bei vielen gespeicherten, wenigen pro Token aktiven Parametern anders skalieren als ein dichtes Modell; das macht 30B MoE und 30B dense nicht gleichwertig. **Aktive Experten nie stillschweigend reduzieren**, um eine bessere Zahl zu erzeugen. Falls experimentell gewünscht, als gesonderte Qualitätsänderung beschriften und gegen Standard mit denselben Aufgaben prüfen.

Spekulatives Decoding ist workload- und implementierungsabhängig: [PhoneBorg](https://github.com/dzaczek/phoneborg/blob/main/docs/BENCHMARKS.md#speculative-decoding) fand auf einem Pixel 8 Pro mit Qwen3-4B Q4_K_M 4,92 Token/s ohne, 2,20 mit Draft-Modell; bei einem externen Head half es teils Code/JSON und schadete Prosa/Übersetzung. Dort erzeugte wiederholter identischer Prompt mit persistierendem N-Gramm-Pool sogar einen Replay-Artefakt. Für unseren Telefon-Head ist der Effekt offen; frische Prompts und Cachezustand dokumentieren.

CPU ist die belastbare Ausgangsbasis. [llama.cpp dokumentiert](https://github.com/ggml-org/llama.cpp/blob/master/docs/backend/snapdragon/README.md) CPU, Adreno OpenCL und ein experimentelles Hexagon-Backend für geeignete Snapdragon-Konfigurationen. Das beweist weder NPU-Unterstützung für Snapdragon 835/865/8+ Gen 1 noch für Tensor G4 oder eine bestimmte App. Device-Listing und tatsächlich ausgeführte Operatoren/Logs prüfen; ein NPU-Marketingname oder das Laden einer Bibliothek ist kein Inferenzbeweis. Vulkan ist ebenfalls ein gesondertes Backend, nicht gleichbedeutend mit NPU.

Bei Screen-off Wachzustand der App, WLAN und Verbindungsabbrüche tatsächlich beobachten; geplante Foreground-Service-/Akku-Ausnahme nur bei Bedarf und gerätespezifisch. Keine Überbrückung von Schutzmechanismen als Leistungstrick. Bei HOT-/kritischer Temperatur, Akku-Aufblähung, Ladeproblemen, wiederholten OOMs, Swap-Sturm, fehlerhaften Ausgaben oder Verlust eines Geräts: Test stoppen, abkühlen bzw. Fehler beheben. Temperaturwerte sind gerätespezifisch; keine erfundene universelle Gradgrenze. Ein Gewinn gilt erst als belastbar, wenn er in Wiederholungen und im warmen Dauerbetrieb über der beobachteten Streuung liegt und keine relevanten Fehler/Qualitätseinbußen verursacht.

## Minimaler Ergebnisdatensatz pro Lauf

Als JSONL je Lauf, Rohwerte behalten; `null` bedeutet unbekannt, nicht null gemessen:

```json
{"run_id":"...","utc":"...","engine":"...","engine_version":"...","rpc_builds":[],"head":"...","nodes":[],"device_facts":{},"network":{"path":"LAN","band":"unknown","idle_rtt_ms":null,"throughput_mbps":null},"model":{"name":"...","sha256":"...","quant":"...","active_experts":"model-default"},"context_tokens":4096,"prompt_tokens_actual":512,"output_tokens_actual":128,"settings":{"split":[],"threads":{},"affinity":{},"batch":null,"ubatch":null,"kv_k":"...","kv_v":"...","backend":"CPU","speculation":"off","cache":"cold"},"screen":"off","thermal_start":{},"thermal_end":{},"ttft_ms":null,"prefill_tokens_per_s":null,"decode_tokens_per_s":null,"inter_token_p95_ms":null,"aggregate_tokens_per_s":null,"memory":{},"errors":[],"quality_check":"...","result":"PASS|FAIL|INCONCLUSIVE"}
```

Zusätzlich Prompt-Identität bzw. datenschutzgerechten Hash, Wiederholungsnummer, Cache-Vorbefüllung, Modellladezeit, tatsächliche Parallelität und Rohmesspunkte erfassen. Ohne Originalprompt kann dessen Inhalt später nicht reproduziert werden; deshalb Testprompts sicher und versioniert separat vorhalten. PASS bedeutet vollständiger erfolgreicher Lauf mit korrekter Ausgabe und ausreichender Reserve, FAIL einen konkret dokumentierten Defekt, INCONCLUSIVE fehlende Evidenz oder nicht vergleichbare Bedingungen. Median und Streuung aus Einzelläufen, p95 nur bei genügend Einzelmesspunkten ausweisen; eine Stichprobe ergibt keine verlässliche p95.

## Cannot-Miss / Quellenprüfung

- **PASS Quellenlage:** Primärquellen zu DistAI, PrivateLM-Release, prima.cpp, llama.cpp und PhoneBorg sind verlinkt; deren Aussagen und reale Geräte bleiben getrennt von Hypothesen.
- **FAIL/noch offen:** kein echter Geräte-, Durchsatz-, Screen-off-, Thermal- oder End-to-End-Test; keine Engine als Sieger belegt. PrivateLMs angegebene 26B-Rate ist nicht reproduzierbar genug für einen fairen Vergleich. Aktuelle APK-Buildinhalte, RPC-Versionen und Android-/Modellkompatibilität müssen am konkreten Release überprüft werden.
- **Pflicht vor Ergebnis:** telefonbasierter Koordinator, direktes LAN, Display aus, korrekte vollständige Antwort, stabile Worker und Speichersicherheit im Dauerlauf nachweisen. Beim Vergleich keine heimliche Reduktion der Experten, des Kontexts oder der Ausgabequalität. Langsamen Knoten auch ganz weglassen testen; Kapazität und Geschwindigkeit getrennt bewerten.

## Ergänzung 3. Dezember: WLAN-Locks bei ausgeschaltetem Display

In der bisher eingesetzten DistAI-Variante wählt `NodeService.kt` ab Android API 29 ausschließlich `WIFI_MODE_FULL_LOW_LATENCY`. Laut aktueller [Android-Referenz](https://developer.android.com/reference/android/net/wifi/WifiManager#WIFI_MODE_FULL_LOW_LATENCY) wirkt dieser Lock nur bei WLAN-Verbindung, eingeschaltetem Bildschirm und App im Vordergrund. Ein gehaltener Lock ist deshalb kein Nachweis wirksamer Funkoptimierung im gewünschten Display-aus-Betrieb.

Für API 29–33 ist `WIFI_MODE_FULL_HIGH_PERF` ein gezielter Vergleichskandidat: Die dokumentierte Wirkung umfasst auch ausgeschaltetes Display und Hintergrundbetrieb, soweit die Hardware unterstützt. Ab API 34 wird HIGH_PERF automatisch auf LOW_LATENCY mit dessen Einschränkungen abgebildet; ein einfacher Moduswechsel verspricht dort keinen Nutzen. Quelle: [Android HIGH_PERF](https://developer.android.com/reference/android/net/wifi/WifiManager#WIFI_MODE_FULL_HIGH_PERF).

Das noch nicht installierte **CPU-tunbare Debug-A/B-Paar** ist vorbereitet: `apk/DistAI-screenoff-wifi-cpu-tuning-api29-lowlatency-baseline-debug.apk` behält ab API 29 LOW_LATENCY, während `apk/DistAI-screenoff-wifi-cpu-tuning-candidate-debug.apk` ausschließlich für API 29–33 HIGH_PERF wählt und ab API 34 LOW_LATENCY behält. Beide enthalten dieselbe strikte optionale Coordinator-CPU-API (`cpu_threads`, `batch_threads`, `poll`), sodass ein später gewählter Threadwert unter beiden WLAN-Modi fair konstant bleiben kann. Beide APKs belegen im paketierten Manifest `application-debuggable`, haben denselben Debug-Signer, dieselben ABIs sowie identische native Bibliotheken; der kontrollierte ZIP-Vergleich zeigt allein `classes3.dex` als abweichenden Eintrag. Vollständige Hashes, API-Bereiche und das Mess-Gate stehen in `apk/DistAI-screenoff-wifi-cpu-tuning-debug-ab.provenance.json`. Keines der APKs wurde auf einem Telefon installiert oder gestartet. Nach Sicherung und Baseline müssen gleiche Geräte, Modell, Split, CPU-Parameter und Displayzustand mit tatsächlichen Lock-/Wi-Fi-Zuständen und wiederholten Tokenraten verglichen werden. Vorhandener Partial-CPU-Wakelock und DistAI-Keepalive sind davon getrennt. Keine Routeränderung und keine parallelen Ping-Messungen.


### Interpretation des bisherigen UDP-Tests

`DistAi/app/src/main/java/com/distai/app/Keepalive.kt` sendet Antworten periodisch an den festen `Native.KEEPALIVE_PORT` des Peers, nicht an den Quellport des empfangenen Pakets. Ein Testclient, der von einem zufälligen lokalen UDP-Port sendet und ausschließlich dort auf Antworten wartet, kann daher null Antworten sehen, obwohl der Phone-Keepalive arbeitet. Der frühere Test mit null Antworten ist kein Funktionsnachweis und kein Ausfallnachweis für diesen Protokollpfad. Vor einem späteren gezielten A/B-Test muss der dokumentierte feste Rückport konfliktfrei geprüft und tatsächlich beobachtet werden. Während Rohsicherungen oder Tokenmessungen keine zusätzlichen Ping-/Durchsatztests starten.

### REDMAGIC 6: aktiven Lüfter gesondert prüfen

REDMAGIC nennt für die 6-Serie einen eingebauten Lüfter als Bestandteil des Kühlsystems ([Herstellerankündigung](https://global.redmagic.gg/blogs/press/redmagic-6-and-redmagic-6-pro-available-globally-on-april-9th-starting-from-599-599-509)). Das ist ein weiterer konkreter Kandidat für nachhaltige Leistung auf Phone07: vor Ort vorhandene OEM-Lüftereinstellungen lesend erfassen, beim späteren Dauerlastvergleich einen unterstützten Modus mit dokumentiertem Altwert testen und Temperaturen sowie Tokenrate tatsächlich messen. Keine Lüfter-/Kühlungsdienste beim Entrümpeln entfernen, keine Temperatur- oder Taktschutzfunktion deaktivieren. Die App-Bedienung, der aktuelle Lüfterzustand und ein LLM-Gewinn sind am konkreten Gerät bislang nicht verifiziert; keine Drehzahl aus Angaben anderer Varianten übernehmen.

### Physisches Display aus und Android-Schlafzustand getrennt messen

Die [scrcpy-Gerätedokumentation](https://github.com/Genymobile/scrcpy/blob/master/doc/device.md) unterscheidet das Abschalten des Panels während der Fernbedienung (`--turn-screen-off`) vom Einschlafen des Geräts. `--stay-awake` wirkt beim Laden und stellt den vorherigen Wert beim Ende wieder her. Ab Android 15 dokumentiert scrcpy außerdem `adb shell cmd display power-off 0` für das Display. Videoübertragung lässt sich gesondert abschalten ([Videodokumentation](https://github.com/Genymobile/scrcpy/blob/master/doc/video.md)).

Für die spätere A/B-Reihe ist deshalb neben Android-Schlafzustand ein weiterer zulässiger Kandidat: physisches Panel dunkel, Betriebssystem für Fernbedienung weiter aktiv, ohne unnötige Video-/Audioübertragung. Das könnte WLAN-/Foreground-Verhalten ändern; das ist eine Hypothese, kein gemessener Gewinn und kein Beleg dafür, dass ein Android-LOW_LATENCY-Lock dann tatsächlich wirksam ist. Vor Nutzung müssen aktuelle lokale scrcpy-Optionen, physischer Displayzustand, Wakefulness, tatsächlicher WLAN-Lockzustand und vorhandener Rückweg geprüft werden. Der defekte Pixel darf nicht für eine unkontrollierte Display-Aufweckprobe verwendet werden. Keine solche Änderung während der laufenden Sicherungen vorgenommen.
