#!/usr/bin/env bash
# =============================================================================
#  🕵️ KleinanzeigenDealRadar – One-Click-Installer (Proxmox VE)
#
#  Überwacht Kleinanzeigen-Suchaufträge, vergleicht neue Inserate mit dem
#  Marktmedian vergleichbarer Inserate (pro Modellvariante), lässt nur
#  Kandidaten von einem LLM (OpenRouter) beurteilen und alarmiert per
#  Telegram NUR bei wirklich guten Deals.
#
#  Installation (auf dem Proxmox-Host als root) — EINZEILER:
#    bash -c "$(wget -qLO - https://raw.githubusercontent.com/HatchetMan111/KleinanzeigenDealRadarServer/main/install/kleinanzeigen-dealradar.sh)"
#
#  Optionen (hinter den Einzeiler hängen): --id 250 --memory 2048 --cores 2
#  Alternativ aus einem lokalen Repo-Checkout:
#    bash install/kleinanzeigen-dealradar.sh --id 250
#
#  Danach die Web-UI des CT (:8796) öffnen und alles dort eintragen
#  (Keys, Telegram, Suchaufträge) — keine .env-Pflege nötig.
#
#  Hinweis: Web-UI (:8796) ohne Login — nur im LAN betreiben.
#  Kleinanzeigen-AGB verbieten automatisierten Zugriff; Betrieb ist
#  maßvoller privater Gebrauch auf eigenes Risiko (s. README).
# =============================================================================
set -Eeuo pipefail

if [ -f /run/systemd/container ] || grep -q "container=lxc" /proc/1/environ 2>/dev/null; then
    echo "✗ FEHLER: Dieser Installer muss AUF DEM PROXMOX-HOST laufen, NICHT im Container!" >&2
    exit 1
fi

APP_PORT=8796
CT_ID=""; CT_MEMORY=2048; CT_CORES=2; CT_DISK=10; CT_STORAGE=""
while [ $# -gt 0 ]; do
  case "$1" in
    --id) CT_ID="$2"; shift 2;;
    --memory) CT_MEMORY="$2"; shift 2;;
    --cores) CT_CORES="$2"; shift 2;;
    --disk) CT_DISK="$2"; shift 2;;
    --storage) CT_STORAGE="$2"; shift 2;;
    *) echo "Unbekannte Option: $1" >&2; exit 1;;
  esac
done

REPO_TARBALL="https://github.com/HatchetMan111/KleinanzeigenDealRadarServer/archive/refs/heads/main.tar.gz"
REMOTE_STAGE=""

# Lokaler Checkout (install/ liegt neben app/) oder Einzeiler (per Pipe geladen)?
SCRIPT_DIR="."
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi
SRC_DIR="$(dirname "$SCRIPT_DIR")"
if [ ! -f "$SRC_DIR/app/service.py" ]; then
  echo "ℹ Kein lokaler Checkout erkannt (Einzeiler-Modus) — lade Repo herunter: $REPO_TARBALL"
  REMOTE_STAGE="$(mktemp -d)"
  wget -qO "$REMOTE_STAGE/repo.tar.gz" "$REPO_TARBALL" \
    || curl -fsSL -o "$REMOTE_STAGE/repo.tar.gz" "$REPO_TARBALL"
  tar -xzf "$REMOTE_STAGE/repo.tar.gz" -C "$REMOTE_STAGE"
  SRC_DIR="$REMOTE_STAGE/KleinanzeigenDealRadarServer-main"
fi
[ -f "$SRC_DIR/app/service.py" ] || { echo "✗ Repo-Dateien nicht gefunden (SRC_DIR=$SRC_DIR)" >&2; exit 1; }
INNER_PATH="$SRC_DIR/install/kleinanzeigen-dealradar-inner.sh"
[ -f "$INNER_PATH" ] || { echo "✗ Inner-Installer fehlt: $INNER_PATH" >&2; exit 1; }

CT_EXISTS=0
if [ -z "$CT_ID" ]; then
  # Resume: vorhandenen DealRadar-CT wiederverwenden statt einen zweiten zu erstellen
  # ACHTUNG: Spaltennummern nicht verwenden — die Lock-Spalte ist oft leer und
  # awk kollabiert sie, sodass der Name mal in $3, mal in $4 steht. Zeilen-Suche:
  CT_ID="$(pct list 2>/dev/null | awk '/kleinanzeigen-dealradar/ {print $1; exit}')"
  if [ -n "$CT_ID" ]; then
    CT_EXISTS=1
    echo "ℹ Vorhandener CT $CT_ID (kleinanzeigen-dealradar) gefunden — wird wiederverwendet (Resume)"
  else
    CT_ID="$(pct list | awk 'NR>1 {print $1}' | sort -n | tail -1)"
    CT_ID=$((CT_ID + 1))
  fi
fi
if [ "$CT_EXISTS" = 0 ] && pct status "$CT_ID" >/dev/null 2>&1; then
  HN="$(pct config "$CT_ID" 2>/dev/null | awk '/^hostname:/ {print $2}')"
  [ "$HN" = "kleinanzeigen-dealradar" ] || { echo "✗ CT $CT_ID existiert bereits (hostname: ${HN:-?}) — andere --id wählen" >&2; exit 1; }
  CT_EXISTS=1
  echo "ℹ CT $CT_ID existiert bereits (kleinanzeigen-dealradar) — wird wiederverwendet (Resume)"
fi
[ -z "$CT_STORAGE" ] && CT_STORAGE="local-lvm"
pvesm status "$CT_STORAGE" >/dev/null 2>&1 || CT_STORAGE="local"

# Template-ID aus pveam-Liste greppen (NICHT per Spaltennummer: $1=VolID, $2=Größe!)
pick_template() {
  local arch ref
  arch="$(dpkg --print-architecture 2>/dev/null || echo amd64)"
  ref="$(pveam list local 2>/dev/null \
        | grep -oE "vztmpl/debian-1[23]-standard[^ ]*_${arch}\.tar\.zst" \
        | sort -rV | head -1 || true)"
  if [ -z "$ref" ]; then
    echo "ℹ Kein passendes Debian-Template vorhanden – lade herunter"
    pveam download local "debian-13-standard_${arch}.tar.zst" >/dev/null 2>&1 || true
    ref="$(pveam list local 2>/dev/null \
          | grep -oE "vztmpl/debian-1[23]-standard[^ ]*_${arch}\.tar\.zst" \
          | sort -rV | head -1 || true)"
  fi
  [ -n "$ref" ] || { echo "✗ Kein Debian-Template gefunden (pveam download local …)" >&2; exit 1; }
  echo "local:$ref"
}
if [ "$CT_EXISTS" = 0 ]; then
  echo "ℹ Erstelle LXC $CT_ID (RAM ${CT_MEMORY}M, ${CT_CORES} Cores, ${CT_DISK}G auf $CT_STORAGE)"
  TEMPLATE="$(pick_template)"
  pct create "$CT_ID" "$TEMPLATE" \
    --hostname kleinanzeigen-dealradar \
    --cores "$CT_CORES" --memory "$CT_MEMORY" --swap 512 \
    --rootfs "${CT_STORAGE}:${CT_DISK}" \
    --net0 name=eth0,bridge=vmbr0,ip=dhcp \
    --unprivileged 1 --tags "dealradar"
fi

# WICHTIG: pct push/exec geht nur auf einen LAUFENDEN CT — erst starten und warten
pct start "$CT_ID" >/dev/null 2>&1 || true
echo "ℹ Warte, bis CT $CT_ID bereit ist …"
for _ in $(seq 1 30); do
  pct exec "$CT_ID" -- true >/dev/null 2>&1 && break
  sleep 2
done
pct exec "$CT_ID" -- true >/dev/null 2>&1 || { echo "✗ CT $CT_ID startet nicht (pct status prüfen)" >&2; exit 1; }

STAGE="$(mktemp -d)"
tar -czf "$STAGE/app.tar.gz" -C "$SRC_DIR" \
  --exclude=.venv --exclude=.git --exclude=data --exclude=spike/spike_out --exclude=.pytest_cache \
  --exclude=.env --exclude=config/searches.yaml .
pct push "$CT_ID" "$STAGE/app.tar.gz" /root/dealradar-app.tar.gz --perms 0644 >/dev/null
pct exec "$CT_ID" -- mkdir -p /root/dealradar-src >/dev/null
pct exec "$CT_ID" -- tar -xzf /root/dealradar-app.tar.gz -C /root/dealradar-src >/dev/null
pct push "$CT_ID" "$INNER_PATH" /root/dealradar-inner.sh --perms 0700 >/dev/null

pct exec "$CT_ID" -- env APP_PORT="$APP_PORT" bash /root/dealradar-inner.sh

IP="$(pct exec "$CT_ID" -- hostname -I 2>/dev/null | awk '{print $1}')"
echo ""
echo "✓ KleinanzeigenDealRadar installiert!"
echo "  Web-UI:  http://$IP:$APP_PORT"
echo "  Weiter:  In der Web-UI Keys/Telegram eintragen + testen,"
echo "           Suchaufträge anlegen und „Jetzt pollen“ klicken."
rm -rf "$STAGE"
[ -n "$REMOTE_STAGE" ] && rm -rf "$REMOTE_STAGE"
