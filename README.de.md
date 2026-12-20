<div align="center">

[English](https://github.com/Hoffmann77/ha-dwd-precipitation/blob/main/README.md) | **Deutsch**

# DWD Precipitation

**Radarbasierte Niederschlagsmessungen und -vorhersagen des Deutschen Wetterdienstes (DWD), für deinen genauen Standort, direkt in Home Assistant.**

*Ein Community-Projekt: nicht vom Deutschen Wetterdienst (DWD) erstellt, empfohlen oder unterstützt.*

[![Marketplace und HACS](https://img.shields.io/badge/Marketplace%20%26%20HACS-Standardkatalog-41BDF5.svg?style=flat-square)](https://hoffmann77.github.io/ha-dwd-precipitation/de/getting-started/installation)
[![GitHub Release](https://img.shields.io/github/v/release/Hoffmann77/ha-dwd-precipitation?include_prereleases&style=flat-square)](https://github.com/Hoffmann77/ha-dwd-precipitation/releases/latest)
[![Tests](https://img.shields.io/github/actions/workflow/status/Hoffmann77/ha-dwd-precipitation/tests.yml?branch=main&label=tests&style=flat-square)](https://github.com/Hoffmann77/ha-dwd-precipitation/actions/workflows/tests.yml)
[![HACS Validate](https://img.shields.io/github/actions/workflow/status/Hoffmann77/ha-dwd-precipitation/validate.yaml?branch=main&label=HACS%20validate&style=flat-square)](https://github.com/Hoffmann77/ha-dwd-precipitation/actions/workflows/validate.yaml)
[![License](https://img.shields.io/github/license/Hoffmann77/ha-dwd-precipitation?style=flat-square)](LICENSE)

[**📖 Doku**](https://hoffmann77.github.io/ha-dwd-precipitation/de/) ·
[Installation](https://hoffmann77.github.io/ha-dwd-precipitation/de/getting-started/installation) ·
[Konfiguration](https://hoffmann77.github.io/ha-dwd-precipitation/de/getting-started/configuration) ·
[Entitäten](https://hoffmann77.github.io/ha-dwd-precipitation/de/entities/overview) ·
[Regenwarnungen](https://hoffmann77.github.io/ha-dwd-precipitation/de/entities/rain-warnings) ·
[Häufige Fragen](https://hoffmann77.github.io/ha-dwd-precipitation/de/help/faq) ·
[Fehlerbehebung](https://hoffmann77.github.io/ha-dwd-precipitation/de/help/troubleshooting)

</div>

---

> [!IMPORTANT]
> Diese Integration funktioniert **nur** für Standorte **in Deutschland** und in Gebieten direkt an der deutschen Grenze.
> Die Radarkomposits des DWD decken andere Länder nicht ab.

> [!TIP]
> **[Zur Dokumentation](https://hoffmann77.github.io/ha-dwd-precipitation/de/)**: jeder Sensor, jede Option, wie alles funktioniert, und Hilfe bei Problemen. Auch [auf Englisch](https://hoffmann77.github.io/ha-dwd-precipitation/).

## Funktionen

- **Standortgenau:** Die Werte stammen aus der etwa 1 km großen Gitterzelle des Radars, die deine Koordinaten enthält
- **Aktuell:** Die Sensoren der Kurzfristvorhersage werden alle 5 Minuten aktualisiert
- **Zwei-Stunden-Vorhersage:** vorhergesagte Mengen, Spitzenintensität, die nasseste Stunde und wann der Regen beginnt und aufhört
- **Niederschlagsart:** Regen, Nieselregen, Schnee, Schneeregen, Graupel, Hagel, gefrierender Regen
- **Gemessene Summen:** vorige Stunde, letzte 24 Stunden, gestern, und ein Zähler für die Tage ohne Regen
- **Langzeitsummen:** laufende Regensummen für die Statistik von Home Assistant, sodass Wochen-, Monats- und Jahressummen sofort funktionieren
- **Regenwarnungen:** deine eigenen Warnungen, etwa „Wäsche, 60 Minuten vorher“, jede eine An/Aus-Entität für Automationen, auf Wunsch nur für Regen ab einer Mindestmenge
- **Regenereignisse für Blueprints** (optional): jeder Schauer, verfolgt von der ersten Vorhersage, bis er vorbei ist, mit vorhergesagten und gemessenen Mengen nebeneinander
- **Einstellbare Schwellen:** Lege fest, wie viel Regen zählt, für die Vorhersagesensoren wie für die Regenereignisse

## Entitäten

Alle Entitäten gehören zu einem Gerät **DWD Precipitation** pro eingerichtetem Standort (Regenwarnungen sind jeweils ein eigenes Gerät):

- **Radar-Kurzfristvorhersage, alle 5 Minuten:** Niederschlag letzte 60 min, nächste 60 min, nächste 60–120 min und nächste 120 min; Niederschlagsintensität aktuell, nächste 5 min, nächste 5–10 min und nächste 10–15 min; Spitzenintensität nächste 60 min, nächste 60–120 min und nächste 120 min; Maximaler Stundenniederschlag nächste 120 min; Niederschlagsbeginn und -ende; Nächster Niederschlag (Entfernung, Richtung und ob er heranzieht) und Niederschlagsbeginn Umkreis; Niederschlag erwartet; Niederschlagsausblick; Niederschlagsart aktuell
- **Angeeichte Analysen, stündlich und täglich:** Niederschlag vorige Stunde, letzte 24h und gestern
- **Für die Statistik:** Niederschlag gesamt und Niederschlag gesamt täglich
- **Zeitraum ohne Niederschlag**, und die optionalen Sensoren **Regenereignisse** und **Stündlicher Niederschlagsverlauf** für Blueprints, letzterer mit gleitenden Summen über die letzten 2 bis 72 Stunden
- **Regenwarnung** des Orts, eingebaut: ein Status-Sensor ohne Mindestmengen und ein Regler für die Vorwarnzeit, bereit für den Blueprint
- **Regenwarnungen**, die du selbst hinzufügst, jede ein eigenes Gerät mit einer An/Aus- und einer Status-Entität und einem Regler für die Vorwarnzeit. Der Status nennt Beginn, Ende und die erwartete Niederschlagsart (vor dem Regen geschätzt aus dem Umkreis von 5 km auf der Seite, von der er kommt)

Die [Entitätsübersicht](https://hoffmann77.github.io/ha-dwd-precipitation/de/entities/overview) listet jede Entität mit ihrer ID, Einheit und Aktualisierungsrate.

> [!NOTE]
> Du aktualisierst von einer Version vor 2026.11.0? Mehrere Entitäten wurden umbenannt, und bestehende Installationen behalten ihre alten Entitäts-IDs. Siehe [Aktualisieren](https://hoffmann77.github.io/ha-dwd-precipitation/de/help/upgrading).

## Blueprint und Dashboard-Kachel

Für die Regenwarnungen gibt es zwei fertige Bausteine in diesem Repository:

- **Blueprint „DWD Regenwarnung“** ([`blueprints/automation/dwd/dwd_regenwarnung.yaml`](blueprints/automation/dwd/dwd_regenwarnung.yaml)): meldet jedes Regenereignis einmal, als Benachrichtigung und als Sprachdurchsage, mit eigenem Zeitfenster und eigener Mindestintensität (mm/h) je Weg, zum Beispiel um Niesel von Durchsagen auszunehmen. Die Texte wie „In 20 Minuten beginnt leichter Regen für 35 Minuten.“ sind anpassbar. Mit einem optionalen Text-Helfer (`input_text`, einer pro Automation) als Gedächtnis wird ein schon gemeldetes Ereignis nach einem Neustart von Home Assistant oder einem Neuladen nicht noch einmal gemeldet. Importiere die Datei unter **Einstellungen > Automationen & Szenen > Blueprints > Blueprint importieren** und wähle den Sensor „Regenwarnung“ des Orts (oder „Regenwarnung Status“ einer selbst angelegten Warnung).
- **Dashboard-Karte „DWD Regenwarnung“** (`custom:dwd-rain-warning-card`): zeigt den nächsten Regen als Text und die Vorhersage der nächsten zwei Stunden als Farbverlauf dahinter. Die Integration bringt sie mit und lädt sie selbst, nach einem Neustart steht sie in der Kartenauswahl; sonst ist nichts zu installieren:
  ```yaml
  type: custom:dwd-rain-warning-card
  entity: sensor.home_rain_warning   # oder ..._rain_warning_status einer Warnung
  # forecast_entity: binary_sensor.home_precipitation_expected   # wird selbst gefunden
  ```

## Screenshots

<img src="https://raw.githubusercontent.com/Hoffmann77/ha-dwd-precipitation/main/docs/assets/screenshot_config_flow.png" alt="Einrichtungsdialog mit dem Namensfeld und der Standortkarte." height="400"/>

<img src="https://raw.githubusercontent.com/Hoffmann77/ha-dwd-precipitation/main/docs/assets/screenshot_entities_2026-8-0.png" alt="Geräteseite mit den Niederschlagssensoren und ihren aktuellen Werten." height="400"/>

## Installation

**Home Assistant 2026.11 und neuer:** DWD Precipitation ist im eingebauten Marketplace. Öffne den Marketplace in den **Einstellungen**, suche nach *DWD Precipitation* und wähle **Installieren**, oder nutze diesen Button:

[![Öffne deine Home-Assistant-Instanz und öffne ein Repository im Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=Hoffmann77&repository=ha-dwd-precipitation&category=integration)

Schon mit HACS installiert? Dann musst du nichts tun: Der Marketplace übernimmt es, wenn Home Assistant 2026.11 zum ersten Mal startet.

**Home Assistant 2026.10 und älter:** Installiere es mit [HACS](https://hacs.xyz) und starte Home Assistant danach neu:

[![Öffne deine Home-Assistant-Instanz und ein Repository im Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Hoffmann77&repository=ha-dwd-precipitation&category=integration)

Füge DWD Precipitation danach mit diesem Button zu Home Assistant hinzu:

[![Öffne deine Home-Assistant-Instanz und richte eine neue Integration ein.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=dwd_precipitation)

Gib einen Namen ein und wähle den Standort; die [Konfigurationsanleitung](https://hoffmann77.github.io/ha-dwd-precipitation/de/getting-started/configuration) erklärt jede Option. Manuelle Installation, Updates und Entfernen beschreibt die [Installationsanleitung](https://hoffmann77.github.io/ha-dwd-precipitation/de/getting-started/installation).

## Datenquelle

Alle Werte beruhen auf Daten des **Deutschen Wetterdienstes (DWD)**, von seinem [Open-Data-Server](https://opendata.dwd.de/):

<img src="docs/assets/dwd-logo.png" alt="Logo des Deutschen Wetterdienstes" width="200"/>

Quelle: Deutscher Wetterdienst, unter [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) ([Rechtliche Hinweise des DWD](https://www.dwd.de/DE/service/rechtliche_hinweise/rechtliche_hinweise_node.html)). Die Integration verarbeitet die Daten: Sie liest die Gitterzelle des Radars, die deinen Standort enthält, und leitet daraus Summen, Spitzenwerte, Beginn und Ende sowie Regenereignisse ab. Jede Entität nennt die Quelle in ihrem Attribut `attribution`: „Based on data from Deutscher Wetterdienst (DWD)“ (Datenbasis: Deutscher Wetterdienst).

Dieses Projekt wird nicht vom DWD erstellt, empfohlen oder unterstützt. Seine **Regenwarnungen** sind Regeln, die du auf die Radarvorhersage des DWD legst, keine amtlichen Wetterwarnungen des DWD; die gibt der DWD selbst auf [dwd.de](https://www.dwd.de/) heraus.

**[Aktueller Status der Radarstationen des DWD](https://www.dwd.de/DE/leistungen/radarniederschlag/rn_info/home_freie_radarstatus_kartendaten.html)**

## Lizenz

Diese Integration steht unter der [Apache License 2.0](LICENSE).

Sie verdankt den Mitwirkenden des Pakets **[wradlib](https://github.com/wradlib/wradlib)** viel: Frühe Versionen enthielten Teile davon, und die Testsuite prüft jeden Parser und jede Gitterzellen-Suche weiterhin dagegen.
