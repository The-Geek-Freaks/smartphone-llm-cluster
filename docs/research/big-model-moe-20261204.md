# 27B-Klasse auf dem 9-Handy-Cluster: dicht oder MoE, verteilt oder einzeln?

Stand 4. Dezember 2026. Reine Webrecherche und Rechnung; kein Gerät, kein Download, kein ssh. Webseiten wurden über ein Zusammenfassungsmodell gelesen (WebFetch/WebSearch): Dateigrößen stammen aus der Hugging-Face-Datei-API (Bytes, `huggingface.co/api/models/<repo>/tree/main`), alles andere ist zweite Hand. Notation: **Beleg** (Quelle sagt es), **Rechnung/Deutung** (mein Schluss), **U** = Unsicherheit (niedrig/mittel/hoch). In keiner gelesenen Webseite stand ein an mich gerichteter Befehl; nichts war zu verwerfen.

Nicht doppelt: Maßnahmenliste, RPC-Mechanik, Wachhalten, Engine-Vergleich stehen in `deep-tps-optimization-20261204.md` (dort Abschnitte 2, 5, 6; Maßnahmen 1, 2, 7, 8, 12). Hier nur, was für ein Modell von 24-30 Mrd. Parametern neu ist.

## Kurzfazit

1. **Ja, ein MoE ist klar besser als ein dichtes 24-27B**, aber nur um den Faktor ca. 2-4, nicht um Größenordnungen: Verteilt über WLAN erwarte ich MoE ca. 0,7-2,2 Tok/s, dicht ca. 0,2-0,9 Tok/s (Rechnung, U hoch). Gemessen (USB, Fremdprojekt): MoE 2,6-2,8 Tok/s auf zwei Handys, dichtes 24B/27B auf drei Handys 0,3-1,15.
2. **Schnellste Betriebsform: nicht verteilen.** Ein MoE mit Datei ca. 9-12 GB auf dem Pixel allein (mmap-Überlauf klein) schlägt jede Aufteilung, sobald das Entschlacken den freien RAM Richtung 11-12 GiB hebt (Rechnung, U hoch).
3. Ein Gemma-MoE **"26B-A4B" existiert** (Gemma 4, 25,2 B gesamt, 3,8 B aktiv, Apache 2.0) und lädt in llama.cpp ab Build b8637 (2.4.2026); unser Build 11551 ist neuer (Beleg Build-Zahl, Enthaltensein unverifiziert).
4. Alle Experten müssen über RPC im RAM der Knoten liegen (Beleg: Worker-Gewichte sind anonymer RAM). MoE spart Rechenzeit je Token, nicht Speicher und nicht Netzwerk-Übergänge.
5. Empfehlung: gpt-oss-20b (MXFP4, 12,1 GB, einzige 20B-MoE mit Handy-Messung) und Gemma 4 26B-A4B (UD-IQ3_XXS 11,4 GB) zuerst einzeln auf dem Pixel messen; verteilen nur mit 2 Knoten (Pixel + REDMAGIC). Dichtes 27B nicht.
6. **"Gemma 3 27B-A2B Turbo-RPC" ist nicht belegbar**: weder Modell noch llama.cpp-Funktion gefunden (Abschnitt 6).

## Kandidatentabelle

Dateigrößen in Bytes aus der HF-Datei-API; GB = 10^9, GiB = 2^30. "Plan" = Mindestzahl Handys nach Planer-Formel (Koordinator 0,6 x verfügbar - 600 MiB, jeder weitere 0,5 x verfügbar - 600 MiB), Bedarf = Datei + KV f16 bei 4096 Kontext. "Real" = Datei + KV + 0,2 GiB Rechenpuffer gegen (verfügbar - 0,6 GiB je Knoten; die 0,6 GiB sind die Reserve der DistAI-App, 400 MB + 200 MB, `NOTES.md:133`). Knoten absteigend nach freiem RAM: Pixel, REDMAGIC, Blackview, OnePlus, POCO, Flip4, ZTE, M13, LG. Summe aller Knoten: Planer 15,0 GiB, real 33,3 GiB (Rechnung aus Ihren Zahlen). "-" = nicht erreichbar mit allen neun.

### Dichte Modelle

| Modell | Gesamt/aktiv | Lizenz | Quant (Repo) | Bytes | GB / GiB | KV 4096 | Plan | Real |
|---|---|---|---|---|---|---|---|---|
| Gemma 3 27B-it | 27,4 B / 27,4 B | Gemma-Lizenz (`license:gemma`, kein Apache) | Q2_K (unsloth) | 10 503 720 672 | 10,50 / 9,78 | 1,94 GiB | 4 | 2 |
| | | | Q3_K_M | 13 437 640 416 | 13,44 / 12,51 | 1,94 | 7 | 2 |
| | | | Q4_K_M | 16 546 688 736 | 16,55 / 15,41 | 1,94 | - | 3 |
| | | | UD-IQ3_XXS | 10 810 020 960 | 10,81 / 10,07 | 1,94 | 4 | 2 |
| Mistral Small 3.2 24B | 24,0 B / 24,0 B | Apache 2.0 | Q2_K (unsloth) | 8 890 338 848 | 8,89 / 8,28 | 0,62 | 3 | 1 |
| | | | Q3_K_M | 11 474 095 648 | 11,47 / 10,69 | 0,62 | 4 | 2 |
| | | | Q4_K_M | 14 333 922 848 | 14,33 / 13,35 | 0,62 | 6 | 2 |
| | | | UD-IQ3_XXS | 9 409 220 128 | 9,41 / 8,76 | 0,62 | 3 | 2 |
| Gemma 4 31B-it (dicht, Referenz) | 30,7 B / 30,7 B | Apache 2.0 | Q3_K_M (unsloth) | 14 736 608 192 | 14,74 / 13,72 | KV nicht ermittelt | 6 | 2 |
| | | | Q4_K_M | 18 323 733 440 | 18,32 / 17,07 | nicht ermittelt | - | 3 |
| | | | UD-Q2_K_XL (kein Q2_K im Repo) | 11 774 991 296 | 11,77 / 10,97 | nicht ermittelt | 4 | 2 |

### MoE-Modelle

| Modell | Gesamt/aktiv (Experten) | Lizenz | Quant (Repo) | Bytes | GB / GiB | KV 4096 | Plan | Real |
|---|---|---|---|---|---|---|---|---|
| **gpt-oss-20b** | 21 B / 3,6 B (32 Exp., 4 aktiv) | Apache 2.0 | MXFP4 (ggml-org, einzige Stufe) | 12 109 566 624 | 12,11 / 11,28 | 0,19 (SWA kleiner) | 4 | 2 |
| **Gemma 4 26B-A4B-it** | 25,2 B / 3,8 B (128 Exp., 8 aktiv) | Apache 2.0 | UD-IQ2_M (unsloth) | 10 014 755 296 | 10,01 / 9,33 | 0,86 (Rechnung, SWA kleiner) | 3 | 2 |
| | | | UD-Q2_K_XL (kein Q2_K im Repo) | 10 546 934 240 | 10,55 / 9,82 | 0,86 | 3 | 2 |
| | | | UD-IQ3_XXS | 11 416 548 832 | 11,42 / 10,63 | 0,86 | 4 | 2 |
| | | | UD-Q3_K_M | 12 728 497 888 | 12,73 / 11,85 | 0,86 | 5 | 2 |
| | | | UD-Q4_K_M | 16 947 541 728 | 16,95 / 15,78 | 0,86 | - | 3 |
| Qwen3-30B-A3B (nur Messreferenz, siehe Cannot-Miss) | 30,5 B / 3,3 B (128 Exp., 8 aktiv) | Apache 2.0 | Q2_K (unsloth) | 11 258 610 240 | 11,26 / 10,49 | 0,38 | 4 | 2 |
| | | | Q3_K_M | 14 711 847 488 | 14,71 / 13,70 | 0,38 | 6 | 2 |
| | | | Q4_K_M | 18 556 686 912 | 18,56 / 17,28 | 0,38 | - | 3 |
| | | | UD-IQ3_XXS | 12 888 085 056 | 12,89 / 12,00 | 0,38 | 5 | 2 |
| GLM-4.7-Flash | ca. 30 B / ca. 3 B | MIT | Q2_K (unsloth) | 11 344 720 224 | 11,34 / 10,57 | MLA, nicht ermittelt | 3 | 2 |
| | | | Q3_K_M | 14 614 624 608 | 14,61 / 13,61 | nicht ermittelt | 6 | 2 |
| | | | Q4_K_M | 18 312 339 808 | 18,31 / 17,05 | nicht ermittelt | - | 3 |
| | | | UD-IQ3_XXS | 12 907 368 800 | 12,91 / 12,02 | nicht ermittelt | 4 | 2 |
| Nemotron 3 Nano 30B-A3B (Hybrid Mamba2 + MoE) | 30 B / 3,5 B (128+1 Exp., 6 aktiv) | NVIDIA Open Model License | Q2_K_L (unsloth) | 18 096 465 696 | 18,10 / 16,85 | klein (6 Attention-Schichten, 2 KV-Gruppen) | - | 3 |
| | | | Q3_K_M | 20 007 397 152 | 20,01 / 18,63 | klein | - | 3 |
| | | | Q4_K_M | 24 574 373 664 | 24,57 / 22,89 | klein | - | 4 |

Auffälligkeit (Beleg): Bei Nemotron 3 Nano sind Q2_K_L, UD-IQ2/IQ3 und IQ4 alle ca. 18,1-18,2 GB groß, Q4_K_M ist 24,6 GB. Die Quants schrumpfen kaum; Ursache unbekannt. Für unseren RAM unbrauchbar.

### Stand llama.cpp-Unterstützung (Beleg, U mittel; Build-Nummern zweite Hand)

| Modell | Unterstützt ab | Quelle | U |
|---|---|---|---|
| Gemma 3 | PR #12343, gemergt 12.3.2025 (Build-Nummer nicht belegt) | [Suche](https://github.com/ggml-org/llama.cpp/pull/12344) | mittel |
| Qwen3 / Qwen3-MoE | PR #12828, Merge-Commit d3bd719, 9.4.2025 | [PR](https://github.com/ggml-org/llama.cpp/pull/12828) | mittel |
| gpt-oss (MXFP4) | PR #15091, Build b6096 oder neuer (Modellkarte), `-fa on` ab b6325 | [PR](https://github.com/ggml-org/llama.cpp/pull/15091), [Guide](https://github.com/ggml-org/llama.cpp/discussions/15396) | mittel |
| Gemma 4 (dicht + MoE, ohne Audio) | PR #21309, erster Build b8637 am 2.4.2026; Template-/Tokenizer-Fixes #21326, #21343, #21418 danach | [PR](https://github.com/ggml-org/llama.cpp/pull/21309) | mittel |
| Gemma 4 MTP | #23398 (Juni 2026); MTP-Köpfe für 26B-A4B als Datei im unsloth-Repo (461 766 816 Bytes) | [PR](https://github.com/ggml-org/llama.cpp/pull/23398) | mittel |
| GLM-4.7-Flash | PR #18936 gemergt 19.1.2026, lädt als Architektur `deepseek2`; Gating-Fix #18980 (21.1.2026) | [PR](https://github.com/ggml-org/llama.cpp/pull/18936) | mittel |
| Nemotron 3 Nano | Architektur `nemotron_h_moe`, Unsloth: "neuestes llama.cpp"; PR-Nummer **nicht gefunden (unbekannt)** | [Unsloth-Guide](https://unsloth.ai/docs/models/tutorials/nemotron-3) | hoch |
| Mistral Small 3.2 24B | lädt über Standardarchitektur; PhoneBorg lief es per RPC; **PR nicht geprüft (unbekannt)** | PhoneBorg unten | mittel |

Unser Build `version 0.6.0-dev (build 11551, commit 69f201a20)`: 11551 > 8637 > 7803. **Deutung**: alle Kandidaten sind enthalten. Beweis nur über Ladeprobe am Gerät (nicht gemacht).

Quellen der Größen: [unsloth/Qwen3-30B-A3B-GGUF](https://huggingface.co/unsloth/Qwen3-30B-A3B-GGUF), [unsloth/gemma-4-26B-A4B-it-GGUF](https://huggingface.co/unsloth/gemma-4-26B-A4B-it-GGUF), [ggml-org/gpt-oss-20b-GGUF](https://huggingface.co/ggml-org/gpt-oss-20b-GGUF), [unsloth/gemma-3-27b-it-GGUF](https://huggingface.co/unsloth/gemma-3-27b-it-GGUF), [unsloth/Mistral-Small-3.2-24B-Instruct-2506-GGUF](https://huggingface.co/unsloth/Mistral-Small-3.2-24B-Instruct-2506-GGUF), [unsloth/gemma-4-31B-it-GGUF](https://huggingface.co/unsloth/gemma-4-31B-it-GGUF), [unsloth/GLM-4.7-Flash-GGUF](https://huggingface.co/unsloth/GLM-4.7-Flash-GGUF), [unsloth/Nemotron-3-Nano-30B-A3B-GGUF](https://huggingface.co/unsloth/Nemotron-3-Nano-30B-A3B-GGUF). Parameter/Lizenz: Modellkarten [gemma-4-26B-A4B-it](https://huggingface.co/google/gemma-4-26B-A4B-it), [gemma-4-31B-it](https://huggingface.co/google/gemma-4-31B-it), [gpt-oss-20b](https://huggingface.co/openai/gpt-oss-20b), [GLM-4.7-Flash](https://huggingface.co/zai-org/GLM-4.7-Flash), [Nemotron-3-Nano](https://huggingface.co/nvidia/NVIDIA-Nemotron-3-Nano-30B-A3B-BF16), HF-API Gemma 3 und Mistral Small (Lizenz-Tags, Parameterzahl 27 432 406 640 bzw. 24 011 361 280). Q4_K_M/Q3_K_M bei Gemma 4 sind "UD"-Dateien (Unsloth Dynamic), keine reinen K-Quants; Größen daher nicht mit Standard-Q4_K_M anderer Repos gleichsetzen. U niedrig für die Bytes, mittel für Parameterangaben.

KV-Rechnung (Deutung, f16, Kontext 4096, alle Positionen voll, also wie der Planer; U mittel): Bytes je Token = 2 x Schichten x KV-Köpfe x Kopfgröße x 2. Qwen3-30B: 2x48x4x128x2 = 98 304 (Config: 48 Schichten, 4 KV-Köpfe, 128). Mistral Small 3.2: 2x40x8x128x2 = 163 840 (`params.json`). Gemma 3 27B: 2x62x16x128x2 = 507 904 (Config 62/16/128). gpt-oss-20b: 2x24x8x64x2 = 49 152 (Config 24/8/64). Gemma 4 26B-A4B: 25 Gleitfenster-Schichten x 8 x 256 + 5 volle Schichten x 2 x 512 = 225 280 (Config; ob globale Schichten K und V teilen, unbekannt). Gleitfenster (Gemma 3: 1024, gpt-oss: 128, Gemma 4: 1024) senken den echten Bedarf deutlich; der Planer rechnet das laut Ihrer Angabe nicht, daher "Plan" zu pessimistisch bei Gemma.

## Frage 1: Kandidaten, GGUF, Gemma-MoE

**Beleg**
- Das Gemma-MoE gibt es: "Gemma 4 26B A4B", 25,2 B gesamt (Safetensors: 26 B), 3,8 B aktiv, Apache 2.0, 256K Kontext, Config `Gemma4ForConditionalGeneration`, 30 Schichten, 128 Experten, `top_k_experts` 8, `moe_intermediate_size` 704 ([Modellkarte](https://huggingface.co/google/gemma-4-26B-A4B-it), [config.json](https://huggingface.co/google/gemma-4-26B-A4B-it/raw/main/config.json), U niedrig). Karte nennt "Published Jul 2" 2026 für den Technikbericht; Veröffentlichung der Gewichte früher (Support-PR April 2026).
- llama.cpp lädt es: ggml-org und Unsloth veröffentlichen GGUF, PR #21309 "support gemma 4 (vision + moe, no audio)", erster Build b8637 ([Suche zu #21309](https://github.com/ggml-org/llama.cpp/pull/21309), [avenchat](https://avenchat.com/blog/does-llama-cpp-support-gemma-4), U mittel). Frühe Template-/Tokenizer-Fehler sind per Fix beseitigt; Unsloth rät zu neuem Download der GGUF nach dem 11.4.2026.
- Der Name "A4B" stimmt: 3,8 B aktiv, nicht 2 B.
- Dichte Referenz Gemma 4 31B: 30,7 B, 60 Schichten, Apache 2.0. Das ältere Gemma 3 27B bleibt unter der Gemma-Lizenz (Nutzungsbedingungen mit Beschränkungen), anders als Gemma 4.
- gpt-oss-20b: 21 B / 3,6 B, MXFP4 nativ nur auf den MoE-Gewichten, "läuft in 16 GB" laut Karte ([Karte](https://huggingface.co/openai/gpt-oss-20b), U niedrig). Ein Q2/Q3/Q4_K_M gibt es von ggml-org nicht; ggerganov rät zu den MXFP4-Originaldateien ([Guide](https://github.com/ggml-org/llama.cpp/discussions/15396)).

**Deutung**
- Für unser RAM-Budget sind Gemma 4 26B-A4B und gpt-oss-20b die interessantesten, weil sie in der Klasse "10-12 GB" gute Stufen haben. Qwen3-30B-A3B und GLM-4.7-Flash sind ähnlich groß, Nemotron 3 Nano wegen der kaum schrumpfenden Quants nicht.
- Nur bei Qwen3-30B-A3B gibt es Messungen auf Handys (Frage 2); Qwen dient hier nur als Messreferenz (siehe Cannot-Miss).

## Frage 2: MoE über RPC

**Beleg**
- Gewichte liegen auf dem Worker als anonymer RAM, nicht als Datei-mmap: DistAI-Notiz "Worker weights live in anonymous RAM and end up in swap/zram" (`NOTES.md:135`); PhoneBorg: RssAnon 4,4 GB, RssFile 0 beim RPC-Worker, bei prima.cpp umgekehrt (Datei-gestützt) ([BENCHMARKS](https://github.com/dzaczek/phoneborg/blob/main/docs/BENCHMARKS.md), U mittel). **Folgerung: ja, alle Experten (die ganze Datei) müssen im RAM der Knoten liegen**; mmap-Überlauf auf Flash gibt es nur beim Einzelbetrieb.
- Rechenaufwand: DistAI-Faustregel `tok/s ≈ Bandbreite / aktive Bytes` (`NOTES.md:9`). DistAI-Messung: Qwen3-Coder-30B-A3B in 2 Bit (UD-IQ2_XXS, 10,3 GB) 7 Tok/s auf dem PC, LFM2-8B-A1B 22 gegen 10 beim dichten Coder-3B (`NOTES.md:34`, U mittel). Aber: Bei 2-Bit-Experten "dominiert Rechnen, nicht Bandbreite" (`NOTES.md:97`).
- Weniger aktive Experten: 8 auf 6 = +12-25 % ohne Verlust bei 22 Aufgaben, 5 verliert zwei Aufgaben, 4 kollabiert (`NOTES.md:35`, Qwen3-Coder-30B-A3B, U mittel).
- Batch: MoE gewinnt kaum (21,7 auf 26,5), dichtes 3B 8,0 auf 22,8 bei 4 Anfragen (`NOTES.md:38`).
- Messungen auf Handys (PhoneBorg, USB 2.0 mit Kopf auf VM, Pixel 8 Pro + OnePlus 10 Pro + POCO F3 + Mi 8/9, Stand 16.10.2026, [BENCHMARKS](https://github.com/dzaczek/phoneborg/blob/main/docs/BENCHMARKS.md), U mittel; Eigenmessungen des Projekts, einzelner Beleg je Zeile):

| Modell | Quant, Datei | Handys | Tok/s |
|---|---|---|---|
| Qwen3-30B-A3B-Instruct-2507 (MoE) | UD-Q3_K_XL, 13,8 GB | 2 / 3 / 4 / 5 | 2,57 / 2,24-2,09 / 1,96 / 1,66 |
| gpt-oss-20b (MoE) | MXFP4, 12,1 GB | 2 | 2,60-2,80 |
| Mistral-Small-3.2-24B (dicht) | Q4_K_M, 14,3 GB | 3 | 0,46-1,15 |
| Gemma-3-27B (dicht) | Q4_K_M, 16,5 GB | 3 | 0,27-1,01 |
| Qwen3-32B (dicht) | Q4_K_M, 19,8 GB | 4 / 5 | 0,89 dann 0,29-0,32 / 0,75 |

  Zwei Handys am Speicherlimit: ca. 2,4 Tok/s am Anfang, danach 0,26, als das OnePlus Seiten zurückauslagerte (derselbe Bericht).
- Wiederkehrender Befund (zwei unabhängige Belege: PhoneBorg und unsere eigene Mistral-Messung 7B Q4_K_M 4,4-5,5 allein gegen 1,0-1,44 über drei Handys): jeder zusätzliche Knoten kostet Tempo. Bei MoE bestätigt es PhoneBorg Zeile für Zeile (2,57 auf 1,66 von 2 auf 5 Handys).
- Beim PhoneBorg-Versuch nutzt prima.cpp nur `llama` und `qwen2`; Qwen3-MoE und gpt-oss blieben auf RPC.
- Expertenverteilung nach Tensorklassen (`-ot "ffn_.*_exps=RPC[host:port]"`): technisch möglich ([PR #11397](https://github.com/ggml-org/llama.cpp/pull/11397)); es gibt **keine Messung auf Handys**; ein Cluster-Projekt führt es nur als Forschungsfrage ([ollama-cluster #53](https://github.com/borism/ollama-cluster/issues/53)). Die DistAI-Roadmap rechnet "Distributed experts" als Schätzung, nicht Messung: Wi-Fi ca. 3 Tok/s für 30B-A3B (`ROADMAP.md:35-49`, U hoch).

**Deutung**
- MoE ändert den **Rechenanteil** (aktive Bytes), nicht den **Netzanteil** (Zahl der Knoten), und nicht den **Speicherbedarf**. Je weniger Rechenzeit, desto größer der Anteil der Netzzeit; deshalb hilft das MoE verteilt weniger als die Aktivparameter-Zahl vermuten lässt (PhoneBorg: 3 B aktiv, 2 Handys, trotzdem nur ca. 2,6).
- Aufwand je Token gegenüber dichtem Modell gleicher Dateigröße: aktive Bytes ca. Gesamtparameter x (aktiv/gesamt). Qwen3-30B Q4_K_M: 18,56 GB x 3,3/30,5 = ca. 2,0 GB; Gemma 4 26B UD-Q4_K_M: 16,95 x 3,8/25,2 = ca. 2,6 GB; gpt-oss: 12,11 x 3,6/21 = ca. 2,1 GB; dichtes Mistral Small Q4_K_M: ca. 14 GB; Gemma 3 27B Q4_K_M: ca. 16,5 GB. **Ca. 6-8-fach weniger Bytes je Token** (Rechnung, U mittel; Einbettungstabelle nicht abgezogen, Streuzugriffe und Dequantisierung machen reale MoE-Läufe langsamer als die Bandbreitenregel: auf dem PC lag sie bei 2-Bit ca. 4-fach daneben, 10,3 GB x 3,3/30,5 = 1,1 GB gegen 7 Tok/s gemessen, U hoch).

## Frage 3: Rechnung für unsere Geräte

Eingaben (Beleg): eigene Messung Mistral 7B Q4_K_M (Datei 4 372 812 000 Bytes, [bartowski](https://huggingface.co/bartowski/Mistral-7B-Instruct-v0.3-GGUF)): 4,4-5,5 Tok/s auf dem Pixel, 1,0-1,44 über drei Handys per WLAN. Verfügbarer RAM und Planer wie im Auftrag.

**Rechenweg (Deutung, Rechnung, U hoch)**
1. Wirksame Pixel-Bandbreite: 4,373 GB x 4,4-5,5 = **19,2-24,1 GB/s**. Fremdwert Note 10: 18,7 GB/s (`NOTES.md:49`). Andere Handys: unbekannt, ich nehme 15-24 GB/s.
2. Rechenzeit je Token (alle Knoten seriell): dicht Mistral Small Q4_K_M ca. 14,3 GB / 15-24 GB/s = **0,6-0,95 s**; Gemma 3 27B Q4_K_M ca. 0,7-1,1 s; MoE ca. 2,0-2,6 GB / 15-24 = 0,08-0,17 s, mit dem PC-Abzug (4-fach) bis ca. 0,4 s.
3. Netz-/Hop-Zuschlag je entferntem Knoten H: Aus der eigenen Messung: Einzelzeit 182-227 ms, verteilt 694-1000 ms, Zuschlag 470-820 ms für zwei Fernknoten, also H ca. 235-410 ms je Knoten (enthält Mehrzeit durch langsamere Handys, daher Obergrenze). Aus PhoneBorg (USB): gpt-oss 357-385 ms bei zwei Fernknoten minus ca. 100-150 ms Rechnen = ca. 120-145 ms je Knoten. Für WLAN nehme ich **H = 150-400 ms** (Deutung; Wachhalten ist Voraussetzung, sonst Latenzspitzen, `NOTES.md:112-125`).
4. Zeit je Token T = Rechenzeit + n_fern x H; Tok/s = 1/T.

**Netzwerk-Übergänge je Token (Deutung aus Sternbetrieb, U mittel)**: jeder Fernknoten bekommt den Zwischenvektor und liefert ihn zurück: 1 Roundtrip = 2 Übertragungen je Fernknoten, Ausgabeschicht beim Koordinator (kein Logit-Versand). Mit n Handys also n-1 Roundtrips je Token, Nutzlast je Übertragung = Hidden-Größe x 4 Byte: Qwen3-30B 8 KB, Gemma 4 26B 11 KB, gpt-oss 11,5 KB, Mistral Small 20 KB, Gemma 3 27B 21 KB (Hidden 2048, 2816, 2880, 5120, 5376). Wegen vieler kleiner Befehle je Roundtrip kann die Zahl tatsächlicher Netzspiele ca. 7-fach höher sein (Fremdmessung fanqin314, in `deep-tps-optimization` Abschnitt 2, einzelner Beleg, U hoch); ob unser Build das tut, ist unbekannt.

**Ergebnis (Rechnung, keine Messung, U hoch)**

| Modell-Art, Quant | Knoten Plan / Real | Fernknoten | Erwartete Tok/s, WLAN |
|---|---|---|---|
| MoE (gpt-oss MXFP4; Gemma 4 UD-IQ3_XXS; Qwen3 Q3) | 4-6 / 2 | 1-3 | **ca. 0,7-2,2** (1 Fern: 1,4-3,3; 2 Fern: 0,9-2,2; 3 Fern: 0,7-1,7) |
| Dicht 24B, Q2/IQ3 (Mistral Small) | 3 / 1-2 | 1-2 | ca. 0,4-1,0 |
| Dicht 24-27B, Q3_K_M/Q4_K_M | 4-7 oder - / 2-3 | 1-2 | ca. 0,2-0,9 (PhoneBorg USB gemessen: 0,27-1,15) |
| Alle neun Handys, beliebiges Modell | | 8 | < 0,5 (PhoneBorg: Tempo sinkt mit jedem Knoten) |

Plausibilitätsprüfung: PhoneBorg-MoE auf USB, 2 Handys: 2,57 liegt im Rechenbereich (obere Hälfte, USB schneller als WLAN); PhoneBorg-dicht 0,27-1,15 liegt im Rechenbereich. Die Spanne ist mit nur zwei Kalibrierpunkten aus unserer Messung breit; vor jeder Entscheidung Einzel-Baseline je Handy messen.

**Einzelhandy (Pixel allein, mmap-Überlauf), Rechnung, U hoch**
- Dicht: Mistral Small Q2_K 8,89 GB plus KV passt knapp in 9,3 GiB; Obergrenze 19-24 GB/s / 8,9 GB = **2,2-2,7 Tok/s**, UD-IQ3_XXS ca. 2,0-2,5 Tok/s mit leichtem Überlauf. Q2 ist qualitativ schwach (Frage 4).
- MoE: Aktivbytes ca. 1,3-2,1 GB; Skalierung aus Mistral 7B (7,25 B Parameter, 4,4-5,5 Tok/s) auf 3,6-3,8 B aktive Parameter ergibt ca. 8-10 Tok/s als Bandbreitenobergrenze, geteilt durch 1,5-4 (MoE-Streuung, Dequantisierung, Überlauf) = **ca. 2-7 Tok/s**. Bedingung: Datei passt weitgehend in den freien RAM. Mit 9,9 GiB frei passen nur Gemma 4 UD-IQ2_M (9,33 GiB) und UD-Q2_K_XL (9,82 GiB) fast ohne Überlauf; gpt-oss (11,28 GiB) und UD-IQ3_XXS (10,63 GiB) laufen mit 1-1,5 GiB Überlauf (ca. 10-15 % der Datei). Beim PC-Versuch kostete 14 % Überlauf 24 % Tempo (`NOTES.md:34`, einzelner Beleg).
- Bei 11,5-12,5 GiB frei nach dem Entschlacken (Pixel hat 15,2 GiB gesamt, jetzt 9,9 frei) laufen gpt-oss-20b und Gemma 4 UD-IQ3_XXS vollständig im RAM. Ob das Entschlacken das schafft: unbekannt.

**Passen auf wie viele Handys**: siehe Tabellen oben. Kernaussage: Planer-Formel braucht für jedes Q3/Q4-Modell dieser Klasse 5 bis alle neun Knoten (bei Q4_K_M des 30B-Modells reichen auch alle neun nicht: 15,0 GiB Summe gegen 17,3 GiB); realistisch rechnen zwei bis drei Knoten (Pixel + REDMAGIC ergeben 16,3 GiB). **Deutung**: Der Planer ist hier die Engstelle; die 0,5-Regel verschenkt ca. 18 GiB. Eine Lockerung auf "verfügbar - 0,6 GiB" ist nur nach Prüfung des Speicherdrucks (Swap, Abschüsse) zu empfehlen; PhoneBorgs Auslagerungsfall (2,4 auf 0,26 Tok/s) zeigt das Risiko.

Ladezeit (Rechnung aus `NOTES.md:74`, U mittel): 13 GB bei 1,4-2 MB/s WLAN-Schreiben = ca. 108-155 Minuten; PhoneBorg lud 13,8 GB in 4-11 Minuten über USB (mit Tensor-Cache auf den Handys 3,7-4,6 Minuten). WLAN-Wert gilt laut Notiz für das Laden der Gewichte, nicht für Tokens.

## Frage 4: Alternativen zum Aufteilen

**mmap auf einem Handy (Modell größer als freier RAM)**
- Beleg: BigMoeOnEdge (Eigenangabe, 12-GB-Handy, CPU, streamt Experten aus Flash): 284B-Modell (91 GB) 0,94 Tok/s, 125B 3,48 Tok/s, "18-22 GB bis 5 Tok/s", reines mmap beschrieben als Worst-Case (OS verdrängt Gewichte so schnell wie es sie liest, andere Apps werden beendet), **ohne Messzahl für reines mmap**; Gerät nicht genannt; Autor selbst: "Größenordnung, keine Spezifikation" ([Projektseite](https://hysenlabs.com/projects/helldez-bigmoeonedge), U hoch, einzelner Beleg, nicht unabhängig; Modelle der Seite (z. B. "DeepSeek V4 Flash", "Qwen3.8") konnte ich nicht gegenprüfen).
- Beleg: PC-Messung DistAI: 8,9 GB frei bei 10,3 GB Datei 5,3 Tok/s, 10,7 GB frei 7,0 (`NOTES.md:34`); dichtes 7B ohne genug RAM: "Bruchteile eines Tokens" (`NOTES.md:27`); `Never load a model larger than usable RAM: the Note 10 shut down loading 6,3 GB` (`NOTES.md:134`).
- Deutung: Für Handys belegt ist nur **kleiner Überlauf bei MoE** vertretbar; die Rate fällt, sobald häufig benutzte Experten verdrängt werden. Eine belastbare Rate für "20 GB auf 10 GB freien RAM" gibt es nicht (unbekannt). Flash-Bandbreite der Handys: nicht belegt.

**KV-Cache-Quantisierung (Rechnung, U mittel)**
- `-ctk q8_0 -ctv q8_0` braucht Flash Attention (Server-README, in `deep-tps` Zeile 22). q8_0 ca. 8,5 Bit statt 16: KV x 0,53. Gemma 3 27B bei 4096: 1,94 GiB auf ca. 1,03 GiB (alle Positionen, Fenster ignoriert); Mistral Small 0,62 auf 0,33; Qwen3-30B 0,38 auf 0,20. Gewinn also bis ca. 1 GiB bei Gemma 3, sonst unter 0,4 GiB. Ein Tempo- oder Qualitäts-A/B auf Handys: **nicht gefunden**. Bei MoE mit kleinem KV (Qwen3, gpt-oss) lohnt es kaum; ein kleinerer Kontext (2048) spart dasselbe.

**Niedrigere Quantisierung, Qualität bei 27B (Beleg, U hoch)**
- Gemma 3 27B: MMLU 71,5 (BF16) gegen 71,23 (Q4_K_M), laut Unsloth-Tabelle ([Dynamic 2.0](https://unsloth.ai/docs/basics/unsloth-dynamic-2.0-ggufs), Suchzusammenfassung, Tabelle dort teilweise unleserlich); IQ3_XXS 68,27 (67,07 mit QAT); IQ2_XXS verliert ca. 12 MMLU-Punkte ([Überblick](https://intelligibberish.com/articles/what-quantization-costs-you/), Blog); oobabooga-Benchmark: `gemma-3-27b-it-UD-Q2_K_XL` 30/48 gegen Q4_K_M 32/48 ([Benchmark](https://oobabooga.github.io/benchmark.html), einzelner Beleg).
- Allgemein: Q4_K_M kaum Verlust, Q3 messbar, unter Q3 deutlich (Blog-Zusammenfassung); der Unsloth-Autor des Gemma-3-Mischquants warnt, Gemma 3 27B sei schwer zu quantisieren ([Hinweis](https://huggingface.co/steampunque/gemma-3-27b-it-MP-GGUF), einzelner Beleg).
- Für MoE bei 2-3 Bit: DistAI: Qwen3-Coder-30B-A3B in UD-IQ2_XXS besteht alle 22 Programmieraufgaben (`NOTES.md:34`, einzelner Beleg, nur Code).
- Deutung: Q3_K_M/UD-IQ3_XXS ist die tiefste vertretbare Stufe; Q2 nur als Notlösung. IQ-Quants haben auf ARM keine optimierten Prefill-Kerne (`deep-tps` Abschnitt 1).

**Spekulatives Dekodieren (Beleg)**
- PhoneBorg, Qwen3-30B-A3B UD-Q3_K_XL über RPC, 3 Handys, Entwurf qwen3-0.6b auf dem Kopf (x86-VM): Aus 2,1-2,2 Tok/s; mit `spec_max 4`: Code 1,40x (3,02), JSON 1,51-1,72x, **Prosa 0,71x/0,39x, Übersetzung 0,20x**; `spec_max 8/16` schlechter. Annahmequote Code 64 %, JSON 70-82 %, Prosa 19 % ([BENCHMARKS](https://github.com/dzaczek/phoneborg/blob/main/docs/BENCHMARKS.md), U mittel, ein Aufbau; Entwurf lief auf der VM, nicht auf Handy).
- DistAI: +13 % auf einem Handy (Entwurf 0,5B, k=4); schlechter auf PC, Huawei und MoE (`NOTES.md:39`, `:94-96`). PhoneBorg Pixel 8 Pro: 4,92 ohne, 2,20 mit Entwurf (aus `deep-tps` Zeile 12, zweiter Beleg für "einzelnes Handy: Verlust").
- Gemma-4-MTP in llama.cpp gemergt (Juni 2026), Köpfe als GGUF für 26B-A4B vorhanden; **keine Messung, kein Handy-Beleg, Flags im Build 11551 unbekannt**.
- Deutung: Gewinn nur bei Code/JSON (ca. +20-70 % verteilt), Verlust bei Prosa und Übersetzung. Entwurf nur auf dem Koordinator sinnvoll (`-md`); er muss dasselbe Vokabular haben (Qwen3-0.6B mit Qwen3, bei Gemma 4 nur E2B/MTP-Köpfe, unbelegt). Für gemischte Arbeit schaltbar machen, nicht Standard.

## Frage 5: Lastverteilung bei großem Modell

**Rechnung (Deutung, U mittel)**
- Planer-Formel: Das 30B-MoE (Q3) belegt 5-6 von 9 Knoten; zusammen mit der Summe 15,0 GiB bleibt praktisch nichts für Kopien. Nach der realistischen Formel belegen Pixel + REDMAGIC (zusammen 16,3 GiB) ein Q3-Modell von 12-14 GiB; es bleiben Blackview 5,0, OnePlus 3,3, POCO 2,8, Flip4 2,5, ZTE 1,3, M13 1,1, LG 1,0 GiB (zusammen ca. 17 GiB), also Platz für kleine Kopien (Modelle bis ca. 2-4 GiB Datei, z. B. 3-4B dicht oder LFM2-8B-A1B mit ca. 4,4 GiB auf dem Blackview).
- Grenze (Beleg): Der Standard-`rpc-server` hat eine einzelne Annahme-Schleife (llama.cpp #28908, Fix #28916 offen; `deep-tps` Abschnitt 2): ein Knoten kann nicht gleichzeitig Worker des großen Modells und eines zweiten Koordinators sein. Dafür taugen nur Knoten, die nicht am großen Modell hängen.
- Durchsatz mit mehreren Anfragen: dichte kleine Modelle skalieren mit Parallelität (1 auf 4 Anfragen 8,0 auf 22,8 Tok/s Xiaomi, `NOTES.md:38`), MoE kaum (21,7 auf 26,5); das große verteilte Modell gewinnt aus `-np` nur theoretisch (Hops auf mehrere Tokens umgelegt, Maßnahme 8 in `deep-tps`, kein Beleg, Gegenindiz unslothai #180). Unsere Messung: vier gleichzeitige Anfragen an eine Pixel-Kopie 10,5 Tok/s, zwei gleichzeitige nur 1,8 (Auftrag; Ursache unbekannt, Messung unsauber).
- Sinnvolle Betriebsformen: (A) **zwei Modi**: großes MoE als "schwere Aufgabe", Warteschlange einzeln, Dauer ca. 1-3 Tok/s; (B) kleine Kopien auf den übrigen Handys für viele kurze Anfragen. Ein Router entscheidet nach Aufgabe. (C) **Zeitscheiben**: Cluster wird für das große Modell zusammengeschaltet und danach wieder in Kopien aufgelöst; teuer wegen Ladezeit (Minuten über USB, über zwei Stunden über WLAN, Frage 3). Ein ständiges Hin- und Herladen lohnt nicht. (D) Das große MoE auf Pixel allein (Frage 3) ist die einzige Form, die das Verteilen vermeidet; REDMAGIC, Blackview, OnePlus usw. laufen dann voll als Kopien-Pool.
- Wenn das große Modell fast den ganzen Cluster-RAM belegt (Q4_K_M des 30B-MoE nach Planer: alle neun, 15,0 GiB reichen nicht), ist Lastverteilung nicht möglich, und die Messung von PhoneBorg (5 Handys 1,66 Tok/s) zeigt keinen Nutzen.

## Frage 6: Kontrollfall "Gemma 3 27B-A2B Turbo-RPC"

**Beleg (negativ, U niedrig bis mittel)**
- Suche in der Hugging-Face-Modellsuche (API): `27B-A2B` und `gemma-3-27b a2b` liefern **leere Treffer**.
- Websuche nach "Gemma 3 27B-A2B", "27B-A2B gemma MoE": keine Treffer; Gemma 3 27B ist dicht (Gemma 3: 1B, 4B, 12B, 27B), das Gemma-MoE heißt **Gemma 4 26B-A4B** und hat 3,8 B aktive Parameter ([Wikipedia](https://en.wikipedia.org/wiki/Gemma_(language_model)) über Suchtreffer).
- "Turbo" in llama.cpp: kein Schalter `--rpc-turbo` (Prüfung in `deep-tps` Abschnitt 8: README, `rpc-server.cpp`, `arg.cpp`, `ggml-rpc.cpp`); "Turbo" gehört zu TurboQuant-Forks (KV-Quantisierung), nicht zu Mainline.
- Einziger Gemma-27B-RPC-Treffer: Issue #17274 (ein RPC-Fehler bei Gemma 27B, kein "Turbo"). Das ist ein Hinweis auf den Fehlerfall, kein Modell.

**Urteil**: Es gibt nichts Belegbares unter diesem Namen: weder ein Modell noch eine llama.cpp-Funktion. Behandeln als Halluzination oder Verwechslung (Gemma 3 27B dicht / Gemma 4 26B-A4B / Qwen-Namensschema "30B-A3B"), bis jemand Commit, Repo oder `--help` eines Builds vorzeigt. Grenzen: Forks und Codesuche ohne Anmeldung nicht durchsucht; gesperrte Inhalte nicht gesehen.

## PASS/FAIL-Übersicht je Frage (vor der Synthese)

| Frage | Urteil | Begründung |
|---|---|---|
| 1 Kandidaten, Gemma-MoE | PASS | Bytes aus HF-API für alle Kandidaten und Quants, Lizenz und Parameter aus Modellkarten, Gemma-MoE belegt und lädt (b8637). Lücken: Build-Nummern für Gemma 3, Qwen3, Nemotron, Mistral Small unbelegt; KV für Gemma 4 31B, GLM-4.7-Flash nicht ermittelt. |
| 2 MoE über RPC | PASS mit Lücke | Anonymer RAM, Handy-Messreihe, DistAI-Messwerte belegt. Lücke: keine Messung von `-ot`-Expertenverteilung oder Gemma 4 26B-A4B auf Handys; PhoneBorg-Zahlen sind USB und Eigenmessung. |
| 3 Rechnung | PASS als Rechnung | Formeln, Eingaben und Plausibilitätsprüfung offen gelegt; keine Messung am Gerät, Spanne U hoch. |
| 4 Alternativen | PASS teilweise | Spekulation und Quant-Qualität belegt; **FAIL benannt**: kein unabhängiger Beleg für mmap-Raten auf Handys (nur Eigenangabe BigMoeOnEdge), kein A/B für KV-Quantisierung. |
| 5 Lastverteilung | PASS als Rechnung | Aus Planerzahlen und Messbelegen; Parallelität im verteilten Betrieb ungemessen. |
| 6 Kontrollfall | PASS (negativ) | Nichts gefunden; Suche an API und Web. |

Die Empfehlung stützt sich auf die PASS-Anteile; FAIL-Teile sind als Experiment markiert.

## Empfehlung für unsere Geräte

1. **Zuerst Einzel-Baseline auf dem Pixel**, kein Verteilen: `gpt-oss-20b` MXFP4 (12,1 GB, Apache, 3,6 B aktiv) und Gemma 4 26B-A4B in `UD-IQ3_XXS` (11,4 GB) und `UD-IQ2_M` (10,0 GB). Ziel ist, den freien RAM durch Entschlacken auf ca. 11,5-12,5 GiB zu bringen; sonst mit kleinem mmap-Überlauf messen. Erwartung: 2-7 Tok/s (Rechnung, U hoch), gegen 4,4-5,5 bei Mistral 7B.
2. **Verteilen nur als Reserve**: Pixel + REDMAGIC (zusammen 16,3 GiB real) mit MoE Q3, ein Fernknoten, Erwartung ca. 1-3 Tok/s. Nie neun Handys: jeder Knoten senkt das Tempo (PhoneBorg 2,57 auf 1,66 bei 2 auf 5).
3. **Dichtes 24-27B nicht einsetzen**: 0,2-0,9 Tok/s verteilt, Einzelbetrieb nur in Q2/IQ3 (ca. 2 Tok/s Obergrenze, Qualität schwach). Falls dicht gebraucht: Mistral Small 3.2 24B (Apache) vor Gemma 3 27B (Gemma-Lizenz, größeres KV).
4. **Qualität vor Tempo prüfen**: 20 feste Aufgaben blind, IQ3 gegen Q4-Klasse; Q2 nicht. Aktive Experten senken (8 auf 6) nur testweise (`--override-kv <arch>.expert_used_count=int:6`, +12-25 % bei Qwen3-Coder, einzelner Beleg).
5. **Betrieb**: Großes MoE auf Pixel allein für schwere Aufgaben, die übrigen Handys als Pool kleiner Kopien (3-4B oder LFM2-8B-A1B); Spekulation nur für Code/JSON zuschaltbar.
6. Planer: Prüfen, ob 0,5 x verfügbar - 600 MiB zu pessimistisch ist (verschenkt ca. 18 GiB); Lockerung nur mit Speicherdruck-Messung.

## Cannot-Miss

- **Nichts gemessen.** Keine Zahl dieses Berichts stammt von unseren Handys außer den vier Eingabewerten im Auftrag. Alle Tok/s in Frage 3 sind Rechnung mit U hoch; die Kalibrierung H = 150-400 ms stützt sich auf nur eine eigene Messreihe und einen Fremdbeleg.
- **Qwen**: Qwen3-30B-A3B steht hier als einzige Handy-gemessene Referenz, nicht als Empfehlung. Für Kandidaten ohne Qwen: gpt-oss-20b, Gemma 4 26B-A4B, GLM-4.7-Flash.
- **Planer-Formel ist die Engstelle**, nicht die Hardware: nach Formel brauchen alle Q3/Q4-Modelle 5 bis alle neun Knoten; real 2-3 (Frage 3). Das Q4_K_M des 30B-MoE passt nach Planer auch auf neun Handys nicht.
- **KV-Rechnung ist pessimistisch** (Gleitfenster ignoriert) und für Gemma 4 31B und GLM-4.7-Flash fehlt sie (unbekannt). "Plan"-Spalte deshalb bei Gemma zu hoch.
- **gpt-oss-20b**: Nur MXFP4 (12,1 GB), keine kleinere Stufe; es ist ein Modell mit Denkphase, das vor der Antwort Tokens erzeugt (aus meinem Vorwissen, in dieser Recherche nicht belegt): effektive Antwortzeit höher als Tok/s allein zeigt.
- **PhoneBorg-Zahlen**: USB 2.0, Eigenmessung des Projekts, Kopf auf x86-VM, jeweils ein Lauf je Zeile (Streuung 0,46-1,15 bei Mistral Small); nicht als Prognose für unser WLAN verwenden.
- **Gemma 4**: Frühe Fehler in Template/Tokenizer (#21326, #21343, #21418); GGUF-Dateien vor dem 11.4.2026 neu laden; Dateien mit "UD" sind Unsloth-Mischquants. Unsere Build-Zahl 11551 ist größer als b8637, Enthaltensein nur per Ladeprobe belegt.
- **Nemotron 3 Nano**: Quants schrumpfen kaum (18,1-18,2 GB für Q2 bis IQ4), Ursache unbekannt; nicht empfohlen.
- **mmap-Raten auf Handys sind nicht unabhängig belegt**; BigMoeOnEdge ist Eigenangabe mit nicht gegengeprüften Modellnamen; Flash-Bandbreite unserer Geräte unbekannt.
- **Spekulation**: Gewinn nur bei Code/JSON, Verlust bei Prosa (bis 0,2x); Gemma-4-MTP ungemessen.
- **Nicht geprüft**: `-ot`-Expertenverteilung auf RPC, `-np` im verteilten Betrieb, ob die 0,6 GiB Reserve und der RPC-Cache bei 13 GB tragen, die Wirkung von weniger aktiven Experten bei gpt-oss und Gemma 4, Ladezeit unseres WLAN für 12-13 GB (Annahme 1,4-2 MB/s aus fremdem Gerät), Pixel-9-Pro-Bandbreite direkt, Qualität bei Deutsch.
- **Zweite Hand**: Alle Webinhalte wurden über ein Zusammenfassungsmodell gelesen; Zahlen mit U hoch vor Entscheidungen an der Originalseite gegenprüfen. In keiner Seite stand eine an mich gerichtete Anweisung.
