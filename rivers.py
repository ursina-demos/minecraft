"""Bounded, deterministic river routing around protected terrain features.

Routes share caller-provided boundary anchors.  All decisions use world
coordinates, and the terrain callback must return the uncarved base height.
Obstacle radii already include the river, its banks and any desired margin.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
import heapq
import math

RIVER_LANE_SPACING = 512
RIVER_LANE_OFFSET = -96
RIVER_SEGMENT_LENGTH = 256
RIVER_GRID_STEP = 8
RIVER_MAX_OFFSET = 384
RIVER_ROUTE_OVERSHOOT = 192
RIVER_BANK_WIDTH = 12
RIVER_HALF_WIDTH_MIN = 3.5
RIVER_HALF_WIDTH_MAX = 5.5
_FIRST_CORRIDOR_WIDTH = 144
_SEA_LEVEL = 17
_EPSILON = 1.0e-9

Point = tuple[float, float]
Obstacle = tuple[float, float, float]
HeightGetter = Callable[[int, int], float]
PreferredCenter = float | Callable[[float], float]


def point_segment_distance_squared(point: Point, start: Point, end: Point) -> float:
    """Squared horizontal distance to a closed world-coordinate segment."""

    dx, dz = end[0] - start[0], end[1] - start[1]
    denominator = dx * dx + dz * dz
    if denominator <= _EPSILON:
        return (point[0] - start[0]) ** 2 + (point[1] - start[1]) ** 2
    fraction = max(0.0, min(1.0, (
        (point[0] - start[0]) * dx + (point[1] - start[1]) * dz
    ) / denominator))
    return ((point[0] - start[0] - fraction * dx) ** 2
            + (point[1] - start[1] - fraction * dz) ** 2)


def _segment_clear(start: Point, end: Point, obstacles: tuple[Obstacle, ...]) -> bool:
    min_x, max_x = min(start[0], end[0]), max(start[0], end[0])
    min_z, max_z = min(start[1], end[1]), max(start[1], end[1])
    for cx, cz, radius in obstacles:
        if (cx + radius < min_x or cx - radius > max_x
                or cz + radius < min_z or cz - radius > max_z):
            continue
        if point_segment_distance_squared((cx, cz), start, end) < radius * radius - _EPSILON:
            return False
    return True


def _simplify_collinear(points: list[Point]) -> list[Point]:
    result: list[Point] = []
    for point in points:
        if result and point == result[-1]:
            continue
        while len(result) >= 2:
            a, b = result[-2:]
            cross = ((b[0] - a[0]) * (point[1] - b[1])
                     - (b[1] - a[1]) * (point[0] - b[0]))
            dot = ((b[0] - a[0]) * (point[0] - b[0])
                   + (b[1] - a[1]) * (point[1] - b[1]))
            if abs(cross) > _EPSILON or dot < 0.0:
                break
            result.pop()
        result.append(point)
    return result


def _smooth_route(points: list[Point], obstacles: tuple[Obstacle, ...]) -> tuple[Point, ...]:
    """Two endpoint-locked Chaikin passes, retaining any unsafe corner."""

    points = _simplify_collinear(points)
    for _iteration in range(2):
        if len(points) <= 2:
            break
        result = [points[0]]
        for start, end in zip(points, points[1:]):
            first = (.75 * start[0] + .25 * end[0], .75 * start[1] + .25 * end[1])
            second = (.25 * start[0] + .75 * end[0], .25 * start[1] + .75 * end[1])
            if not _segment_clear(result[-1], first, obstacles):
                # The two shortened edges would cut across this protected
                # corner.  Retain the original safe vertex instead.
                result.append(start)
            result.extend((first, second))
        result.append(points[-1])
        points = _simplify_collinear(result)
    return tuple(points)


def build_river_route(
    start: Point,
    end: Point,
    obstacles: Iterable[Obstacle],
    height_at: HeightGetter,
    preferred_x: PreferredCenter,
    *,
    seed: int = 0,
) -> tuple[Point, ...] | None:
    """Find one safe river centerline, preserving its exact boundary anchors.

    Eight-neighbor A* tries lateral corridors of 144, 224 and finally 384
    blocks, with 192 blocks past each endpoint to go around boundary features.
    Low terrain and the supplied preferred centerline are cheaper.  Every
    actual edge is checked against complete inflated obstacle circles, and
    diagonal moves also require both orthogonal grid neighbors to be clear.
    The bounded search returns ``None`` if all corridors are blocked; callers
    must choose another complete route rather than carving through a feature.

    ``preferred_x`` may be a constant lane center or a deterministic function
    of world Z.  It must be stable across neighboring segment requests.  No
    terrain generation, random state or chunk state is read by this module.
    """

    start = float(start[0]), float(start[1])
    end = float(end[0]), float(end[1])
    if not all(math.isfinite(value) for point in (start, end) for value in point):
        raise ValueError("River anchors must be finite")
    circles = tuple(sorted((float(cx), float(cz), float(radius))
                           for cx, cz, radius in obstacles))
    if any(not all(math.isfinite(value) for value in obstacle)
           or obstacle[2] < 0 for obstacle in circles):
        raise ValueError("River obstacle circles must be finite with nonnegative radii")
    if not _segment_clear(start, start, circles) or not _segment_clear(end, end, circles):
        return None
    if start == end:
        return (start,)
    if abs(end[1] - start[1]) > RIVER_SEGMENT_LENGTH + _EPSILON:
        raise ValueError("River routes must fit within one 256-block segment")
    if end[1] < start[1]:
        reverse = build_river_route(end, start, circles, height_at, preferred_x, seed=seed)
        return None if reverse is None else tuple(reversed(reverse))
    if start[1] == end[1]:
        return (start, end) if _segment_clear(start, end, circles) else None

    center_at = preferred_x if callable(preferred_x) else lambda _z: float(preferred_x)
    min_z = start[1] - RIVER_ROUTE_OVERSHOOT
    max_z = end[1] + RIVER_ROUTE_OVERSHOOT
    z_rows = [min_z + row * RIVER_GRID_STEP
              for row in range(math.ceil((max_z - min_z) / RIVER_GRID_STEP))]
    z_rows.append(max_z)
    centers = [float(center_at(z)) for z in z_rows]
    if not all(math.isfinite(center) for center in centers):
        raise ValueError("River preferred centers must be finite")
    heights: dict[Point, float] = {}

    for corridor_width in (_FIRST_CORRIDOR_WIDTH, 224, RIVER_MAX_OFFSET):
        route = _find_route(start, end, circles, height_at, centers,
                            z_rows, corridor_width, heights, int(seed))
        if route is not None:
            return _smooth_route(route, circles)
    return None


def _find_route(start, end, obstacles, height_at, centers, z_rows,
                corridor_width, heights, seed):
    """One bounded A* attempt; the wider retry shares cached base heights."""

    step = RIVER_GRID_STEP
    min_column = math.ceil((min(centers) - corridor_width) / step)
    max_column = math.floor((max(centers) + corridor_width) / step)
    last_row = len(z_rows) - 1
    source, target = (min_column - 2, -1), (max_column + 2, -2)
    coordinates = {source: start, target: end}
    walkable = {source: True, target: True}
    useful_obstacles = tuple(
        obstacle for obstacle in obstacles
        if (obstacle[0] + obstacle[2] >= min(min_column * step, start[0], end[0])
            and obstacle[0] - obstacle[2] <= max(max_column * step, start[0], end[0])
            and obstacle[1] + obstacle[2] >= z_rows[0]
            and obstacle[1] - obstacle[2] <= z_rows[-1])
    )

    def valid(node):
        if node in walkable:
            return walkable[node]
        column, row = node
        if (not min_column <= column <= max_column or not 0 <= row <= last_row
                or abs(column * step - centers[row]) > corridor_width + _EPSILON):
            return False
        point = float(column * step), z_rows[row]
        coordinates[node] = point
        walkable[node] = _segment_clear(point, point, useful_obstacles)
        return walkable[node]

    def anchor_neighbors(point):
        closest_column = math.floor(point[0] / step)
        closest_row = min(range(len(z_rows)), key=lambda row: abs(z_rows[row] - point[1]))
        return tuple((column, row)
                     for row in range(max(0, closest_row - 1), min(last_row, closest_row + 1) + 1)
                     for column in range(closest_column - 1, closest_column + 3)
                     if valid((column, row))
                     and math.dist(point, coordinates[(column, row)]) <= step * 2 + _EPSILON)

    source_neighbors = anchor_neighbors(start)
    target_neighbors = anchor_neighbors(end)
    target_row = min(range(len(z_rows)), key=lambda row: abs(z_rows[row] - end[1]))
    if not source_neighbors or not target_neighbors:
        return None

    def neighbors(node):
        if node == source:
            return source_neighbors
        if node == target:
            return target_neighbors
        column, row = node
        result = []
        for dx, dz in ((0, 1), (-1, 1), (1, 1), (-1, 0), (1, 0),
                       (-1, -1), (1, -1), (0, -1)):
            candidate = column + dx, row + dz
            if not valid(candidate):
                continue
            if dx and dz and (not valid((column + dx, row))
                              or not valid((column, row + dz))):
                continue
            result.append(candidate)
        if node in target_neighbors:
            result.append(target)
        return result

    def preference(node):
        point = coordinates[node]
        if point not in heights:
            value = float(height_at(math.floor(point[0]), math.floor(point[1])))
            heights[point] = value if math.isfinite(value) else _SEA_LEVEL
        row = target_row if node == target else max(0, node[1])
        return (1.0 + max(0.0, heights[point] - _SEA_LEVEL) * .025
                + abs(point[0] - centers[row]) * .008)

    def tie(node):
        return ((node[0] * 73856093) ^ (node[1] * 19349663) ^ seed) & 0xFFFFFFFF

    costs = {source: 0.0}
    previous = {}
    frontier = [(math.dist(start, end), 0.0, tie(source), source)]
    while frontier:
        _estimate, cost, _tie, current = heapq.heappop(frontier)
        if cost > costs.get(current, math.inf) + _EPSILON:
            continue
        if current == target:
            route = [coordinates[target]]
            while current != source:
                current = previous[current]
                route.append(coordinates[current])
            route.reverse()
            return route
        current_point = coordinates[current]
        for neighbor in neighbors(current):
            point = coordinates[neighbor]
            if not _segment_clear(current_point, point, useful_obstacles):
                continue
            distance = math.dist(current_point, point)
            # Small backward penalty permits the necessary detours around a
            # cluster while favoring a river which advances along its lane.
            backwards = .1 if point[1] < current_point[1] else 0.0
            candidate_cost = cost + distance * (preference(neighbor) + backwards)
            if candidate_cost >= costs.get(neighbor, math.inf) - _EPSILON:
                continue
            costs[neighbor] = candidate_cost
            previous[neighbor] = current
            heapq.heappush(frontier, (
                candidate_cost + math.dist(point, end), candidate_cost,
                tie(neighbor), neighbor,
            ))
    return None
