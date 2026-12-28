# Minecraft-Discord-Bot

Sendet Infos von deinem Minecraft-Server in deinen Discord-Server.

## Funktionen

**Automatisch**
- Live-Statusnachricht (wird jede Minute bearbeitet): online/offline, Spielerliste, TPS, Uptime, CPU/RAM vom Host, Weltgröße
- Meldungen: Beitritt/Verlassen (mit Sitzungsdauer), Tode, Advancements, Serverstart, Herunterfahren, Absturz, „nicht erreichbar“
- Spielzeit-Tracking pro Spieler, mit der Mod [KriesePlaytime](spielzeit-mod) auch AFK-Zeit, Tage und Sitzungen
- Wartungsmodus von *fiw admin utils*: Statusnachricht zeigt „🛠️ Wartungsarbeiten“ mit dem Wartungstext, Meldungen bei Beginn, Ende und Countdown
- Optional: Chat-Brücke Minecraft ↔ Discord (`CHAT_CHANNEL_ID` setzen und im Developer Portal unter **Bot** den **Message Content Intent** einschalten)

- Serverkarte (BlueMap): Draufsicht mit Spielermarkern im Karten-Kanal, alle 15 Min aktualisiert, mit Button zur Live-Karte

- Webpanel: Nachrichten und Embeds als Bot senden, bearbeiten und planen (Zugriff über Tailscale)

**Slash-Befehle für alle:** `/status`, `/spieler`, `/spielzeit [spieler] [zeitraum]`, `/tps`, `/karte`, `/bann [spieler]`, `/umfrage`, `/termin`, `/erinnerung`, `/wuerfeln`, `/muenze`, `/auswahl`
**Admin-Befehle:** `/befehl`, `/whitelist`, `/say`

## Einrichtung

### 1. Bot in Discord anlegen
1. https://discord.com/developers/applications → **New Application** → Namen vergeben
2. Links **Bot** → **Reset Token** → Token kopieren (geheim halten!)
3. Links **OAuth2 → URL Generator**: Scopes `bot` + `applications.commands`, Rechte *View Channels*, *Send Messages*, *Embed Links*, *Read Message History*
4. Generierte URL öffnen und den Bot zu deinem Server einladen

Privileged Intents brauchst du nur für die Chat-Brücke: dann **Message Content Intent** einschalten. Für die Warnung „Server offline“ an Chatnachrichten zusätzlich das Recht *Add Reactions* vergeben.

### 2. IDs kopieren
In Discord: Einstellungen → Erweitert → **Entwicklermodus** an. Danach Rechtsklick auf Server, Kanal bzw. Rolle → **ID kopieren**.

### 3. Auf dem Server
```bash
# Ordner neben deine docker-compose.yml kopieren
cd mc-discord-bot
cp .env.example .env
nano .env          # Token, IDs und RCON-Passwort eintragen
chmod 600 .env
```
Dann den Dienst `discord-bot` aus `docker-compose.example.yml` in deine `docker-compose.yml` übernehmen und Pfade anpassen:
- `./data:/mc:ro` muss auf **denselben Ordner** zeigen, der beim Minecraft-Container als `/data` eingebunden ist.
- `RCON_HOST` in der `.env` = Name des Minecraft-Dienstes in der Compose-Datei (z. B. `mc`).

```bash
docker compose up -d --build discord-bot
docker compose logs -f discord-bot
```

### RCON
Beim Image `itzg/minecraft-server` ist RCON standardmäßig an; setz einfach `RCON_PASSWORD`.
Ohne itzg in `server.properties`: `enable-rcon=true`, `rcon.password=...`, `rcon.port=25575`.
**Port 25575 niemals im Router oder unter `ports:` freigeben.** Bot und Server reden über das interne Docker-Netz.

## Anpassen
- `ANNOUNCE` in der `.env`: Event-Typen entfernen, die nicht gemeldet werden sollen
- `STATUS_CHANNEL_ID`: eigener Kanal (z. B. `#server-status`), am besten schreibgeschützt für Mitglieder
- `ADMIN_ROLE_ID`: Rolle für Admin-Befehle. In Discord unter Servereinstellungen → Integrationen → Bot kannst du außerdem festlegen, wer welche Befehle sieht.

## Hinweise
- Spielzeiten und die ID der Statusnachricht liegen in `mc-discord-bot/data/state.json`.
- Todesnachrichten werden über das englische Server-Log erkannt. Exotische Mod-Todesarten können fehlen.
- `/tps` nutzt den Vanilla-Befehl `tick query`.

## Webpanel über Tailscale
1. `PANEL_PASSWORD` in der `.env` setzen (mind. 12 Zeichen) und `docker compose up -d --build`
2. Tailscale auf dem Server: `curl -fsSL https://tailscale.com/install.sh | sh` und `sudo tailscale up`
3. Im Tailscale-Adminbereich unter DNS **MagicDNS** und **HTTPS Certificates** aktivieren
4. `sudo tailscale serve --bg 8090`
5. Tailscale-App auf Handy/PC installieren, mit demselben Konto anmelden, Adresse `https://<servername>.<tailnet>.ts.net` öffnen

Das Panel ist nur an 127.0.0.1 gebunden, also weder im Heimnetz noch über playit erreichbar.

## Erweiterungen

### Konto-Verknüpfung
- `/verknuepfen NAME` gibt einen Code. Im Spiel auf Survival `!link CODE` in den Chat schreiben. Der Code gilt 10 Minuten.
- `/entknuepfen` hebt die Verknüpfung auf. Admins: `/verknuepfung-setzen @nutzer NAME`.
- Verknüpfte Spieler bekommen `LINKED_ROLE_ID` und je nach Spielzeit eine Rolle aus `PLAYTIME_ROLES` (Abgleich alle 10 Minuten und beim Join).
- Schreibt jemand im Spiel `@Name` (Minecraft-Name eines verknüpften Spielers), wird die Person in Discord gepingt.
- Der Bot braucht dafür das Recht **Rollen verwalten**, und seine Rolle muss **über** den vergebenen Rollen stehen.

### Whitelist-Anfragen
`/whitelist-anfrage NAME` postet eine Anfrage mit Knöpfen **Freischalten / Ablehnen** im Admin-Kanal. Die Person bekommt das Ergebnis per Direktnachricht.

### Profile, Bestenlisten, Wochenrückblick
- `/profil [spieler]`: Spielzeit, dabei seit, zuletzt online, Tode, Mobs, Advancements, Strecke, Abbau, Diamanten.
- `/bestenliste KATEGORIE`: Top 10 für Spielzeit, Tode, Mobs, Diamanten, Strecke, Abbau, Sprünge, Advancements.
- Wochenrückblick jeden `RECAP_DAY` um `RECAP_HOUR` Uhr. Der erste kommt eine Woche nach dem ersten Start. Vorschau für Admins: `/rueckblick`.

### Bann-Auskunft
`/bann [spieler]` zeigt, ob jemand gebannt ist, wie lange noch und wann der Bann endet. Ohne Namen gilt der verknüpfte Name. Die Antwort sieht nur, wer fragt. Den Grund sehen nur die Person selbst (verknüpft) und Admins.
Gelesen werden die Banns von *fiw admin utils* (`/fiw ban`, `/fiw tempban`, `/fiw punish`, aus `config/fiw-admin/punishments.json`) und die `banned-players.json` von Minecraft. Gibt es beides, zählt der längere Bann. Das normale `/ban` bannt immer dauerhaft. IP-Banns und Banns in Velocity kennt der Befehl nicht.

### Server-Steuerung (Pterodactyl)
- `/server` mit Status, Starten, Neustarten, Stoppen (mit Bestätigung) und Backup.
- API-Schlüssel: Panel → Account (oben rechts) → **API Credentials** → neuen Schlüssel anlegen → als `PTERO_API_KEY` eintragen.
- Nach einem Absturz startet der Bot den Server nach 60 Sekunden neu, falls Pterodactyl es nicht selbst tut (höchstens 3x pro Stunde). Der Auszug aus dem Crash-Report kommt in den Admin-Kanal.
- Warnungen im Admin-Kanal bei dauerhaft niedrigen TPS oder vollem RAM, höchstens alle 30 Minuten.
- Für Backups muss beim Server im Panel ein **Backup-Limit über 0** eingestellt sein.

### Orte
`/ort setzen NAME [x y z]` (ohne Koordinaten: die eigene Position im Spiel), `/ort liste`, `/ort loeschen NAME`. Orte erscheinen als blaue Rauten auf dem Kartenbild, und die Liste verlinkt auf die Stelle in der Live-Karte.

### Meldungen
Im Spiel `!report TEXT` schreiben: Im Report-Kanal entsteht ein Thread mit Position und Kartenlink, die Admin-Rolle wird gepingt.

### Ledger
`/ledger x z [y] [radius] [tage]` (nur Admins): Wer hat an dieser Stelle in den letzten Tagen etwas abgebaut, platziert oder aus Kisten genommen.

### Umfragen, Verlosungen, Termine, Erinnerungen
- `/umfrage frage [antworten] [dauer] [mehrfachauswahl] [im_spiel]`: Antworten mit `;` trennen (leer = Ja/Nein, bis 10). Abgestimmt wird per Knopf, das Ergebnis steht live als Balken in der Nachricht. Ein zweiter Klick auf dieselbe Antwort nimmt die Stimme zurück. Am Ende antwortet der Bot mit dem Ergebnis. Beenden vorzeitig: Knopf 🔒 (nur wer sie gestartet hat oder Admins).
  Mit `im_spiel` wird die Umfrage im Spielchat angekündigt (Antworten anklickbar) und man stimmt mit `!umfrage NR ANTWORT` ab. `!umfrage` zeigt alle laufenden. Verknüpfte Spieler zählen nur einmal, egal ob sie in Discord oder im Spiel abstimmen.
- `/verlosung preis [dauer] [gewinner] [beschreibung] [nur_verknuepft]` (Admins): Knopf „Teilnehmen“, Auslosung zur eingestellten Zeit mit Ping der Gewinner, danach Knopf „Neu auslosen“.
- `/termin titel wann [beschreibung] [ort] [erinnerung] [im_spiel]`: Knöpfe Dabei / Vielleicht / Nicht dabei / Absagen. Vor Beginn pingt der Bot alle, die zugesagt haben, und kündigt es im Spiel an. Im Spiel: `!termine`, `!dabei NR`, `!vielleicht NR`, `!absage NR`.
- `/erinnerung neu wann text [privat]`, `/erinnerung liste`, `/erinnerung loeschen`
- Zeitangaben: `20:00`, `20 Uhr`, `morgen 19:30`, `samstag 20 Uhr`, `24.12. 18:00`, `in 2h`, `45m`, `1d 12h`
- Kleinkram: `/wuerfeln [2W20+3]`, `/muenze`, `/auswahl Nether; End; Mine`

Alles läuft in dem Kanal, in dem der Befehl benutzt wird. Die Knöpfe funktionieren auch nach einem Neustart des Bots weiter. Beendete Umfragen, Verlosungen und Termine werden nach 30 Tagen aus `state.json` gelöscht.

### Wöchentlicher Mod-Bericht
`tools/weekly-mod-report.sh` lässt Mod-Checker und Dependency-Checker laufen und schickt das Ergebnis per Webhook. Einrichtung steht oben in der Datei.

## Einstellungen im Webpanel

Im Panel gibt es den Reiter **⚙️ Einstellungen**. Dort lässt sich alles ändern, was früher in der `.env` stand:

- Kanäle und Rollen werden aus Listen gewählt, du musst keine IDs mehr kopieren.
- Das Panel warnt, wenn dem Bot in einem Kanal Rechte fehlen oder eine Rolle über der Bot-Rolle steht.
- Für RCON, BlueMap und Pterodactyl gibt es je einen Knopf **Verbindung testen**. Er testet vor dem Speichern mit den eingegebenen Werten.
- **Speichern & Bot neu starten**: Der Bot beendet sich und Docker startet ihn neu (`restart: unless-stopped`). Nach etwa 10 Sekunden lädt die Seite von selbst neu. Du bleibst dabei angemeldet.

Die Werte liegen in `data/settings.json` (Rechte 600) und haben Vorrang vor der `.env`. Geheimnisse wie das RCON-Passwort oder den Ptero-API-Schlüssel schickt das Panel nie an den Browser zurück. Lässt du so ein Feld leer, bleibt der bisherige Wert.

**Panel-Einstellungen verwerfen** löscht die Datei. Danach gilt wieder nur die `.env`.

In der `.env` bleiben nur `DISCORD_TOKEN`, `GUILD_ID` und `PANEL_PASSWORD`. Die stehen dort bewusst: Ohne sie kann das Panel gar nicht erst starten.

## Spielzeit mit der Mod KriesePlaytime

Die Mod aus dem Ordner [`spielzeit-mod/`](spielzeit-mod) zählt auf dem Server mit, der Bot liest ihre Datei `playtime/playtime.json`. Die fertige Jar gibt es unter **Actions → Spielzeit-Mod bauen → Artifacts**.

- `/spielzeit spieler:NAME`: insgesamt, heute, 7 Tage, 30 Tage, aktuelle oder letzte Sitzung, jeweils mit AFK-Anteil
- `/spielzeit zeitraum:…`: Top 10 insgesamt, heute, 7 oder 30 Tage
- `/spieler` zeigt 💤 bei AFK und stimmt auch nach einem Bot-Neustart
- `/profil`, `/bestenliste`, Wochenrückblick, `/kb seen` und die Spielzeit-Rollen nutzen dieselben Werte
- Panel → Einstellungen → **AFK-Zeit nicht als Spielzeit zählen** (Standard: aus)

Ohne die Mod nutzt der Bot wie bisher ChatMod oder die Minecraft-Statistiken. Entfernst du die Mod wieder, benenne auch den Ordner `playtime` um, sonst bleiben die Werte stehen.

## PvP-Protokoll und „Heutiges Opfer“

Dafür braucht der Server den kleinen Mod **PvPLog** aus dem Ordner [`pvplog-mod/`](pvplog-mod). Er schreibt jeden Treffer von Spieler zu Spieler ins Server-Log, der Bot liest mit. Die fertige Jar gibt es unter **Actions → PvPLog-Mod bauen → Artifacts**.

- `/pvp [spieler] [tage]`: wer wem wie viel Schaden gemacht hat, wer am meisten austeilt und einsteckt, letzte Treffer
- `/opfer`: heutiges Opfer und wie oft jeder schon Opfer des Tages war
- Ab 0:00 Uhr wird, wer als Erstes von einem anderen Spieler getroffen wird, zum **Heutigen Opfer**. Der Bot verkündet das mit Ping im eingestellten Kanal (Panel → Einstellungen → Kanäle) und auf Wunsch im Spielchat.

Gespeichert werden die Treffer der letzten 90 Tage (höchstens 20 000).

## Admin-Befehle im Spiel: `/kb`

Kommen mit dem PvPLog-Mod (ab Version 1.1.0). Nur für OPs, mit Tab-Vervollständigung. Andere Spieler sehen davon nichts.

| Befehl | Was passiert |
|---|---|
| `/kb restart <Minuten> [Grund]` | Countdown im Chat und als Titel, Ankündigung in Discord, dann Neustart über Pterodactyl |
| `/kb restart abbrechen` | Countdown stoppen |
| `/kb ankuendigung <Text>` | Titel bei allen im Spiel und Nachricht im Discord-Kanal „Ankündigungen aus dem Spiel“ |
| `/kb backup` | Backup über Pterodactyl |
| `/kb seen <Spieler>` | Zuletzt online, Spielzeit, verknüpftes Discord-Konto |
| `/kb meldungen` | Offene `!report`-Meldungen. Mit [TP] teleportierst du dich hin, mit [erledigt] schließt du sie. |
| `/kb meldung <Nr> erledigt [Antwort]` | Meldung in Discord als erledigt markieren. Der Spieler bekommt die Antwort, auch wenn er gerade offline ist. |
| `/kb ort <Name>` / `/kb ort loeschen <Name>` | Deine Position als Ort auf der Karte speichern oder löschen |
| `/kb opfer reset` | Opfer des Tages zurücksetzen |

Restart, Ankündigung, Backup und Opfer-Reset werden zusätzlich im Admin-Kanal protokolliert.
