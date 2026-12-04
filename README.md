# Voxel Clone

Voxel Clone ist ein Survival-Spiel mit Ursina. In einer Welt aus Blöcken erkundest du Dörfer und Höhlen, handelst mit Dorfbewohnern und suchst mit Enderaugen nach dem Portal zum Enderdrachen. [Zur Projektseite](https://ursina-demos.github.io/minecraft/)

## Einblick in die Spielmechanik

Hier liegen vier Python-Module aus dem Spiel. Sie laufen ab Python 3.10 mit der Standardbibliothek.

| Modul | Aufgabe |
| --- | --- |
| [end_portals.py](end_portals.py) | Prüft, ob alle zwölf Portalrahmen gefüllt und zum Zentrum ausgerichtet sind. Berechnet die Flugbahn eines geworfenen Enderauges. |
| [rivers.py](rivers.py) | Berechnet Flussläufe zwischen vorgegebenen Punkten und führt sie um geschützte Geländebereiche herum. |
| [villager_reputation.py](villager_reputation.py) | Verwaltet Verletzungen, Erholung und Preisaufschläge beim Handel mit Dorfbewohnern. |
| [explosives.py](explosives.py) | Simuliert die Bewegung und Zündzeit von TNT und löst Kettenreaktionen in der Spielwelt aus. |

Ein Enderauge steigt beim Wurf in Richtung einer weit entfernten Festung auf. Diesen ersten Zielpunkt kannst du nach dem Klonen im Projektordner berechnen.

```sh
python3 -c 'from end_portals import searching_eye_target; print(searching_eye_target((0, 64, 0), (100, 32, 0)))'
```

Das Ergebnis ist `(12.0, 72.0, 0.0)`.

## Steuerung im Spiel

Mit **WASD** bewegst du dich, mit den **Pfeiltasten** drehst du die Kamera. Die **Leertaste** lässt dich springen. **Entf** oder **Rückschritt** baut Blöcke ab oder greift an. **Eingabe** platziert Blöcke und benutzt Gegenstände.

Die aktuelle Veröffentlichung umfasst die vier Spielmodule und die Projektseite. Der vollständige Browser-Build und die iOS-App sind derzeit nur lokal verfügbar.
