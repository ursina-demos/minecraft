"""Validated exact player location for an optional survival-save extension."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import math


DIMENSIONS = frozenset(('overworld', 'nether', 'end'))


def _number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f'{name} must be a number')
    try:
        result = float(value)
    except OverflowError as exc:
        raise ValueError(f'{name} is outside the finite coordinate range') from exc
    if not math.isfinite(result) or not -(2**31) <= result <= 2**31 - 1:
        raise ValueError(f'{name} is outside the finite coordinate range')
    return result


def _position(value: object) -> tuple[float, float, float]:
    if not isinstance(value, (tuple, list)) or len(value) != 3:
        raise ValueError('Player position must contain three coordinates')
    return tuple(_number(part, 'Player coordinate') for part in value)


@dataclass(frozen=True, slots=True)
class PlayerSession:
    dimension: str
    position: tuple[float, float, float]
    yaw: float = 0.0
    pitch: float = 0.0
    overworld_return: tuple[float, float, float] | None = None
    sneaking: bool = False
    pending_respawn: bool = False
    respawn_bed: tuple[float, float, float] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.dimension, str) or self.dimension not in DIMENSIONS:
            raise ValueError('Unknown player dimension')
        object.__setattr__(self, 'position', _position(self.position))
        object.__setattr__(self, 'yaw', _number(self.yaw, 'Player yaw') % 360.0)
        pitch = _number(self.pitch, 'Player pitch')
        if not -89.0 <= pitch <= 89.0:
            raise ValueError('Player pitch must be between -89 and 89 degrees')
        object.__setattr__(self, 'pitch', pitch)
        if self.overworld_return is not None:
            object.__setattr__(self, 'overworld_return', _position(self.overworld_return))
        if not isinstance(self.sneaking, bool) or not isinstance(self.pending_respawn, bool):
            raise ValueError('Player pose and respawn flags must be booleans')
        if self.respawn_bed is not None:
            if not self.pending_respawn:
                raise ValueError('A pending bed requires pending respawn')
            object.__setattr__(self, 'respawn_bed', _position(self.respawn_bed))

    def document(self) -> dict[str, object]:
        result = dict(dimension=self.dimension, position=list(self.position),
                      yaw=self.yaw, pitch=self.pitch)
        if self.overworld_return is not None:
            result['overworld_return'] = list(self.overworld_return)
        if self.sneaking:
            result['sneaking'] = True
        if self.pending_respawn:
            result['pending_respawn'] = {
                'bed_position': None if self.respawn_bed is None else list(self.respawn_bed)}
        return result


def normalize_player_session(value: object | None) -> PlayerSession | None:
    if value is None or isinstance(value, PlayerSession):
        return value
    required = {'dimension', 'position', 'yaw', 'pitch'}
    if (not isinstance(value, Mapping)
            or not required <= set(value) <= required | {'overworld_return', 'sneaking', 'pending_respawn'}):
        raise ValueError('Player session contains unexpected or missing fields')
    respawn = value.get('pending_respawn')
    if 'pending_respawn' in value and (
            not isinstance(respawn, Mapping) or set(respawn) != {'bed_position'}):
        raise ValueError('Pending respawn must contain a bed position or null')
    return PlayerSession(value['dimension'], value['position'], value['yaw'],
                         value['pitch'], value.get('overworld_return'),
                         value.get('sneaking', False), respawn is not None,
                         None if respawn is None else respawn['bed_position'])


def capture_player_session(world: object, player: object) -> PlayerSession | None:
    """Keep old lightweight integrations working when no player exists."""
    if not all(hasattr(player, name) for name in ('x', 'y', 'z')):
        return None
    pending = getattr(world, '_pending_player_respawn', None)
    return PlayerSession(
        str(getattr(world, 'dimension', 'overworld')),
        tuple(float(getattr(player, axis)) for axis in ('x', 'y', 'z')),
        float(getattr(player, 'rotation_y', 0.0)),
        float(getattr(player, 'pitch', 0.0)),
        getattr(world, '_last_overworld_return', None),
        bool(getattr(player, 'is_sneaking', False)),
        pending is not None,
        None if pending is None else pending.bed_position,
    )
