# 🕵️ KleinanzeigenDealRadar

Überwacht Kleinanzeigen-Suchaufträge, prüft neue Inserate gegen den **Marktmedian vergleichbarer Inserate** (pro Modellvariante), lässt Kandidaten von einem LLM beurteilen und alarmiert per **Telegram nur bei wirklich guten Deals** — statt bei jedem Treffer.

**Alles wird in der Web-UI eingetragen** — Suchaufträge (URL, Varianten, Ausschluss-Wörter, Schwelle, Poll-Intervall), OpenRouter-Key/Modell und Telegram-Token/Chat-ID. Keine `.env`-Pflege nötig (die bleibt nur systemd-Fallback). Keys werden ausschließlich lokal im `data/settings.json` (chmod 600, gitignored) gespeichert und der Browser sieht nur maskierte Hinweise (`••••1234`).

## Gibt es das nicht schon als Open-Source-Projekt? (Recherche, live verifiziert 2026-12-11)

**Nein — kein reifes OSS-Projekt deckt die volle Kette ab** (Suche überwachen → Marktpreis-Modell → KI-Urteil → Alarm nur bei guten Deals). Es existieren nur Teilstücke:

| Projekt | Sterne / Stand | Was es kann | Was fehlt |
|---|---|---|---|
| [DanielWTE/ebay-kleinanzeigen-api](https://github.com/DanielWTE/ebay-kleinanzeigen-api) | 265★, MIT, gepusht 2026-11-08 | Playwright/FastAPI: Suchen & Inserate als API (aktiv gepflegt) | Keine Jobs, kein Alarm, keine Bewertung — nur Daten-Eingang |
| [TheDR-lul/klein-sniper](https://github.com/TheDR-lul/klein-sniper) | 9★, CC BY-NC, 2025-10 | Rust: scrapt Suchen, Ø-Preis/Abweichung je Modell, Telegram-Alarm unter Schwelle | Keine KI (nur %-Schwelle), klein/ungetestet |
| [metimol/Keigen](https://github.com/metimol/Keigen) | 7★, MIT, 2026-09 | Telegram-Bot, mobile API, Google-GenAI: Query-Expansion + semantisches Filtern, Monitoring-Jobs | KI filtert *Relevanz*, kein Marktpreis-/Deal-Score; schwergewichtig (Redis/LangChain) |
| [luisKisters/kleinscoutr](https://github.com/luisKisters/kleinscoutr) | 8★, 2026-10 | Python-stdlib: Sweep → harte Filter → Punkte-Score (Zustand/Fotos/Verkäufer) → Markdown-Report | Kein Dauer-Alarm, keine KI, kein Marktmedian |
| [IvanSytnik/dealradar](https://github.com/IvanSytnik/dealradar) | 1★, view-only, 2026-11 | Konzeptuell am nächsten: Telegram, **pro-Modell-Mediane**, Regeln→KI, nur gute Deals | Lizenz „view-only" (kein Fork erlaubt), winzig, TS/AWS |
| [jonasehrlich/ek-scraper](https://github.com/jonasehrlich/ek-scraper) | 24★, MIT, 2026-12 | Suchen-Scraper mit Benachrichtigung (Pushover/ntfy/E-Mail) | Kein Telegram, keine Bewertung/Marktlogik |
| Kommerziell: kleinanzeigen.de „Gespeicherte Suche", Apify-Actor, idealo-Preisalarm | — | Alarm auf *jeden* Treffer bzw. Neuware-Preise | Nicht OSS, keine Gebraucht-Marktbewertung |

Nur am Rande: Der in einer ersten (offline erstellten) Recherche genannte `second666/KleinanzeigenBot` existiert live nicht (404) — ersetzt durch die obigen, verifizierten Treffer. Monid-Discovery und Treg-Katalog wurden ebenfalls geprüft: **kein Kleinanzeigen-Endpunkt** (nur eBay/Craigslist/Facebook Marketplace).

**Der harte Kern, den niemand fertig liefert:** ein Marktpreis-Modell für gebrauchte Einzelstücke. Genau das baut dieses Projekt selbst (Median über beobachtete, vergleichbare Inserate — pro Variante).

## So funktioniert es

1. **Beobachten:** Playwright lädt gespeicherte Such-URLs sequentiell (nie parallel, Jitter, Standard 10 min), parst Titel/Preis/Ort/Foto/Beschreibung. Dedup per Inserats-ID in SQLite.
2. **Markt-Vorfilter (kostenlos):** Pro Suchauftrag und *Modellvariante* (z. B. „ROG Ally Z1" vs. „Ally X") wird der Median der letzten 30 Tage beobachtet. Nur Inserate ≥ konfiguriertem Abschlag (Default 25 %) unter dem Median — ohne Ausschluss-Keyword — gehen weiter. Inserate ohne erkennbare Variante werden gegen den Median der *billigsten* Variante geprüft (keine Fake-Deals).
3. **KI-Urteil (OpenRouter):** Nur Vorfilter-Kandidaten kosten einen LLM-Call (Default `google/gemini-2.5-flash-lite`, Vision an). Das Modell bekommt den **echten Median als Fakt** und darf keinen eigenen Marktpreis erfinden; es bewertet Zustand, Bundle, Relevanz und Betrugsflags und liefert strukturiertes JSON.
4. **Alarm:** Telegram (Foto, Preis vs. Median, Score, Gründe) **nur wenn** Abschlag ≥ Schwelle **und** Score ≥ 70 **und** kein harter Betrugsflag. Alles andere landet nur in der Web-UI.

Erster Poll einer Suche seedet nur das Markt-Sample (kein Alarm). Web-UI (:8796, ohne Login — nur LAN) ist die einzige Verwaltungsoberfläche:

- **⚙️ Einstellungen:** OpenRouter-Key + Modell, Telegram-Token + Chat-ID eintragen/speichern/löschen, mit **Test-Buttons** (Telegram-Testnachricht, Key-Prüfung gegen OpenRouters `/auth/key` — kostenlos, kein LLM-Call).
- **🔍 Suchaufträge:** anlegen/bearbeiten/pausieren/löschen, Varianten als Textzeilen `name: keyword1, keyword2` (eine Zeile je Variante, spezifischste zuerst), Ausschluss-Wörter, Deal-Schwelle in %, Poll-Intervall — plus **„Jetzt pollen“** für einen sofortigen Einzel-Poll im Hintergrund.
- **📋 Inserate:** alle Treffer mit Urteil; Feedback-Buttons (`deal`/`kein_deal`/`betrug`) dienen der Kalibrierung.

`config/searches.yaml` seedet nur eine *leere* Datenbank (Erststart); danach ist die UI die Quelle der Wahrheit und UI-Edits werden nie von der Datei überschrieben.

### Bewusst nicht im Scope
- Kein automatisches Anschreiben/Verhandeln mit Verkäufern.
- Keine Captcha-/DataDome-Umgehung im großen Stil: Bei Sperrzeichen pausiert der Poll mit Fehler statt zu hämmern.

> ⚠️ Kleinanzeigen-AGB verbieten automatisierten Zugriff. Das ist maßvoller privater Gebrauch auf eigenes Risiko; Account-/IP-Sperren sind möglich. Niedrige Frequenz + Heimanschluss erforderlich.

## Start

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python playwright beautifulsoup4 pyyaml fastapi uvicorn hatchling pytest httpx
.venv/bin/playwright install chromium
.venv/bin/uvicorn app.main:app --port 8796              # Web-UI öffnen: http://localhost:8796
# → In der UI: Keys + Telegram eintragen & testen, Suchauftrag anlegen, „Jetzt pollen“
.venv/bin/python -m app.service --once                  # optional: Poll ohne UI
.venv/bin/python -m app.service --eval 30               # 30 Kandidaten KI-prüfen, OHNE Alarm (Eval)
.venv/bin/python -m app.service --loop                  # Dauerbetrieb
.venv/bin/python -m pytest tests/ -q
```

Keys nur per UI (oder als systemd-Fallback per `.env`, s. `.env.example` — UI-Werte gewinnen).

## Proxmox-LXC

```bash
# auf dem Proxmox-Host (root), aus diesem Checkout:
bash install/kleinanzeigen-dealradar.sh --id 250
```

Erstellt einen Debian-LXC, installiert App + Playwright-Chromium und zwei systemd-Services (`dealradar-api`, `dealradar-poller`). Danach die Web-UI (`http://<CT-IP>:8796`) öffnen und **alles dort eintragen** — Keys, Telegram, Suchaufträge; kein Neustart für UI-Änderungen nötig. (`config/searches.yaml`/`.env` im CT sind nur noch Erststart-Seed bzw. systemd-Fallback.)

## Bekannter Stand / offene Schritte
- ✅ Phase 0 Recherche (live), Phase 1 Scraper-Spike (live: HTTP 200, 25/25 Inserate geparst, keine Sperre), Phase 2 Dedup/Varianten-Mediane, LLM+Telegram-Code, **vollständige Web-UI (alles eintragbar inkl. Keys mit Maskierung + Test-Buttons)**, Tests (10/10).
- ⏳ Live-Eval: OpenRouter-Key + Telegram in der UI eintragen, Test-Buttons drücken, `--eval 30` gegen Handlabels laufen lassen.
- ⏳ Echter Proxmox-Lauf + Reboot-Test (Installer ist `bash -n`-geprüft, aber noch nicht auf einem Host gefahren).
- ⏳ 48–72h-Polling-Stabilität gegen DataDome im Dauerbetrieb beobachten.
- ⏳ GitHub (dieses Repo): Push nach `HatchetMan111/KleinanzeigenDealRadarServer`.
