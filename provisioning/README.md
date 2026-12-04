# Telefon-Cluster: Einrichtung und Aufnahme neuer Geräte

Die Flotte läuft über WLAN; USB dient nur zur anfänglichen, autorisierten ADB-Einrichtung oder wenn ein Gerät kein Wireless-Debugging unterstützt. Dieser Leitfaden ist für neue oder erneut aufzunehmende Geräte. Bereits eingerichtete Geräte nicht nach diesem Text „neu aufsetzen“: Live-Registry, gerätespezifische Belege und Dashboard-Zeitstempel haben Vorrang.

Vor jeder Änderung vorhandene Daten, Paketquellen, Sperr-/Energieeinstellungen und die physische Geräteidentität erfassen.

## 1. Identität und vorhandenen Zustand prüfen

USB-Debugging nur falls nötig aktivieren und den vertrauten PC am Telefon bestätigen. `adb devices -l` auf dem PC aufrufen; je Befehl eine konkrete Seriennummer mit `adb -s SERIENNUMMER ...` wählen. `adb -s SERIENNUMMER shell getprop ro.build.version.sdk`, `adb -s SERIENNUMMER shell getprop ro.product.cpu.abilist` und `adb -s SERIENNUMMER shell pm list packages | findstr /i "com.termux com.tailscale.ipn"` liefern Version, ABI und bereits installierte Apps. Seriennummern nicht vertauschen. ADB ist kein Root.

Zusätzliche gemountete öffentliche/SD-Volumes vor jeder Sicherungs- oder Bereinigungsentscheidung separat aufnehmen. Ein Alias oder eine geschützte Vendor-Partition ist kein persönlicher Datenbestand; unbekannte oder unlesbare Volumes bleiben ein Gate statt einer Ausnahme.

## 2. Termux und optional Termux:API

Bestand und Installationsquelle prüfen, bevor eine APK gewählt wird. Bereits vorhandene Termux-Daten und Plugins erhalten; verschiedene Bezugsquellen nicht mischen. Termux und sämtliche Plugins müssen vom selben Anbieter signiert sein. Offizielle Wege: [Termux/F-Droid](https://f-droid.org/packages/com.termux/), [Termux:API/F-Droid](https://f-droid.org/packages/com.termux.api/), alternativ [Termux GitHub Releases](https://github.com/termux/termux-app/releases) und [Termux:API GitHub Releases](https://github.com/termux/termux-api/releases). Bei GitHub für Android 7+ die passende `apt-android-7`-Variante und Architektur verwenden. Geprüfte Installationsdateien liegen unter `apk/vendor`; Quelle, Version und Signatur stehen in `vendor-manifest.json`. Vorhandene Installationen haben Vorrang: Ihre Bezugsquelle und Signatur müssen vor einem Update geprüft werden. APK-Datei und, falls bereits installiert, die installierte APK mit Android Build Tools `apksigner verify --print-certs DATEI.apk` vergleichen; ein Hash allein belegt den Herausgeber nicht. Bei Abweichung stoppen, nicht deinstallieren oder Daten löschen.

Termux einmal öffnen und sein Bootstrap abschließen lassen. Das beigefügte Skript in Termux ausführen:

```sh
bash bootstrap-termux.sh /pfad/zum/bereitgestellten-schluessel.pub
```

Die Datei muss ein eigener, bereits autorisierter **öffentlicher** SSH-Schlüssel sein. Das Skript installiert `openssh python git curl busybox termux-api` über die vorhandenen Termux-Repositories und zeigt Identität und Fingerabdruck; es startet keinen Server und ändert weder Schlüsseldateien noch SSH-Konfiguration. `termux-api` ist das CLI-Paket; für Android-API-Funktionen wird zusätzlich die passend signierte Termux:API-App benötigt. Paketquellen und Netzverbindung müssen funktionieren.

## 3. SSH bei Bedarf sicher in Betrieb nehmen

In Termux zunächst `id -un`, `ps -A | grep '[s]shd'`, `ss -ltn` und bestehende Dateien unter `~/.ssh/` sowie `$PREFIX/etc/ssh/sshd_config` prüfen. Android kann Prozess- und Socket-Sicht einschränken; fehlende Ausgabe beweist nicht sicher einen freien Port. Vorhandenen Dienst und dessen Konfiguration verstehen und nach Möglichkeit wiederverwenden. Keinen vorhandenen SSH-Dienst oder Schlüssel ersetzen.

Erst wenn der öffentliche Schlüssel per Fingerabdruck geprüft wurde, ggf. den vollständigen einzelnen öffentlichen Schlüssel **ohne Überschreiben** zu `~/.ssh/authorized_keys` hinzufügen und vorher prüfen, ob er bereits enthalten ist. Verzeichnis und Datei nur für den Termux-Benutzer lesbar/schreibbar halten (`chmod 700 ~/.ssh; chmod 600 ~/.ssh/authorized_keys`). Konfiguration und Standarddienst nicht pauschal ändern. Termux OpenSSH nutzt üblicherweise Port 8022; tatsächliche Konfiguration und Belegung prüfen, dann ggf. `sshd -t` und `sshd` starten. Vom autorisierten Client per `ssh -p 8022 TERMUX_BENUTZER@TAILSCALE_IP` verbinden und den Host-Key-Fingerabdruck prüfen. Erst nach erfolgreichem Test ist SSH nachgewiesen.

## 4. Tailscale dem bestehenden Tailnet hinzufügen

[Offizielle Android-Anleitung](https://tailscale.com/docs/install/android): Bei unterstütztem Android über Play Store oder die offizielle Downloadseite installieren; vorhandene Installation und Registrierung erhalten. App öffnen, VPN-Aufforderung annehmen und mit dem bereits zum bestehenden Tailnet gehörenden Konto anmelden oder den offiziell angebotenen QR-Weg nutzen. Falls die bestehende Policy eine Gerätefreigabe verlangt, im bestehenden Admin-Kontext durchführen. Anschließend in App und Machines-Liste Geräteknoten, Tailnet und Tailscale-Adresse prüfen und die Erreichbarkeit zwischen Telefonen testen. Keine Auth-Keys werden hier erstellt oder hinterlegt. Android erlaubt nur eine aktive VPN-App gleichzeitig; tatsächliche Konflikte im Einzelfall prüfen.

## 5. WLAN-ADB, Display aus und Abnahme

Android 11 und neuer: nach Identitätsprüfung vorzugsweise drahtloses Debugging mit TLS-Pairing. Älteres Android (etwa das LG V30 mit Android 9): autorisiertes USB-ADB, anschließend gezieltes `adb -s SERIAL tcpip 5555`, reguläre Freigabe des ADB-Schlüssels des Steuerrechners und physische Identitätsprüfung über WLAN. Ein gesetzter Port beweist keine Wiederherstellung nach Neustart; kein Root- oder Bootloader-Eingriff gehört zu diesem Ablauf.

Bei Geräten mit defektem Display ist nur eine vorhandene, autorisierte Debug-Verbindung über scrcpy eine Bedienhilfe; bei `unauthorized` oder deaktiviertem Debugging ist eine reguläre Bestätigung am Gerät nötig. Sperrmethoden und Display-Verhalten getrennt sichern und prüfen: ein langer Timeout belegt nicht „nie sperren“. Vor Freigabe des USB-Kabels tatsächliche WLAN-Steuerung bei ausgeschaltetem Display prüfen. Tailscale allein beweist weder WLAN-ADB noch stabilen Clusterbetrieb.

## 6. Cluster- und Bereinigungsgrenzen

Danach einzeln Netzwerk, Temperatur/Drosselung, Speicher, Akku und Wiederverbindung beobachten. Erst ein echter Prompt über WLAN bei ausgeschaltetem Display und abgezogenem USB-Datenkabel ist ein Nutzungsnachweis. RAM-/Prozessbereinigung und App-Entfernung folgen erst nach vollständigen, aktuellen Sicherungs- und Zielbelegen je interner und öffentlicher Quelle. System UI, Einstellungen, WLAN, ADB, Berechtigungsdienste, Verwaltung und Clusterlaufzeit bleiben erhalten.

Das Dashboard und Observatory ergänzen verifizierte neue Geräte dynamisch aus der Registry; ein ausstehender Slot ist kein verbundenes Telefon.
