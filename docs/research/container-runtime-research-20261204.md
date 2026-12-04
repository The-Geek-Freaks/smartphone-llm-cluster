# Container und Dienste auf nicht gerooteten Android-Handys: Recherche (04.12.2026)

Reine Webrecherche. Kein Gerät angesprochen, nichts installiert. Alle Aussagen stammen aus den genannten Quellen; ob etwas auf euren neun Geräten läuft, ist damit NICHT bewiesen.

Kennzeichnung: **Beleg** = wortnah aus der Quelle (kurz, sinngemäß), **Deutung** = mein Schluss. Unsicherheit: hoch / mittel / niedrig (hoch = Aussage wackelig). "Tentativ" = nur eine Quelle oder nur Sekundärquelle.

## Kurzfazit

1. Der einzige belegte Weg für OCI-Images ohne Root in Termux ist udocker im Modus P (proot); der Termux-Zweig des Handbuchs sagt, "the only mode currently supported is P using PRoot". Es gibt im Termux-Repo ein Paket udocker 1.3.17.
2. Echte Container-Funktionen fehlen: keine cgroup-Limits, keine eigenen Netz-Namespaces (Container teilen das Host-Netz), Ports unter 1024 nicht möglich, kein Mount, kein systemd.
3. Rootless Podman/Docker in Termux scheitert an der App-Seccomp-/SELinux-Sperre (`clone(CLONE_NEWUSER)` = EINVAL, `unshare` = EPERM, gemessen auf Android 13), nicht nur an der Kernel-Konfiguration.
4. QEMU in Termux ohne KVM: Dhrystone etwa 44-mal langsamer als proot (ein Messwert, Sekundärquelle). Für Dienste nicht empfehlenswert.
5. AVF/"Linux Terminal" (echte Debian-VM) gibt es nur, wo das Gerät AVF/pKVM bietet: realistisch nur Pixel 9 Pro. Docker darin ist nicht belegt (Quellen widersprüchlich); Start nur per UI-Schalter, Zugriff danach per adb forward + ssh.
6. Orchestrierung: Kubernetes/k3s und Nomad (exec/exec2) brauchen Root bzw. Namespaces/cgroups. Belegte Handy-Projekte laufen entweder auf postmarketOS (Bootloader offen, bei euch ausgeschlossen), in QEMU, oder mit eigenem Mini-Agenten. Docker Swarm: keine Quelle gefunden.
7. Empfehlung: schlanker eigener Controller (Python, ssh über Termux-sshd, adb als Rückfall), der "Dienste" als Termux-native Prozesse oder udocker-Container pro Handy startet; Replikate = Instanzen auf verschiedenen Handys; kein Orchestrator.
8. Hintergrund: Phantom-Process-Killer-Schalter sind pro Android-Version verschieden und nur teils per adb dauerhaft setzbar; Herstellerlogik (MIUI/One UI) ist per adb nicht belegt lösbar. Termux-Erstkonfiguration braucht einmal die UI (scrcpy).
9. 32-Bit (Galaxy M13): Termux-Arch `arm` existiert, udocker-Paket schließt keine Architektur aus, offizielle Images gibt es als arm32v7. Aber nichts davon ist auf einem realen Gerät belegt (hoch unsicher).
10. Kontrollfall: Einen udocker-Modus "A1 (Android binder)" gibt es nicht. Quelle: `execmode.py` kennt nur P1,P2,F1-F4,R1-R3,S1; weder "A1" noch "binder" taucht im Handbuch auf.

## Vergleichstabelle

| Option | Voraussetzung | Geht | Geht nicht | Installationsweg ohne UI | Quelle | Unsicherheit |
|---|---|---|---|---|---|---|
| udocker (Termux, Modus P1/P2) | Termux, `pkg install udocker`, Termux-proot | OCI-Pull (Docker Hub), run/exec/logs, Bind-Mounts | cgroups, Net-Namespace, Ports <1024, Mounts, strace | Termux-APK per `adb install`; Erst-Setup einmal per UI/scrcpy, danach ssh | udocker-Handbuch, Padilha-BR/docker-termux | mittel |
| udockerd (Docker-API über udocker) | wie oben, Python 3.12+ | docker-CLI-kompatibel: create/start/stop/rm/logs/exec/pull | Compose, Netzwerke, Volumes, Restart-Policy, Healthcheck | `pip install udockerd` in Termux | bjia56/udockerd | hoch (2 Sterne, jung) |
| proot-distro (Debian/Alpine, auch `run`/`build` für OCI) | Termux, `pkg install proot-distro` | Nutzerland-Dienste, auch OCI-Images; Cross-Arch per qemu-user | systemd, cgroups, Namespaces, FUSE, iptables | wie oben | termux/proot-distro README | niedrig-mittel |
| Native Termux-Prozesse (ohne Container) | Termux-Pakete oder statische arm64-Binärdateien | volle CPU-Leistung, kein ptrace-Overhead | keine Isolation | adb push + ssh | PhoneBorg (statisches llama.cpp), Termux | niedrig |
| AVF "Linux Terminal" (Debian-VM) | Android 15 QPR/16+, AVF/pKVM-Gerät, UI-Schalter | echte VM, eigener Kernel, ssh über adb forward | Docker nicht belegt, nur per UI aktivierbar, VM stirbt evtl. bei Display aus | Schalter per UI; danach `adb forward` + ssh | AVF-Anleitungen (Sekundärquellen) | hoch |
| Podroid (Alpine-VM, QEMU oder AVF) | ARM64, Android 8+ (QEMU) | Podman/Docker/LXC in VM, Port-Forward | langsam ohne AVF, 32-Bit nicht genannt | App-APK; AVF braucht zwei adb-Grants | extv.github.io/Podroid | hoch (Eigenwerbung) |
| QEMU in Termux (Alpine + Docker) | Termux, QEMU-Pakete | echtes Docker in VM | Geschwindigkeit, Hintergrund, Ressourcen | pkg + qcow2 (UI/ssh) | termux-packages #30165, karimjedda.com | mittel |
| Rootless Podman/Docker nativ | User-Namespaces | nichts belegt | `clone(NEWUSER)`/`unshare` gesperrt | n/a | passt-android PR #1, droidc #10 | mittel |
| k3s / k0s | Root oder Kernel-Features | eigener proot-Kubelet (PoC), QEMU-VM-Variante | k3s unter proot "limited success" | n/a | dev.to (jamiu__tijani), Termux-Anleitungen | hoch |
| Nomad (raw_exec / exec2) | Go-Binary, bei exec2 Root + Linux 5.15 + Landlock | raw_exec startet beliebige Prozesse ohne Isolation, im Prinzip | exec2 braucht Root; Nomad auf Termux nicht belegt | n/a | HashiCorp-Doku, nomad #20285 | hoch |
| Docker Swarm | Docker-Daemon | nicht belegt | Daemon braucht Namespaces/cgroups | n/a | keine Quelle gefunden | hoch |
| Eigener Controller (ssh/adb) | Termux-sshd, adb | läuft heute schon im Muster PhoneBorg, android-cluster-worker | kein Scheduler "von der Stange" | Python stdlib | PhoneBorg, android-cluster-worker | niedrig |

## 1. Termux + udocker

**Beleg (Handbuch, indigo-dc.github.io/udocker/user_manual.html, github.com/indigo-dc/udocker/blob/master/docs/user_manual.md):** udocker läuft mit der eigenen Benutzerkennung ohne Privilegien. Modi: P1 ("accelerated mode using seccomp", Standard), P2 ("seccomp accelerated mode disabled"), F1-F4 (Fakechroot, "cannot be moved across hosts"), R1-R3 (runc/crun, brauchen "user mode namespaces"), S1 (Singularity). Termux-Abschnitt: "the only mode currently supported is P using PRoot", empfohlen wird Termux-eigenes proot über `UDOCKER_USE_PROOT_EXECUTABLE`. P1 kann bei Kernels über 4.0 Probleme machen, dann P2. Port-Optionen `--publish` nur in Pn-Modi; Ports unter 1024 sind nicht möglich; Mounts, Systemzeit, geschützte Geräte nicht; "Debugging or using strace with the PRoot engine will not work". Fremdarchitektur nur mit qemu-user, dann "much slower". cgroups: im Handbuch nicht erwähnt.
**Beleg (Termux-Paket):** `packages/udocker/build.sh` in termux-packages: Version 1.3.17, Abhängigkeiten curl, proot, python, resolv-conf, keine ausgeschlossene Architektur; sieben Patches (u. a. qemu, Hardlinks zu Symlinks, resolv.conf, "support-32-bit-x86").
**Beleg (Padilha-BR/docker-termux, ein Gerät: Galaxy S24 Ultra, Android 16, Kernel 6.1.145, aarch64):** Gebündeltes proot 4.8.0 stirbt bei jedem fork+exec mit SIGSYS; Lösung: Termux-proot 5.1 mit `--link2symlink`. Hardlinks werden von SELinux verweigert (apk scheitert ohne `--link2symlink`). Kein `/etc/resolv.conf` → Container ohne DNS. `docker pull` meldet android/arm64, Docker Hub kennt das nicht; Lösung `--platform=linux/arm64`. termux-exec setzt `LD_PRELOAD`, das proot stört. Netz "not isolated", `-p` wird absichtlich ignoriert. Fehlt: Compose, Netzwerke, Restart-Policy, Healthcheck, `--memory`/`--cpus`. `docker logs` bei abgekoppeltem Container ohne TTY leer. Messung: `docker build` mit `apk add jq` 13,8 s gegen 3,4 s bei proot-distro.
**Beleg (George-Seven/Termux-Udocker):** Hilfsskript; nennt, nicht alle Images hätten 32-Bit-Builds.
**Deutung:** Das ist der kleinste Weg zu "Image von Docker Hub aufs Handy". Er liefert Dateisystem-Isolation light, aber weder Ressourcenbegrenzung noch Portabstraktion. Replikate auf demselben Handy kollidieren bei festen Ports; Replikate über Handys hinweg nicht. Der Padilha-Befund ist Einzelquelle (tentativ), passt aber zu den Termux-Patches im Paket (Hardlinks, qemu, resolv.conf), die einen zweiten, unabhängigen Hinweis auf dieselben Probleme geben.
**Unsicherheit:** mittel. Nicht geprüft: udocker `save/load/export/import` (für "umziehen"), `udocker ps/logs`-Verhalten ohne TTY im reinen udocker.

## 2. Termux + proot-distro

**Beleg (github.com/termux/proot-distro):** Läuft "anything available as a Docker/OCI image"; Befehle install, login, run, build, push, backup, restore. Architekturen aarch64, arm, i686, x86_64, riscv64; `linux/arm/v7` wird als Plattform akzeptiert; 32-Bit-Gäste laufen nativ auf 64-Bit-Hosts, wenn der Kernel `PER_LINUX32` kann. Grenzen: kein echtes Root, keine cgroups/Namespaces, kein FUSE, einige iptables-Ziele nicht, "Service supervisors such as systemd and OpenRC are generally not possible". Overhead: proot fängt jeden Systemaufruf per ptrace ab, dateisystemlastige Arbeit "noticeably slower than native". Layer mit zstd-Kompression schlagen fehl.
**Beleg (Sekundärquelle, Suchtreffer):** Ein Messwert nennt etwa 10-15 % Verlust bei I/O gegenüber nativ (tentativ); Dhrystone proot-distro vs. QEMU siehe Abschnitt 4. Padilha: proot-Overhead hängt vom gebundenen Verzeichnis ab (4 s ohne Bind, 13 s mit $HOME).
**Unterschied zu 1 (Deutung):** udocker holt OCI-Images per Docker-Hub-Protokoll und hat container-orientierte CLI (run mit Umgebungsvariablen, Entrypoint, Bind-Mounts, Publish-Option). proot-distro ist eine Distributions-Umgebung, neuerdings mit eigener OCI-Fähigkeit (`run`/`build`), aber kein Container-Lebenszyklus (Start/Stopp/Logs/Restart) im Docker-Sinn; den baut man als Controller selbst. Beide laufen letztlich auf proot. Der Overhead ist für Rechenlast klein, für viele kleine Dateioperationen (Paketmanager, Datenbanken) deutlich.
**Unsicherheit:** niedrig-mittel (Primärquelle; Overhead-Zahlen nur aus Sekundärquellen).

## 3. Android Virtualization Framework / "Linux Terminal"

**Beleg (source.android.com/docs/core/virtualization):** "AVF is supported only on ARM64 devices"; Hypervisor ist pKVM; Linux Terminal dort nicht erwähnt.
**Beleg (AOSP docs, custom_vm.md):** Der `vm`-Befehl aus der APEX com.android.virt erfordert ein "rooted AVF-enabled device".
**Beleg (Sekundärquellen, Suchtreffer):**
- Terminal-App startet eine Debian-VM; Aktivierung nur über Einstellungen > Entwickleroptionen > "Linux development environment"; Download etwa 567 MB. Prüfen: `getprop ro.virtualization.supported`. Pixel und einige Android-One-Geräte unterstützen es, Samsung laut einer Seite nicht (Stand 01.07.2026).
- Port-Weiterleitung: Android 16 fragt nach Ports (z. B. 5900); Terminal-Einstellungen haben "Port control"; Ports unter 1024 gesperrt; `forwarder-guest-launcher` leitet weiter.
- SSH von außen: sshd in der VM auf 2222, dann `adb forward tcp:2222 tcp:2222`, `ssh root@localhost -p 2222`; die VM-IP wechselt bei jedem Boot (MichalTorma/android-terminal-setup, DEV-Artikel). Ein Repo (Android-411) nennt zusätzlich socat in Termux als Weiterleitung ohne adb auf dem PC (tentativ).
- Hintergrund: ohne Gegenmaßnahme kann die VM mit Display aus beendet werden; Android 17 hat eine Keep-awake-Funktion mit Zeitgrenze von 1 Minute bis 1 Tag (ferrumclaudepilgrim/avf-guide, Pixel 6 und Pixel 10 Pro auf Android 17). VM-Lebensdauer ist an die Terminal-App gebunden (DigijEth/VM_Magisk_Module, Root-Modul; Nicht-Root-Variante: App im Vordergrund mit Benachrichtigung).
- RAM: Standard 1024 MiB, Regler bis etwa zwei Drittel des Geräts (avf-guide); droid-pkvm nennt 4 von 8 GB.
- Docker: avf-guide: "systemd-nspawn available", Docker nicht behandelt. ExTV/avf-android: Docker/Podman brauche einen eigenen Gastkernel (getestet Pixel 10 Pro XL). MichalTorma listet "Full Docker installation" im Setup, ohne Details. droid-pkvm: k3s in der VM, getestet "primarily on a Pixel Tablet".
**Verfügbarkeit auf euren Geräten (Deutung):** Pixel 9 Pro wahrscheinlich ja (Sekundärquelle nennt Pixel 9-Familie unter dokumentierten Geräten). Galaxy Z Flip4: nein laut Sekundärquelle (Samsung). OnePlus 8 Pro, LG V30, BL8800 Pro, M13, REDMAGIC 6, POCO M3 Pro, ZTE: unbekannt, nach Alter und ausgelieferter Android-Version (10-11 bzw. 9) aber nicht zu erwarten; Prüfung wäre `getprop ro.virtualization.supported` (nicht ausgeführt). Der Pixel hat zudem ein defektes Display: der Entwickleroptionen-Schalter und App-Start gehen nur per scrcpy.
**Deutung:** Interessant nur als Sonderknoten Pixel 9 Pro, wenn man eine echte Linux-VM (inkl. Docker, falls es mit Stock-Kernel klappt) will. Headless-Betrieb ohne UI ist nicht belegt.
**Unsicherheit:** hoch (fast nur Sekundärquellen, Android-17-Verhalten, kein Beleg für stabilen Dauerbetrieb).

## 4. Rootless Podman/Docker nativ, QEMU in Termux

**Beleg (github.com/Raymer8639/passt-android/pull/1):** Auf Termux, Android 13, Kernel 5.15.194, normale App-UID: `socket(AF_NETLINK, SOCK_RAW, NETLINK_ROUTE)` = EPERM; `setgroups(0, NULL)` = SIGSYS (App-Seccomp tötet den Prozess); `clone(CLONE_NEWUSER)` = EINVAL; `unshare(CLONE_NEWNS|CLONE_NEWIPC|CLONE_NEWUTS)` = EPERM.
**Beleg (github.com/keplersj/droidc/issues/10):** Rootless Podman braucht `clone(CLONE_NEWUSER|…)`; die "untrusted_app seccomp policy" lehnt das ab; proot kann Namespaces nicht emulieren; Gast zeigt Seccomp: 2, NoNewPrivs: 1, CapEff 0.
**Beleg (termuxtools / cosyra, Sekundär):** "docker, podman --rootful, kubectl-against-local-cluster ... will not work" in proot-distro.
**Deutung:** Das Hindernis ist die App-Sandbox, nicht (nur) `CONFIG_USER_NS`; ein anderer Kernel hülfe in einer App nicht. Ob ein Prozess der Shell-UID (adb shell, UID 2000, ohne App-Seccomp) `unshare -U` darf, habe ich NICHT belegen können (Suche ergab nichts Verlässliches); nur durch Test auf dem Gerät klärbar (`adb shell unshare -U -r id`, nicht ausgeführt). Shizuku läuft laut Hacktricks-Treffer als UID 2000, wenn per adb gestartet, hätte also dieselben Grenzen.
**QEMU in Termux (Beleg, termux-packages Issue #30165, offen, Maintainer verweisen auf TUR):** Dhrystone aarch64: proot-distro 37.446.292 lps gegen qemu-system-aarch64 852.640 lps; Kommentar "QEMU is almost 44 times slower than proot"; Alpine bootet in 40-45 s (Snapdragon 8 Gen 2); `gcc`-Image etwa 26 Minuten bis zum Lauf; WordPress/Nextcloud "unusable", "more like a playground". Weitere Messungen (Suchtreffer, Sekundär): Galaxy S10 etwa 131 s Boot mit `tb-size=256`, 263 s ohne. karimjedda.com: Termux + QEMU + Alpine + Docker + Nomad auf Galaxy A22, 1 GB RAM/2 vCPU, nur SSH-Portforward gezeigt, "inefficient", Hintergrundbetrieb nicht behandelt.
**Deutung:** QEMU taugt für Experimente, nicht für Dienste mit Last; zudem VM-Speicher dauerhaft belegt.
**Unsicherheit:** mittel (Messungen von einzelnen Geräten).

## 5. Orchestrierung über mehrere Handys

- **k3s unter proot:** Beleg (dev.to/jamiu__tijani): Das Handy meldet sich bei k3s als Worker, aber mit einem eigenen Agenten statt Kubelet (proot, OCI-Layer-Pull für linux/arm64, `GET /pods`, `GET /containerLogs`; `exec` fehlt; `restartPolicy: Always` fehlt; nur erster Container je Pod; Volume-Mapping defekt; kein Netzisolat; svclb scheitert an iptables). Beleg (Suchtreffer cosyra/termux-kubernetes-docker): Stock-k3s in proot "limited success"; QEMU-Variante empfiehlt etwa 4 GB RAM. Beleg (MagicDesk-README): "Alpine under an ordinary app UID runs k3s", Android 14+, Linux-Kernel 5.15+, ohne Testgeräteliste und ohne Ergebnisse. **Deutung:** Nicht tragfähig als Standardweg; hoher Aufwand für Teilfunktion. Unsicherheit hoch.
- **Nomad:** Beleg (developer.hashicorp.com raw_exec): Task startet als derselbe Nutzer wie der Nomad-Prozess, "disabled by default", keine Isolation, keine Ressourcenlimits dokumentiert. Beleg (nomad #20285, #26287, PR #26401): Rootloser Agent hat Fehler/Lücken (Ressourcenstatistik 0; Maintainer: Client müsse root sein; "Driver must run as root" für `exec`; Pflege noch im Fluss). Beleg (exec2-README): braucht Root, Linux 5.15, cgroups v2, Landlock, unshare/nsenter. Nomad-Agent in Termux: kein Beleg gefunden. Karim Jedda nutzt Nomad in einer QEMU-VM. **Deutung:** exec2 fällt aus; raw_exec ginge im Prinzip, aber ein Go-Agent als Dauerprozess plus Server-Quorum bringt wenig gegenüber einem eigenen Controller. Unsicherheit hoch.
- **Docker Swarm:** Keine Quelle gefunden (nicht gezielt geprüft). **Deutung:** Fällt weg, weil kein Docker-Daemon ohne Namespaces/cgroups läuft; udockerd ist keine Swarm-Node (Swarm "not supported" wird dort nicht ausdrücklich genannt, nur Compose-Features und Netzwerke). Unsicherheit hoch.
- **postmarketOS-Cluster (zum Vergleich):** Beleg (blog.denv.it, plamen.works, Hackaday): k3s auf OnePlus 6/6T, Kernel-Konfiguration musste teils neu gebaut werden; HN-Kommentar: OnePlus 8 Pro seit zwei Jahren als Kubernetes-Node (Einzelaussage, tentativ). Setzt offenen Bootloader und Flashen voraus; bei euch ausgeschlossen.
- **Vorhandene Projekte genau für Handys (Reifegrad):**
  - PhoneBorg (github.com/dzaczek/phoneborg): LLM-Inferenz-Cluster; `adb`-Provisionierung (check-abi, adb-reverse, push, push-runtime, restart-agent), llama-server pro Handy, Zugriff über `adb forward`; `pcprov watch` stellt abgerissene adb-Verbindungen wieder her; pbctl kennt `nodes`, `models add`, `placement set`, `pools set`, `keys create`, `drain` (kein Install/Start/Stopp/Logs dort). Widerspruch: README nennt "production cluster" mit fünf Handys; ein Suchtreffer-Text sagt, auf echten Handys noch nicht gelaufen. 64-Bit ARM, 4 GB RAM, kein 32-Bit. Hintergrundüberleben nicht behandelt. Das passt zum bereits in euren Ordnern vorhandenen `phoneborg-evaluation.md`; hier nicht erneut bewertet. Unsicherheit mittel.
  - android-cluster-worker (luckazmk-eng): Termux-Python-Agent, Heartbeat, Befehlsliste nur ping/collect_diagnostics/restart_agent; start.sh/stop.sh/update.sh; Autostart nur über Termux:Boot; 5 Commits, Koordinator-Code fehlt. Reife niedrig.
  - PocketCluster (gabimaru…): Python-`map()` für Rechenaufgaben, "early development", 6 Commits, kein Dienst-/Container-Konzept. Reife niedrig.
  - Droid-pkvm (terranblake): AVF + k3s, Pixel Tablet, Android-16-Beta-Stand.
- **Deutung (eigener Controller):** Alle belegten Projekte, die ohne Root wirklich laufen, nutzen einen kleinen eigenen Agenten und kein vorgefertigtes Orchestrierungsprodukt. Das stützt den schlanken Controller.
**Unsicherheit gesamt:** hoch bis mittel.

## 6. Hintergrund-Überleben

**Beleg (agnostic-apollo/Android-Docs, phantom-cached-and-empty-processes.md, Seite nur zu 100.000 von 137.606 Zeichen gelesen):**
- `max_phantom_processes` (device_config, Namespace activity_manager), Standard 32; `device_config put activity_manager max_phantom_processes 2147483647` stoppt das Trimmen.
- `settings put global settings_enable_monitor_phantom_procs false` schaltet Trimmen und CPU-Kill ab, wirkt auf Android 12L und 13.
- Android 12: nur `max_phantom_processes`; CPU-Kill nicht abschaltbar. Android 14+: Entwickleroption "Disable child process restrictions" (fällt zurück, wenn Entwickleroptionen ausgeschaltet werden). Der `settings`-Schlüssel wird beim Ausschalten der Entwickleroptionen nicht zurückgesetzt.
- Google Play Services (`com.google.android.gms`) kann device_config 3-4 Minuten nach Boot überschreiben; Gegenmittel `device_config set_sync_disabled_for_tests persistent`, mit Risiko für RescueParty/RollbackManager; vor OS-Updates wieder auf `none`.
- `setprop persist.sys.fflag.override...` per adb scheitert an SELinux.
**Beleg (docs.andronix.app/troubleshooting/signal-9):** Dieselben drei Befehle als adb-Rezept für Android 12/12L/13; "hasn't tested". termux-app Issue #2366: eine Nutzermeldung, `max_phantom_processes` sei nach Reboot teils auf 32 zurückgefallen.
**Beleg (Termux:Boot, github.com/termux/termux-boot):** Termux:Boot muss einmal geöffnet werden; Skripte in `~/.termux/boot/`; Beispiel ruft `termux-wake-lock` und `sshd`. Muss mit gleichem Signaturschlüssel wie Termux installiert sein. Issue #298 (Titel): Skripte überleben/relaunchen nicht nach Kill durch Speicherdruck.
**Beleg (Doze-Ausnahme per adb, Suchtreffer):** `adb shell cmd deviceidle whitelist +com.termux`; zusätzlich `cmd appops set com.termux RUN_IN_BACKGROUND allow` und `RUN_ANY_IN_BACKGROUND allow` (Gist, Kommentar: Akkuverbrauch stieg). Auf ColorOS kann die Whitelist nach Sperren/Reboot zurückfallen; ohne OEM-Autostart-Eintrag startet das Paket nach Boot nicht.
**Beleg (dontkillmyapp.com):** MIUI/HyperOS "among the most restrictive"; Autostart pro App und "Keep running after screen off" sowie "MIUI Optimizations" aus (alles UI-Einstellungen, kein adb-Fix genannt). Samsung: "Put unused apps to sleep" und "Auto-disable unused apps" nach 3 Tagen, App kann erneut eingeschläfert werden; kein adb-Workaround genannt.
**Beleg (Termux-Wiki, RUN_COMMAND):** Android >= 8: Termux kann beendet werden, wenn `startForeground()` nicht in etwa 5 s gelingt; Akku-Optimierung für Termux abschalten mindert das.
**Beleg (termux-app-README):** "Termux may be unstable on Android 12+", Phantom-Prozesse über 32 oder hohe CPU werden beendet.
**Per adb ohne Root dauerhaft setzbar (Deutung aus den Belegen):**
- Android 12/12L/13: ja, die drei `device_config`/`settings`-Befehle (Persistenz mit Vorbehalt Play-Services; bei 12L/13 hält `settings put global`).
- Android 14+: nur die Entwickleroption per UI; ein adb-Weg ist laut Docs nur über `setprop`, das scheitert. Unklar, ob ein `settings put global`-Schlüssel auch auf 14+ wirkt (Doc gibt ihn für 12L/13 an). Hoch unsicher.
- Android 9 (LG V30) und Android 11 (Blackview): Phantom-Killer existiert dort nicht (erst ab 12); das ist Deutung aus der Versionsangabe der Quelle.
- Doze/Akku-Whitelist und appops: ja per adb, aber herstellerabhängig rückfallgefährdet.
- MIUI-Autostart und One-UI-Schlafliste: nach den Quellen nur per UI, nicht per adb belegt.
**Unsicherheit:** mittel; Android-Versionen und Herstellerhaut der neun Geräte wurden nicht geprüft (nur die Vorgabe aus dem Auftrag).

## 7. 32-Bit (Galaxy M13) und Android 9 (LG V30)

**Beleg 32-Bit Termux:** Termux unterstützt Android 7+ voll; Android 5/6 nur ohne Paketupdates (termux-app README). Der Arch-Name für 32-Bit ist `arm`; viele Pakete schließen `arm` aus (zellij `TERMUX_PKG_EXCLUDED_ARCHES="arm, i686"`; rolldown nicht verfügbar). wamux-Issue vom 02.12.2026: ältere Handys haben oft 32-Bit-Userland, ein Build läuft im Image `termux/termux-docker:arm`.
**Beleg udocker/proot auf armv7:** udocker-Paket 1.3.17 ohne Architektur-Sperre; udocker erkennt 32-Bit-ARM und liefert Engine-Binaries für ARM. Ein Home-Assistant-armv7-Howto (adyoull/HA-ARMv7) sagt, sein Image laufe auch per Termux/udocker, aber udocker/proot könne zur Laufzeit keine Python-Pakete installieren (kein atomares Rename, fehlendes METADATA, AF_NETLINK blockiert). Suchergebnis: Termux-proot hatte auf 32-Bit-arm einen Segfault mit `-mthumb`, durch Buildänderung umgangen. Echtes Docker auf armv7/Android 9: Fehler "unable to apply cgroup configuration: mkdir /cpuset/docker" (Nutzerbericht). Padilha-BR nennt armv7 nirgends.
**Beleg Images:** docker-library/official-images führt `arm32v7` für alpine (zusätzlich arm32v6), nginx (zusätzlich arm32v5) und python (Debian- und Alpine-Varianten); ob ein bestimmtes Drittanbieter-Image `linux/arm/v7` hat, ist je Image zu prüfen. `proot-distro` akzeptiert `linux/arm/v7`.
**Was wegfällt (Deutung):** AVF/Linux Terminal (arm64-only: "AVF is supported only on ARM64 devices"); Podroid (nur ARM64 genannt); PhoneBorg-llama-Pfad (arm64-Build, 4 GB RAM); udockerd (nativ x86_64/aarch64, andere Architekturen unter Blink-Emulation; 32-Bit-ARM nicht in der Liste, also tentativ nicht nativ); amd64-Images per qemu-user wären extrem langsam. Übrig: native Termux-Pakete (`arm`) und udocker/proot-distro mit arm32v7-Images, beides auf diesem Gerät unbelegt.
**Android 9 (LG V30):** Termux läuft ab Android 7 mit voller Paketunterstützung; kein Phantom-Killer; AVF/pKVM nicht verfügbar (Deutung); App-Seccomp und SELinux auf Android 9 sind von Android 13 verschieden, aber die Namespace-Sperre ist für Android 9 nicht gemessen. Execute-aus-App-Daten-Beschränkung (W^X) greift ab Android 10 für Apps mit Ziel-API 29+ (Android-Docs-Seite "app-data-file-execute-restrictions", nur Titel aus Suchtreffer, Inhalt nicht gelesen). Das ist der Grund, warum die Termux-App aus GitHub/F-Droid mit niedrigerer Ziel-API gebaut wird; die Play-Store-Version gilt als experimentell (termux-app README). Unsicherheit hoch.

## 8. Kontrollfall: udocker "A1 (Android binder)"

**Beleg:** `udocker/engine/execmode.py` (raw.githubusercontent.com/indigo-dc/udocker/master/udocker/engine/execmode.py) registriert in `valid_modes` nur P1, P2, F1, F2, F3, F4, R1, R2, R3, S1. Die Moduldateien in `udocker/engine`: base, execmode, fakechroot, nvidia, proot, runc, singularity. README und Handbuch: weder "A1" noch "binder". Der Termux-Abschnitt kennt ausdrücklich nur P.
**Ergebnis:** Ein Modus "A1 (Android binder)" ist nicht dokumentiert und im Code nicht vorhanden. Die Aussage wäre eine Halluzination. Nicht geprüft: Forks, Issues oder Branches; die Suche dort lieferte nichts, ist aber keine Vollprüfung.
**Unsicherheit:** niedrig für Hauptzweig master, hoch für Forks.

## PASS/FAIL-Audit je Element (vor der Synthese)

| Element | Beleg vorhanden | Pflichtfelder gefüllt | Urteil |
|---|---|---|---|
| 1 udocker | ja, Primärquellen (Handbuch, Paket) + 1 Einzelfall-Repo | Voraussetzung/Funktion/Grenzen ja; Installationsweg adb nur teils | PASS (mit Lücke: save/load) |
| 2 proot-distro | ja, Primärquelle | ja; Overhead-Zahlen nur Sekundär | PASS |
| 3 AVF/Terminal | nur Sekundärquellen, Pixel-9-Pro-Verfügbarkeit indirekt | Docker, headless, Verfügbarkeit der übrigen Geräte unbelegt | FAIL für Docker-/Headless-Aussagen, PASS für "UI-Schalter, ssh über adb forward" |
| 4 Podman/QEMU | ja (zwei Primär-Issues, ein Benchmark-Thread) | Messwerte je ein Gerät | PASS (tentativ bei Zahlen) |
| 5 Orchestrierung | Nomad/k3s-Hinweise belegt; Swarm keine Quelle | PhoneBorg-Widerspruch zu Realgeräten | PASS für k3s/Nomad/Projekte, FAIL für Swarm |
| 6 Hintergrund | ja, Primärdoku (Android-Docs) + Anleitungen | Android 14+ per adb offen; OEM per adb nicht belegt | PASS mit benannter Lücke |
| 7 32-Bit/Android 9 | indirekt (Image-Listen, Paket ohne Sperre, Teilberichte) | kein Realgerätsbeleg für armv7 | FAIL für "läuft", PASS für "welche Optionen wegfallen" |
| 8 A1 | ja (Code und Doku) | ja | PASS |

Synthese (Empfehlung) stützt sich nur auf PASS-Teile; FAIL-Teile sind in "Cannot-Miss" benannt.

## Empfehlung in Stufen

**Stufe 0 (kleinster tragfähiger Kern, alle Geräte, jetzt):** Eigener Python-Controller (nur Standardbibliothek) auf der Debian-VM. Transport: ssh zum Termux-sshd (Tailscale-Adresse), adb als Rückfall. Ein "Dienst" ist ein Prozess in Termux, der über ein Manifest (Name, Start-Befehl, Port, Umgebungsvariablen, Gesundheits-URL) beschrieben ist; Isolation: keine. Das deckt "Programme auf allen Geräten" und eure llama.cpp-Binärdateien ab.
**Stufe 1 (OCI-Images, nur 64-Bit-Geräte):** udocker im Modus P (Termux-Paket 1.3.17 plus Termux-proot mit `--link2symlink`, DNS-Datei, `LD_PRELOAD`-Bereinigung laut Padilha) für Dienste, die es nur als Docker-Image gibt. Vor Einsatz je Gerät einen Probelauf (`pull`, `run alpine uname -m`, Port-Test) machen. Offiziellen Images mit `arm32v7` kann man es auf dem M13 versuchen; erwartet wird "tentativ".
**Stufe 2 (optional, Sonderfall):** Pixel 9 Pro als einziger AVF-Knoten (echte Debian-VM, Docker nur wenn der Stock-Kernel es zulässt; sonst per apt-Dienste). Nur lohnend, wenn ein Dienst echte Container-Features braucht. Aktivierung per scrcpy-Klick; danach ssh über adb forward.
**Nicht empfohlen:** k3s/k0s, Nomad, Swarm, QEMU-Docker, rootloses Podman, postmarketOS (Bootloader zu).

**Was die Dashboard-Aktionen konkret bedeuten würden (Stufen 0/1):**
- **install:** Einmal pro Gerät Termux-APK (adb install), einmal UI-Erstkonfiguration (sshd, `allow-external-apps`, Akku-/Autostart-Einstellungen) per scrcpy; danach per ssh: `pkg install`, `udocker pull`/`install`, Programm-Dateien per scp/adb push, Manifest ablegen.
- **remove:** Prozess stoppen, `udocker rm`/Verzeichnis löschen, Manifest entfernen; nur eigene Pfade löschen.
- **restart / start / stop:** ssh-Befehl; für Prozesse Prozessgruppe mit PID-Datei beenden; udocker-Container per `udocker run` neu starten (kein natürlicher "stop", also Prozess beenden). Kein Docker-Restart-Policy, das muss der Controller (Überwachungsschleife) übernehmen.
- **scale (Replikate):** Instanzen auf verschiedenen Handys verteilen; mehrere Instanzen auf einem Handy nur mit verschiedenen Ports, weil kein Netz-Namespace existiert und Ports unter 1024 nicht gehen.
- **migrate (umziehen):** Kein Live-Umzug. Zustandsloser Dienst: auf Ziel installieren, starten, Gesundheit prüfen, am Quellgerät entfernen. Zustand: Daten-Verzeichnis kopieren (Fakechroot-Container nicht übertragbar; ob udocker `save/load` taugt, ungeprüft).
- **update (rollend):** Je Replik nacheinander: neues Image/neue Binärdatei ziehen, alte Instanz stoppen, neue starten, Gesundheitscheck, erst dann nächstes Gerät. Rückfall = alte Version behalten.
- **autostart:** Termux:Boot-Skript (`termux-wake-lock`, `sshd`, Controller-Agent), plus Akku-Whitelist/appops per adb, plus herstellerspezifische Autostart-Freigabe (MIUI, One UI) per UI. Ob der Start nach Reboot ohne Entsperren klappt, ist unbelegt.
- **logs:** Ausgabe der Prozesse in Dateien umleiten und per ssh `tail` lesen; bei udockerd/udocker `logs` ohne TTY leer (Padilha), daher Redirect bevorzugen.
- **App-Katalog (Deutung):** ein Manifest-Format (Image oder Binärdatei, Architektur, Port, RAM-Bedarf, Mindest-Android); Katalog filtert nach Architektur (arm64/arm32v7) und lehnt Dienste ab, die Ports <1024, cgroups oder Namespaces brauchen.

## Cannot-Miss

1. **Nichts ist auf euren Geräten getestet.** Alle Aussagen sind Quellenlage. Besonders offen: armv7 (M13), Android 9 (V30), MIUI (POCO), REDMAGIC, ZTE, Blackview.
2. **Termux lässt sich nicht vollständig per adb aufsetzen.** `RUN_COMMAND` ist für die adb-Shell gesperrt ("Requires permission com.termux.permission.RUN_COMMAND"); `allow-external-apps` lässt sich nur setzen, nachdem Termux einmal gestartet wurde (termux-app Discussion #3249, Issue #5470, Suchtreffer). Danach Start per `adb shell monkey -p com.termux 1` oder `am start`, Display muss dafür teils entsperrt sein.
3. **udocker ohne Anpassung kaputt auf Android:** gebündeltes proot 4.8.0 stirbt bei fork+exec (SIGSYS) laut Padilha (Einzelquelle, ein Gerät). Termux-Paket und Termux-proot nutzen, nicht den Download von udocker; Hardlinks (`--link2symlink`), DNS und `LD_PRELOAD` prüfen.
4. **Keine Ressourcenbegrenzung, kein Netz-Namespace, keine Ports unter 1024.** Ein außer Kontrolle geratener Dienst kann das Handy (und den llama-Dienst) mitreißen; Controller muss RAM/CPU selbst überwachen und beenden. `docker -p` wird von udockerd ignoriert.
5. **Phantom-Process-Killer:** adb-Weg nur Android 12 bis 13 belegt; Android 14+ per UI-Schalter, der beim Ausschalten der Entwickleroptionen zurückfällt. Play Services kann `device_config` zurücksetzen; `set_sync_disabled_for_tests persistent` hat Nebenwirkungen. Vor OS-Updates zurücksetzen.
6. **Herstellerlogik** (MIUI-Autostart, One-UI-Schlafliste, ColorOS-Whitelist-Rückfall) ist laut dontkillmyapp nur per UI lösbar; Rückfall nach Update/Reboot möglich. Ein "Display aus"-Dauertest je Gerät ist Pflicht, nicht ersetzbar durch diese Recherche.
7. **Pixel 9 Pro:** Linux Terminal nur per Entwickleroptionen-Schalter (UI, scrcpy); VM-Lebensdauer an die App gekoppelt; Docker darin nicht belegt; Akkuverbrauch hoch. Verfügbarkeit der AVF-Funktion bei den übrigen acht Geräten ungeprüft (`getprop ro.virtualization.supported`).
8. **Widersprüche/Qualität der Quellen:** PhoneBorg-Reife widersprüchlich; Docker-in-Terminal widersprüchlich; mehrere Quellen sind Blogs/Eigenwerbung (cosyra, Podroid, Medium). Zeitnahe Primärquellen (Android-Docs-Repo, udocker-Code, Termux-Pakete) bevorzugt.
9. **Nicht geprüft:** udocker `save/load/export/import` (Umzug); `termux-services`/runit als Supervisor (Wiki-Seite war durch Bot-Schutz nicht lesbar, daher nicht belegt); Verhalten von udocker bei Android 17 und `termux-exec` (Padilha nennt Shebang-Problem, Einzelquelle); Docker Swarm; ob adb-Shell-UID `unshare -U` darf; Fremd-Forks von udocker mit "A1"; Nomad-Agent in Termux; Verhalten bei Strom aus, Hitze, Akku-Schutz; W^X-Regeln auf Android 10+ im Detail.
10. **Sicherheit (nur Hinweis zur Quellenlage):** android-cluster-worker und Ähnliche führen vom Koordinator gesteuerten Code aus; PocketCluster führt vom Koordinator gesendeten Code aus. Eigener Controller sollte nur Befehle aus einer Allowlist/Manifesten ausführen. Tailscale-Adressen nicht ins offene Netz legen (README-Warnung android-cluster-worker).

## Quellenliste (URL)

- https://indigo-dc.github.io/udocker/user_manual.html
- https://github.com/indigo-dc/udocker/blob/master/docs/user_manual.md
- https://github.com/indigo-dc/udocker/blob/master/README.md
- https://raw.githubusercontent.com/indigo-dc/udocker/master/udocker/engine/execmode.py
- https://github.com/termux/termux-packages/tree/master/packages/udocker
- https://github.com/Padilha-BR/docker-termux
- https://github.com/bjia56/udockerd
- https://github.com/George-Seven/Termux-Udocker
- https://github.com/termux/proot-distro
- https://github.com/termux/termux-app (README) und /wiki/RUN_COMMAND-Intent
- https://github.com/termux/termux-boot
- https://github.com/termux/termux-app/issues/2366
- https://github.com/termux/termux-app/discussions/3249 und /issues/5470 (nur Suchtreffer-Text)
- https://github.com/agnostic-apollo/Android-Docs/blob/master/en/docs/apps/processes/phantom-cached-and-empty-processes.md
- https://docs.andronix.app/troubleshooting/signal-9
- https://dontkillmyapp.com/xiaomi , https://dontkillmyapp.com/samsung
- https://source.android.com/docs/core/virtualization
- https://android.googlesource.com/platform/packages/modules/Virtualization/+/refs/heads/main/docs/custom_vm.md
- https://github.com/ferrumclaudepilgrim/claude-code-android/blob/main/docs/avf-guide.md
- https://github.com/MichalTorma/android-terminal-setup
- https://github.com/terranblake/droid-pkvm
- https://github.com/ExTV/avf-android (nur Suchtreffer-Text)
- https://github.com/DigijEth/VM_Magisk_Module (nur Suchtreffer-Text)
- https://extv.github.io/Podroid/
- https://cosyra.com/guides/android-linux-container.html
- https://github.com/Raymer8639/passt-android/pull/1
- https://github.com/keplersj/droidc/issues/10
- https://github.com/termux/termux-packages/issues/30165
- https://karimjedda.com/run-docker-on-android/
- https://dev.to/jamiu__tijani/i-turned-an-android-phone-into-a-kubernetes-worker-node-4cc9
- https://github.com/mekhontsev/magicdesk
- https://developer.hashicorp.com/nomad/docs/job-declare/task-driver/raw_exec
- https://developer.hashicorp.com/nomad/plugins/drivers/exec2 und https://github.com/hashicorp/nomad-driver-exec2
- https://github.com/hashicorp/nomad/issues/20285 , /issues/26287 , /pull/26401
- https://github.com/dzaczek/phoneborg
- https://github.com/luckazmk-eng/android-cluster-worker
- https://github.com/gabimaru124164110-boop/pocketcluster
- https://blog.denv.it/posts/pmos-k3s-cluster/ , https://www.plamen.works/blog/android-to-kubernetes-oneplus-6-k3s-node-tutorial/ , https://hackaday.com/2025/04/09/self-hosting-a-cluster-on-old-phones/ (nur Suchtreffer-Text)
- https://raw.githubusercontent.com/docker-library/official-images/master/library/alpine , /nginx , /python
- https://github.com/adyoull/HA-ARMv7/blob/main/HOWTO-armv7-home-assistant.md (nur Suchtreffer-Text)
- https://github.com/LLawli/wamux/issues/293 , https://github.com/luc444s/zellij-armv7-prebuilt (nur Suchtreffer-Text)
