# 0016 — Die Einrichtung wartet höchstens 8 Sekunden auf die ersten Downloads

Status: angenommen (2027.1.0)

## Kontext {#context}

Die Einrichtung lud jedes Produkt einmal herunter, alle parallel, und wartete
auf alle. Der Start von Home Assistant wartet auf die Einrichtung, sodass der
langsamste Download bestimmte, wie lange alles andere warten musste. Das ist
meist RV, das einzige Produkt, das sein ganzes Archiv braucht (3,5-17,5 MB).

[#163](https://github.com/Hoffmann77/ha-dwd-precipitation/issues/163) berichtet,
was das bei einer langsamen Verbindung zu DWD OpenData kostet: 36 s für ein
RV-Archiv von 11,6 MB und eine Einrichtung von 157 s, die das ganze System
aufhielt. Jedes andere Produkt war nach 6 s da. Eine Grenze gab es nicht: Eine
Anfrage wird erst nach 30 s ganz ohne Daten aufgegeben und dann noch einmal
von vorn begonnen.

## Entscheidung {#decision}

- Jede erste Aktualisierung läuft als Hintergrundaufgabe des
  Konfigurationseintrags. Die Einrichtung wartet `FIRST_REFRESH_WAIT`, 8 s, auf
  sie, und nicht länger, als sie brauchen.
- **Ein Download, der dann noch läuft, wird nicht abgebrochen.** Er geht
  weiter, und sein Coordinator veröffentlicht die Daten wie jede spätere
  Veröffentlichung. Die Entitäten gibt es von Anfang an; bis dahin sind sie
  nicht verfügbar. Wird der Eintrag entladen, bricht das den Download ab.
- Der Eintrag ist nur dann „nicht bereit“, wenn jedes Produkt *fehlgeschlagen*
  ist. Eines, das noch lädt, ist nicht fehlgeschlagen und steht nicht in der
  Warnung über Produkte, die der DWD nicht geliefert hat.
- 8 s reichen auf der gemeldeten Verbindung für alles außer RV und liegen
  unter den 10 s, ab denen Home Assistant vor einer langsamen Integration
  warnt.
- **Keine Option.** Bei einer schnellen Verbindung würde sie nichts ändern.
  Bei einer langsamen brächte das Ausschalten nur die Verzögerung zurück.
- Was beim Start eine erste Veröffentlichung braucht, kommt damit zurecht, dass
  sie später kommt. Die Regenereignisse und der stündliche Verlauf hören schon
  vor der ersten Aktualisierung zu, und die Summen zählen eine
  Veröffentlichung, wann immer sie kommt. Ein wiederhergestellter
  Trockenzähler hat seine Lückenprüfung
  ([0011](0011-dry-streak-gaps-checked-against-rw.md)). Bei einem neuen, dessen
  Beginn auf RW und SF beruht, rückt der Beginn zurück, sobald sie da sind,
  außer es hat seitdem geregnet.

## Verworfene Alternativen {#alternatives-turned-down}

- **Gar nicht warten.** Der Start würde nie aufgehalten, aber jeder Sensor wäre
  nach jedem Neustart kurz nicht verfügbar, auch bei einer schnellen
  Verbindung, und Automatisierungen können darauf reagieren. Die Einrichtung
  könnte auch nicht erkennen, dass der DWD nicht erreichbar ist; genau dann
  soll Home Assistant den Eintrag erneut versuchen.
- **RV immer auf später verschieben**, wie es das Issue vorschlägt. Das nähme
  allen nach jedem Start für etwa eine Minute die Sensoren von RV.
- **Eine Zeitgrenze, die den Download abbricht** (`asyncio.wait_for`). Der
  nächste Versuch finge denselben langsamen Download von vorn an.
