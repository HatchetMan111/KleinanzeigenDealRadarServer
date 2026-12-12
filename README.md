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
- **📋 Inserate:** alle Treffer mit Urteil, **Foto-Vorschau** (per Hotlink vom Kleinanzeigen-CDN — der Server lädt/speichert keine Bilder selbst, also kein zusätzlicher Scrape-Verkehr) und eigener **Marktwert-Spalte**: Angebotspreis bleibt in der Preis-Spalte (gratis = „🎁 Kostenlos“), daneben steht die KI-Wertschätzung (Free-Value) bzw. der Varianten-Median (Deal-Modus). Ebenfalls Feedback-Buttons (`deal`/`kein_deal`/`betrug`) zur Kalibrierung.

`config/searches.yaml` seedet nur eine *leere* Datenbank (Erststart); danach ist die UI die Quelle der Wahrheit und UI-Edits werden nie von der Datei überschrieben.

### Bewusst nicht im Scope
- Kein automatisches Anschreiben/Verhandeln mit Verkäufern.
- Keine Captcha-/DataDome-Umgehung im großen Stil: Bei Sperrzeichen pausiert der Poll mit Fehler statt zu hämmern.

> ⚠️ Kleinanzeigen-AGB verbieten automatisierten Zugriff. Das ist maßvoller privater Gebrauch auf eigenes Risiko; Account-/IP-Sperren sind möglich. Niedrige Frequenz + Heimanschluss erforderlich.

## Einrichtung Schritt für Schritt (Web-UI)

Alles wird in der Web-UI eingetragen — keine Dateien editieren, kein Neustart nötig. Reihenfolge: erst KI + Telegram einrichten, dann Suchaufträge anlegen.

### 1. KI einrichten (OpenRouter)

1. Auf [openrouter.ai](https://openrouter.ai) registrieren, Guthaben aufladen (wenige $ reichen; der Standardtarif kostet Bruchteile von Cent pro Bewertung).
2. Unter **Keys** einen API-Key erzeugen.
3. In der UI unter **Einstellungen → OpenRouter API-Key** eintragen, **Modell** wählen (Default: `google/gemini-2.5-flash-lite` — günstig, kann Text + Fotos bewerten; kostenlose Modelle gehen auch, schätzen aber schwächer/unsicherer), **Speichern**.
4. **🔑 OpenRouter-Key testen** klicken → muss „✅ Key gültig“ zeigen.

Der Key wird nur lokal im CT gespeichert (`data/settings.json`, nur für den App-User lesbar) und nie im Klartext an den Browser zurückgegeben.

### 2. Telegram einrichten (Alarm aufs Handy)

1. In Telegram **@BotFather** öffnen → `/newbot` → Namen + Username wählen → **Token kopieren** (scharfes Geheimnis: nie teilen, nur in der UI eintragen).
2. Den neuen Bot öffnen und **START** drücken (oder irgendeine Nachricht schreiben). **Ohne Start darf ein Bot dich nicht anschreiben.**
3. In der UI unter **Einstellungen**: Token ins Feld **Telegram Bot-Token**, dann **🔎 Chat-ID ermitteln** klicken → deinen Chat **übernehmen**, **Speichern**, **📲 Telegram testen** → Testnachricht muss aufs Handy kommen.

> Die **Chat-ID ist deine eigene numerische Telegram-ID** (nur Ziffern) — **nicht** der Bot-Name und **nicht** der Token. „Bot was blocked by the user“ heißt: Bot in Telegram entsperren / erneut START drücken.

### 3. Suchauftrag anlegen — zwei Wege

**A) In eigenen Worten (KI):** Auf der Seite **Suchaufträge** oben den Wunsch eintippen, z. B.:

- „Ich suche ein E-Bike bei mir in der Nähe von Creglingen, nur mit Versand, nichts Defektes“
- „Rog Ally, aber bitte Z1 und Ally X getrennt bewerten, Alarm ab 25 % unter Marktpreis“
- „Verschenkte Möbel über 40 € zum Abholen“

→ **✨ Von KI anlegen lassen.** Die KI füllt Name, Suchbegriffe, Modus, Erfüllung, Varianten und Ausschlüsse aus; die Kleinanzeigen-URL baut der Code deterministisch aus den Suchbegriffen. Ergebnis wird mit Zusammenfassung angezeigt und ist unten markiert — bei Bedarf dort **✏️ Bearbeiten**.

**B) Manuell:** Formular ausfüllen: Name, Such-URL (aus der Kleinanzeigen-Suche kopieren), Modus (s. u.), Erfüllung, Varianten, Ausschluss-Wörter → **💾 Suchauftrag speichern** (mit Erfolgsmeldung + markierter Karte). Danach **▶ Jetzt pollen** für die ersten Treffer.

**C) Bestehende Kleinanzeigen-Suchen übernehmen (Bulk-Import):** Suchen, die du auf kleinanzeigen.de schon gespeichert hast, musst du nicht einzeln nachbauen: Öffne jede gespeicherte Suche dort, kopiere die **URL aus der Adressleiste** (oder den App-Teilen-Link), füge alle URLs zeilenweise in das Feld **„📥 Bestehende Suchen übernehmen“** ein und klicke **Importieren**. Name wird aus der URL abgeleitet, ein Umkreis (`locationStr`+`radius` in der URL) wird automatisch als Abhol-Umkreis erkannt, Tracking-Parameter werden entfernt. **Idempotent:** Dieselbe Liste darfst du wöchentlich erneut einfügen — Duplikate werden übersprungen, nur neue Suchen werden angelegt. Ehrlich: Ein vollautomatischer Abgleich mit deinem Kleinanzeigen-Konto ist nicht möglich (keine öffentliche API für gespeicherte Suchen; eine Login-Session im CT-Browser-Profil wäre fragil und sicherheitskritisch, deshalb bewusst nicht gebaut). Der Copy-Paste-Weg ist der offiziell unterstützte — er funktioniert ohne Login und ohne Passwort-Weitergabe.

**Achtung Login-Links — so geht's richtig:** Links der Form `m-suche-verwenden.html?id=…` (aus der gespeicherten-Suchen-Übersicht / E-Mail) leiten ohne Login auf die Anmeldeseite um — die eigentliche Suche steckt nur serverseitig hinter der ID. Der Import versucht, solche Links live aufzulösen (mit der CT-Browser-Session, falls eingeloggt), landet er auf der Login-Seite, wird er als **„Gespeicherte Suche #<id>“** mit Warnhinweis importiert (unterscheidbar, aber noch ohne Treffer). Der Scraper erkennt Login-Weiterleitungen und meldet „Login nötig“ statt still leer zu laufen.

Schritt-für-Schritt für gespeicherte Suchen:

1. Auf kleinanzeigen.de einloggen und deine **gespeicherte Suche öffnen** (der `m-suche-verwenden`-Link genügt — nach dem Login landest du automatisch auf der Ergebnisseite).
2. Warten, bis in der **Adressleiste** die echte URL steht (`https://www.kleinanzeigen.de/s-suche/…`).
3. **Diese finale URL kopieren** (in der App: Teilen-Link der geöffneten Suche verwenden).
4. In DealRadar unter **Suchaufträge → 📥 Bestehende Suchen übernehmen** einfügen → **URLs importieren**. Name, Umkreis und Modus werden aus der URL erkannt; die Karte zeigt danach die echte Suche.

Warum nicht automatisch? Kleinanzeigen bietet keine API für gespeicherte Suchen, und eine Übernahme der Login-Session (Passwort/Cookies im CT) wäre fragil und sicherheitskritisch — deshalb der Copy-Paste-Weg über die finale URL, der ohne jede Zugangsdaten funktioniert.

### 4. Die zwei Modi — und wie die KI „schätzt“

**🎯 Deal-Modus:** Pro Modellvariante (z. B. ROG Ally Z1 vs. Ally X) rechnet das Programm den **Median** der beobachteten Gebrauchtpreise. Nur Inserate **≥ Schwelle unter dem Median** (Default 25 %, braucht mind. 5 Vergleichspreise) gehen an die KI. Die KI bekommt den Median als Fakt (damit wird der Abschlag gerechnet) und bewertet Zustand/Bundle/Betrug; zusätzlich schätzt sie den **konkreten Marktwert dieses einen Inserats** aus Konfiguration und Foto — der steht dann in der Marktwert-Spalte („ca. X € geschätzt“) und ist bei heterogenen Suchen (alter Xeon-PC neben neuem i7) aussagekräftiger als der Gruppen-Median. Ist noch kein Urteil da (🌱 Sample), zeigt die Spalte den Live-Median — bei großer Streuung mit **Spanne + Stichprobe** (z. B. „Ø 200 €, Spanne 45–2.199 € · n=25“): dann lohnen sich Varianten in der Suche. **Gesucht-Anzeigen** („Suche …“/„gesucht“ — ein Käufer sucht, kein Angebot) werden automatisch erkannt, vom Median ausgeschlossen und nie bewertet/alarmiert (🔍-Badge in der Liste). Alarm: Abschlag ≥ Schwelle **und** Score ≥ 70 **und** kein Betrugsflag.

**📉 Preis-Drop-Alarm (optional, Default ab 15 % Senkung, mind. 5 €):** Fällt der Preis eines bereits beobachteten Inserats um mindestens die in der Suche eingestellte Schwelle, wird es erneut durch die volle Pipeline geschickt (inkl. KI). Ein neuer Alarm zeigt dann „📉 Preis gesenkt: alt → neu“. 0 % in der Suche schaltet das ab.

**🎁 Nur Kostenloses (Free-Value, nativ aktiviert ab 40 €):** Hier gibt es keinen Preis zum Vergleichen — die KI schätzt den **realistischen Gebraucht-Marktwert** aus Titel + Beschreibung + Foto (was würde jemand in den nächsten Tagen dafür zahlen). Das ist ein **Marktwert, kein persönlicher Nutzen**: Eine abgenutzte Wohnwand schätzt die KI z. B. auf 30–80 €, ein guter Zustand höher. Vorher filtert ein kostenloser Vorfilter: nur geschenkt (Preis 0/keiner), kein Defekt/Schrott (Ausschluss-Wörter), und ein **Wert-Hinweis** muss vorkommen (Sofa, Wohnwand, Waschmaschine …) — sonst wird die KI gar nicht erst aufgerufen (das siehst du in der UI als Ablehnungs-Grund, z. B. `no_value_hint`). Alarm: **Wert ≥ Mindestwert** (Default 40 €, in der Suche einstellbar) **und** Score ≥ 70 **und** kein Betrug. Im Urteil siehst du „Wert ca. X € · Score Y“ — auch unter der Schwelle, damit du die Schätzung prüfen kannst.

**Seed / erstes Pollen:** Deal-Suchen sammeln beim ersten Poll nur Marktpreise (kein Alarm). Gratis-Suchen werden **sofort** bewertet. Ältere Gratis-Treffer mit Status 🌱 kannst du jederzeit mit **„🔁 Gratis-Sample mit KI nachbewerten“** auf der Hauptseite nachträglich durch die KI schicken lassen.

### 5. Erfüllung: Abholung oder Versand

Pro Suche wählbar: 🌍 überall · 📦 **Nur Versand** (nur Inserate mit „Versand möglich“) · 📍 **Abholung im Umkreis** (PLZ + Radius — wird direkt als `locationStr`/`radius` an die Kleinanzeigen-Suche angehängt, die Treffer sind also schon lokal; die Distanz aus dem Ortstext wird zusätzlich geprüft).

### 6. Wenn nichts alarmiert (Fehlersuche)

| Symptom | Blick in die UI / Ursache |
|---|---|
| Eintrag hat Status 🌱 | Noch nie bewertet (Seed). Bei Gratis: **Nachbewerten**-Button; bei Deals: erst Markt-Sample sammeln lassen, Tage später kommen neue Inserate mit Bewertung. |
| Ablehnungs-Grund im Urteil (`no_value_hint`, `discount_too_small`, `kein Versand möglich` …) | Der Vorfilter hat aussortiert — Schwelle/Hinweise/Ausschlüsse anpassen oder Formulierung der Suche schärfen. |
| Score < 70 oder Wert < Schwelle | Bewusst kein Alarm — Schwelle im Suchauftrag senken, wenn du mehr (auch schwächere) Treffer willst. |
| „KI nicht konfiguriert“ | OpenRouter-Key in den Einstellungen eintragen + Test-Button. |
| Telegram „chat not found“ / „bot was blocked“ | Chat-ID muss numerisch sein (Button **Chat-ID ermitteln** nach gehaltenem `/start`), Bot ggf. in Telegram entsperren. |
| Keine neuen Inserate | **▶ Jetzt pollen** klicken und auf Fehler im Feld achten (z. B. DataDome-Blockade → Browser-Profil im CT kurz manuell nutzen / Frequenz senken). |

Und: Feedback-Buttons (`deal` / `kein_deal` / `betrug`) an jedem Inserat helfen dir beim Kalibrieren — wenn die KI zu oft falsch lag, Schwelle oder Modell in den Einstellungen anpassen.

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
- ✅ **Frisch-Install-Simulation bestanden:** Repo-Tarball von GitHub in leeres Verzeichnis → frische venv nur aus `requirements.txt` → Chromium-Install ins App-Verzeichnis → erster Poll legt **Beispiel-Suche (geseedet) + nativen Gratis-Suchauftrag** an und sammelt Inserate, UI auf allen Routen HTTP 200. Dabei gefunden + gefixt: Seed-Reihenfolge (YAML-Seed muss vor der nativen Suche kommen, sonst bleibt sie auf frischen Installationen aus).
- ⏳ 48–72h-Polling-Stabilität gegen DataDome im Dauerbetrieb beobachten.
- ✅ GitHub: gepusht nach `HatchetMan111/KleinanzeigenDealRadarServer`.

## Rechtliches & Lizenz

- **Lizenz:** MIT (siehe `LICENSE`) — eigener Code, von Grund auf selbst implementiert. Es wurde **kein Code aus anderen Projekten übernommen** (die Recherche oben diente nur der Einordnung, welche Teilstücke es schon gibt); genutzte Bibliotheken stehen unter ihren eigenen Lizenzen (u. a. Playwright, FastAPI, BeautifulSoup — alle permissiv).
- **Markennamen** (Kleinanzeigen, Telegram, OpenRouter u. a.) gehören ihren jeweiligen Eigentümern und werden nur beschreibend verwendet; keine Verbindung zu diesen Anbietern.
- **Nutzung auf eigenes Risiko:** Der Abruf von kleinanzeigen.de-Seiten kann gegen deren AGB verstoßen (s. Hinweis oben) — Frequenz bewusst niedrig halten, keine Schutzmechanismen im großen Stil umgehen, keine Verkäufer automatisiert anschreiben. Für Sperren/Konsequenzen ist der Betreiber selbst verantwortlich.
- Keine Garantie für Richtigkeit der Deal-Urteile — KI-Einschätzungen und Mediane sind Entscheidungshilfen, keine Kaufberatung.
