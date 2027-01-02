---
title: Aktualisieren
description: Was sich beim Aktualisieren von DWD Precipitation ändert, einschließlich der in 2026.11.0 umbenannten Entitäten.
---

Jede Version ist in den
[Versionshinweisen auf GitHub](https://github.com/Hoffmann77/ha-dwd-precipitation/releases)
beschrieben. Diese Seite behandelt die Änderungen, die deine Aufmerksamkeit
brauchen oder die dich sonst überraschen könnten.

## 2027.1.0 {#202710}

### Home Assistant wartet nicht mehr auf einen langsamen Download {#home-assistant-no-longer-waits-for-a-slow-download}

Bei einer langsamen Verbindung zum Server des DWD konnte der Download der
ersten Dateien den Start von Home Assistant um Minuten aufhalten. Die
Integration wartet jetzt höchstens 8 Sekunden darauf. Was länger dauert, meist
die Vorhersage aus RV, wird im Hintergrund heruntergeladen, und seine Sensoren
sind bis dahin `unavailable` („Nicht verfügbar“). Bei einer normalen Verbindung
ändert sich nichts. Siehe
[Nach einem Neustart](../how-it-works/availability.md#after-a-restart).

### Verpasste Stunden: Eine fehlende Datei hält die anderen nicht mehr auf {#missed-hours-one-missing-file-no-longer-blocks-the-others}

`Zeitraum ohne Niederschlag` holt verpasste Stunden nach. Hatte der DWD eine
davon nie veröffentlicht, wurden die Stunden davor nicht geprüft, und Regen in
ihnen setzte den Zähler nicht zurück. Jetzt bleibt nur die fehlende Stunde
außen vor.
### Neu: Stündlicher Niederschlagsverlauf {#new-hourly-precipitation-history}

**Stündlicher Niederschlagsverlauf**, einzuschalten mit der Option *Sensor
„Stündlicher Niederschlagsverlauf“ hinzufügen*: der angeeichte Regen jeder
vergangenen Stunde, standardmäßig der letzten 72, für Blueprints, die Regen
über mehrere Stunden oder Tage betrachten. Bittet dich ein Blueprint, für
seine eigene Aufzeichnung der RW-Stunden *Technische Details zu den Sensoren
hinzufügen* einzuschalten, kann er stattdessen diesen Sensor lesen. Siehe
[Stündlicher Niederschlagsverlauf](../entities/hourly-history.md).

### Regenereignisse: zwei Stunden gemessener Schritte {#rain-events-two-hours-of-measured-steps}

Der Sensor `Regenereignisse` hat ein neues Attribut, `measured`: die
gemessenen Radarschritte der letzten zwei Stunden. Seine anderen Attribute
sind unverändert und `schema` bleibt `1`, sodass Blueprints weiter
funktionieren. Siehe [Regenereignisse](../entities/rain-events.md#the-timeline).

### Weniger verlorene Speicherungen nach einem Absturz {#fewer-lost-saves-after-a-crash}

Die Aufzeichnung der Regenereignisse wurde an einem trockenen Tag nur
geschrieben, wenn Home Assistant beendet wurde. Jetzt wird sie mindestens
alle 6 Stunden geschrieben, sodass ein Stromausfall weniger davon verliert.

## 2026.11.0 {#2026110}

### Umbenannte Entitäten {#renamed-entities}

Die Namen der Entitäten geben das Zeitfenster, das sie abdecken, jetzt
einheitlich an (siehe
[Die Namen lesen](../entities/overview.md#reading-the-names)). Installationen,
die vor 2026.11.0 eingerichtet wurden, behalten ihre Entitäts-IDs; nur die
Namen haben sich geändert, deine Automationen, Skripte und Dashboards
funktionieren also weiter. Neue Installationen bekommen die neuen IDs:

| Neuer Name | ID bei Installationen von vor 2026.11.0 | ID bei neuen Installationen |
|------------|-----------------------------------------|-----------------------------|
| Niederschlag letzte 60 min | `sensor.<name>_precipitation_now` | `sensor.<name>_precipitation_last_60_min` |
| Niederschlag nächste 60 min | `sensor.<name>_precipitation_next_1h` | `sensor.<name>_precipitation_next_60_min` |
| Niederschlag nächste 60–120 min | `sensor.<name>_precipitation_next_1_2h` | `sensor.<name>_precipitation_next_60_120_min` |
| Maximaler Stundenniederschlag nächste 120 min | `sensor.<name>_peak_hourly_precipitation_next_2h` | `sensor.<name>_peak_hourly_precipitation_next_120_min` |
| Spitzenintensität nächste 60 min | `sensor.<name>_peak_intensity_next_1h` | `sensor.<name>_peak_intensity_next_60_min` |
| Spitzenintensität nächste 60–120 min | `sensor.<name>_peak_intensity_next_1_2h` | `sensor.<name>_peak_intensity_next_60_120_min` |
| Niederschlagsart aktuell | `sensor.<name>_precipitation_type` | `sensor.<name>_precipitation_type_now` |
| Niederschlag vorige Stunde | `sensor.<name>_precipitation_last_1h` | `sensor.<name>_precipitation_previous_hour` |
| Niederschlag gesamt | `sensor.<name>_precipitation_total_hourly` | `sensor.<name>_precipitation_total` |

Die IDs sind in jeder Sprache gleich, denn Home Assistant bildet sie aus den
englischen Namen. Alle anderen Entitäten haben ihre Namen und ihre IDs
behalten.

Wenn du die neuen IDs auch bei einer älteren Installation möchtest, benenne
die Entitäten in ihren Einstellungen um (oder nutze **Entitäts-IDs neu
erstellen** auf der Geräteseite) und passe deine Automationen, Skripte und
Dashboards entsprechend an. Keine neue ID wurde von einer älteren Version an
eine andere Entität vergeben, es gibt also keine Konflikte.

### Neue Entitäten {#new-entities}

- **Niederschlagsintensität aktuell** (mm/h): die aktuelle Regenrate. Siehe
  [RADVOR RV](../entities/radvor-rv.md#precipitation-intensity-now).
- **Niederschlag nächste 120 min** (mm): die Vorhersagesumme für die ganzen
  zwei Stunden. Siehe
  [RADVOR RS](../entities/radvor-rs.md#precipitation-next-120-min).
- **Spitzenintensität nächste 120 min** (mm/h): die stärkste Rate in den
  nächsten zwei Stunden. Siehe
  [RADVOR RV](../entities/radvor-rv.md#peak-intensities).
- **Regenereignisse**, einzuschalten mit der Option
  *Sensor „Regenereignisse“ hinzufügen*. Siehe
  [Regenereignisse](../entities/rain-events.md).
- **Regenwarnungen**: deine eigenen Warnungen, etwa „Wäsche, 60 Minuten
  vorher“, hinzugefügt mit **Regenwarnung hinzufügen** am Eintrag des
  Standorts. Sie brauchen Home Assistant 2025.4 oder neuer. Siehe
  [Regenwarnungen](../entities/rain-warnings.md).

### Niederschlag vorige Stunde ist eine volle Stunde {#precipitation-previous-hour-is-a-clock-hour}

`Niederschlag vorige Stunde` (früher *Precipitation last 1h*) war bisher die
Stunde bis :50. Jetzt ist es die letzte volle Stunde, etwa 11:00–12:00, die zu
den Stundenstatistiken von Home Assistant passt. Der Wert kommt etwa
27 Minuten nach der vollen Stunde.

`Niederschlag gesamt` wechselt mit auf volle Stunden. Eine aus einer älteren
Version übernommene Summe wechselt bei ihrer ersten Aktualisierung und lässt
dabei die 10 Minuten dazwischen einmal aus, statt 50 Minuten doppelt zu
zählen. Siehe [ADR 0002](/development/adr/0002-rw-reads-the-clock-hour).

### Zeitraum ohne Niederschlag: Wahl der Quelle {#timespan-without-precipitation-choice-of-source}

Die neue Option *Gemessen mit* wählt zwischen Radar und Regenmessern (der
angeeichten Stunde des DWD, RW) und nur Radar (`Niederschlag letzte 60 min`, RS).
Neue Installationen nutzen RW; **bestehende Installationen behalten RS**, ein
Update ändert also nichts. Wenn du RW bevorzugst, stelle es in den Optionen
um; der Zähler behält dabei seinen Wert. Siehe
[Zeitraum ohne Niederschlag](../entities/dry-streak.md).

### Niederschlag gesamt täglich bei neuen Installationen deaktiviert {#precipitation-total-daily-disabled-on-new-installs}

`Niederschlag gesamt täglich` zählt den Regen jedes Tages in den Statistiken
erst am Folgetag, deshalb ist der Sensor bei neuen Installationen
deaktiviert; `Niederschlag gesamt` ist der, den du verwenden solltest.
**Installationen, die ihn schon hatten, behalten ihn aktiviert.** Siehe
[Laufende Summen](../entities/totals.md#precipitation-total-daily).
