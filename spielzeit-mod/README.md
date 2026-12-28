# KriesePlaytime

**Serverseitige** Fabric-Mod für Minecraft 26.3. Zählt pro Spieler Gesamtzeit, AFK-Zeit, Tage und Sitzungen und schreibt alles nach `playtime/playtime.json`. Der Discord-Bot aus diesem Repo liest die Datei. Spieler müssen nichts installieren.

## Installation

`krieseplaytime-1.0.0.jar` in den `mods`-Ordner des **Servers** legen, neu starten. Braucht Fabric API.

Beim ersten Start übernimmt die Mod die bisherige Spielzeit aus ChatMod und den Minecraft-Statistiken, es zählt jeweils der größere Wert. AFK-Zeit und Tage gibt es erst ab der Installation.

## Befehle im Spiel (für alle)

| Befehl | Zeigt |
|---|---|
| `/spielzeit` | deine Zeit: gesamt, heute, 7 Tage, Sitzung |
| `/spielzeit <Spieler>` | dasselbe für jemand anderen |
| `/spielzeit top [heute\|woche\|monat]` | Top 10 |

## Einstellungen: `config/krieseplaytime.json`

| Feld | Bedeutung | Standard |
|---|---|---|
| `afkNachMinuten` | so lange ohne Eingabe = AFK, 0 = aus | 5 |
| `zeitzone` | bestimmt, wann ein neuer Tag beginnt | Europe/Berlin |
| `ausblenden` | Namen, die in `/spielzeit top` fehlen | leer |

Als Eingabe zählen Blickrichtung, Tasten, Hotbar, Inventar und Chat. Geschoben werden (Wasser, Lore) und reines Klicken an einer Farm zählen nicht. Wer AFK wird, bekommt auch die Wartezeit davor als AFK angerechnet.

## Daten

Gespeichert wird alle 30 Sekunden, bei Join, Verlassen, AFK-Wechsel und Stopp. Nach einem Absturz fehlen höchstens die letzten 30 Sekunden. `playtime.json.bak` ist der Stand vom letzten Serverstart. Aufgehoben werden 400 Tage und die letzten 20 Sitzungen pro Spieler.
