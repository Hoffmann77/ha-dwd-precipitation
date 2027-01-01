# 0015 — Verpasste Veröffentlichungen teilen sich eine Nachholliste, und eine fehlende Datei hält den Rest nicht auf

Status: angenommen (2027.1.0)

## Kontext {#context}

Drei Funktionen holen Veröffentlichungen nach, die verpasst wurden, während
Home Assistant aus war oder der DWD ausfiel: die laufende Summe, die
Lückenprüfung des Trockenzählers
([0011](0011-dry-streak-gaps-checked-against-rw.md)) und der stündliche
Verlauf ([0014](0014-rain-history-is-kept-not-fetched.md)). Jede hatte dafür
ihre eigene Schleife, und die drei hatten sich auseinanderentwickelt:

- Die Summe begann mit der ältesten und versuchte jede Veröffentlichung, was
  auch immer fehlschlug. War der DWD nicht erreichbar, waren das bis zu 47
  fehlschlagende Anfragen, und mit jeder neuen Stunde wieder.
- Der Trockenzähler und der Verlauf begannen mit der neuesten und hörten beim
  ersten Fehler auf. Ein Ausfall kostete sie eine Anfrage, aber eine einzige
  Stunde, die der DWD nie veröffentlicht hat, hielt jede Runde an derselben
  Stelle an: Die Stunden davor wurden nicht abgerufen, bis sie zu alt waren,
  und Regen in ihnen setzte den Trockenzähler nie zurück.

## Entscheidung {#decision}

- Ein `ReleaseBacklog` hält fest, was gebraucht wird, und führt die Runden
  aus: eine zur Zeit, die neueste zuerst, und eine Veröffentlichung verlässt
  die Liste erst, wenn sie abgerufen ist. Seine Nutzer sagen, was sie
  brauchen, übernehmen das Abgerufene und speichern die Liste, wenn sie es
  müssen. Die Summe hängt nicht von der Reihenfolge ab.
- **Was fehlgeschlagen ist, entscheidet, wie es weitergeht** (`is_outage`).
  Ein 404 oder 410 oder eine Datei, die ankam, aber nicht gelesen werden
  konnte, ist ein Problem dieser einen Datei: Sie wird übersprungen, und die
  Runde geht weiter. Ein Verbindungsfehler, eine Zeitüberschreitung oder ein
  anderer HTTP-Fehler bedeutet, dass der DWD gerade nicht liefert, und beendet
  die Runde.
- Nach einer übersprungenen Veröffentlichung wird erst wieder gefragt, wenn
  eine neuere fällig ist, nicht mit jeder Runde: Der Trockenzähler startet mit
  RS als Quelle alle 5 Minuten eine. Ausgenommen ist die neueste fällige, denn
  ein 404 heißt bei ihr meist nur, dass sie sich verspätet.
- Das Auffüllen der Regenereignisse behält seine eigene Schleife. Es teilt ein
  Zeitbudget auf drei Arten von Daten in fester Reihenfolge auf, und seine
  Schritte verlassen das Zeitfenster innerhalb von ein bis zwei Stunden,
  sodass ein fehlender nicht lange blockieren kann.

## Verworfene Alternativen {#alternatives-turned-down}

- **Bei allen dreien beim ersten Fehler aufhören**, die neueste zuerst. Am
  einfachsten und eine Anfrage pro Ausfall, aber die Summe verlöre dann den
  Regen jeder Stunde vor einer, die der DWD nie veröffentlicht hat.
- **Bei allen dreien alles versuchen**, wie es die Summe tat. Richtig, aber es
  wiederholt während eines Ausfalls Dutzende Anfragen, von denen jede eine
  halbe Minute bis zur Zeitüberschreitung brauchen kann.
- **Eine Veröffentlichung nach einer Anzahl von 404 aufgeben.** Der DWD
  veröffentlicht nach einem eigenen Ausfall durchaus Stunden später; einmal pro
  Stunde zu fragen, bis die Datei zu alt ist, kostet höchstens 47 kleine
  Anfragen.
