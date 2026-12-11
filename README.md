# 🕵️ KleinanzeigenDealRadar

Überwacht Kleinanzeigen-Suchaufträge, prüft neue Inserate gegen den **Marktmedian vergleichbarer Inserate** (pro Modellvariante), lässt Kandidaten von einem LLM beurteilen und alarmiert per **Telegram nur bei wirklich guten Deals** — statt bei jedem Treffer.

**Alles wird in der Web-UI eingetragen** — Suchaufträge (URL, Varianten, Ausschluss-Wörter, Schwelle, Poll-Intervall), OpenRouter-Key/Modell und Telegram-Token/Chat-ID. Keine `.env`-Pflege nötig (die bleibt nur systemd-Fallback). Keys werden ausschließlich lokal im `data/settings.json` (chmod 600, gitignored) gespeichert und der Browser sieht nur maskierte Hinweise (`••••1234`).

## Warum Eigenbau?

Bei der Recherche (Dezember 2026) gab es kein Open-Source-Projekt, das die volle Kette abdeckt — Suche überwachen → Marktpreis-Modell → KI-Urteil → Alarm nur bei guten Deals. Vorhandene Projekte liefern nur Teilstücke (reiner Scraper-/Daten-Eingang ohne Bewertung, oder Alarm auf jeden Treffer ohne Marktlogik). Der fehlende Kern ist ein **Marktpreis-Modell für gebrauchte Einzelstücke** — genau das baut dieses Projekt selbst: Median über beobachtete, vergleichbare Inserate, pro Modellvariante.

## So funktioniert es

1. **Beobachten:** Playwright lädt gespeicherte Such-URLs sequentiell (nie parallel, Jitter, Standard 10 min), parst Titel/Preis/Ort/Foto/Beschreibung. Dedup per Inserats-ID in SQLite.
2. **Markt-Vorfilter (kostenlos):** Pro Suchauftrag und *Modellvariante* (z. B. „ROG Ally Z1" vs. „Ally X") wird der Median der letzten 30 Tage beobachtet. Nur Inserate ≥ konfiguriertem Abschlag (Default 25 %) unter dem Median — ohne Ausschluss-Keyword — gehen weiter. Inserate ohne erkennbare Variante werden gegen den Median der *billigsten* Variante geprüft (keine Fake-Deals).
3. **KI-Urteil (OpenRouter):** Nur Vorfilter-Kandidaten kosten einen LLM-Call (Default `google/gemini-2.5-flash-lite`, Vision an). Das Modell bekommt den **echten Median als Fakt** und darf keinen eigenen Marktpreis erfinden; es bewertet Zustand, Bundle, Relevanz und Betrugsflags und liefert strukturiertes JSON.
4. **Alarm:** Telegram (Foto, Preis vs. Median, Score, Gründe) **nur wenn** Abschlag ≥ Schwelle **und** Score ≥ 70 **und** kein harter Betrugsflag. Alles andere landet nur in der Web-UI.

**Zweiter Modus „Nur Kostenloses“ (nativ aktiviert):** Beim ersten Start wird automatisch der Suchauftrag **„🎁 Kostenloses > 40 € (nativ)“** angelegt (Kategorie „Zu verschenken“, aktiv). Dort zählt kein Median — stattdessen: nur geschenkte Sachen (Preis 0 oder kein Preis in der Kategorie), Ausschluss von Defekt/Schrott schon im Vorfilter, Wert-Hinweis nötig (Sofa, Klavier, Waschmaschine …), dann schätzt die KI den realistischen Marktwert. Alarm nur ab **≥ 40 € geschätztem Wert** (konfigurierbar) + Score ≥ 70 + kein Betrugsflag — Telegram-Text dann „🎁 KOSTENLOS · Wert ca. X €“. Den nativen Suchauftrag kannst du wie jeden anderen in der UI bearbeiten, pausieren oder löschen (Löschen wird respektiert, er kommt nicht zurück). Eigene Suchaufträge können den Modus per Auswahlfeld „Nur Kostenloses“ genauso nutzen.

Erster Poll einer Suche seedet nur das Markt-Sample (kein Alarm). Web-UI (:8796, ohne Login — nur LAN, mit Favicon + **Hell/Dunkel-Umschalter** oben rechts, wird im Browser gespeichert) ist in drei Seiten geteilt: **Hauptseite** (`/`, nur Inserate & Urteile mit Feedback), **Suchaufträge** (`/suchauftraege`, Übersicht „was wird gesucht“ + alle Aktionen) und **Einstellungen** (`/einstellungen`, Keys & Telegram):

- **⚙️ Einstellungen:** OpenRouter-Key + Modell, Telegram-Token + Chat-ID eintragen/speichern/löschen, mit **Test-Buttons** (Telegram-Testnachricht inkl. echter Telegram-Fehlermeldung, Key-Prüfung gegen OpenRouters `/auth/key` — kostenlos, kein LLM-Call). **Chat-ID-Hilfe:** Nach einem `/start` an den Bot findet „🔎 Chat-ID ermitteln“ die numerische ID aus den Bot-Nachrichten zum Anklicken — der Bot-*Name* als Chat-ID ist der klassische Fehler („chat not found“).
- **🔍 Suchaufträge** (eigene Seite `/suchauftraege`): Übersichtskarten zeigen URL, Varianten, Ausschluss-Wörter, Schwelle, Intervall, Status, letzten Poll und Inserate-Anzahl; anlegen/bearbeiten/pausieren/**löschen**, Varianten als Textzeilen `name: keyword1, keyword2` (eine Zeile je Variante, spezifischste zuerst) — plus **„Jetzt pollen“** für einen sofortigen Einzel-Poll im Hintergrund. Speichern zeigt eine sichtbare Erfolgs-/Fehlermeldung und markiert die neue Karte.
- **🤖 KI-Suchauftrag aus Freitext:** Wunsch in eigenen Worten beschreiben („E-Bike bei Creglingen, nur Versand, nichts Defektes“) → die eingerichtete KI (OpenRouter) baut daraus den Suchauftrag (Keywords, Modus, Erfüllung, Varianten, Ausschlüsse) und legt ihn direkt an. Die URL baut deterministisch der Code aus den Keywords — die KI erfindet keine URL. Ohne hinterlegten Key kommt eine klare Fehlermeldung statt eines stillen Fehlers.
- **🚚 Erfüllung pro Suchauftrag:** 🌍 überall · 📦 **nur Versand** (Filter auf Karten mit „Versand möglich“) · 📍 **Abholung im Umkreis** (eigene PLZ + Radius in km — wird als `locationStr`/`radius` direkt in der Kleinanzeigen-Such-URL angewendet, sodass schon die Trefferliste lokal ist; zusätzlich Distanz-Gate als Sicherheitsnetz). Gilt für Deal- wie Free-Value-Suchen.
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

## Proxmox-LXC (Einzeiler)

Auf dem Proxmox-Host als root ausführen — der Installer lädt sich das Repo selbst herunter, erstellt den LXC und installiert alles darin:

```bash
bash -c "$(wget -qLO - https://raw.githubusercontent.com/HatchetMan111/KleinanzeigenDealRadarServer/main/install/kleinanzeigen-dealradar.sh)"
```

Optionen dahinter anhängen, z. B. `--id 250 --memory 2048`. Alternativ aus einem lokalen Checkout: `bash install/kleinanzeigen-dealradar.sh --id 250`.

Erstellt einen Debian-LXC, installiert App + Playwright-Chromium und zwei systemd-Services (`dealradar-api`, `dealradar-poller`). Danach die Web-UI (`http://<CT-IP>:8796`) öffnen und **alles dort eintragen** — Keys, Telegram, Suchaufträge; kein Neustart für UI-Änderungen nötig. (`config/searches.yaml`/`.env` im CT sind nur noch Erststart-Seed bzw. systemd-Fallback.)

## Bekannter Stand / offene Schritte
- ✅ Phase 0 Recherche (live), Phase 1 Scraper-Spike (live: HTTP 200, 25/25 Inserate geparst, keine Sperre), Phase 2 Dedup/Varianten-Mediane, LLM+Telegram-Code, **vollständige Web-UI (alles eintragbar inkl. Keys mit Maskierung + Test-Buttons)**, Tests (16/16), inkl. **nativem „Kostenloses > 40 €“-Suchauftrag** (Free-Value-Modus mit Wertschätzung + 40-€-Alarmregel).
- ⏳ Live-Eval: OpenRouter-Key + Telegram in der UI eintragen, Test-Buttons drücken, `--eval 30` gegen Handlabels laufen lassen.
- ✅ Echter Proxmox-Lauf per Einzeiler: **CT 207 `kleinanzeigen-dealradar` @ 10.120.1.169:8796** (Develop-Host ProxSmartHome), beide Services aktiv, erster Poll mit 25 Inseraten geseedet, **Reboot-Test bestanden** (Services + Daten kommen automatisch zurück). Drei Installer-Bugs aus dem Live-Lauf sind gefixt (Template-ID per grep, CT-Start vor Push + Resume, `PLAYWRIGHT_BROWSERS_PATH` fest aufs App-Verzeichnis).
- ⏳ 48–72h-Polling-Stabilität gegen DataDome im Dauerbetrieb beobachten.
- ✅ GitHub: gepusht nach `HatchetMan111/KleinanzeigenDealRadarServer`.

## Rechtliches & Lizenz

- **Lizenz:** MIT (siehe `LICENSE`) — eigener Code, von Grund auf selbst implementiert. Es wurde **kein Code aus anderen Projekten übernommen** (die Recherche oben diente nur der Einordnung, welche Teilstücke es schon gibt); genutzte Bibliotheken stehen unter ihren eigenen Lizenzen (u. a. Playwright, FastAPI, BeautifulSoup — alle permissiv).
- **Markennamen** (Kleinanzeigen, Telegram, OpenRouter u. a.) gehören ihren jeweiligen Eigentümern und werden nur beschreibend verwendet; keine Verbindung zu diesen Anbietern.
- **Nutzung auf eigenes Risiko:** Der Abruf von kleinanzeigen.de-Seiten kann gegen deren AGB verstoßen (s. Hinweis oben) — Frequenz bewusst niedrig halten, keine Schutzmechanismen im großen Stil umgehen, keine Verkäufer automatisiert anschreiben. Für Sperren/Konsequenzen ist der Betreiber selbst verantwortlich.
- Keine Garantie für Richtigkeit der Deal-Urteile — KI-Einschätzungen und Mediane sind Entscheidungshilfen, keine Kaufberatung.
