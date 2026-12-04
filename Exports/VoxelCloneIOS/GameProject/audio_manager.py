"""Synthesized music and positional effects for the voxel world."""

from __future__ import annotations

import math
import os
import random
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterable, Iterator

from ursina import Audio, Entity, time

from settings import (
    END_DRAGON_MUSIC_PATH,
    END_MUSIC_PATH,
    MUSIC_VOLUME,
    SOUND_EFFECT_PATHS,
    AUDIO_DIR,
    NETHER_MUSIC_PATH,
    OVERWORLD_MUSIC_PATH,
)

if TYPE_CHECKING:
    from world import VoxelWorld


# Ursina's Audio entity uses a regular Panda ``AudioManager`` rather than an
# ``Audio3DManager``.  Moving the Entity therefore does not attenuate the
# underlying AudioSound.  Keep one explicit linear curve here so every caller
# that supplies a world position gets predictable Minecraft-scale falloff.
# The near plateau avoids sharp changes while a mob is in melee range; sounds
# at or beyond the far distance are silent.
SPATIAL_EFFECT_NEAR_DISTANCE = 2.0
SPATIAL_EFFECT_FAR_DISTANCE = 32.0

# Lava uses the same pooled one-shot path as every other effect.  The long
# ambient sample is retriggered just after it ends, while the short pop is
# independently scattered between it.  Sampling the world only when either
# timer expires keeps the hot path independent of the amount of loaded lava.
LAVA_AMBIENT_INITIAL_DELAY = 0.5
LAVA_POP_INITIAL_DELAY = 1.75
LAVA_AMBIENT_INTERVAL = (8.5, 13.0)
LAVA_POP_INTERVAL = (2.0, 5.5)
LAVA_SOUND_RETRY_INTERVAL = 1.0
# The shared distance curve has zero gain at exactly 32 blocks.  Keep the
# nearest-lava query inside that open interval as well as validating the
# returned source below, so a silent candidate cannot consume a full cadence.
LAVA_SOUND_MAX_DISTANCE = math.nextafter(SPATIAL_EFFECT_FAR_DISTANCE, 0.0)
LAVA_AMBIENT_VOLUME = 0.34
LAVA_POP_VOLUME = 0.42


def _finite_xyz(value: object) -> tuple[float, float, float] | None:
    """Coerce a Vec3/sequence-like value to one finite world position."""

    try:
        raw = (
            getattr(value, "x"),
            getattr(value, "y"),
            getattr(value, "z"),
        )
    except Exception:
        try:
            raw = (value[0], value[1], value[2])  # type: ignore[index]
        except Exception:
            return None
    try:
        result = tuple(float(component) for component in raw)
    except Exception:
        return None
    if len(result) != 3 or not all(math.isfinite(component) for component in result):
        return None
    return result


def spatial_volume_multiplier(
    source: object,
    listener: object,
    *,
    near_distance: float = SPATIAL_EFFECT_NEAR_DISTANCE,
    far_distance: float = SPATIAL_EFFECT_FAR_DISTANCE,
) -> float:
    """Return a clamped linear distance gain for one positional effect.

    Invalid positions deliberately retain full volume so a malformed optional
    position cannot make an otherwise valid gameplay sound disappear.
    """

    source_xyz = _finite_xyz(source)
    listener_xyz = _finite_xyz(listener)
    if source_xyz is None or listener_xyz is None:
        return 1.0
    try:
        near = float(near_distance)
        far = float(far_distance)
    except (TypeError, ValueError):
        near = SPATIAL_EFFECT_NEAR_DISTANCE
        far = SPATIAL_EFFECT_FAR_DISTANCE
    if not math.isfinite(near):
        near = SPATIAL_EFFECT_NEAR_DISTANCE
    if not math.isfinite(far):
        far = SPATIAL_EFFECT_FAR_DISTANCE
    near = max(0.0, near)
    far = max(near + 1e-6, far)
    distance = math.dist(source_xyz, listener_xyz)
    if distance <= near:
        return 1.0
    if distance >= far:
        return 0.0
    return max(0.0, min(1.0, (far - distance) / (far - near)))


def _music_configuration() -> tuple[dict[str, Path], dict[str, str]]:
    tracks = {
        "overworld": OVERWORLD_MUSIC_PATH, "nether": NETHER_MUSIC_PATH,
        "end": END_MUSIC_PATH, "dragon": END_DRAGON_MUSIC_PATH,
        "ember": AUDIO_DIR / "ember_ambient.wav", "mist": AUDIO_DIR / "mist_ambient.wav",
    }
    biome_tracks = {
        "Nether Wastes": "ember", "Crimson Forest": "ember",
        "Soul Sand Valley": "mist", "Warped Forest": "mist",
    }
    return tracks, biome_tracks


class _LazyAudioCache(dict[str, Audio | None]):
    """Keep all discoverable keys while decoding only requested clips.

    Normal lookups and value iteration retain the familiar dictionary API.
    Runtime maintenance must use ``loaded_items`` so stopping a clip never
    decodes every other track as a side effect.
    """

    def __init__(
        self,
        keys: Iterable[str],
        load: Callable[[str], Audio],
    ) -> None:
        super().__init__((key, None) for key in keys)
        self._load = load

    def __getitem__(self, key: str) -> Audio:
        clip = super().__getitem__(key)
        if clip is None:
            clip = self._load(key)
            super().__setitem__(key, clip)
        return clip

    def get(self, key: str, default=None):
        return self[key] if key in self else default

    def values(self) -> Iterator[Audio]:
        return (self[key] for key in self)

    def items(self) -> Iterator[tuple[str, Audio]]:
        return ((key, self[key]) for key in self)

    def loaded_items(self) -> tuple[tuple[str, Audio], ...]:
        return tuple(
            (key, clip)
            for key, clip in super().items()
            if clip is not None
        )

    def forget(self, key: str) -> None:
        if key in self:
            super().__setitem__(key, None)


class GameAudio(Entity):
    """Play project-generated audio, decoding it on demand on the mobile runtime."""

    def __init__(self, world: VoxelWorld) -> None:
        super().__init__(name="game_audio", model=None, collider=None)
        self.world = world
        music_paths, self._nether_biome_tracks = _music_configuration()
        self._music_paths = music_paths
        for path in music_paths.values():
            if not path.is_file():
                raise FileNotFoundError(f"Missing music track: {path}")
        self._mobile_audio = (
            sys.platform == "emscripten" or os.environ.get("VOXEL_IOS") == "1"
        )

        def load_music(key: str) -> Audio:
            # Ursina treats strings as asset names to glob below its asset
            # roots. A Path is required for an exact absolute audio clip.
            return Audio(
                music_paths[key], autoplay=False, loop=True,
                volume=float(MUSIC_VOLUME),
            )

        if self._mobile_audio:
            self._music_cache = _LazyAudioCache(music_paths, load_music)
        else:
            self._music_cache = {
                key: load_music(key) for key in music_paths
            }
        self._effect_paths = {key: (path,) for key, path in SOUND_EFFECT_PATHS.items()}
        # Audio(Path) does not retain a public source path in Ursina 8.2, so
        # keep an authoritative side table. This is required to rotate real
        # effect variants without accidentally replaying the first clip.
        self._effect_clip_paths: dict[int, Path] = {}
        self._effect_cache: dict[str, list[Audio]] = {}
        for key, paths in self._effect_paths.items():
            self._effect_cache[key] = (
                [] if self._mobile_audio else [self._create_effect_clip(paths[0])]
            )
        self._effect_variant_cursor: dict[str, int] = {
            key: 0 for key in self._effect_paths
        }
        self._effect_steal_cursor: dict[str, int] = {
            key: 0 for key in self._effect_paths
        }
        # id(Audio) -> (clip, source position, unattenuated caller volume,
        # dimension).  Re-evaluating these short-lived voices in update() keeps
        # their loudness correct while the player moves, without compounding
        # the gain from the previous frame.
        self._spatial_effect_voices: dict[
            int,
            tuple[Audio, tuple[float, float, float], float, str],
        ] = {}
        # A compact event log is useful to smoke-test call sites without an
        # audio device and has negligible cost compared with a decoded clip.
        self.effect_events: list[str] = []
        # Preserve the established public dimension keys used by UI/tests.
        # Mobile aliases must also be lazy, otherwise merely exposing these
        # keys would decode three tracks before the player enters the world.
        self._dimension_music_keys = {
            "overworld": "overworld", "nether": "nether",
        }
        if "end" in self._music_cache:
            self._dimension_music_keys["end"] = "end"
        if self._mobile_audio:
            self.tracks = _LazyAudioCache(
                self._dimension_music_keys,
                lambda dimension: self._music_cache[
                    self._dimension_music_keys[dimension]
                ],
            )
        else:
            self.tracks = {
                dimension: self._music_cache[key]
                for dimension, key in self._dimension_music_keys.items()
            }
        self._active_dimension = ""
        self._active_track_key: str | None = "__uninitialised__"
        self._lava_rng = random.Random()
        self._lava_ambient_remaining = LAVA_AMBIENT_INITIAL_DELAY
        self._lava_pop_remaining = LAVA_POP_INITIAL_DELAY
        self._lava_dimension_revision = int(
            getattr(self.world, "dimension_revision", 0)
        )
        self._sync_track()

    @staticmethod
    def _new_effect_audio(path: Path, *, volume: float = 1.0) -> Audio:
        return Audio(
            path,
            autoplay=False,
            loop=False,
            volume=max(0.0, min(1.0, float(volume))),
        )

    def _create_effect_clip(self, path: Path) -> Audio:
        """Create one pooled voice and remember its actual decoded variant."""

        clip = self._new_effect_audio(path)
        self._effect_clip_paths[id(clip)] = Path(path)
        return clip

    def _listener_world_position(self) -> tuple[float, float, float] | None:
        """Read the live player's ear position at the instant of playback."""

        try:
            player = getattr(self.world, "player", None)
            player_position = _finite_xyz(player)
        except Exception:
            return None
        if player_position is None:
            return None
        try:
            eye_height = float(getattr(player, "eye_height", 0.0))
        except Exception:
            eye_height = 0.0
        if not math.isfinite(eye_height):
            eye_height = 0.0
        return (
            player_position[0],
            player_position[1] + max(0.0, eye_height),
            player_position[2],
        )

    @staticmethod
    def _stop_pooled_clip(clip: Audio) -> None:
        """Stop a stolen voice without destroying the pooled Audio entity."""

        if not GameAudio._stop_clip_safely(clip, destroy=False):
            raise RuntimeError("Audio voice could not be stopped for reuse")

    @staticmethod
    def _stop_clip_safely(clip: Audio, *, destroy: bool) -> bool:
        """Best-effort stop that never lets an audio backend abort gameplay."""

        try:
            clip.stop(destroy=bool(destroy))
            return True
        except TypeError:
            try:
                # Some facades expose ``destroy`` as positional-only. Preserve
                # False before falling back to a legacy zero-argument stub.
                clip.stop(bool(destroy))
                return True
            except TypeError:
                try:
                    clip.stop()
                    return True
                except Exception:
                    return False
            except Exception:
                return False
        except Exception:
            return False

    def _evict_effect_clip(self, failed: Audio) -> None:
        """Stop and remove a defective voice from every runtime side table."""

        for pool in self._effect_cache.values():
            pool[:] = [candidate for candidate in pool if candidate is not failed]
        self._spatial_effect_voices.pop(id(failed), None)
        self._effect_clip_paths.pop(id(failed), None)
        self._stop_clip_safely(failed, destroy=True)

    def _replace_failed_effect_clip(
        self,
        pool: list[Audio],
        failed: Audio,
        path: Path,
    ) -> None:
        """Evict one broken backend voice and preload at most one replacement."""

        self._evict_effect_clip(failed)
        if len(pool) >= 4:
            return
        try:
            replacement = self._create_effect_clip(path)
        except Exception:
            return
        pool.append(replacement)

    @staticmethod
    def _clean_effect_volume(value: object) -> float:
        try:
            result = float(value)
        except (TypeError, ValueError):
            return 0.0
        if not math.isfinite(result):
            return 0.0
        return max(0.0, min(1.0, result))

    def _refresh_spatial_effect_volumes(self) -> None:
        """Update active positional voices against the live player position."""

        voices = getattr(self, "_spatial_effect_voices", None)
        if not voices:
            return
        try:
            listener = self._listener_world_position()
        except Exception:
            listener = None
        try:
            current_dimension = str(getattr(self.world, "dimension", ""))
            dimension_known = True
        except Exception:
            current_dimension = ""
            dimension_known = False
        expired: list[int] = []
        failed: list[Audio] = []
        for identity, (clip, source, base_volume, dimension) in tuple(voices.items()):
            try:
                playing = bool(getattr(clip, "playing", False))
            except Exception:
                failed.append(clip)
                continue
            if not playing:
                expired.append(identity)
                continue
            try:
                if dimension_known and dimension != current_dimension:
                    gain = 0.0
                elif listener is None:
                    # Preserve the last known safe volume until a valid live
                    # listener can be read again.
                    continue
                else:
                    gain = spatial_volume_multiplier(source, listener)
                clip.volume = self._clean_effect_volume(base_volume * gain)
            except Exception:
                # A failed backend property update is cosmetic. Detach this
                # voice and evict it from the pool so it cannot keep playing at
                # a stale untracked volume or fail again every frame.
                failed.append(clip)
        for identity in expired:
            voices.pop(identity, None)
        for clip in failed:
            self._evict_effect_clip(clip)

    @property
    def effect_keys(self) -> frozenset[str]:
        return frozenset(self._effect_paths)

    def play_effect(
        self,
        key: str,
        *,
        position: tuple[float, float, float] | None = None,
        volume: float = 1.0,
    ) -> bool:
        """Play one short effect, manually attenuated from its world position."""

        effect_key = str(key)
        paths = self._effect_paths.get(effect_key)
        if not paths:
            return False
        variant_cursor = self._effect_variant_cursor.get(effect_key, 0)
        variant_index = variant_cursor % len(paths)
        self._effect_variant_cursor[effect_key] = variant_cursor + 1
        path = paths[variant_index]
        pool = self._effect_cache.setdefault(effect_key, [])
        idle_fallback: Audio | None = None
        matching_idle: Audio | None = None
        for candidate in tuple(pool):
            try:
                playing = bool(getattr(candidate, "playing", False))
            except Exception:
                # One poisoned getter must not hide later healthy voices.
                self._evict_effect_clip(candidate)
                continue
            if playing:
                continue
            if idle_fallback is None:
                idle_fallback = candidate
            if self._effect_clip_paths.get(id(candidate)) == path:
                matching_idle = candidate
                break

        clip = matching_idle
        if clip is None and len(pool) < 4:
            try:
                clip = self._create_effect_clip(path)
            except Exception:
                return False
            pool.append(clip)
        elif clip is None:
            # Prefer replacing an idle voice of the wrong variant. Only when
            # every voice is active do we advance the independent steal cursor.
            clip = idle_fallback
            if clip is None:
                steal_cursor = self._effect_steal_cursor.get(effect_key, 0)
                clip = pool[steal_cursor % len(pool)]
                self._effect_steal_cursor[effect_key] = steal_cursor + 1
                try:
                    self._stop_pooled_clip(clip)
                except Exception:
                    self._evict_effect_clip(clip)
                    clip = None
            if clip is not None and self._effect_clip_paths.get(id(clip)) != path:
                self._evict_effect_clip(clip)
                clip = None
            if clip is None:
                try:
                    clip = self._create_effect_clip(path)
                except Exception:
                    return False
                pool.append(clip)
        base_volume = self._clean_effect_volume(volume)
        voices = getattr(self, "_spatial_effect_voices", None)
        if voices is None:
            voices = {}
            self._spatial_effect_voices = voices
        voices.pop(id(clip), None)
        source = _finite_xyz(position) if position is not None else None
        try:
            if source is not None:
                listener = self._listener_world_position()
                gain = (
                    spatial_volume_multiplier(source, listener)
                    if listener is not None
                    else 1.0
                )
                clip.volume = self._clean_effect_volume(base_volume * gain)
                voices[id(clip)] = (
                    clip,
                    source,
                    base_volume,
                    str(getattr(self.world, "dimension", "")),
                )
            else:
                clip.volume = base_volume
            # Do not also assign ``clip.position``. Ursina 8.2's flat
            # AudioManager ignores it, while a future positional implementation
            # could otherwise apply a second attenuation curve here.
            clip.play()
        except Exception:
            # Audio is cosmetic: a device/backend failure must never interrupt
            # mob death, a door toggle, an explosion, or a completed trade.
            voices.pop(id(clip), None)
            self._replace_failed_effect_clip(pool, clip, path)
            return False
        self.effect_events.append(effect_key)
        if len(self.effect_events) > 128:
            del self.effect_events[:-128]
        return True

    def _nether_track_key(self) -> str | None:
        try:
            player = getattr(self.world, "player", None)
            generator = getattr(self.world, "generator", None)
            biome_name_at = getattr(generator, "biome_name_at", None)
        except Exception:
            return "nether"
        if player is None or not callable(biome_name_at):
            return "nether"
        try:
            biome_name = str(
                biome_name_at(math.floor(float(player.x)), math.floor(float(player.z)))
            )
        except Exception:
            return "nether"
        return self._nether_biome_tracks.get(biome_name, "nether")

    def _loaded_music_items(self) -> tuple[tuple[str, Audio], ...]:
        if isinstance(self._music_cache, _LazyAudioCache):
            return self._music_cache.loaded_items()
        return tuple(self._music_cache.items())

    def _release_mobile_music_clip(self, key: str, track: Audio) -> None:
        """Drop both the Audio reference and Panda's decoded-sound cache."""

        self._stop_clip_safely(track, destroy=True)
        try:
            # Ursina entity destruction leaves its AudioSound in ``_clip``.
            # Dropping that reference is required to release WebAudio buffers.
            track.clip = None
        except Exception:
            pass
        try:
            from ursina.audio import Filename, _audio_manager

            uncache = getattr(_audio_manager, "uncache_sound", None)
            if not callable(uncache):
                uncache = getattr(_audio_manager, "uncacheSound", None)
            if callable(uncache):
                uncache(Filename.fromOsSpecific(str(self._music_paths[key].resolve())))
        except Exception:
            # Other Audio facades may expose no cache API. Stop/release still
            # works there, without letting cosmetic cleanup break gameplay.
            pass

    def _release_inactive_mobile_music(self, track_key: str | None) -> None:
        """Retain only the active decoded song on memory-limited runtimes."""

        if not isinstance(self._music_cache, _LazyAudioCache):
            return
        # Public aliases must not keep a destroyed Audio entity alive. Their
        # key mappings remain available and recreate the exact song on demand.
        for dimension in self.tracks:
            self.tracks.forget(dimension)
        for key, track in self._music_cache.loaded_items():
            if key == track_key:
                continue
            self._release_mobile_music_clip(key, track)
            self._music_cache.forget(key)

    def _sync_track(self) -> None:
        try:
            dimension = str(self.world.dimension)
        except Exception:
            return
        if dimension == "overworld":
            track_key = "overworld"
        elif dimension == "nether":
            track_key = self._nether_track_key()
        elif dimension == "end":
            track_key = self._end_track_key()
        else:
            track_key = None
        if dimension == self._active_dimension and track_key == self._active_track_key:
            return
        # Release the previous decoded song before loading the next one; two
        # long WebAudio PCM buffers can otherwise exceed an iOS memory budget.
        self._release_inactive_mobile_music(track_key)
        try:
            active_track = self._music_cache.get(track_key) if track_key is not None else None
        except Exception:
            # A first-use mobile decode/device failure is cosmetic. A later
            # explicit transition can retry without failing each game frame.
            active_track = None
        if dimension == "nether" and active_track is not None:
            if isinstance(self.tracks, _LazyAudioCache):
                self._dimension_music_keys["nether"] = track_key
            self.tracks["nether"] = active_track
        elif dimension == "end" and active_track is not None:
            if isinstance(self.tracks, _LazyAudioCache):
                self._dimension_music_keys["end"] = track_key
            self.tracks["end"] = active_track
        seen: set[int] = set()
        for _, track in self._loaded_music_items():
            identity = id(track)
            if identity in seen:
                continue
            seen.add(identity)
            if track is not active_track:
                # Music is cached for a later dimension/biome return. Ursina's
                # stop() defaults to destroy=True, which would invalidate it.
                self._stop_clip_safely(track, destroy=False)
        if active_track is not None:
            try:
                active_track.volume = float(MUSIC_VOLUME)
                active_track.play()
            except Exception:
                # Music is cosmetic and has no safe alternate source here.
                # Stop without destroying so a later explicit transition may
                # recover, but do not retry every frame in the current state.
                self._stop_clip_safely(active_track, destroy=False)
        self._active_dimension = dimension
        self._active_track_key = track_key

    def _end_track_key(self) -> str | None:
        """Use original boss music near the live fight, End music elsewhere."""

        if "dragon" in self._music_cache:
            try:
                progress = getattr(self.world, "end_progress", {})
                defeated = bool(progress.get("dragon_defeated", False))
                player = getattr(self.world, "player", None)
                x, z = float(player.x), float(player.z)
                if (
                    not defeated
                    and math.isfinite(x)
                    and math.isfinite(z)
                    and math.hypot(x, z) <= 128.0
                ):
                    return "dragon"
            except Exception:
                pass
        return "end" if "end" in self._music_cache else None

    def _next_lava_sound_delay(self, bounds: tuple[float, float]) -> float:
        """Return one bounded delay even if an injected RNG misbehaves."""

        minimum, maximum = map(float, bounds)
        midpoint = (minimum + maximum) * 0.5
        try:
            delay = float(self._lava_rng.uniform(minimum, maximum))
        except Exception:
            delay = midpoint
        if not math.isfinite(delay):
            delay = midpoint
        return max(minimum, min(maximum, delay))

    def _update_lava_sounds(self, delta_time: object) -> None:
        """Occasionally play spatial lava sounds near loaded lava."""

        effect_paths = getattr(self, "_effect_paths", {})
        ambient_available = "lava.ambient" in effect_paths
        pop_available = "lava.pop" in effect_paths
        if not ambient_available and not pop_available:
            return

        try:
            dimension_revision = int(
                getattr(self.world, "dimension_revision", 0)
            )
        except Exception:
            dimension_revision = 0
        seen_revision = getattr(
            self,
            "_lava_dimension_revision",
            dimension_revision,
        )
        if seen_revision != dimension_revision:
            # Never reuse a source selected in the dimension being unloaded.
            self._lava_dimension_revision = dimension_revision
            self._lava_ambient_remaining = LAVA_AMBIENT_INITIAL_DELAY
            self._lava_pop_remaining = LAVA_POP_INITIAL_DELAY
            return

        try:
            dt = float(delta_time)
        except (TypeError, ValueError):
            dt = 0.0
        if not math.isfinite(dt):
            dt = 0.0
        dt = max(0.0, min(0.25, dt))

        try:
            ambient_remaining = float(
                getattr(
                    self,
                    "_lava_ambient_remaining",
                    LAVA_AMBIENT_INITIAL_DELAY,
                )
            )
        except (TypeError, ValueError):
            ambient_remaining = LAVA_AMBIENT_INITIAL_DELAY
        try:
            pop_remaining = float(
                getattr(self, "_lava_pop_remaining", LAVA_POP_INITIAL_DELAY)
            )
        except (TypeError, ValueError):
            pop_remaining = LAVA_POP_INITIAL_DELAY
        if not math.isfinite(ambient_remaining):
            ambient_remaining = LAVA_AMBIENT_INITIAL_DELAY
        if not math.isfinite(pop_remaining):
            pop_remaining = LAVA_POP_INITIAL_DELAY

        if ambient_available:
            ambient_remaining -= dt
            self._lava_ambient_remaining = ambient_remaining
        if pop_available:
            pop_remaining -= dt
            self._lava_pop_remaining = pop_remaining
        ambient_due = ambient_available and ambient_remaining <= 0.0
        pop_due = pop_available and pop_remaining <= 0.0
        if not ambient_due and not pop_due:
            return

        listener = self._listener_world_position()
        query = getattr(self.world, "nearest_loaded_lava_position", None)
        source = None
        if listener is not None and callable(query):
            try:
                source = _finite_xyz(
                    query(
                        listener,
                        max_distance=LAVA_SOUND_MAX_DISTANCE,
                    )
                )
            except Exception:
                source = None
        if (
            source is not None
            and listener is not None
            and spatial_volume_multiplier(source, listener) <= 0.0
        ):
            # Defend against a query implementation that returns an inclusive
            # boundary candidate (or otherwise ignores max_distance).
            source = None
        if source is None:
            # Loaded chunks change as the player moves, so retry soon without
            # performing an expensive query every frame while none qualify.
            if ambient_due:
                self._lava_ambient_remaining = LAVA_SOUND_RETRY_INTERVAL
            if pop_due:
                self._lava_pop_remaining = LAVA_SOUND_RETRY_INTERVAL
            return

        if ambient_due:
            played = False
            try:
                played = bool(
                    self.play_effect(
                        "lava.ambient",
                        position=source,
                        volume=LAVA_AMBIENT_VOLUME,
                    )
                )
            except Exception:
                played = False
            self._lava_ambient_remaining = (
                self._next_lava_sound_delay(LAVA_AMBIENT_INTERVAL)
                if played
                else LAVA_SOUND_RETRY_INTERVAL
            )
        if pop_due:
            played = False
            try:
                played = bool(
                    self.play_effect(
                        "lava.pop",
                        position=source,
                        volume=LAVA_POP_VOLUME,
                    )
                )
            except Exception:
                played = False
            self._lava_pop_remaining = (
                self._next_lava_sound_delay(LAVA_POP_INTERVAL)
                if played
                else LAVA_SOUND_RETRY_INTERVAL
            )

    def update(self) -> None:
        self._sync_track()
        self._refresh_spatial_effect_volumes()
        self._update_lava_sounds(getattr(time, "dt", 0.0))

    def stop_all(self) -> None:
        seen: set[int] = set()
        try:
            for key, track in self._loaded_music_items():
                if id(track) in seen:
                    continue
                seen.add(id(track))
                if isinstance(self._music_cache, _LazyAudioCache):
                    self._release_mobile_music_clip(key, track)
                else:
                    self._stop_clip_safely(track, destroy=True)
            for pool in self._effect_cache.values():
                for clip in tuple(pool):
                    if id(clip) in seen:
                        continue
                    seen.add(id(clip))
                    self._stop_clip_safely(clip, destroy=True)
        finally:
            # Never leave destroyed Audio entities reachable through the pool,
            # even when one backend raises while shutting down.
            self._spatial_effect_voices.clear()
            self._effect_clip_paths.clear()
            self._effect_variant_cursor.clear()
            self._effect_steal_cursor.clear()
            for pool in self._effect_cache.values():
                pool.clear()
            if isinstance(self._music_cache, _LazyAudioCache):
                for key in self._music_cache:
                    self._music_cache.forget(key)
                for dimension in self.tracks:
                    self.tracks.forget(dimension)
            self._active_dimension = ""
            self._active_track_key = None
