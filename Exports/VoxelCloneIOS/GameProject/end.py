"""Deterministic floating End islands, dragon arena and inhabited End cities."""
from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Generator

from block_types import (
    AIR, BEDROCK, CHORUS_FLOWER, CHORUS_PLANT, END_CRYSTAL, END_STONE,
    OBSIDIAN, VILLAGE_IRON_BARS,
)
from chunk import Chunk, local_index
from end_structures import (
    END_CITY_BASE_Y, END_CITY_GRID_SIZE, END_CITY_RADIUS,
    END_CITY_STARTER_CENTER, EndCityChestInfo, EndCityPlan, EndItemFrameInfo,
    end_city_layout,
)
from settings import CHUNK_HEIGHT, CHUNK_SIZE_X, CHUNK_SIZE_Z, WORLD_SEED
from terrain import EditMapping, PerlinNoise2D, coordinate_hash, coordinate_random


_OUTER_ISLAND_GRID = 144
_CITY_ISLAND_RADIUS = 124
_CHORUS_GRID = 9
_CHORUS_REACH = 4


@dataclass(frozen=True, slots=True)
class EndCrystalPlan:
    position: tuple[int, int, int]
    cage: bool
    seed: int
    radius: int = 2


@dataclass(frozen=True, slots=True)
class EndGatewayPlan:
    position: tuple[int, int, int]
    destination: tuple[float, float, float]


class EndGenerator:
    """A safe central arena and an unlimited outer-island dimension.

The original world's seed is accepted unchanged. All End-specific hashes use
their own salts, so dimension transitions never alter Overworld generation.
Player edits are applied after every feature, including crystals and frames.
"""
    dimension = "end"
    exit_portal_center = (0, 25, 0)

    def __init__(self, seed: int = WORLD_SEED) -> None:
        self.seed = int(seed)
        self.noise = PerlinNoise2D(self.seed ^ 0x454E4449534C45)

    def spawn_position(self) -> tuple[float, float, float]:
        return 48.5, 25.0001, 0.5

    @staticmethod
    def gateway_plans() -> tuple[EndGatewayPlan, ...]:
        return (EndGatewayPlan((64, 27, 0), (285.5, 25.0001, 0.5)),
                EndGatewayPlan((288, 27, 0), (61.5, 25.0001, 0.5)))

    @lru_cache(maxsize=16)
    def crystal_plans(self) -> tuple[EndCrystalPlan, ...]:
        heights = (33, 37, 41, 45, 49, 52, 35, 39, 43, 47)
        result = []
        for index, height in enumerate(heights):
            angle = index * math.tau / 10
            x, z = round(math.cos(angle)*42), round(math.sin(angle)*42)
            result.append(EndCrystalPlan(
                (x, min(CHUNK_HEIGHT-6, height)+1, z), index in (4, 5),
                coordinate_hash(self.seed, index, 0, 0x4352595354),
                3 if index in (3, 4, 5) else 2,
            ))
        return tuple(result)

    def end_crystal_positions(self) -> tuple[tuple[int, int, int], ...]:
        return tuple(plan.position for plan in self.crystal_plans())

    @lru_cache(maxsize=512)
    def structure_plan_for_cell(self, cell_x: int, cell_z: int) -> EndCityPlan | None:
        cx, cz = int(cell_x), int(cell_z)
        seed = coordinate_hash(self.seed, cx, cz, 0x454E4443495459)
        # The first city has a fixed orientation and landing route.
        if (cx, cz) == (0, 0):
            return EndCityPlan(*END_CITY_STARTER_CENTER, END_CITY_BASE_Y, 0, seed, True)
        if coordinate_random(self.seed, cx, cz, 0x454E4443495450) > 0.56:
            return None
        # Keep existing world-space city identities when larger native pieces
        # expand the layout's lookup radius. Loot/progress uses these anchors.
        margin = 70
        span = END_CITY_GRID_SIZE - 2*margin
        x = cx*END_CITY_GRID_SIZE + margin + seed % span
        z = cz*END_CITY_GRID_SIZE + margin + (seed >> 16) % span
        if math.hypot(x, z) < 290:
            return None
        return EndCityPlan(x, z, END_CITY_BASE_Y, int((seed >> 32)&3), seed)

    def structure_plans_in_bounds(self, min_x: int, max_x: int, min_z: int, max_z: int) -> tuple[EndCityPlan, ...]:
        radius = END_CITY_RADIUS
        plans = []
        for cx in range((int(min_x)-radius)//END_CITY_GRID_SIZE,
                        (int(max_x)+radius)//END_CITY_GRID_SIZE+1):
            for cz in range((int(min_z)-radius)//END_CITY_GRID_SIZE,
                            (int(max_z)+radius)//END_CITY_GRID_SIZE+1):
                plan = self.structure_plan_for_cell(cx, cz)
                if plan and (min_x-radius <= plan.center_x <= max_x+radius
                             and min_z-radius <= plan.center_z <= max_z+radius):
                    plans.append(plan)
        return tuple(plans)

    @lru_cache(maxsize=2048)
    def _outer_island_shapes(self, cell_x: int, cell_z: int) -> tuple[tuple[float, ...], ...]:
        """Broad overlapping lobes and separate, low satellite islands."""
        seed = coordinate_hash(self.seed, cell_x, cell_z, 0x49534C414E44)
        cx = cell_x*_OUTER_ISLAND_GRID + 30 + seed % 85
        cz = cell_z*_OUTER_ISLAND_GRID + 30 + (seed >> 8) % 85
        shapes = []
        if seed % 100 >= 30 and math.hypot(cx, cz) >= 280:
            radius = 49 + (seed >> 16) % 23
            aspect = .78 + ((seed >> 24) % 40)/100
            peak = 27 + (seed >> 32) % 7
            shapes.append((cx, cz, radius, radius*aspect, peak))
            # Offset lobes join the main island into uneven headlands instead
            # of repeating the same small circular hill in every grid cell.
            for index in range(1 + (seed >> 40) % 2):
                branch = coordinate_hash(seed, index, 0, 0x4C4F4245)
                angle = (branch % 6283)/1000
                distance = radius*(.50 + ((branch >> 16) % 25)/100)
                sub_radius = radius*(.60 + ((branch >> 24) % 18)/100)
                shapes.append((cx+math.cos(angle)*distance, cz+math.sin(angle)*distance,
                               sub_radius, sub_radius*(.80 + ((branch >> 32) % 35)/100),
                               peak-2))
        satellite = coordinate_hash(self.seed, cell_x, cell_z, 0x534154454C4C)
        for index in range(1 + satellite % 3):
            value = coordinate_hash(satellite, index, 0, 0x534D414C4C)
            px = cell_x*_OUTER_ISLAND_GRID + value % _OUTER_ISLAND_GRID
            pz = cell_z*_OUTER_ISLAND_GRID + (value >> 16) % _OUTER_ISLAND_GRID
            if math.hypot(px, pz) < 280:
                continue
            radius = 5 + (value >> 32) % 10
            shapes.append((px, pz, radius, radius*(.75 + ((value >> 40) % 50)/100),
                           16 + (value >> 48) % 8))
        return tuple(shapes)

    @staticmethod
    def _shape_height(x: int, z: int, shape: tuple[float, ...], shore: float,
                      relief: float) -> int:
        cx, cz, radius_x, radius_z, peak = shape
        distance = math.hypot((x-cx)/radius_x, (z-cz)/radius_z)
        if distance >= 1 + shore*.16:
            return -1
        return max(8, round(peak - 10*distance*distance + relief))

    @lru_cache(maxsize=32768)
    def surface_height(self, world_x: int, world_z: int) -> int:
        x, z = int(world_x), int(world_z)
        radius = math.hypot(x, z)
        if radius <= 90:
            # Flat central fighting ground blends into an irregular rim.
            edge = 89 + 5*self.noise.noise(x*.055, z*.055)
            if radius > edge:
                return -1
            if radius <= 68:
                return 24
            return 24 - int((radius-68)*.25)
        if radius < 256:
            return -1
        shore = self.noise.noise(x*.035, z*.035)
        relief = 7*self.noise.noise(x*.014, z*.014) + 2*self.noise.noise(x*.055, z*.055)
        natural_height = -1
        grid = _OUTER_ISLAND_GRID
        for cx in range(x//grid-1, x//grid+2):
            for cz in range(z//grid-1, z//grid+2):
                for shape in self._outer_island_shapes(cx, cz):
                    natural_height = max(natural_height, self._shape_height(x,z,shape,shore,relief))

        # A city stands on one large irregular island, with only its entrance
        # foundation levelled. Elevated towers/bridges leave rolling terrain
        # and chorus groves beneath them.
        foundation = None
        r = _CITY_ISLAND_RADIUS
        for plan in self.structure_plans_in_bounds(x-r, x+r, z-r, z+r):
            dx, dz = x-plan.center_x, z-plan.center_z
            if abs(dx) > r or abs(dz) > r:
                continue
            local_x, local_z = dx, dz
            for _ in range((-plan.yaw)&3):
                local_x, local_z = local_z, -local_x
            for shape in ((0,0,96,82,plan.base_y+5), (32,-26,67,72,plan.base_y+3),
                          (-37,23,69,62,plan.base_y+2)):
                natural_height = max(natural_height,
                                     self._shape_height(local_x,local_z,shape,shore,relief))
            distance = max(abs(dx),abs(dz))
            if distance < 20:
                weight = min(1.0,max(0.0,(distance-8)/12))
                foundation = (plan.base_y, weight)
        if foundation is not None:
            base, weight = foundation
            natural_height = round(base + (max(base,natural_height)-base)*weight)
        # The original return gateway and its entrance path stay walkable.
        if 283 <= x <= 321 and abs(z) <= 4:
            return END_CITY_BASE_Y
        return natural_height

    height_at = surface_height
    get_height = surface_height

    def biome_name_at(self, world_x: int, world_z: int) -> str:
        if math.hypot(world_x, world_z) < 128:
            return "The End"
        return "End Highlands" if self.surface_height(world_x,world_z) >= 0 else "End Barrens"

    def biome_at(self, world_x: int, world_z: int) -> str:
        return self.biome_name_at(world_x, world_z)

    def nearest_village_center(self, *_args, **_kwargs) -> None:
        return None

    @staticmethod
    def structure_chests_for_plan(plan: EndCityPlan) -> tuple[EndCityChestInfo, ...]:
        return tuple(EndCityChestInfo(plan.position(x,y,z), kind,
                         coordinate_hash(plan.seed,index,0,0x4348455354))
                     for index,(x,y,z,kind) in enumerate(end_city_layout(plan.seed).chests))

    def structure_chest_at(self, world_x: int, y: int, world_z: int) -> EndCityChestInfo | None:
        position = (int(world_x), int(y), int(world_z))
        for plan in self.structure_plans_in_bounds(position[0],position[0],position[2],position[2]):
            for chest in self.structure_chests_for_plan(plan):
                if chest.position == position:
                    return chest
        return None

    @staticmethod
    def item_frames_for_plan(plan: EndCityPlan) -> tuple[EndItemFrameInfo, ...]:
        return tuple(EndItemFrameInfo(plan.position(x,y,z), "elytra",
                         coordinate_hash(plan.seed,index,0,0x4652414D45), (yaw+plan.yaw)&3)
                     for index,(x,y,z,yaw) in enumerate(end_city_layout(plan.seed).item_frames))

    def item_frame_at(self, world_x: int, y: int, world_z: int) -> EndItemFrameInfo | None:
        position = (int(world_x),int(y),int(world_z))
        for plan in self.structure_plans_in_bounds(position[0],position[0],position[2],position[2]):
            for frame in self.item_frames_for_plan(plan):
                if frame.position == position:
                    return frame
        return None

    def shulker_spawn_anchors(self, min_x: int, max_x: int, min_z: int, max_z: int) -> tuple[tuple[int,int,int], ...]:
        result = []
        for plan in self.structure_plans_in_bounds(min_x,max_x,min_z,max_z):
            for local in end_city_layout(plan.seed).shulkers:
                position = plan.position(*local)
                if min_x <= position[0] <= max_x and min_z <= position[2] <= max_z:
                    result.append(position)
        return tuple(sorted(result))

    def structure_spawners_in_bounds(self, min_x, max_x, min_z, max_z):
        return tuple({"position":position,"mob_type":"shulker",
                      "seed":coordinate_hash(self.seed,position[0],position[2],0x5348554C4B)}
                     for position in self.shulker_spawn_anchors(min_x,max_x,min_z,max_z))

    @staticmethod
    @lru_cache(maxsize=64)
    def _city_clearance_columns(seed: int) -> dict[tuple[int,int], tuple[int,int]]:
        """Reserve rooms, including their AIR, but allow trees under bridges."""
        columns = {}
        for x,y,z,_block,_yaw in end_city_layout(seed).blocks:
            previous = columns.get((x,z), (y,y))
            columns[x,z] = min(previous[0],y), max(previous[1],y)
        return columns

    @lru_cache(maxsize=4096)
    def chorus_tree_for_cell(self, grid_x: int, grid_z: int) -> tuple[tuple[int,int,int,int], ...]:
        """Plan a whole connected tree before clipping it to streamed chunks."""
        seed = coordinate_hash(self.seed,grid_x,grid_z,0x43484F525553)
        x = grid_x*_CHORUS_GRID + 2 + seed%5
        z = grid_z*_CHORUS_GRID + 2 + (seed>>8)%5
        density = 56 + 44*self.noise.noise(x*.018+11.3,z*.018-7.1)
        if seed%100 >= density or math.hypot(x,z)<256:
            return ()
        top = self.surface_height(x,z)
        if top < 0:
            return ()
        height = 3 + (seed>>16)%4
        trunk_top = top + height
        blocks = {(x,y,z):CHORUS_PLANT for y in range(top+1,trunk_top+1)}
        blocks[x,trunk_top+1,z] = CHORUS_FLOWER
        # Uneven upward arms give the characteristic tall forked silhouette.
        directions = ((1,0),(0,1),(-1,0),(0,-1))
        start = (seed>>24)&3
        for index in range(2 + (seed>>32)%2):
            value = coordinate_hash(seed,index,0,0x4252414E4348)
            dx,dz = directions[(start+index)&3]
            branch_y = trunk_top - 1 - value%2
            length = 1 + (value>>8)%3
            for step in range(1,length+1):
                blocks[x+dx*step,branch_y,z+dz*step] = CHORUS_PLANT
            bx,bz = x+dx*length,z+dz*length
            rise = 2 + (value>>16)%4
            for y in range(branch_y+1,branch_y+rise+1):
                blocks[bx,y,bz] = CHORUS_PLANT
            blocks[bx,branch_y+rise+1,bz] = CHORUS_FLOWER
            if (value>>24)%3 == 0:
                # A second fork stays inside the fixed planning halo.
                sx,sz = -dz,dx
                fork_y = branch_y+rise-1
                blocks[bx+sx,fork_y,bz+sz] = CHORUS_PLANT
                blocks[bx+sx,fork_y+1,bz+sz] = CHORUS_PLANT
                blocks[bx+sx,fork_y+2,bz+sz] = CHORUS_FLOWER
        plans = self.structure_plans_in_bounds(x-_CHORUS_REACH-1,x+_CHORUS_REACH+1,
                                               z-_CHORUS_REACH-1,z+_CHORUS_REACH+1)
        for (px,y,pz),_block in blocks.items():
            if y >= CHUNK_HEIGHT or y <= self.surface_height(px,pz):
                return ()
            if 282 <= px <= 322 and abs(pz)<=5 and y<=31:
                return ()
            for plan in plans:
                local_x,local_z = px-plan.center_x,pz-plan.center_z
                for _ in range((-plan.yaw)&3):
                    local_x,local_z = local_z,-local_x
                local_y = y-plan.base_y
                columns = self._city_clearance_columns(plan.seed)
                for dx,dz in ((0,0),(1,0),(-1,0),(0,1),(0,-1)):
                    column = columns.get((local_x+dx,local_z+dz))
                    if column is not None and column[0]-1 <= local_y <= column[1]+1:
                        return ()
        return tuple((*position,block) for position,block in sorted(blocks.items()))

    def generate_chunk_job(self, chunk_x: int, chunk_z: int,
                           modifications: EditMapping | None = None) -> Generator[None,None,Chunk]:
        cx, cz = int(chunk_x), int(chunk_z)
        ox, oz = cx*CHUNK_SIZE_X, cz*CHUNK_SIZE_Z
        blocks = bytearray(CHUNK_SIZE_X*CHUNK_HEIGHT*CHUNK_SIZE_Z)
        rotations = bytearray(len(blocks))

        def put(x, y, z, block, yaw=0):
            lx,lz = int(x)-ox,int(z)-oz
            if 0<=lx<CHUNK_SIZE_X and 0<=lz<CHUNK_SIZE_Z and 0<=y<CHUNK_HEIGHT:
                index = local_index(lx,int(y),lz)
                blocks[index],rotations[index] = int(block)&255,int(yaw)&3

        for lx in range(CHUNK_SIZE_X):
            x = ox+lx
            for lz in range(CHUNK_SIZE_Z):
                z = oz+lz
                top = self.surface_height(x,z)
                if top < 0:
                    continue
                edge_drop = max(0,top-18)
                thickness = 5+edge_drop+int(2+self.noise.noise(x*.035,z*.035)*2)
                for y in range(max(1,top-thickness),top+1):
                    put(x,y,z,END_STONE)
            yield

        for plan in self.crystal_plans():
            x,y,z = plan.position
            if not (ox-plan.radius<=x<ox+CHUNK_SIZE_X+plan.radius
                    and oz-plan.radius<=z<oz+CHUNK_SIZE_Z+plan.radius):
                continue
            for dx in range(-plan.radius,plan.radius+1):
                for dz in range(-plan.radius,plan.radius+1):
                    if dx*dx+dz*dz > plan.radius*plan.radius+.5:
                        continue
                    for py in range(10,y):
                        put(x+dx,py,z+dz,OBSIDIAN)
            put(x,y-1,z,BEDROCK)
            put(x,y,z,END_CRYSTAL)
            if plan.cage:
                for dx in range(-2,3):
                    for dz in range(-2,3):
                        if abs(dx)==2 or abs(dz)==2:
                            for py in range(y,y+3):
                                put(x+dx,py,z+dz,VILLAGE_IRON_BARS)
                        put(x+dx,y+3,z+dz,VILLAGE_IRON_BARS)
            yield

        # Inactive central exit fountain. Runtime activates only the clear
        # 3x3 interior after defeating the dragon, using persistent edits.
        if ox-3<=0<ox+CHUNK_SIZE_X+3 and oz-3<=0<oz+CHUNK_SIZE_Z+3:
            for x in range(-3,4):
                for z in range(-3,4):
                    if x*x+z*z > 13:
                        continue
                    put(x,24,z,BEDROCK)
                    if max(abs(x),abs(z))==2:
                        put(x,25,z,BEDROCK)
                    elif abs(x)<=1 and abs(z)<=1:
                        put(x,25,z,AIR)
            yield

        # Obsidian spawn floor and level gateway approach are always available.
        for px,pz,radius in ((48,0,2),(64,0,3),(288,0,4)):
            if not (ox-radius<=px<ox+CHUNK_SIZE_X+radius and oz-radius<=pz<oz+CHUNK_SIZE_Z+radius):
                continue
            for x in range(px-radius,px+radius+1):
                for z in range(pz-radius,pz+radius+1):
                    put(x,24,z,OBSIDIAN if px==48 else END_STONE)
                    for y in range(25,29):
                        put(x,y,z,AIR)
        for gateway in self.gateway_plans():
            x,y,z = gateway.position
            put(x,y-2,z,BEDROCK)
            put(x,y+2,z,BEDROCK)
            for dx,dz in ((-1,0),(1,0),(0,-1),(0,1)):
                put(x+dx,y-1,z+dz,BEDROCK)
                put(x+dx,y+1,z+dz,BEDROCK)
                # Horizontal rays must reach the one-cell aperture. The
                # bedrock cross sits above/below it, as in a vanilla gateway.
                put(x+dx,y,z+dz,AIR)
            put(x,y,z,AIR)

        for plan in self.structure_plans_in_bounds(ox,ox+CHUNK_SIZE_X-1,oz,oz+CHUNK_SIZE_Z-1):
            for x,y,z,block,yaw in end_city_layout(plan.seed).blocks:
                put(*plan.position(x,y,z),block,(yaw+plan.yaw)&3)
            yield

        # Plan neighboring trees in world space so arms cross chunk seams.
        grid,reach = _CHORUS_GRID,_CHORUS_REACH
        for gx in range((ox-reach)//grid,(ox+CHUNK_SIZE_X-1+reach)//grid+1):
            for gz in range((oz-reach)//grid,(oz+CHUNK_SIZE_Z-1+reach)//grid+1):
                for x,y,z,block in self.chorus_tree_for_cell(gx,gz):
                    put(x,y,z,block)
        yield

        if modifications:
            for (x,y,z),(block,yaw) in modifications.items():
                put(x,y,z,block,yaw)
            yield
        return Chunk(cx,cz,blocks=blocks,rotations=rotations)

    generate_chunk_steps = generate_chunk_job

    def generate_chunk(self, chunk_x: int, chunk_z: int, modifications: EditMapping | None = None) -> Chunk:
        job = self.generate_chunk_job(chunk_x,chunk_z,modifications)
        while True:
            try:
                next(job)
            except StopIteration as result:
                return result.value
