"""CPU geometry for selecting characters riding in boats.

Seated targeting uses the same transformed model vertices as rendering, so
lowering a tall passenger cannot leave its clickable bounds above its head.
"""

from __future__ import annotations

from functools import lru_cache
import math


def _rotate_x(point, pivot, angle):
    x, y, z = (point[i] - pivot[i] for i in range(3))
    c, s = math.cos(angle), math.sin(angle)
    return pivot[0]+x, pivot[1]+c*y-s*z, pivot[2]+s*y+c*z


def _rotate_y(point, pivot, angle):
    x, y, z = (point[i] - pivot[i] for i in range(3))
    c, s = math.cos(angle), math.sin(angle)
    return pivot[0]+c*x+s*z, pivot[1]+y, pivot[2]-s*x+c*z


def _rotate_z(point, pivot, angle):
    x, y, z = (point[i] - pivot[i] for i in range(3))
    c, s = math.cos(angle), math.sin(angle)
    return pivot[0]+c*x-s*y, pivot[1]+s*x+c*y, pivot[2]+z


@lru_cache(maxsize=64)
def seat_lower(species: str) -> float:
    """Mean hip height for bipeds, zero for other passengers."""
    from minecraft_mob_models import bake_mob_model
    model = bake_mob_model(str(species))
    pivots = [cube.animation_pivot[1] for cube in model.cubes
              if round(cube.animation_role) in (4, 5, 34, 35)]
    return sum(pivots) / len(pivots) if pivots else 0.0


def seated_pose_point(point, pivot, role, lower, *, carrying_block=False):
    """Rotate around the hip or shoulder and lower the passenger onto the seat."""
    role = int(round(role))
    x_angle = y_angle = z_angle = 0.0
    if 34 <= role <= 37:
        # This rig has a dedicated lower leg. Fold it back across the rear bench.
        side = -1.0 if role % 2 == 0 else 1.0
        pitch = -1.62 + side * .06
        yaw = -side * .23
        point = _rotate_y(_rotate_x(point, pivot, pitch), pivot, yaw)
        if role >= 36:
            knee = (pivot[0], pivot[1] - .70, pivot[2])
            knee = _rotate_y(_rotate_x(knee, pivot, pitch), pivot, yaw)
            point = _rotate_y(point, knee, side * 2.71)
        return point[0], point[1] - float(lower), point[2]
    if role in (4, 5):
        side = -1.0 if role == 4 else 1.0
        x_angle, y_angle = -1.08, side * 0.16
    elif role in (2, 3):
        x_angle = -1.15 if float(lower) > 1.2 else -0.75
        if carrying_block:
            z_angle = -0.12 if role == 2 else 0.12
    p = tuple(point)
    for angle, rotate in ((x_angle, _rotate_x), (y_angle, _rotate_y), (z_angle, _rotate_z)):
        if abs(angle) > .00001:
            p = rotate(p, pivot, angle)
    return p[0], p[1]-float(lower), p[2]


@lru_cache(maxsize=128)
def seated_model_bounds(species: str, *, carrying_block=False):
    """Local AABB after seating; apply the actor's existing scale and yaw next."""
    from minecraft_mob_models import bake_mob_model
    model = bake_mob_model(str(species))
    lower = seat_lower(str(species))
    points = [seated_pose_point(point, cube.animation_pivot, cube.animation_role, lower,
                                carrying_block=bool(carrying_block))
              for cube in model.cubes for face in cube.faces for point in face.vertices]
    return (tuple(min(point[axis] for point in points) for axis in range(3)),
            tuple(max(point[axis] for point in points) for axis in range(3)))
