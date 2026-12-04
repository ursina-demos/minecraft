"""Launch the Ursina survival sandbox with the desktop profile by default."""

from __future__ import annotations

import ios_runtime

from settings import (
    CAMERA_FOV,
    CHUNK_SIZE_X,
    DATA_BORDER,
    PROFILE,
    SHOW_SKY,
    UNLOAD_DISTANCE,
    VSYNC,
    WINDOW_SIZE,
    WINDOW_TITLE,
    validate_settings,
)


def main() -> None:
    validate_settings()

    # Apply low-level Panda settings before ShowBase opens the window.  The
    # RPi profile keeps multisampling disabled; local biome music and the
    # pooled spatial gameplay effects remain enabled.
    if PROFILE == "rpi":
        from panda3d.core import loadPrcFileData

        loadPrcFileData(
            "voxel-rpi",
            "framebuffer-multisample 0\nmultisamples 0\n",
        )

    # Import graphics objects only after validating pure-Python configuration.
    from ursina import (
        Entity,
        Sky,
        Texture,
        Ursina,
        camera,
        color,
        destroy as destroy_entity,
        time,
        window,
    )

    from atmosphere import AtmosphereManager
    from audio_manager import GameAudio
    from block_types import TNT
    from door_visuals import DoorVisualController
    from end_object_visuals import EndObjectVisualController
    from end_victory import EndVictoryController
    from explosive_visuals import ExplosionVisualController
    from explosives import ExplosionController
    from falling_block_visuals import FallingBlockVisualController
    from first_person_viewmodel import FirstPersonViewModel
    from interaction import VoxelInteraction
    from mob_visuals import MobBurningVisualManager
    from mobs import MobManager
    from player_controller import VoxelPlayer
    from ui import GameUI
    from world import VoxelWorld
    from world_fire_visuals import FireVisualController

    class _ExplosionVisualTicker(Entity):
        """Give non-Entity explosion flashes exactly one frame-update owner."""

        def __init__(self, visuals: ExplosionVisualController) -> None:
            super().__init__(
                name="explosion_visual_ticker",
                model=None,
                collider=None,
            )
            self.visuals = visuals

        def update(self) -> None:
            self.visuals.tick(max(0.0, min(float(time.dt), 0.25)))

    class _WorldFireVisualTicker(Entity):
        """Animate the loaded world's flames without individual fire entities."""

        def __init__(self, world: VoxelWorld, visuals: FireVisualController) -> None:
            super().__init__(name="world_fire_visual_ticker", model=None, collider=None)
            self.world = world
            self.visuals = visuals

        def update(self) -> None:
            self.visuals.update(
                self.world.active_fire_visual_states(),
                max(0.0, min(float(time.dt), 0.25)),
            )

    class _FallingBlockVisualTicker(Entity):
        def __init__(self, world: VoxelWorld, visuals: FallingBlockVisualController) -> None:
            super().__init__(name="falling_block_visual_ticker", model=None, collider=None)
            self.world = world
            self.visuals = visuals

        def update(self) -> None:
            self.visuals.update(self.world.active_falling_blocks())

    class _EndObjectVisualTicker(Entity):
        def __init__(self, world: VoxelWorld, visuals: EndObjectVisualController) -> None:
            super().__init__(name="end_object_visual_ticker", model=None, collider=None)
            self.world, self.visuals = world, visuals

        def update(self) -> None:
            self.visuals.update(
                self.world.active_end_object_visual_states(),
                max(0.0, min(float(time.dt), 0.25)),
            )

    app = Ursina(
        title=WINDOW_TITLE,
        borderless=False,
        fullscreen=False,
        size=WINDOW_SIZE,
        development_mode=False,
        editor_ui_enabled=False,
        show_ursina_splash=False,
        vsync=VSYNC,
    )
    ios_runtime.initialize_app(app)
    window.vsync = VSYNC
    window.color = color.rgb32(135, 188, 226)
    try:
        window.fps_counter.enabled = False
        window.exit_button.enabled = False
        window.cog_button.enabled = False
    except Exception:
        pass
    try:
        Texture.default_filtering = None
    except Exception:
        pass

    camera.fov = CAMERA_FOV
    camera.clip_plane_near = 0.05
    camera.clip_plane_far = float((UNLOAD_DISTANCE + DATA_BORDER + 2) * CHUNK_SIZE_X)
    sky = Sky(color=color.rgb32(148, 202, 240)) if SHOW_SKY else None

    world = None
    mobs = None
    ui = None
    interaction = None
    game_audio = None
    viewmodel = None
    door_visuals = None
    mob_burning_visuals = None
    explosion_visuals = None
    explosion_controller = None
    explosion_visual_ticker = None
    world_fire_visuals = None
    world_fire_visual_ticker = None
    falling_block_visuals = None
    falling_block_visual_ticker = None
    end_object_visuals = None
    end_object_visual_ticker = None
    end_victory = None
    test_directory = None
    _run_returned = False
    try:
        if ios_runtime.elytra_test_enabled():
            from pathlib import Path
            from tempfile import TemporaryDirectory

            from elytra_flight_test import LAUNCH_POSITION, prepare_launch_world

            test_directory = TemporaryDirectory(prefix="voxel-flight-")
            world = VoxelWorld(prepare_launch_world(Path(test_directory.name)),
                               overworld_spawn=LAUNCH_POSITION)
        else:
            world = VoxelWorld()
        player = VoxelPlayer(
            world,
            world.spawn_position(),
            preserve_glide_while_streaming=test_directory is not None,
            zoom_allowed=lambda: ui is None or not (ui.inventory_open or ui.trade_open),
        )
        world.set_player(player)
        ui = GameUI(world, player)
        mobs = MobManager(world, player, ui)
        ui.set_mob_manager(mobs)

        game_audio = GameAudio(world)
        atmosphere = AtmosphereManager(world, mobs, sky)
        ui.set_atmosphere(atmosphere)

        viewmodel = FirstPersonViewModel()
        door_visuals = DoorVisualController(
            world=world,
            dimension_provider=lambda: str(world.dimension),
        )
        mob_burning_visuals = MobBurningVisualManager()
        explosion_visuals = ExplosionVisualController(
            dimension_provider=lambda: str(world.dimension),
        )
        explosion_visual_ticker = _ExplosionVisualTicker(explosion_visuals)
        world_fire_visuals = FireVisualController()
        world_fire_visual_ticker = _WorldFireVisualTicker(world, world_fire_visuals)
        falling_block_visuals = FallingBlockVisualController(world=world)
        falling_block_visual_ticker = _FallingBlockVisualTicker(world, falling_block_visuals)
        end_object_visuals = EndObjectVisualController(max_positions=64)
        end_object_visual_ticker = _EndObjectVisualTicker(world, end_object_visuals)

        # VoxelInteraction remains the integration owner for held items,
        # collectible drops, survival persistence, beds, doors and TNT ticks.
        interaction = VoxelInteraction(
            world,
            player,
            ui,
            mobs,
            viewmodel=viewmodel,
            audio=game_audio,
            atmosphere=atmosphere,
            door_visuals=door_visuals,
        )
        explosion_controller = ExplosionController(
            world,
            tnt_block_id=TNT,
            prime_sound="tnt.primed",
            explosion_sound="tnt.explode",
            dimension_provider=lambda: str(world.dimension),
            cell_loaded=world._fluid_cell_loaded,
            player_target=interaction.explosion_player_target,
            mob_targets=interaction.explosion_mob_targets,
            damage_player=interaction.handle_explosion_player_damage,
            damage_mob=interaction.handle_explosion_mob_damage,
            block_drop=interaction.handle_exploded_block,
            block_structure=interaction.explosion_block_structure,
            sound=interaction.handle_explosion_sound,
            lifecycle_token=lambda: (
                int(getattr(world, "dimension_revision", 0)),
                int(player.respawn_revision),
            ),
            **explosion_visuals.callback_bundle(),
        )
        interaction.set_explosion_controller(explosion_controller)
        world.set_fire_tnt_callback(
            lambda position: explosion_controller.ignite(
                position, dimension=str(world.dimension), owner=None,
            ) is not None
        )
        mobs.set_burning_visuals(mob_burning_visuals)

        # Route every player damage source through the armour-aware UI and
        # expose the same authoritative inventory/respawn state to its widgets.
        player.set_damage_handler(ui.take_damage)
        player.set_fire_state_handler(ui.set_fire_state)
        player.bind_inventory(interaction.inventory)
        ui.bind_inventory(interaction.inventory)
        ui.set_respawn_provider(interaction.respawn_target)
        world.set_end_return_provider(interaction.respawn_target)
        ui.set_item_break_handler(
            lambda _item: game_audio.play_effect(
                "item.break",
                position=(float(player.x), float(player.y) + 0.8, float(player.z)),
            )
        )
        end_victory = EndVictoryController(
            world, player, ui, interaction, mobs, viewmodel=viewmodel,
            audio=game_audio,
        )
        if test_directory is None:
            interaction.restore_player_session()
        else:
            from elytra_flight_test import start_flight_test

            start_flight_test(player, interaction.inventory, world, mobs)

        # Keep explicit references for readability and to avoid accidental GC
        # in Ursina versions with different scene-ownership details.
        _runtime_objects = (
            world,
            player,
            ui,
            mobs,
            interaction,
            atmosphere,
            game_audio,
            viewmodel,
            door_visuals,
            mob_burning_visuals,
            explosion_controller,
            explosion_visuals,
            explosion_visual_ticker,
            world_fire_visuals,
            world_fire_visual_ticker,
            falling_block_visuals,
            falling_block_visual_ticker,
            end_object_visuals,
            end_object_visual_ticker,
            end_victory,
            sky,
        )
        if ios_runtime.is_mobile():
            ios_runtime.bind_runtime(_runtime_objects)
        if ios_runtime.uses_external_frame_pump():
            # The bundled runtime already schedules Panda frames. Entering
            # TaskManager.run() here would block JavaScript and native IPC.
            print("[Voxel iOS] Setup complete; external runtime framepump", flush=True)
        else:
            app.run()
        _run_returned = True
    finally:
        def _shutdown_runtime() -> None:
            # Teardown every independent owner even if saving or one renderer-side
            # cleanup fails.  Reporting cleanup failures must not hide the original
            # exception that stopped the application.
            cleanup_errors: list[Exception] = []
    
            def _cleanup(callback: object) -> None:
                if not callable(callback):
                    return
                try:
                    callback()
                except Exception as exc:
                    cleanup_errors.append(exc)
    
            if end_victory is not None:
                _cleanup(end_victory.dispose)
            if interaction is not None:
                _cleanup(interaction.prepare_shutdown)
            elif ui is not None:
                _cleanup(ui.recover_transient_stacks)
            if explosion_controller is not None:
                for primed_tnt in tuple(explosion_controller.primed):
                    _cleanup(
                        lambda entity_id=primed_tnt.entity_id: explosion_controller.cancel(
                            entity_id,
                            restore_origin=True,
                        )
                    )
            if world is not None:
                _cleanup(world.save_all_dimensions)
            if interaction is not None:
                _cleanup(interaction.save_state)
                _cleanup(interaction.boats.dispose)
            if mobs is not None:
                _cleanup(mobs.clear_projectiles)
                for controller_name in ("end_mobs", "end_boss"):
                    _cleanup(getattr(getattr(mobs, controller_name, None), "dispose", None))
            if mob_burning_visuals is not None:
                _cleanup(mob_burning_visuals.dispose)
            if world_fire_visuals is not None:
                _cleanup(world_fire_visuals.dispose)
            if world_fire_visual_ticker is not None:
                world_fire_visual_ticker.enabled = False
                _cleanup(lambda: destroy_entity(world_fire_visual_ticker))
            if falling_block_visuals is not None:
                _cleanup(falling_block_visuals.destroy)
            if falling_block_visual_ticker is not None:
                falling_block_visual_ticker.enabled = False
                _cleanup(lambda: destroy_entity(falling_block_visual_ticker))
            if end_object_visuals is not None:
                _cleanup(end_object_visuals.destroy)
            if end_object_visual_ticker is not None:
                end_object_visual_ticker.enabled = False
                _cleanup(lambda: destroy_entity(end_object_visual_ticker))
            if door_visuals is not None:
                _cleanup(door_visuals.destroy)
            if explosion_visuals is not None:
                _cleanup(explosion_visuals.destroy)
            if explosion_visual_ticker is not None:
                explosion_visual_ticker.enabled = False
                _cleanup(lambda: destroy_entity(explosion_visual_ticker))
            if viewmodel is not None:
                viewmodel.enabled = False
                _cleanup(lambda: destroy_entity(viewmodel))
            if game_audio is not None:
                _cleanup(game_audio.stop_all)
            if test_directory is not None:
                _cleanup(test_directory.cleanup)
            for cleanup_error in cleanup_errors:
                print(f"Voxel runtime cleanup failed: {cleanup_error}")

        if ios_runtime.is_mobile() and _run_returned:
            # Keep the full scene alive while the external runtime steps it;
            # clean up only when the native host explicitly stops the game.
            ios_runtime.retain_runtime(_runtime_objects, _shutdown_runtime)
        else:
            _shutdown_runtime()


if __name__ == "__main__":
    main()
