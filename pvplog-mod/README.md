# PvPLog

Kleiner **serverseitiger** Fabric-Mod für Minecraft 26.3. Er schreibt jeden Treffer von Spieler zu Spieler ins Server-Log:

```
[21:14:03] [Server thread/INFO] (PvPLog) PvP: Steve -> Alex 4.50 minecraft:iron_sword
```

- Schaden = tatsächlich erlittener Wert nach Rüstung (2.0 = ein Herz)
- Waffe = Item in der Haupthand, bei Fernkampf das Projektil (`minecraft:arrow`, `minecraft:trident` …)
- Komplett geblockte Treffer (Schild) werden nicht protokolliert

Der Discord-Bot liest diese Zeilen und baut daraus `/pvp` und „Heutiges Opfer“.

## Installation

`pvplog-1.0.0.jar` in den `mods`-Ordner des **Servers** legen, neu starten. Braucht Fabric API. Spieler müssen nichts installieren.

## Bauen

JDK 25, dann:

```bash
./gradlew build        # Windows: .\gradlew.bat build
```

Die Jar liegt danach in `build/libs/`.
