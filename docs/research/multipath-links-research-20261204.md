# Mehrwege-Konnektivität für den 9-Handy-Cluster: Machbarkeitsbericht

Stand: 4. Dezember 2026. Reine Recherche, keine Geräte angesprochen. Web-Seiten wurden teils über einen zusammenfassenden Abruf gelesen (kein Volltext-Zugriff); Zahlen und Zitate daraus sind deshalb mit Unsicherheit versehen.

Konventionen: **Beleg** = was die Quelle sagt. **Deutung** = mein Schluss. Quellenkürzel `[Sn]` stehen am Ende, `[L1]`/`[L2]` sind die lokalen Dateien. Unsicherheit (U): hoch / mittel / niedrig. „Üblich/wiederkehrend“ nur ab zwei unabhängigen Belegen, sonst „tentativ“.

## Kurzfazit

1. Nutzdaten bleiben auf 5-GHz-WLAN (IP/TCP). llama.cpp-RPC ist beim Decodieren latenz-, nicht bandbreitengebunden; Bluetooth und NFC sind dafür um Größenordnungen zu langsam (Rechenbeispiel unten). (U mittel)
2. Der einzige Funkweg mit belegbarem Leistungsvorteil ist der Hotspot auf dem Koordinator (ein Luftsprung statt zwei im Stern). Das ist eine Hypothese; nur A/B-Messung entscheidet. (U hoch)
3. Hotspot per `adb shell cmd wifi start-softap` ist im AOSP-Quelltext vorhanden, aber der sichtbare Code prüft auf Root-UID. Ohne Root per adb: unsicher bis wahrscheinlich nein; vorab auf einem Gerät testen. (U hoch)
4. Wi-Fi Direct: nur über die App-API (`WifiP2pManager`) aufbaubar; `cmd wifi` kennt nur Dialog-Testbefehle. STA+P2P-Gleichzeitigkeit auf unseren Geräten ist unbekannt. (U mittel)
5. Bluetooth: als Heartbeat-/Notfall-Steuerkanal sinnvoll (BLE, kleine Nachrichten); kein Rechenweg (real ca. 1-2 Mbit/s klassisch). (U mittel)
6. NFC: nur Tap-to-Join/Provisionierung (wenige hundert Byte); Android Beam ist entfernt; nicht per adb auslösbar, Bildschirm/Entsperrung nötig. NFC-Hardware je Gerät nicht erfasst. (U mittel)
7. Bündeln: MPTCP ist per App nicht nutzbar (Kernel-Opt-in plus Root für Pfadverwaltung; GKI-6.6-Defconfig ohne MPTCP gefunden). Bündeln hilft ohnehin nur Prefill und Modellverteilung, nicht dem Decode. (U mittel)
8. Kontrollfall `--rpc-bluetooth`: in llama.cpp (master, 4.12.2026) nicht auffindbar; rpc-server kennt nur `-H -t -d -p -c -h`, Sockets sind AF_INET/TCP. Behauptung ist nach aktuellem Stand unbelegt. (U mittel)
9. Wi-Fi Aware (NAN): Android 8+, optional je Gerät; Datenpfad nur IPv6, rpc-server bindet aber IPv4 -> Weiterleitung nötig. Erst nach Stufe 3.
10. Kein gefundenes Projekt bündelt mehrere Funkwege für LLM-Inferenz; alle belegten Projekte nutzen eine IP-Verbindung (Wi-Fi/USB), PhoneMesh-AI plant Wi-Fi Direct (Prototyp, keine Messwerte). (U mittel)

## Tabelle je Verbindungsweg

| Weg | Urteil | Realistische Datenrate | Steuerbefehl ohne Root (adb) | Rolle | Quelle | Unsicherheit |
|---|---|---|---|---|---|---|
| WLAN-Infrastruktur 5 GHz | machbar (läuft) | PHY 433-1200 Mbit/s laut Geräteabfrage [L1:21-22,62-66,103-110]; netto unbekannt: 39-181 Mbit/s Hostpfad (fremde Hardware, zweiter Hand) [S17]; DistAi-README nennt ca. 2 MB/s [S13] (unverifiziert) | `adb shell cmd wifi status` (nicht privilegierte Liste) [S15]; `adb shell dumpsys wifi` [L1:9] | Nutzdaten | S13, S15, S17, L1 | Rate hoch, Urteil niedrig |
| Hotspot/SoftAP auf Koordinator | eingeschränkt (STA+AP am Gerät laut Abfrage; Root-Frage offen) | unbekannt, nicht gemessen; Hypothese: weniger Luftzeit im Stern | `adb shell cmd wifi start-softap <ssid> wpa2 <pass> -b 5` (Syntax aus Sekundärquellen [S16]; AOSP-Code hat den Fall, Root-UID-Prüfung sichtbar [S15]) | Nutzdaten (A/B) | S1, S15, S16, L1 | hoch |
| Wi-Fi Direct (P2P) | eingeschränkt (App-API; Hardware-Feature da, STA+P2P unbekannt) | unbekannt; „zig bis wenige hundert Mbit/s“ nur als ungemessene Generalangabe [S18] | keiner. `cmd wifi` hat nur Dialog-Tests [S17]; nur `dumpsys wifip2p` lesend [S18] | Nutzdaten (Experiment) und Provisionierung | S3, S4, S17, S18, L1:131 | hoch |
| Wi-Fi Aware (NAN) | unbekannt (Feature je Gerät nicht erfasst) | unbekannt; Doku: „höhere Rate als Bluetooth“, keine Zahl [S5] | `adb shell pm list features` auf `android.hardware.wifi.aware` prüfen (Befehl wie in [L1:9]); Sitzung nur per App-API [S5] | Rückfall/Experiment | S5 | hoch |
| Bluetooth PAN (bnep) | eingeschränkt | ca. 1-2 Mbit/s real, 3 Mbit/s theoretisch EDR [S24]; Test: 1 Mbit/s, Ping 190 ms [S24] | `adb shell cmd bluetooth_manager enable` (Sekundärquelle, OEM-abhängig) [S32] | Notfall/Heartbeat | S24, S32 | mittel |
| Bluetooth RFCOMM | unbekannt (Rate nicht belegt) | unbekannt; Bound ist die Funkstrecke (siehe PAN) | wie oben; Pairing meist mit Bestätigung am Gerät (nicht belegt) | Steuerkanal | S32 | hoch |
| BLE GATT / L2CAP CoC | machbar für kleine Daten | theoretisch ca. 784 kbit/s (BT 4.2, 251 B, 2,5 ms) [S23]; real je Handy/Intervall unbekannt | wie oben; L2CAP-CoC-API ab API 29 [S22] | Heartbeat, Wecken (unbelegt), Provisionierung | S21, S22, S23 | mittel |
| NFC (NDEF, HCE) | eingeschränkt, nur Provisionierung | HCE: Doku-Richtwert ca. 1 KB in ca. 300 ms (ca. 3 KB/s) [S20]; 106 kbit/s Roh bei EMVCo-konformen Geräten [S20] | `adb shell svc nfc enable` (alte Sekundärquelle, ungeprüft) [S32]; Tap nicht per adb auslösbar | Kopplung/Provisionierung | S19, S20, S25 | mittel |
| USB-Tethering | machbar für Host-Handy; Handy-Handy unbekannt | 150-225 Mbit/s (Hostpfad, zweiter Hand, widersprüchliche Angaben 200-225 vs. 150-218) [S17]; DistAi-README nennt 237 MB/s [S13] (nicht reproduzierbar, siehe Cannot-Miss) | `adb shell svc usb setFunctions rndis` (Sekundärquelle, Android 10 eines Geräts) [S31] | Referenz-/Rückfallweg, Steuerung | S13, S17, S31 | hoch |

## 1. Wi-Fi Direct neben bestehender WLAN-Verbindung

Beleg:
- Wi-Fi Direct „Peer-to-Peer ... ohne Verbindung zu einem Netzwerk oder Hotspot“; Android unterstützt keinen Ad-hoc-Modus. Gruppenbesitzer wird durch Aushandlung gewählt oder per `createGroup()` festgelegt; legacy Geräte können als „legacy Wi-Fi STAs“ beitreten [S3, S4]. (U niedrig)
- Berechtigungen: ab Android 13 `NEARBY_WIFI_DEVICES`, davor `ACCESS_FINE_LOCATION`; `discoverPeers`/`requestPeers` brauchen eingeschalteten Standort [S3, S4]. (U niedrig)
- `WifiP2pManager.createGroup(Channel, WifiP2pConfig, ...)` ab API 29, Konfiguration über `WifiP2pConfig.Builder` [S4]. (U niedrig)
- Dokumentiert: Bei P2P bleibt die Uplink-Verbindung „over mobile or any other available network“ erhalten [S4]. Das ist keine Aussage zu gleichzeitigem WLAN-STA. (U mittel)
- Max. Clients: Android-Doku nennt keine Zahl [S4]. Sekundär: „die meisten GO unterstützen 6-10“ (Dissertation) und 4 Clients bei LG/Motorola Nexus (arXiv), herstellerabhängig, ohne Root nicht änderbar [Suche, S34]. Zwei Quellen, widersprüchlich: tentativ.
- Ohne UI/adb: `cmd wifi help` zeigt nur P2P-Dialog-Tests, keine Gruppen-Start/Join-Befehle; „WifiP2pManager is the only real control path“ [S17]; Gruppenbildung aus der Shell braucht App-Rechte und wohl Nutzerzustimmung, `wpa_cli p2p_*` gesperrt [S18]. Zwei Berichte, beide aus Auswertungen eines Probes ohne Gruppenbildung: tentativ, (U hoch). Im AOSP-Quelltext sind `launch-dialog-p2p-invitation-sent/received` die einzigen P2P-Fälle im gelesenen Teil [S15] (Datei nur teilweise gelesen).
- Durchsatz gegenüber AP-Relay: kein Primärbeleg. Ein Projekt verzichtet explizit auf P2P-Durchsatzzahlen: „only has to match the AP link, not beat it“ [S17]. Sekundär wird berichtet, dass ein erzwungener 5-GHz-GO (5180 MHz) funktionierte, dass aber Android die GO-Frequenz selbst wählt und 2,4 GHz bevorzugen könnte [S17]. (U hoch)
- Sibling-Messung: „P2P and hotspot cannot coexist“ und ein Client-STA-Pfad brach nach ca. 3 min [S17]; nur als Forenbericht, Gerät nicht benannt. (U hoch)
- Lokal: Alle 8 erreichbaren Geräte melden `wifi_direct_feature: true` [L1:131,170,...]; `p2p_sta_simultaneity` ist durchgehend „unknown“ [L1:38,76,...]; Pixel 9 Pro meldet `WIFI_FEATURE_P2P` und `WIFI_FEATURE_P2P_RAND_MAC` [L1:26-30]. REDMAGIC war nicht erreichbar [L2:25].

Deutung: Topologie ist Stern um einen Gruppenbesitzer (GO) = der Koordinator; Wi-Fi Direct würde funktional einem Hotspot ohne Internet-Uplink entsprechen. Gegenüber Hotspot bringt es nur dann etwas, wenn Hotspot auf einem Gerät nicht startbar ist (Root) oder STA+AP fehlt. Ein Aufbau ohne App/UI ist nach den Belegen nicht möglich; die DistAI-App müsste die API einbauen. Der Datenpfad liefe über normales IPv4/TCP (192.168.49.x laut Sekundärquelle [S17]) und ist mit rpc-server direkt nutzbar. (U mittel)

## 2. Hotspot/SoftAP auf dem Koordinator

Beleg:
- STA+AP gleichzeitig „seit Android 9“; Framework und Referenz-HAL; Dual-Band-Simultaneous (DBS)-Chips; bei gleichem Band auf unterschiedlichen Kanälen kann der Chip die Funkeinheit zeitteilen („severe performance drop“); AP kann per Kanalwechsel (CSA) auf Kanal oder Band des STA wandern; nur bei Chips mit mehreren unabhängigen MACs empfohlen; gleiche Subnetze erzeugen Routingprobleme [S1]. Clientgrenze nennt die Seite nicht. (U niedrig)
- Lokal: Pixel 9 Pro: `STA + AP Concurrency Supported: true`, `WIFI_FEATURE_DUAL_BAND_SIMULTANEOUS`, `WIFI_FEATURE_AP_STA`, `softap_max_client_resource: 32` [L1:26-33]; OnePlus, Flip4, Phone06, Phone08: STA+AP true [L1:74,115,234,275]; LG V30, Blackview, Phone09: keine Angabe [L1:156,196,316]. Konfigurationswert 32 ist kein Praxisnachweis. (U mittel)
- `SoftApConfiguration.Builder.setChannels(...)` erlaubt bis zu 2 Kanäle/Bänder (Bridged AP); Standard 2,4 GHz [Referenzseite, S35]. (U niedrig)
- `cmd wifi start-softap`: AOSP `WifiShellCommand` (main) hat die Fälle `start-softap` (ruft `startTetheredHotspot`) und `start-lohs` (ruft `startLocalOnlyHotspot`, 10 s Wartezeit) [S15]. Syntax aus Sekundärquellen: `start-softap <ssid> (open|wpa2|wpa3|...) <passphrase> [-b 2|5|6|any|bridged|...] [-x] [-f <MHz>...]`, `stop-softap`, `start-lohs ...`, `stop-lohs`, `force-softap-channel enabled <MHz>|disabled`, „doesn't activate internet tethering“ [S16]. (U mittel)
- Rechteprüfung: Im gelesenen Quelltext wird für Befehle außerhalb von `NON_PRIVILEGED_COMMANDS` `Binder.getCallingUid()` gegen `Process.ROOT_UID` geprüft, `SHELL_UID` wird im gelesenen Teil nicht referenziert [S15] (Datei nur zu etwa 40 % gelesen, Zusammenfassung von Abrufmodell). Für Android-30-Quelle: `force-softap-channel` verlangt Root [Abruf, S15b]. (U hoch)
- Band: 5 GHz nur, wenn das Gerät/Land es zulässt; der Befehl liefert Fehler bei nicht unterstütztem Band [S16]. (U mittel)

Deutung:
- Ohne Root per adb ist `start-softap` laut Quelltext wahrscheinlich verweigert (SecurityException); das ist die größte offene Frage zu diesem Weg. Alternativen: UI-Automatisierung der Einstellungen (`input`, `uiautomator`; nicht belegt in diesem Lauf), oder App-seitig `startLocalOnlyHotspot` (WifiManager, ohne Uplink; Android-Doku dazu nicht abgerufen). Ein App-seitiger getetherter Hotspot braucht systemprivilegierte Rechte (TetheringManager; nicht abgerufen) -> unbekannt.
- Clients behalten Tailscale/LAN-Zugang nur, wenn der Koordinator zusätzlich per STA am Heimnetz hängt und echtes Tethering (NAT) läuft; ein LOHS/`start-softap` allein bietet laut [S16] keinen Internet-Uplink. Dass dann WLAN-ADB vom Debian-Host zu den Workern weiter geht, ist nicht belegt: die Worker sitzen hinter dem NAT des Koordinators. Tailscale auf jedem Worker wäre der naheliegende Weg (Hypothese). (U hoch)
- Luftzeit-Argument (Deutung): Im Infrastruktur-WLAN läuft jedes Koordinator-Worker-Paket Station -> AP -> Station (zwei Funkpassagen). Mit Koordinator als AP entfällt ein Hop. Der Gewinn hängt von Kanalwahl und STA+AP-Betrieb ab (Zeitteilung des Funkmoduls, [S1]), also vom Koordinator-Chip. Pixel 9 Pro meldet DBS [L1:30] und ist damit aussichtsreichster Koordinator; die Bewertung in [L2:7] sieht das ebenfalls als Hypothese.
- Wenn der Koordinator nur AP ist (ohne STA), entfällt das Zeitteilungsproblem, aber auch der eigene Tailscale-/WLAN-ADB-Zugang -> USB-ADB nötig.

## 3. Bluetooth (PAN, RFCOMM, BLE/L2CAP CoC)

Beleg:
- Alle 8 abgefragten Geräte haben `bluetooth` und `bluetooth_le`-Feature [L1:127-130,...]; `bluetooth_enabled` zum Abfragezeitpunkt: Pixel `null`, mehrere `false`, Phone06/08 `true` [L1:48,89,...]. Gleichzeitigkeit Bluetooth/WLAN: „unknown“ [L1:39].
- BLE (Android): GATT „Transferring small amounts of data between nearby devices“; Daten gekoppelter BLE-Geräte sind für alle Apps sichtbar -> App-Verschlüsselung nötig [S21]. (U niedrig)
- L2CAP CoC: `BluetoothAdapter.listenUsingL2capChannel()` (API 29), nur LE, dynamischer PSM, `BluetoothDevice.createL2capChannel(int)` [S22]. (U niedrig)
- BLE-Durchsatz theoretisch ca. 784 kbit/s (BT 4.2, 251-Byte-Nutzlast, 2,5 ms), bei Standard-MTU 23 weniger; Android-Geräte teils nur ein Paket je Verbindungsintervall; WLAN und Bluetooth teilen Antenne/Scheduler [S23]. Foren-/Primerquellen: tentativ.
- Bluetooth-PAN-Tethering: ca. 1-2 Mbit/s real, Test 1 Mbit/s und 190 ms Ping; älterer Forenbeitrag 0,45-1,55 Mbit/s [S24]. Zwei unabhängige Messungen, gleiche Größenordnung: üblich. (U mittel)
- RFCOMM-Durchsatz: kein Beleg gefunden. (U hoch)
- Steuerung: `adb shell cmd bluetooth_manager enable|disable` und `wait-for-state:STATE_ON`; `svc bluetooth` teils nur mit Root; auf neuen Android-Versionen ist ohne Root kein unterstützter Weg zum Abschalten dokumentiert [S32]. Pairing ohne Bestätigung nicht belegt. (U hoch)

Rechenbeispiel (Deutung, Annahme: Hidden-State F32, `n_embd` 4096 -> 16 KB je Hop [S14, S13]): 16 KB bei 1 Mbit/s = ca. 131 ms je Hop und Richtung; ein Tokenschritt mit mehreren Hops: Sekunden. Bei NFC ca. 3 KB/s: ca. 5 s je Hop. Bei 5-GHz-WLAN und 100 Mbit/s netto: ca. 1,3 ms Serialisierungszeit; dort dominiert die Latenz. (U mittel)

Deutung: Bluetooth ist als Rechenweg nicht tragfähig. Sinnvoll sind (a) BLE-GATT-Heartbeat/Statusabfrage („lebt der Worker?“) wenn WLAN ausfällt, (b) kleine Steuerbefehle wie „WLAN neu starten, Prozess neu starten“ (Wirkung auf Android ohne Root einschränkt: nur, was die eigene App darf). Ob ein BLE-Scan eine ruhende App wecken kann, wurde in diesem Lauf nicht belegt. Zuverlässigkeit unter Doze/OEM-Akkuverwaltung unbekannt. Kopplung: BLE-Pairing braucht i. d. R. Nutzerbestätigung (nicht belegt) -> bei 9 Geräten Aufwand; Provisionierung per NFC/QR besser.

## 4. NFC

Beleg:
- NFC-Tags/-Nachrichten: Tag-Dispatch ist bei „unlocked screen“ aktiv; NDEF-Records mit MIME/URI/External-Type und Android Application Records (AAR) [S19]. (U niedrig)
- `RTD_HANDOVER_REQUEST/SELECT/CARRIER` fallen auf `ACTION_TECH_DISCOVERED` zurück, d. h. werden nicht als eigener Intent behandelt [S19]. (U niedrig)
- Android 16: Tags mit http(s)-URI lösen `ACTION_VIEW` aus; Android 17: „Open link“-Benachrichtigung; ab Android 17 und `targetSdk` > BAKLAVA ist `DISPATCH_NFC_MESSAGE`-Berechtigung nötig, angehaltene Apps bekommen keine NFC-Intents; ab Android 16 Erstnutzung-Benachrichtigung mit Abschaltoption (Allowlist) [S19]. (U niedrig)
- HCE (ab Android 4.4): Reader-Seite via `IsoDep`, Emulation via `HostApduService`; „end-to-end NFC solution ... using only Android-powered devices“ möglich; ein logischer Kanal; APDU-Halbduplex; „reasonable upper bound is about 1 KB of data, which can usually be exchanged within 300 ms“; für HCE „no bitrate requirements or guarantees“, EMVCo-konforme Geräte nur 106 kbit/s [S20]. HCE bis Android 9 nicht bei ausgeschaltetem Bildschirm [S20]. (U niedrig)
- Android Beam: Sekundärquellen: ab Android 10 (API 29) abgekündigt, in Android 14 entfernt; Ersatz Quick Share (Bluetooth startet Wi-Fi-Direct-Übertragung) [S25]. Mehrere Treffer, einer widerspricht beim Datum: tentativ bis mittel. Android-Doku zeigt in den abgerufenen NFC-Seiten keine Beam-API mehr [S19, S20].
- NFC-Hardware je Gerät in [L1] nicht erfasst. (Lücke)

Deutung: Realistisch ist „Tap-to-Join“: eine NDEF-Nachricht (External Type `domain:type`) mit SSID, PSK/Token, Koordinator-Adresse und Port als wenigen hundert Byte; als Tag oder per HCE/Reader-Mode zwischen zwei Handys. Es ersetzt Tippen oder QR-Codes bei der Erstkopplung, ist aber nicht automatisierbar (Berührung, Entsperrung/Bildschirm, neue Datenschutz-Dialoge ab Android 16). Als Rechen- oder Steuerkanal ungeeignet.

## 5. Bündelung mehrerer Wege (MPTCP, Anwendungsschicht, MP-QUIC) und RPC-Profil

Beleg MPTCP:
- Upstream-Linux seit 5.6; Socket mit `IPPROTO_MPTCP` (262) „opt-in: applications need to explicitly request it“; Pfadmanager (`net.mptcp.path_manager`) kernel oder userspace (z. B. mptcpd); Endpunkte per `ip mptcp endpoint`; Rückfall auf plain TCP, wenn Gegenseite nicht unterstützt [S6]. (U niedrig)
- GKI: In `arch/arm64/configs/gki_defconfig` des Zweigs `android15-6.6` fand der Abruf kein `CONFIG_MPTCP` (und `CONFIG_BT_BNEP` nicht, `CONFIG_BT_RFCOMM=m` ja) [S7]. Der Abruf `android16-6.12` schlug fehl (HTTP 503). (U mittel)
- Cloudflare-Blogbeitrag (Suchtreffer): „MPTCP is not supported on Android yet“ [S29]. Research-Ports (Samsung S3, Pocophone F1 mit Custom ROM und Root) nutzten Out-of-Tree-Kernel; einzige kommerzielle Nutzung Südkorea (SOCKS-Proxys) [S29]. Zwei unabhängige Hinweise (Blog, Tessares-Beitrag): tentativ/mittel.
- Kernelversionen unserer neun Geräte: nicht erfasst. LG V30 (Android 9) läuft sehr wahrscheinlich auf Kernel unter 5.6 (Deutung, nicht belegt).

Deutung MPTCP: Beide Enden müssten MPTCP-Kernel haben, die Endpunkte brauchen Netlink-Rechte (Root). Per App nicht nutzbar, im Cluster mit Altgeräten nicht erreichbar -> nicht machbar (U mittel).

Beleg Anwendungsschicht:
- Android erlaubt Sockets an ein bestimmtes `Network` zu binden (`network.getSocketFactory().createSocket(...)` im Aware-Beispiel) und Netze per `ConnectivityManager.requestNetwork` anzufordern [S5]. (U niedrig)
- STA/STA ab Android 12; mehrere Internet-WLANs gleichzeitig ab Android 13; optional und standardmäßig aus (OEM-Overlays); Gerät braucht zwei STA-Schnittstellen, nicht gleiches BSSID; 2x2+2x2-DBS empfohlen, 1x1+1x1 abgeraten; `setStaConcurrencyForMultiInternetMode` ist privilegiert [S2]. (U niedrig)
- Lokal: „STA + STA Concurrency Supported: true“ bei Pixel, OnePlus, Flip4, Phone08; `false` bei Phone06 [L1:36,77,118,278,237]. Android-Version je Gerät: in [L1] nicht enthalten. (Lücke)

Beleg MP-QUIC:
- `draft-ietf-quic-multipath-21` (17.3.2026), nach Sekundärquelle vom IESG als Proposed Standard genehmigt, noch ohne RFC-Nummer im Abruf [S28]. Mir ist keine llama.cpp-Integration bekannt (nichts gefunden). (U mittel)

Beleg RPC-Profil (was wird übertragen, wo liegt der Engpass):
- Protokoll: 1 Byte Kommando, 8 Byte Größe, Nutzlast; `GRAPH_COMPUTE` überträgt Knoten-IDs und `rpc_tensor`-Metadaten, keine Tensordaten; bei gleicher Graph-UID genügt `GRAPH_RECOMPUTE`; Kommandos u. a. `SET_TENSOR`, `SET_TENSOR_HASH`, `GET_TENSOR`, `COMM_ALLREDUCE` [S10]. (U mittel: nur ersten 100 000 von 136 407 Zeichen gelesen)
- Transport: nur `AF_INET`, `SOCK_STREAM`, `TCP_NODELAY`; RDMA optional (RoCE/Apple), `GGML_RPC_NO_RDMA` erzwingt TCP; kein Bluetooth, kein AF_UNIX [S11, S8]. (U mittel)
- Lokaler Tensor-Cache `-c` vermeidet erneute Gewichtsübertragung [S8]. (U niedrig)
- DistAI-README: Der Koordinator hält die Ausgabeschicht, „only the small hidden state crosses the network for each token“; jedes Token durchläuft alle Geräte nacheinander, Latenz je Hop summiert sich; Wi-Fi sei latenzunzuverlässig; Kabel bevorzugt [S13]. (U niedrig)
- prima.cpp: je Hop ein Hidden-State-Vektor mit 4e Byte (F32); „Due to Wi-Fi's high latency, pipeline parallelism is better“ [S14]. (U niedrig)
- Mehrere Quellen: layer-split-RPC ist latenz-, nicht bandbreitengebunden; ca. 10 KB je Token bei ca. 5000 Hidden-Größe FP16; reale Nutzung 30-50 Mbit/s auf Gigabit; bei 1-2 ms RTT dominierte der Overhead die ca. 27 ms Rechenzeit je Token; bei 10 GbE (ca. 0,17 ms) war Decode trotzdem 47-100 % langsamer als lokal; Aktivierungskompression half im LAN nicht (ca. 6,5 ms je Hop = TCP-Scheduling/RTT); Prefill amortisiert [S27]. Mehrere unabhängige Quellen (Blogs, GitHub-Issue, arXiv-Paper): üblich, aber nicht für Handy-WLAN gemessen. (U mittel)

Deutung:
- Decode: Pro Hop zwei Übertragungen im Stern (Worker -> Koordinator -> Worker), da der Koordinator Zwischenschritte kopiert (aus Sternarchitektur [S13] und dem Kommentar zu Aktivierungskopien in [S10] abgeleitet, nicht direkt belegt). Bandbreitenbündelung bringt nichts; RTT und Jitter (WLAN-Energiesparen) entscheiden. Mehr Wege helfen höchstens als Latenz-Redundanz (schnellster Weg gewinnt), und das gibt es nur mit Anwendungslogik, die llama.cpp nicht hat.
- Prefill und Modellverteilung sind bandbreitenabhängig: Prefill überträgt Tokens x `n_embd` x 4 Byte je Grenze (z. B. 512 x 16 KB = 8 MB, rein rechnerisch). Hier könnten parallele Verbindungen (je Worker eigene Verbindung, ggf. über verschiedene Schnittstellen) helfen; der Stern nutzt die parallelen Worker-Verbindungen schon, teilt sich aber die Funkstrecke des Koordinators. Der Engpass ist dort das gemeinsame Medium (Luftzeit), kein weiterer Weg des Koordinators ohne zweites Funkmodul.
- Praktisch umsetzbar: Weitere Verbindungswege je Worker verlangen einen TCP-Relay in der App (nicht in llama.cpp); Nutzen unbelegt.

## 6. Vorhandene Projekte und Paper

| Projekt | Funkwege | Beleg | U |
|---|---|---|---|
| prima.cpp (ICLR 2026, arXiv 2504.08791) | Heim-WLAN/Router; Ring-Parallelität; 4 Geräte (2 Laptops, 1 Desktop, 1 Handy), 674 ms/Token bei 70B; mehr Geräte nicht immer besser | [S14] | niedrig |
| exo | TCP, RDMA über Thunderbolt 5, experimentell CUDA-IPC; Discovery per UDP-Broadcast; Bluetooth nicht erwähnt | [S33] (Suchtreffer, sekundär) | mittel |
| PhoneMesh-AI | Wi-Fi Direct als Erstwahl (nur Prototyp: Peer-Erkennung, Verbindung, TCP-Benchmark), Bluetooth nur als „discovery/control fallback“ geplant, Aware/Nearby geplant; keine Modellausführung, keine Messwerte | [S26] (README) | niedrig |
| llama.cpp PR #30415 | Phone-RPC-Cluster (llama.rn), zwei Handys über USB-Bridge „a few days“; Abbruch bei verschwundenem Knoten behoben | [S12] | niedrig |
| Swarm, PrivateLM(-Mesh), OpenLM | llama.cpp-RPC/ggml-rpc über Wi-Fi/LAN/Internet; Swarm mit QUIC-Tunnel und Relay | [S30] (Suchtreffer) | mittel |
| DistAI | WLAN, USB-adb-forward, USB-Tethering, Ethernet; Wahl des Kanals mit geringster Latenz | [S13] | niedrig |

Beleg: Kein Projekt in meinen Treffern nutzt Wi-Fi Aware oder Bluetooth für Nutzdaten; PhoneMesh-AI ist das einzige mit Wi-Fi Direct, ohne Ergebnisse [S26, S30]. Deutung: Das Fehlen belegt nicht, dass es unmöglich ist; es zeigt, dass es keine Referenzimplementierung gibt (tentativ, U hoch). PhoneBorg- und Petals-artige Projekte: in diesem Lauf nicht gefunden bzw. nicht geprüft.

Wi-Fi Aware (NAN):
- Android 8.0+; Feature per `hasSystemFeature(FEATURE_WIFI_AWARE)`; „some devices might not support Wi-Fi Aware if Wi-Fi Direct, SoftAP, or tethering is in use“; `isAvailable()` kann sich jederzeit ändern; Datenpfad per `ConnectivityManager.requestNetwork` mit `WifiAwareNetworkSpecifier`, Verbindung zu IPv6-Adresse und Port des Servers; Android 12: ein Responder kann beliebige Peers akzeptieren, `getAvailableAwareResources()` zeigt Datenpfad-Anzahl; Android 13: Instant Communication Mode (30 s) [S5]. (U niedrig)
- Deutung: rpc-server bindet `0.0.0.0` (IPv4) und der Client verbindet per AF_INET [S11, S10]; Aware liefert IPv6-Link-Local -> es braucht einen Relay-Dienst in der App (z. B. Weiterleitung auf 127.0.0.1:50052). Gerätebestand, Datenpfadlimit und Durchsatz: unbekannt (nur Gerätefragebogen mit `pm list features` offen). Für Cluster mit 8 Workern wäre die Zahl gleichzeitiger Datenpfade die erste Prüffrage. (U hoch)

## 7. Kontrollfall `--rpc-bluetooth`

Beleg (negativ):
- `tools/rpc/README.md` (master): TCP-Transport, optional RDMA; Optionen `-p`, `--device`, `-c`, Umgebungsvariablen `GGML_RPC_NO_RDMA`, `GGML_RPC_DEBUG`, `LLAMA_CACHE`; Client `--rpc host:port,...`; „Bluetooth, RFCOMM, and Unix sockets do not appear“ [S8].
- `rpc-server.cpp`: Parser kennt `-H/--host`, `-t`, `-d/--device`, `-p/--port`, `-c/--cache`, `-h`; kein Bluetooth/RFCOMM/AF_BLUETOOTH/Unix-Socket [S9].
- `transport.cpp`: nur `AF_INET` für `create_server`/`connect`; `AF_INET6` nur für RDMA-GID; kein `AF_BLUETOOTH`/`AF_UNIX` [S11].
- Websuchen nach `--rpc-bluetooth`/RFCOMM/Bluetooth in llama.cpp-Issues und PRs: kein Treffer; die Treffer zu Bluetooth/RFCOMM waren Nordic/Zephyr [Suchen 1-2].

Urteil: In llama.cpp (master, Abruf 4.12.2026) gibt es keine Option `--rpc-bluetooth`; die Behauptung ist als Halluzination zu behandeln, bis jemand ein Commit, einen Fork oder `rpc-server --help` eines Builds zeigt. Grenzen: Quellcode-Dateien wurden über einen zusammenfassenden Abruf gelesen (einmal nur ersten 100 000 von 136 407 Zeichen), eine GitHub-Codesuche ohne Anmeldung war nicht möglich; ältere Branches/Forks nicht geprüft. Der einzige reale Weg über Bluetooth wäre ein App-eigener TCP-nach-RFCOMM-Relay (SPP), ohne Nutzen wegen der Rate. (U mittel)

## PASS/FAIL-Audit je Element

| Element | Beleg vorhanden? | Pflichtfelder (Urteil, Rate, Befehl, Quelle) | Ergebnis |
|---|---|---|---|
| 1 Wi-Fi Direct | API-Doku und Negativbefund Shell (Primär/Sekundär) | Rate und Clientgrenze ohne Primärbeleg; Befehl: keiner | PASS für Urteil/Befehl; FAIL für Rate und STA+P2P-Gleichzeitigkeit (-> „unbekannt“) |
| 2 Hotspot | Primärdoku und AOSP-Quelltext | Root-Frage offen, Clientgrenze nur Konfigurationswert, Tailscale unbelegt | PASS für Konzept und Befehlsexistenz; FAIL für „ohne Root“ und Client-Zugangsverhalten |
| 3 Bluetooth | BLE-Doku primär, Raten sekundär | RFCOMM-Rate fehlt, Wecken unbelegt | PASS für Rolle/PAN/BLE; FAIL für RFCOMM-Rate und Weckfähigkeit |
| 4 NFC | Primärdoku (NFC/HCE) | Rate aus Doku-Richtwert; Hardware je Gerät fehlt | PASS; Gerätebestand FAIL |
| 5 Bündelung | Kernel-Doku primär, GKI-Config mittel, RPC-Profil mehrere Quellen | Kernelversionen der Geräte fehlen | PASS; MP-QUIC-Integration: unbekannt |
| 6 Projekte | README/Paper | Messwerte für Mehrwege fehlen (existieren nicht) | PASS |
| 7 Kontrollfall | Quelltext und README | Volltext-Codesuche nicht möglich | PASS (negativ, mittel) |

Synthese nur aus PASS-Teilen; FAIL-Anteile sind in der Tabelle als „unbekannt“ geführt.

## Empfohlene Architektur in Stufen

Rollenzuweisung (Ziel):
- Nutzdaten (RPC, Modellverteilung): 5-GHz-WLAN (Infrastruktur oder, falls A/B gewinnt, Koordinator-Hotspot), TCP.
- Steuerkanal/Heartbeat: bestehende WLAN-ADB/Tailscale-Wege plus ein kleiner App-Heartbeat über TCP; BLE-GATT als späterer unabhängiger Ersatzweg.
- Kopplung/Provisionierung: NFC-NDEF/QR für Erstverbindung (Gruppen-/Hotspot-Zugangsdaten, Koordinatoradresse), danach nur IP.

Stufen:
1. Baseline messen: Netzzeit gegenüber Rechenzeit isolieren (RTT-p50/p99 im Leerlauf, Zeit je Token, Aufwärmen), vorhandenes WLAN, Display aus. Voraussetzung für jede weitere Entscheidung [L2:15, L2:29].
2. Koordinator-Hotspot testen (A/B): zuerst prüfen, ob `start-softap` ohne Root geht; sonst UI-Automatisierung oder `adb root`-fähiges Testgerät. Koordinator-Kandidat Pixel 9 Pro (DBS, STA+AP) [L1:26-33].
3. Kabel-Referenz (USB `adb forward`/Tethering) als Untergrenze der Latenz, falls nur zwei Geräte; zeigt, wie viel Funk kostet [S13, S12].
4. Wi-Fi-Direct-Experiment in der App (Koordinator = GO, `createGroup` mit festen Daten, 5-GHz-Frequenz erzwingen soweit API erlaubt) nur, wenn Schritt 2 wegen Root scheitert.
5. BLE-Heartbeat/Watchdog (klein, Verschlüsselung in App) nur bei nachgewiesenem WLAN-Ausfallproblem.
6. NFC-Provisionierung als Komfort.
7. Bündelung/Aware/MP-QUIC: zurückgestellt; Anwendungsrelay nur für Prefill/Modellübertragung, wenn gemessen wurde, dass dort der Engpass liegt.

Messen (je Stufe): TCP-RTT (ICMP-Ping nur grob), Zeit je Token, Prefill-Zeit, Verlustrate, Temperatur, Akku; Backend-Identität und Modellbytes identisch.

## A/B-Messplan (eine Variable je Versuch, Rückweg)

Hinweis: Das ist ein Plan; im Rahmen dieser Recherche wurde nichts ausgeführt. Vor jedem Versuch den Ablauf `reversible-change-gate` verwenden (Altwert sichern, Rückbefehl bereit, zurücklesen). Zwei schnelle, stabile Geräte zuerst [L2:29].

| Versuch | Einzige Änderung | Vorher sichern | Befehl (Quelle) | Messung | Rückweg |
|---|---|---|---|---|---|
| A0 | keine | `adb shell cmd wifi status`, `dumpsys wifi` [S15, L1] | - | RTT p50/p99, Token/s, Prefill | - |
| A1 | Koordinator startet 5-GHz-Hotspot, Worker verbinden dorthin | A0-Werte, Worker-WLAN-Netzname notieren | `cmd wifi start-softap <ssid> wpa2 <pass> -b 5` (nur wenn Root-Prüfung bestanden) [S16, S15] | wie A0, plus Koordinator-Temperatur | `cmd wifi stop-softap`; Worker zurück ins Heim-WLAN (`cmd wifi connect-network` gehört zur nicht privilegierten Liste [S15]) |
| A2 | Kanalfrequenz erzwingen | A1-Werte | `cmd wifi force-softap-channel enabled <MHz>` (Root nötig laut Android-30-Quelle [S15b]) | wie A0 | `force-softap-channel disabled` |
| B1 | USB-Kabel zwischen Host und einem Worker statt WLAN | A0 | `adb shell svc usb setFunctions rndis` [S31] | RTT, Token/s | `adb shell svc usb setFunctions` (Rücksetzen auf Standard, Sekundärquelle, ungeprüft) |
| C1 | Wi-Fi-Direct-Gruppe per App statt AP | A0 | App-API, kein Shell-Befehl [S17] | wie A0 | `removeGroup` in App; Gerät zurück ins Heim-WLAN |

Abbruchkriterium: Verlust des Kontrollzugangs (WLAN-ADB/Tailscale) -> sofort zurück; USB-ADB als Zweitweg bereithalten.

## Cannot-Miss

Was nicht übersehen werden darf:
1. **`cmd wifi start-softap` braucht wahrscheinlich Root**: Der AOSP-Code prüft gegen `ROOT_UID`; Android-30-Quelle verlangt Root für `force-softap-channel`. Die Annahme „Hotspot per adb ohne Root“ ist unbelegt. Auf einem Gerät testen, bevor ein Plan darauf aufbaut.
2. **Hotspot trennt Worker vom Heimnetz**: Ohne echtes Tethering mit Uplink gibt es kein Internet/Tailscale; WLAN-ADB vom Debian-Host zu NAT-Workern geht nicht von selbst. Kontrollzugang vorher klären (USB-ADB oder Tailscale je Worker).
3. **STA+AP am Koordinator**: nur mit DBS/mehreren MACs ohne Leistungseinbruch; sonst Zeitteilung des Funkmoduls. Pixel 9 Pro meldet DBS; bei OnePlus/Flip4/Phone06/Phone08 ist nur „STA+AP true“ erfasst, DBS nicht.
4. **Decode ist latenzgebunden**: Bündeln, MPTCP und weitere Funkwege verbessern Tokens/s kaum; bandbreitenabhängig sind nur Prefill und Modellverteilung.
5. **Wi-Fi Aware nutzt IPv6, rpc-server nutzt IPv4 (AF_INET)**: ohne Relay in der App nicht verwendbar.
6. **`--rpc-bluetooth` ist nicht belegt**: nicht in README, rpc-server-Optionen oder Transportcode (master).
7. **NFC ist physisch**: Berührung, Entsperrung, ab Android 16/17 neue Dialoge/Berechtigungen; per adb nicht auslösbar. NFC-Hardware je Gerät wurde nicht erfasst (kein `pm list features` für NFC in [L1]).
8. **Wi-Fi Direct: kein Shell-Weg**; `cmd wifi` nur Dialog-Tests; die App muss `WifiP2pManager` nutzen, GO-Frequenz wählt Android (evtl. 2,4 GHz); Foreground-Service für stehende Gruppe nötig (Sekundärquelle) [S17].
9. **Raten widersprüchlich**: DistAI-README nennt 237 MB/s (USB) und 2 MB/s (WLAN); fremde Messungen 150-225 Mbit/s USB und 39-181 Mbit/s AP. Alle ungeprüft, keine eigene Messung. Nicht als Planwert verwenden.
10. **Wiederkehrende Gerätegrenzen**: Phone06 meldet STA+STA false [L1:237]; Phone06 hat Rx-Linkrate 6 Mbit/s bei der Abfrage [L1:228] (möglicher Messartefakt); REDMAGIC war bei der Abfrage nicht erreichbar [L2:25].

Nicht geprüft/nicht prüfbar:
- Alle gerätespezifischen Aussagen (kein adb): Android-Version je Handy, Kernelversion, NFC-/Aware-Feature, Bluetooth-Koexistenz, P2P-Gleichzeitigkeit; die Datei [L1] nennt Android-Versionen nicht.
- Primärquellen cs.android.com nicht abgerufen; AOSP-Quelltext über googlesource gelesen; `WifiShellCommand.java` nur teilweise (Hilfetext zu `start-softap`/`start-lohs` nicht gesehen; Nutzungszeile stammt aus Sekundärquellen). Android-30-Abruf lieferte widersprüchliche Angaben zu `start-softap`.
- `gki_defconfig` für `android16-6.12`: Abruf 503.
- Bluetooth-Classic-Doku (RFCOMM, PAN-API), Android-Doku zu `LocalOnlyHotspot`/Tethering-Rechten, Doze/BLE-Wecken: nicht abgerufen.
- Wi-Fi-Direct-Durchsatz und Clientgrenze: kein Primärbeleg; Aware-Durchsatz: kein Beleg.
- llama.cpp `ggml-rpc.cpp`: nur ersten 100 000 von 136 407 Zeichen gelesen; ob Zwischenaktivierungen über den Koordinator laufen, ist abgeleitet.
- Sekundärquellen (Foren, Blogs, Suchzusammenfassungen) unterliegen Fehlern; Treffer „PhoneBorg“/„Petals-artige Handy-Cluster“ wurden nicht gefunden.
- IETF-Status Multipath QUIC aus einem Issue (sekundär): in der Datatracker-Seite selbst keine RFC-Nummer bestätigt.

## Quellen

- S1 https://source.android.com/docs/core/connect/wifi-sta-ap-concurrency
- S2 https://source.android.com/docs/core/connect/wifi-sta-sta-concurrency
- S3 https://developer.android.com/develop/connectivity/wifi/wifi-direct
- S4 https://developer.android.com/reference/android/net/wifi/p2p/WifiP2pManager
- S5 https://developer.android.com/develop/connectivity/wifi/wifi-aware
- S6 https://docs.kernel.org/networking/mptcp.html
- S7 https://android.googlesource.com/kernel/common/+/refs/heads/android15-6.6/arch/arm64/configs/gki_defconfig
- S8 https://raw.githubusercontent.com/ggml-org/llama.cpp/master/tools/rpc/README.md
- S9 https://raw.githubusercontent.com/ggml-org/llama.cpp/master/tools/rpc/rpc-server.cpp
- S10 https://raw.githubusercontent.com/ggml-org/llama.cpp/master/ggml/src/ggml-rpc/ggml-rpc.cpp
- S11 https://raw.githubusercontent.com/ggml-org/llama.cpp/master/ggml/src/ggml-rpc/transport.cpp
- S12 https://github.com/ggml-org/llama.cpp/pull/30415
- S13 https://github.com/alex8819/DistAi
- S14 https://arxiv.org/abs/2504.08791 (HTML: https://arxiv.org/html/2504.08791v1)
- S15 https://android.googlesource.com/platform/packages/modules/Wifi/+/refs/heads/main/service/java/com/android/server/wifi/WifiShellCommand.java; S15b https://android.googlesource.com/platform/prebuilts/fullsdk/sources/android-30/+/refs/heads/main/com/android/server/wifi/WifiShellCommand.java
- S16 Websuche „adb shell cmd wifi start-softap...“ (Blogs, u. a. blog.csdn.net, zhihu.com); Sekundärquelle
- S17 https://github.com/MBanucu/phone-link-proxy/issues/12
- S18 https://github.com/brianreborn/familia/issues/383
- S19 https://developer.android.com/develop/connectivity/nfc/nfc
- S20 https://developer.android.com/develop/connectivity/nfc/hce
- S21 https://developer.android.com/develop/connectivity/bluetooth/ble/ble-overview
- S22 https://developer.android.com/reference/android/bluetooth/BluetoothAdapter (Suchtreffer; Zusammenfassung)
- S23 https://community.infineon.com/t5/PSOC-4/Bluetooth-Low-Energy-Throughput-rfcomm-over-l2cap/td-p/103934
- S24 https://www.makeuseof.com/android-windows-tethering-usb-wifi-bluetooth-comparison/ und https://xdaforums.com/t/android-bluetooth-tethering-speed-capped-to-700-kbps.2650089/
- S25 Websuche „Android Beam removed Android 14“ (Wikipedia „Android Beam“ u. a.; Sekundärquellen)
- S26 https://github.com/bslsjdk/PhoneMesh-AI
- S27 https://alisworks.substack.com/p/llamacpp-rpc-multi-machine-distributed, https://balpars.com/posts/one-model-two-machines/, https://arxiv.org/pdf/2608.19147, https://github.com/sloppy-org/slopcode-infra/issues/22 (Letzteres beim direkten Abruf 404; nur als Suchtreffer-Zusammenfassung)
- S28 https://datatracker.ietf.org/doc/draft-ietf-quic-multipath/ und Sekundärquelle https://github.com/Luminous-Dynamics/luminous-platform/issues/246
- S29 https://blog.cloudflare.com/multi-path-tcp-revolutionizing-connectivity-one-path-at-a-time und https://www.tessares.net/open-source/add-mptcp-and-0-rtt-support-to-a-pocophone/
- S30 https://github.com/kunalkushwahatg/swarm, https://github.com/hoomanostovar/privatelm-mesh, https://github.com/Omatsulijoshua/OpenLM (Suchtreffer-Zusammenfassung)
- S31 https://gist.github.com/zlocate/d7980307997473595aa5eacd1a479f5e, https://github.com/wuziguang/usb-tether-watch
- S32 https://www.codegenes.net/blog/how-to-control-bluetooth-operations-using-adb-shell/, https://xdaforums.com/t/how-to-turn-bt-off-permanently.4760719/
- S33 https://github.com/exo-explore/exo und Suchzusammenfassung
- S34 Websuche Wi-Fi-Direct-Clientgrenze (Ohio-State-Dissertation, arXiv 2307.03126)
- S35 https://developer.android.com/reference/android/net/wifi/SoftApConfiguration.Builder
