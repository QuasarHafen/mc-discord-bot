#!/usr/bin/env bash
# Wöchentlicher Mod-Bericht: lässt Mod-Checker und Dependency-Checker laufen und schickt das
# Ergebnis per Discord-Webhook in einen Admin-Kanal.
#
# Einrichtung:
#   1. In Discord: Kanal-Einstellungen -> Integrationen -> Webhooks -> Neuer Webhook -> URL kopieren
#   2. echo "https://discord.com/api/webhooks/..." | sudo tee /opt/mc-discord-bot/tools/webhook.url
#      sudo chmod 600 /opt/mc-discord-bot/tools/webhook.url
#   3. Test:   sudo /opt/mc-discord-bot/tools/weekly-mod-report.sh
#   4. Jeden Sonntag 10:00:  sudo crontab -e  und diese Zeile eintragen:
#      0 10 * * 0 /opt/mc-discord-bot/tools/weekly-mod-report.sh >/dev/null 2>&1

set -uo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
# Serverordner: Umgebungsvariable SURV oder MC_SERVER_DIR aus der .env des Bots
SURV="${SURV:-$(grep -E '^MC_SERVER_DIR=' "$DIR/../.env" 2>/dev/null | cut -d= -f2-)}"
if [ -z "$SURV" ] || [ ! -d "$SURV" ]; then
  echo "Serverordner unbekannt: MC_SERVER_DIR in der .env oder SURV setzen." >&2
  exit 1
fi
CLIENT_MODS="$SURV/automodpack/host-modpack/main/mods"
WEBHOOK="${WEBHOOK_URL:-$(cat "$DIR/webhook.url" 2>/dev/null || true)}"

if [ -z "$WEBHOOK" ]; then
  echo "Keine Webhook-URL: $DIR/webhook.url anlegen oder WEBHOOK_URL setzen." >&2
  exit 1
fi

REPORT=$(mktemp --suffix=.txt)
trap 'rm -f "$REPORT"' EXIT

MOUNTS=(-v "$SURV/mods:/mods:ro")
ARGS=(/mods)
if [ -d "$CLIENT_MODS" ]; then
  MOUNTS+=(-v "$CLIENT_MODS:/client:ro")
  ARGS+=(/client)
fi

{
  echo "MOD-BERICHT $(date '+%d.%m.%Y %H:%M')"
  echo
  echo "##### Updates (mod-checker) #####"
  docker run --rm "${MOUNTS[@]}" mod-checker "${ARGS[@]}" 2>&1
  echo
  echo "##### Abhängigkeiten (dependency-checker) #####"
  docker run --rm -e SIDE=any "${MOUNTS[@]}" dependency-checker "${ARGS[@]}" 2>&1
} > "$REPORT"

count() {  # Zahl aus einer Überschrift wie "== Update verfügbar (3) =="
  grep -m1 -oP "== $1 \(\K[0-9]+" "$REPORT" || echo 0
}
UPD=$(count "Update verfügbar")
MISS=$(count "Fehlende Abhängigkeiten")
WRONG=$(count "Falsche Version")
CONF=$(count "Konflikte")

if [ "$UPD$MISS$WRONG$CONF" = "0000" ]; then
  SUMMARY="✅ **Wöchentlicher Mod-Bericht:** Alles aktuell, keine Abhängigkeits-Probleme."
else
  SUMMARY="🧩 **Wöchentlicher Mod-Bericht:** $UPD Updates verfügbar · $MISS fehlende Abhängigkeiten · $WRONG falsche Versionen · $CONF Konflikte. Details in der Datei."
fi

PAYLOAD=$(printf '{"content": %s, "allowed_mentions": {"parse": []}}' \
  "$(printf '%s' "$SUMMARY" | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read()))')")

curl -sS --fail --form-string "payload_json=$PAYLOAD" -F "files[0]=@$REPORT;filename=mod-bericht.txt" "$WEBHOOK" >/dev/null \
  && echo "Bericht gesendet: $SUMMARY" \
  || { echo "Senden fehlgeschlagen" >&2; exit 1; }
