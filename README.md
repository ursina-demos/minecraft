# Voxel Clone

Voxel Clone is a survival game built with Ursina. Explore villages and caves, trade with villagers, and follow Eyes of Ender to the portal that leads to the Ender Dragon. [Visit the project page](https://ursina-demos.github.io/minecraft/)

## Inside the game

These four Python modules run on Python 3.10 or later using only the standard library.

| Module | What it does |
| --- | --- |
| [end_portals.py](end_portals.py) | Checks whether all twelve portal frames are filled and face the center. Calculates where a thrown Eye of Ender will fly. |
| [rivers.py](rivers.py) | Routes rivers between waypoints and around protected terrain. |
| [villager_reputation.py](villager_reputation.py) | Tracks harm to villagers, recovery over time, and the resulting changes to trade prices. |
| [explosives.py](explosives.py) | Simulates TNT movement, fuse timers, and chain reactions. |

A thrown Eye of Ender rises as it heads toward a distant stronghold. To calculate its first target point, run this command from the cloned repository.

```sh
python3 -c 'from end_portals import searching_eye_target; print(searching_eye_target((0, 64, 0), (100, 32, 0)))'
```

The result is `(12.0, 72.0, 0.0)`.

## Keyboard controls

Move with **WASD**, look around with the **arrow keys**, and jump with **Space**. Use **Delete** or **Backspace** to mine or attack. Press **Enter** to place a block or use an item.

The public release includes the four modules and the project page. The full browser game and the iOS app are currently available only in the local build.
