"""Privileged RCON oracle. Never exposed as an agent tool.

All fixture mutations require the benchmark marker and an exclusive world lease.
The arena is rebuilt per trial; seeds choose layouts, not Minecraft world seeds.
"""
import math
import random
import re
import socket
import struct
import time
import uuid

from .play_variants import build_grove, build_valley
from .lab import DEEP_FLOOR, build_mine, reset_depth, build_shaft, build_route, clear_loose_items, place_drop, check_isolation, build_workshop, workshop_state
from .farm import layout as farm_layout, commands as farm_commands, checks as farm_checks
from .house import layout as house_layout, commands as house_commands, checks as house_checks, mob_spot as pasture_spot, LAND as PASTURE_LAND, far_ore_spots

MARKER = 'ciel-benchmark-v1'
OBJECTIVE = 'cielbench'
ITEM = re.compile(r'^[a-z][a-z0-9_]*$')


class Rcon:
    def __init__(self, password, host='127.0.0.1', port=25576, timeout=10):
        if host not in ('127.0.0.1', 'localhost', '::1') or port == 25575:
            raise ValueError('Use the dedicated benchmark RCON on loopback, not production port 25575')
        self.address, self.timeout, self.password = (host,port), timeout, password
        self.sock = None
        self.serial = 0
        self._connect()

    def _connect(self):
        self.close()
        self.sock = socket.create_connection(self.address, self.timeout)
        try:
            self._send(1, 3, self.password)
            while True:
                rid, kind, _ = self._read()
                if rid == -1:
                    raise RuntimeError('Benchmark RCON authentication failed')
                if rid == 1 and kind == 2:
                    break
            self.last_used = time.monotonic()
        except BaseException:
            self.close()
            raise

    def _send(self, rid, kind, text):
        packet = struct.pack('<ii', rid, kind) + text.encode('utf-8') + b'\0\0'
        self.sock.sendall(struct.pack('<i', len(packet)) + packet)

    def _exact(self, count):
        data = b''
        while len(data) < count:
            chunk = self.sock.recv(count - len(data))
            if not chunk:
                raise ConnectionError('Benchmark RCON disconnected')
            data += chunk
        return data

    def _read(self):
        size = struct.unpack('<i', self._exact(4))[0]
        if not 10 <= size <= 4_194_304:
            raise ValueError('Invalid RCON packet length')
        packet = self._exact(size)
        rid, kind = struct.unpack('<ii', packet[:8])
        return rid, kind, packet[8:-2].decode('utf-8')

    def command(self, text):
        # Inference / shutdown can leave RCON idle long enough for the server to close it.
        # Reconnect BEFORE sending; never retry a possibly applied give/fill command.
        if time.monotonic()-self.last_used >= 5:
            self._connect()
        self.serial += 2
        rid, sentinel = self.serial + 10, self.serial + 11
        self._send(rid, 2, text)
        # Minecraft expects one request frame at a time. Wait for the first response
        # before sending the delimiter, so TCP cannot combine two request frames.
        response_id, _, data = self._read()
        if response_id != rid:
            raise ValueError('Unexpected RCON response id')
        parts = [data]
        # A second request delimits multi-packet responses without relying on timing.
        self._send(sentinel, 2, '')
        while True:
            response_id, _, data = self._read()
            if response_id == sentinel:
                self.last_used = time.monotonic()
                return ''.join(parts)
            if response_id != rid:
                raise ValueError('Unexpected RCON response id')
            parts.append(data)

    def close(self):
        if self.sock:
            self.sock.close()
            self.sock = None


# Surface stations for the play study. The second is directly above a
# legacy table below the bedrock boundary, outside our reset volume.
PLAY_TABLES = ((1, 64, 1), (5, 64, 7))
TOWER_BASE = [(x, y, z) for y in range(64, 68) for x in (2, 3) for z in (0, -1)] + [(2, 68, 0)]
TOWER_TOP = (2, 69, 0)
HIGH_TOP = (2, 72, 0)
HIGH_BASE = TOWER_BASE + [(2, y, 0) for y in range(69, 72)]
TOWER_CASES = ('tower', 'steps', 'scaffold', 'high')
DOOR_CASES = ('door', 'door_upper', 'door_blocked', 'door_remove', 'door_pickup')
TOWER_STEPS = [(0, 64, -1), (1, 64, -1), (1, 65, -1)]
# Two layers around the starting position, all reachable without moving.
PLANK_RING = [(x, y, z) for x in range(-2, 3) for z in range(-2, 3)
              if max(abs(x), abs(z)) == 2 for y in (64, 65)]


class World:
    def __init__(self, rcon, player='Ciel_Debug'):
        if not re.fullmatch(r'[A-Za-z0-9_]{1,16}', player):
            raise ValueError('Invalid benchmark player name')
        self.rcon, self.player = rcon, player
        self.lease = None
        self.owner_online = None
        self.recipient = False

    def guard(self):
        answer = self.rcon.command('data get storage ciel_benchmark:meta suite')
        if not answer.rstrip().endswith('"' + MARKER + '"'):
            raise RuntimeError('Not a marked benchmark world; refusing to modify it')

    def scalar(self, command, *, success=False):
        self.rcon.command(f'scoreboard players set #probe {OBJECTIVE} 0')
        self.rcon.command(f'execute store {"success" if success else "result"} score #probe {OBJECTIVE} run {command}')
        text = self.rcon.command(f'scoreboard players get #probe {OBJECTIVE}')
        match = re.search(r'(-?\d+)\s+\[' + OBJECTIVE + r'\]\s*$', text)
        if match is None:
            raise RuntimeError('Cannot parse authoritative scoreboard result')
        return int(match[1])

    def acquire(self):
        self.guard()
        self.rcon.command(f'scoreboard objectives add {OBJECTIVE} dummy')
        self.rcon.command('scoreboard objectives add cieldeaths deathCount')
        token = uuid.uuid4().hex
        # The condition and write execute atomically on the Minecraft server thread.
        self.rcon.command('execute unless data storage ciel_benchmark:meta active run '
                          f'data modify storage ciel_benchmark:meta active set value "{token}"')
        answer = self.rcon.command('data get storage ciel_benchmark:meta active')
        if not answer.rstrip().endswith('"' + token + '"'):
            raise RuntimeError('Benchmark world is already leased (or stale lease remains)')
        self.lease = token

    def release(self):
        if self.lease:
            if self.recipient:
                for command in ('gamemode spectator Bench_Owner', 'tp Bench_Owner 0.5 64 400.5'):
                    self._write(f'execute if data storage ciel_benchmark:meta {{active:"{self.lease}"}} if entity Bench_Owner run {command}')
                self.recipient = False
            self.rcon.command('execute if data storage ciel_benchmark:meta '
                              f'{{active:"{self.lease}"}} run data remove storage ciel_benchmark:meta active')
            self.lease = None

    def _write(self, command):
        answer = self.rcon.command(command)
        if any(s in answer for s in ('Unknown or incomplete command', 'Incorrect argument', 'No player was found',
                                      'Cannot access', 'outside of the world', 'not loaded', 'too many blocks')):
            raise RuntimeError('Fixture command failed: ' + command.split()[0])

    def _supply(self, task):
        # Clearing items leaves the selected hotbar slot from the previous trial intact.
        empty = task.get('empty_hand')
        if empty and (not task['id'].startswith('lab_') or len(task['inventory']) > 27):
            raise ValueError('Invalid empty-hand fixture')
        for slot, (item, count) in enumerate(task['inventory'].items()):
            if not ITEM.fullmatch(item) or not 1 <= count <= 64:
                raise ValueError('Invalid fixture inventory')
            if empty:
                self._write(f'item replace entity {self.player} inventory.{slot} with minecraft:{item} {count}')
            else:
                self._write(f'give {self.player} minecraft:{item} {count}')

    def reset(self, task, seed):
        self.guard()
        if not self.lease:
            raise RuntimeError('Fixture reset requires the world lease')
        deep = task.get('deep', False)
        if deep and not self.rcon.command('data get storage ciel_benchmark:meta level').rstrip().endswith('"ciel-deep-v1"'):
            raise RuntimeError('Deep reset requires the isolated deep level')
        floor = DEEP_FLOOR if deep else 60
        self.navigation = task.get('navigation')
        self.wall = None
        start_x = start_z = 0
        self.door_glass = None
        self.beam_collect = task.get('beam_collect')
        self.beam_pickup = task.get('beam_pickup')
        self.track_support = bool(task.get('support_finish'))
        if task.get('station_probe') == 'move_place':
            z = task['destination_z']
            self.wall = dict(original=[(0, 63, z)], passage=[],
                             holes=[(0, 64, z), (0, 64, z-1), (0, 64, z+1), (-1, 64, z), (1, 64, z)])
        elif task.get('place_here'):
            self.wall = dict(holes=[(0, 64, 0)], original=[], passage=[])
        elif task.get('repair_wall'):
            if task.get('door_clearance'):
                x, z = (3, 0) if seed % 2 else (0, 3)
                self.wall = dict(original=[(x, 63, z)], holes=[(x, 64, z)], passage=[])
                self.door_glass = [(x, 65, z), (x + int(x == 0), 65, z + int(z == 0))]
            elif task.get('dense_row'):
                # All 16 floor cells are closer than the row, from the initial position.
                self.wall = dict(original=[(x, 63, z) for x in range(-2, 2) for z in range(-2, 2)],
                                 holes=[(x, 64, 3) if seed % 2 else (3, 64, x) for x in (1, 2, 3)],
                                 passage=[])
            elif task.get('rise'):
                offset = -3 if task.get('mirror_support') else 3
                x, z = (offset, 0) if seed % 2 else (0, offset)
                self.wall = dict(original=[(x, 63, z)], holes=[(x, 64 + task['rise'], z)], passage=[])
            elif task.get('gate'):
                axis = task.get('gate_axis')
                if 'gate_offset' in task:
                    # Translate the player and gate together along the row, in ascending order.
                    offset = task['gate_offset']
                    axis = 'z' if seed % 2 else 'x'
                    start_x, start_z = (0, offset) if seed % 2 else (offset, 0)
                # Fixed world replay uses the +Z orientation of the failed loop trial.
                self.wall = gate_layout(7322 if self.beam_collect or task.get("prebuilt") else seed, existing_pillars=task.get('existing_pillars', False),
                                        height=task.get('pillar_height', 2), axis=axis,
                                        reuse=task.get('beam_reuse') or task.get('low_wall'))
                if start_x or start_z:
                    self.wall = {group: [(x + start_x, y, z + start_z) for x, y, z in cells]
                                 for group, cells in self.wall.items()}
            else:
                self.wall = repair_layout(seed, task.get('holes', 2), task.get('rotate_wall', False))
        self.farm = None
        self.house = None
        self.mobs = dict(task.get('mobs', {}))
        self.owner_online = bool(self.scalar('execute if entity Bench_Owner', success=True))
        self.recipient = task.get('handoff') in ('make', 'distant', 'keep', 'give')
        self.recipient_x = 16.5 if task.get('handoff') == 'distant' else 2.5
        if task.get('handoff') and not self.owner_online:
            raise RuntimeError('Handoff fixture requires Bench_Owner')
        if self.navigation:
            if not self.owner_online:
                raise RuntimeError('Benchmark fixture owner is not online')
            self._write('gamemode creative Bench_Owner')
            self._write('tp Bench_Owner 0.5 85 0.5')
        elif self.owner_online:
            # Survival players fall, die and respawn inside the arena.
            self._write('gamemode spectator Bench_Owner')
            self._write('tp Bench_Owner 0.5 64 400.5')
        if not self.scalar(f'execute if entity {self.player}', success=True):
            raise RuntimeError('Benchmark bot is not online')
        # Teleport above the arena before replacing it. Each fill stays under 32768 blocks.
        for command in [f'gamemode creative {self.player}', f'tp {self.player} 0.5 85 0.5',
                        'forceload add -48 -48 48 48',
                        'kill @e[type=!minecraft:player,x=-48,y=59,z=-48,dx=96,dy=40,dz=96]',
                        # Animals a house task left in the pasture beyond the wall would be counted
                        # by the next task's mobs, so that land is cleared for every task.
                        f'forceload add {PASTURE_LAND[0]} {PASTURE_LAND[1]} {PASTURE_LAND[2]} {PASTURE_LAND[3]}',
                        f'kill @e[type=!minecraft:player,x={PASTURE_LAND[0]},y=59,z={PASTURE_LAND[1]},dx={PASTURE_LAND[2]-PASTURE_LAND[0]},dy=40,dz={PASTURE_LAND[3]-PASTURE_LAND[1]}]',
                        f'clear {self.player}', f'effect clear {self.player}']:
            self._write(command)
        self._write(f'scoreboard players set {self.player} cieldeaths 0')
        for y in range(60, 82):
            block = 'bedrock' if y == 60 else 'stone' if y < 63 else task.get('surface','grass_block') if y == 63 else 'air'
            self._write(f'fill -48 {y} -48 48 {y} 48 minecraft:{block}')
        study = task.get('id', '').startswith('lab_')
        if deep:
            reset_depth(self)
        if study:
            self.restored_air = check_isolation(self)
        if deep:
            self._write('fill -48 60 -48 48 60 48 minecraft:stone')
            self._write(f'fill -48 {floor} -48 48 {floor} 48 minecraft:bedrock')
        # Contain exploration, so changes outside the arena cannot affect later trials.
        for x1, z1, x2, z2 in [(-48,-48,48,-48),(-48,48,48,48),(-48,-48,-48,48),(48,-48,48,48)]:
            self._write(f'fill {x1} {floor} {z1} {x2} 81 {z2} minecraft:bedrock')
        rng = random.Random(seed)
        if task['forest'] == 'none':
            trees = []
        elif task['forest'] == 'far':
            trees = [(38 + seed % 5, z) for z in (-8, 0, 8)]
        elif task['forest'] == 'many':
            trees = [(x + seed % 5, z) for x in (6,12,18,24) for z in (-12,-6,0,6)]
        elif task['forest'] == 'near':
            side = rng.choice((-1, 1))
            # A dense forest (house tasks) has a row of three trees at each distance, as many as
            # a player finds near a base; otherwise one tree at each distance.
            rows = (-6, 0, 6) if task.get('dense_forest') else None
            trees = ([(side*(x + seed % 5), z) for x in (6,12,18) for z in rows] if rows
                     else [(side*(x + seed % 5), rng.choice((-6, 0, 6))) for x in (6,12,18)])
        else:
            raise ValueError('Unknown fixture forest')
        for x, z in trees:
            self._write(f'fill {x} 64 {z} {x} 67 {z} minecraft:oak_log[axis=y]')
        if task.get('valley'):
            valley = build_valley(self, trees)
        mine = build_mine(self) if deep and task.get('valley') else None
        if task.get('grove'):
            grove = build_grove(self, trees)
        # Ore blocks set into the ground surface, away from the trees and the spawn point.
        ores = []
        for name, count in sorted(task.get('ores', {}).items()):
            for _ in range(count):
                while True:
                    x, z = rng.randint(-14, 14), rng.choice((-1, 1))*rng.randint(10, 16)
                    if (x, z) not in {(ox, oz) for _, ox, oz in ores}:
                        break
                ores.append((name, x, z))
                self._write(f'setblock {x} 63 {z} minecraft:{name}')
        pasture = bool(task.get('house', {}).get('pasture'))
        if task.get('house'):
            self.house = house_layout(rng, side, task['house']['plan'])
            for command in house_commands(self.house, pasture):
                self._write(command)
            # Ores out of sight in the pasture, for a way that has to look for them (shears' iron).
            for name, x, z in far_ore_spots(rng, task.get('far_ores', {})):
                ores.append((name, x, z))
                self._write(f'setblock {x} 63 {z} minecraft:{name}')
        # Passive mobs on the side away from the trees, or out of sight in the pasture; sheep
        # are white, so their wool is.
        mobs = []
        for name, count in sorted(self.mobs.items()):
            for _ in range(count):
                x, z = pasture_spot(rng) if pasture else (-side*rng.randint(4, 14), rng.randint(-8, 8))
                if task.get('play_tables') and (x, 64, z) in PLAY_TABLES:
                    z += 1
                mobs.append((name, x, z))
                self._write(f'summon minecraft:{name} {x}.5 64 {z}.5' + (' {Color:0b}' if name == 'sheep' else ''))
        if task.get('farm'):
            self.farm = farm_layout(rng, side, task['farm']['size'])
            for command in farm_commands(self.farm):
                self._write(command)
        self.workshop = task.get('workshop', False)
        if self.workshop:
            build_workshop(self)
        if task.get('play_tables'):
            for cell in PLAY_TABLES:
                x, y, z = cell
                self._write(f'setblock {x} {y} {z} minecraft:crafting_table')
                if not self._matches(cell, 'crafting_table'):
                    raise RuntimeError('Fixture workbench placement failed')
        self.station_probe = task.get('station_probe') if study else None
        if self.station_probe in ('exposed', 'buried'):
            if self.station_probe == 'exposed':
                self._write('setblock 3 63 0 minecraft:stone')
            surface = 'stone' if self.station_probe == 'exposed' else 'grass_block'
            if not (self._matches((3, 63, 0), surface) and self._matches((0, 63, 0), 'grass_block')
                    and self._matches((0, 62, 0), 'stone')):
                raise RuntimeError('Unexpected surface or covered stone')
        if self.station_probe == 'torch_support':
            # Keep the idle torch mode from spending the test supply before the first action.
            self._write('setblock 0 64 3 minecraft:torch')
            self._write('setblock 1 63 0 minecraft:stone')
            self._write('setblock 3 63 0 minecraft:stone')
            if not all(self._matches((x, 63, 0), 'stone') for x in (1, 3)):
                raise RuntimeError('Missing stone under torch or alternate stone')
        if self.station_probe == 'detour':
            self._write('fill -4 64 -7 -4 65 7 minecraft:bedrock')
            if not all(self._matches((-4, y, 0), 'bedrock') for y in (64, 65)):
                raise RuntimeError('Missing obstacle')
        if self.station_probe == 'reasons':
            self._write('setblock 1 74 1 minecraft:oak_planks')
            if not self._matches((1, 74, 1), 'oak_planks'):
                raise RuntimeError('Missing high support')
        if self.station_probe in DOOR_CASES:
            # Sealed floor, ceiling and sides leave a single entrance to a two-cell room.
            self._write('fill -5 63 -1 -2 66 1 minecraft:bedrock')
            self._write('fill -4 64 0 -2 65 0 minecraft:air')
            if not all(self._matches((x, y, 0), 'air') for x in (-4, -3, -2) for y in (64, 65)):
                raise RuntimeError('Doorway or interior obstructed')
        if self.station_probe == 'high':
            for x, y, z in HIGH_BASE:
                self._write(f'setblock {x} {y} {z} minecraft:oak_planks')
        if self.station_probe == 'steps':
            for x, y, z in TOWER_STEPS:
                self._write(f'setblock {x} {y} {z} minecraft:stone_bricks')
                if not self._matches((x, y, z), 'stone_bricks'):
                    raise RuntimeError('Missing tower access step')
        self.fixed_furnace = study and task.get('fixed_furnace', False)
        if self.fixed_furnace or self.station_probe in ('fuel', 'window'):
            self.furnace_cell = (-4, 64, 2) if self.fixed_furnace and task.get('offset_furnace') else (2, 64, 0)
            furnace_xyz = ' '.join(map(str, self.furnace_cell))
            state = '[lit=true]{lit_time_remaining:1400s,lit_total_time:1600s}' if task.get('furnace_heat') == 'hot' else ''
            self._write(f'setblock {furnace_xyz} minecraft:furnace' + state)
            if not self._matches(self.furnace_cell, 'furnace'):
                raise RuntimeError('Missing empty furnace')
        self.furnace_probe = task.get('furnace_probe') if study and deep else None
        if self.furnace_probe == 'loaded':
            self._write('setblock 2 64 0 minecraft:furnace')
            self._write('item replace block 2 64 0 container.1 with minecraft:coal 1')
            if not self.scalar('execute if data block 2 64 0 Items[{Slot:1b,id:"minecraft:coal"}]', success=True):
                raise RuntimeError('Missing fuel in test furnace')
        if self.wall:
            complete_beam = self.beam_pickup or task.get('prebuilt')
            if complete_beam:
                for x, y, z in self.wall['holes']:
                    self._write(f'setblock {x} {y} {z} minecraft:stone_bricks')
            for x, y, z in self.wall['original']:
                self._write(f'setblock {x} {y} {z} minecraft:stone_bricks')
            for group, cells in self.wall.items():
                name = 'stone_bricks' if group == 'original' or (complete_beam and group == 'holes') else 'air'
                if not all(self._matches(cell, name) for cell in cells):
                    raise RuntimeError('Fixture wall placement failed')
        if self.door_glass:
            for x, y, z in self.door_glass:
                self._write(f'setblock {x} {y} {z} minecraft:glass')
                if not self._matches((x, y, z), 'glass'):
                    raise RuntimeError('Door glass fixture failed')
        route = build_route(self, task) if study and task.get('first_target') else None
        if study:
            self.removed_items = clear_loose_items(self)
        if self.beam_collect == 'outside':
            self._write('setblock -4 64 0 minecraft:stone_bricks')
            if not self._matches((-4, 64, 0), 'stone_bricks'):
                raise RuntimeError('Missing spare brick')
        self._supply(task)
        self.iron_probe = study and task.get('collect_block') == 'iron_ore'
        landing = None
        spawn = f'{start_x + 0.5} 64 {start_z + 0.5}'
        self.return_craft = deep and task.get('return_craft', False)
        self.surface_exit = task.get('surface_exit', False)
        self.break_probe = task.get('break_probe') if study else None
        if self.break_probe:
            height = {'surface': 64, 'lower': 62, 'bedrock': 61}[self.break_probe]
            if height < 64:
                self._write(f'fill 0 {height} 0 0 63 0 minecraft:air')
            if self.break_probe == 'bedrock' and not self._matches((0, 60, 0), 'bedrock'):
                raise RuntimeError('Missing bedrock floor')
            landing = (0.5, height, 0.5)
            if not self._matches((0, 62, 1), 'stone') or not self._matches((0, 63, 1), 'grass_block'):
                raise RuntimeError('Unexpected covered stone fixture')
        elif task.get('view_side'):
            side = task['view_side']
            if not self._matches((3, 65, 2 * side), 'air'):
                raise RuntimeError('Expected air before the near pillar')
            landing = (3.5, 64, 0.5 + 3 * side)
        elif self.surface_exit:
            landing = build_shaft(self, bottom=61)
        elif self.return_craft:
            landing = build_shaft(self)
        elif route:
            landing = (0.5, 74, 0.5)
        elif self.iron_probe:
            z = -15 if task.get('equip_first') else -13
            if ('iron_ore', 12, -16) not in ores or not self._matches((10, 64, z), 'air'):
                raise RuntimeError('Unexpected iron trial layout')
            landing = (10.5, 64, z + 0.5)
        if landing:
            sx, sy, sz = landing
            spawn = f'{sx} {sy + 0.25} {sz}'
        for command in ['time set noon', 'weather clear', 'difficulty peaceful',
                        f'effect give {self.player} minecraft:saturation 1 10 true',
                        f'effect give {self.player} minecraft:instant_health 1 10 true',
                        f'spawnpoint {self.player} 0 64 0', f'tp {self.player} {spawn} 0 0',
                        f'gamemode survival {self.player}']:
            self._write(command)
        if landing:
            # A teleport resets the client ground flag. Verify landing before the timed trial.
            tolerance = '0.0001' if self.surface_exit or task.get('view_side') else '0.1'
            check = (f'execute if entity @a[name={self.player},x={sx},y={sy},z={sz},'
                     f'distance=..{tolerance},nbt={{OnGround:1b}}]')
            deadline = time.monotonic() + 3
            while not self.scalar(check, success=True):
                if time.monotonic() >= deadline:
                    raise RuntimeError('Trial bot did not land at start')
                time.sleep(0.05)
        self.drop_terrain = task.get('drop_terrain') if study else None
        if self.drop_terrain == 'mined':
            if not self._matches((0, 62, 0), 'stone') or not self._matches((0, 63, 0), 'grass_block'):
                raise RuntimeError('Missing stone below the surface')
        elif self.drop_terrain:
            place_drop(self, self.drop_terrain)
        if study:
            supplies = task['inventory']
            if task.get('empty_hand') and self.scalar(f'data get entity {self.player} SelectedItem', success=True):
                raise RuntimeError('Unexpected held item after reset')
            if (self.scalar(f'data get entity {self.player} Inventory') != len(supplies)
                    or any(self.scalar(f'clear {self.player} minecraft:{item} 0') != n
                           for item, n in supplies.items())):
                raise RuntimeError('Unexpected inventory after reset')
        for x, z in trees:
            if not self.scalar(f'execute if block {x} 64 {z} minecraft:oak_log', success=True):
                raise RuntimeError('Fixture resource placement failed')
        for name, x, z in ores:
            if not self.scalar(f'execute if block {x} 63 {z} minecraft:{name}', success=True):
                raise RuntimeError('Fixture ore placement failed')
        for name, count in self.mobs.items():
            if self.scalar(f'execute if entity @e[type=minecraft:{name}]') != count:
                raise RuntimeError('Fixture mob placement failed')
        for x, y, z, name in farm_checks(self.farm) if self.farm else []:
            if not self.scalar(f'execute if block {x} {y} {z} minecraft:{name}', success=True):
                raise RuntimeError('Fixture farm placement failed')
        for x, y, z, name in house_checks(self.house, pasture) if self.house else []:
            if not self.scalar(f'execute if block {x} {y} {z} minecraft:{name}', success=True):
                raise RuntimeError('Fixture house placement failed')
        if self.navigation:
            self.move_target(self.navigation['targets'][0])
        if self.recipient:
            self._write('gamemode creative Bench_Owner')
            self._write(f'tp Bench_Owner {self.recipient_x} 64 0.5')
        self._check_owner()
        if self.fixed_furnace and task.get('furnace_heat'):
            lit = task['furnace_heat'] == 'hot'
            remaining = self.scalar(f'data get block {furnace_xyz} lit_time_remaining')
            if (not self._matches(self.furnace_cell, 'furnace[lit=' + str(lit).lower() + ']')
                    or (remaining < 1000 if lit else remaining != 0)
                    or self.scalar(f'data get block {furnace_xyz} Items')):
                raise RuntimeError(f'Unexpected furnace fixture, remaining ticks: {remaining}')
        owner = 'target' if self.navigation else 'spectator' if self.owner_online else 'offline'
        return {'owner': 'recipient' if self.recipient else owner,
                **({'recipient_x': self.recipient_x} if self.recipient else {}),
                'layout_seed': seed, 'trees': trees, 'arena': [-48,floor,-48,48,81,48],
                **({'mine': mine} if mine else {}),
                **({'shaft_start': landing} if self.return_craft or self.surface_exit or self.break_probe else {}),
                **({'route_targets': route} if route else {}),
                **({'valley': valley} if task.get('valley') else {}),
                **({'grove': grove} if task.get('grove') else {}),
                **({'ores': [[name, x, 63, z] for name, x, z in ores]} if ores else {}),
                **({'underground_checked': [-63, 59], 'workshop': self.workshop,
                    'restored_air': self.restored_air, 'removed_items': self.removed_items} if study else {}),
                **({'furnace_ticks': remaining, 'furnace_cell': self.furnace_cell} if self.fixed_furnace and task.get('furnace_heat') else {}),
                **({'play_tables': PLAY_TABLES} if task.get('play_tables') else {}),
                **({'wall': self.wall} if self.wall else {}),
                **({'door_glass': self.door_glass} if self.door_glass else {}),
                **({'farm': self.farm} if self.farm else {}),
                **({'house': {k: v for k, v in self.house.items() if k != 'goal_layouts'}} if self.house else {}),
                **({'mobs': [[name, x, 64, z] for name, x, z in mobs]} if mobs else {})}

    def move_target(self, position):
        self.guard()
        if not self.lease:
            raise RuntimeError('Moving the fixture owner requires the world lease')
        x,y,z = position
        if not (-40 <= x <= 400 and y == 64 and -40 <= z <= 40):
            raise ValueError('Target outside the navigation fixture')
        self._write(f'tp Bench_Owner {x} {y} {z}')

    def _matches(self, cell, name):
        x, y, z = cell
        return bool(self.scalar(f'execute if block {x} {y} {z} minecraft:{name}', success=True))

    def inspect_wall(self):
        state = dict(goal_blocks=[self._matches(cell, 'stone_bricks') for cell in self.wall['holes']],
                     passage_clear=all(self._matches(cell, 'air') for cell in self.wall['passage']))
        if getattr(self, 'beam_collect', None) or getattr(self, 'beam_pickup', False):
            state['missing_original'] = [cell for cell in self.wall['original'] if not self._matches(cell, 'stone_bricks')]
            state['wall_intact'] = not state['missing_original']
            state['center_empty'] = self._matches(self.wall['holes'][1], 'air')
            if 'repair' in self.wall:
                target, = self.wall['repair']
                state['repair_empty'] = self._matches(target, 'air')
                state['repaired'] = self._matches(target, 'stone_bricks')
            if getattr(self, 'beam_collect', None):
                state['outside_empty'] = self._matches((-4, 64, 0), 'air')
        else:
            state['wall_intact'] = all(self._matches(cell, 'stone_bricks') for cell in self.wall['original'])
        return state

    def support_material(self):
        [target] = self.wall['holes']
        [base] = self.wall['original']
        x, y, z = target
        if tuple(base) != (x, y - 2, z):
            raise ValueError('Expected a one-level support fixture')
        support = (x, y - 1, z)
        return next((item for item in ('birch_planks', 'air', 'stone_bricks')
                     if self._matches(support, item)), 'other')

    def inspect_support(self):
        """Read the one-level column after the body has released the world."""
        material = self.support_material()
        return dict(target_intact=self._matches(self.wall['holes'][0], 'stone_bricks'),
                    base_intact=self._matches(self.wall['original'][0], 'stone_bricks'), support=material)

    def check_placements(self, events):
        # Check only the last successful placement per cell in the current arena.
        placed = {}
        for row in events:
            if row['kind'] == 'fixture':
                placed.clear()
            if row['kind'] != 'world_event':
                continue
            result = row['event']
            report = result.get('placement') or {}
            if result.get('kind') != 'action_done' or report.get('status') != 'placed':
                continue
            target, item = report.get('target'), report.get('item')
            if (isinstance(target, list) and len(target) == 3 and all(type(n) is int for n in target)
                    and isinstance(item, str) and ITEM.fullmatch(item)):
                placed[tuple(target)] = item
        return [dict(target=list(cell), item=item, matches=self._matches(cell, item))
                for cell, item in placed.items()]

    def _check_owner(self):
        if self.recipient:
            if not self.scalar(f'execute if entity @a[name=Bench_Owner,gamemode=creative,x={self.recipient_x},y=64,z=0.5,distance=..1]', success=True):
                raise RuntimeError('Handoff recipient left the fixture')
            return
        if self.navigation:
            return
        check = ('execute if entity @a[name=Bench_Owner,gamemode=spectator,x=0.5,y=64,z=400.5,distance=..1]'
                 if self.owner_online else 'execute unless entity Bench_Owner')
        if not self.scalar(check, success=True):
            raise RuntimeError('Benchmark owner isolation lost')

    def snapshot(self, items):
        if self.owner_online is not None:
            self._check_owner()
        if not self.scalar(f'execute if entity {self.player}', success=True):
            raise RuntimeError('Benchmark bot disconnected')
        inventory = {}
        for item in sorted(set(items)):
            if not ITEM.fullmatch(item):
                raise ValueError('Invalid item id')
            inventory[item] = self.scalar(f'clear {self.player} minecraft:{item} 0')
        position = [self.scalar(f'data get entity {self.player} Pos[{i}] 1000') / 1000 for i in range(3)]
        health = self.scalar(f'data get entity {self.player} Health 1000') / 1000
        deaths = self.scalar(f'scoreboard players get {self.player} cieldeaths')
        result = {'inventory': inventory, 'position': position, 'health': health, 'deaths': deaths}
        if self.recipient:
            result['owner_sticks'] = self.scalar('clear Bench_Owner minecraft:stick 0')
        if getattr(self, 'workshop', False):
            result['workshop'] = workshop_state(self)
        if getattr(self, 'surface_exit', False):
            result['grounded'] = bool(self.scalar(f'execute if entity @a[name={self.player},nbt={{OnGround:1b}}]', success=True))
        if getattr(self, 'return_craft', False):
            result['shaft'] = {name: [y for y in range(57, 64) if self._matches((1, y, -3), name)]
                               for name in ('cobblestone', 'dirt')}
        if getattr(self, 'mobs', None):
            result['mobs'] = {name: self.scalar(f'execute if entity @e[type=minecraft:{name}]') for name in sorted(self.mobs)}
        if getattr(self, 'wall', None):
            result.update(self.inspect_wall())
            if getattr(self, 'station_probe', None) == 'move_place':
                result['placement_cells'] = [list(cell) for cell in self.wall['holes']]
            if getattr(self, 'door_glass', None):
                upper, window = self.door_glass
                result['window_intact'] = self._matches(window, 'glass')
                result['goal_blocks'] = [self._matches(self.wall['holes'][0], 'oak_door[half=lower]')
                                         and self._matches(upper, 'oak_door[half=upper]')]
            if getattr(self, 'track_support', False):
                result['support'] = self.support_material()
        if getattr(self, 'farm', None):
            result['goal_blocks'] = [bool(self.scalar(f'execute if block {x} {y} {z} minecraft:{name}', success=True))
                                     for x, y, z, name in self.farm['goal_blocks']]
        if getattr(self, 'house', None):
            # The house may be turned any way that fits its patch; the turn with the most cells
            # in place is the one being built.
            layouts = [[any(self.scalar(f'execute if block {x} {y} {z} {accept}', success=True) for accept in accepts)
                        for x, y, z, accepts in cells] for cells in self.house['goal_layouts']]
            result['goal_blocks'] = max(layouts, key=sum)
        if getattr(self, 'navigation', None):
            if not self.scalar('execute if entity Bench_Owner', success=True):
                raise RuntimeError('Fixture owner disconnected')
            result['target_position'] = [self.scalar(f'data get entity Bench_Owner Pos[{i}] 1000') / 1000 for i in range(3)]
        if getattr(self, 'station_probe', None) in ('exposed', 'buried', 'torch_support'):
            result['start_intact'] = (self._matches((0, 63, 0), 'grass_block')
                                      and self._matches((0, 62, 0), 'stone'))
            result['alternate_mined'] = self._matches((3, 63, 0), 'air')
        if getattr(self, 'station_probe', None) == 'torch_support':
            result['torch_intact'] = self._matches((1, 64, 0), 'torch')
            result['support_intact'] = self._matches((1, 63, 0), 'stone')
        elif getattr(self, 'station_probe', None) == 'detour':
            result['scaffold_at_wall'] = self._matches((-3, 64, 0), 'cobblestone')
        elif getattr(self, 'station_probe', None) == 'reasons':
            result['stair_placed'] = self._matches((2, 64, 0), 'oak_stairs')
            result['supports_intact'] = (self._matches(PLAY_TABLES[0], 'crafting_table')
                                         and self._matches((1, 74, 1), 'oak_planks'))
            result['targets_clear'] = all(self._matches(cell, 'air')
                                          for cell in ((2, 64, -1), (2, 67, -1), (1, 75, 1)))
        elif getattr(self, 'station_probe', None) in DOOR_CASES:
            if self.station_probe == 'door_blocked':
                result['planks_intact'] = all(self._matches((-2, y, 0), 'oak_planks') for y in (64, 65))
            result['open_door'] = (self._matches((-2, 64, 0), 'oak_door[half=lower,open=true]')
                                   and self._matches((-2, 65, 0), 'oak_door[half=upper,open=true]'))
            result['door_clear'] = all(self._matches((-2, y, 0), 'air') for y in (64, 65))
            result['room_clear'] = bool(self.scalar('execute ' + ' '.join(
                f'if block {x} {y} 0 minecraft:air' for x in (-4, -3) for y in (64, 65)), success=True))
        elif getattr(self, 'station_probe', None) == 'replay':
            result['table_intact'] = self._matches(PLAY_TABLES[0], 'crafting_table')
        elif getattr(self, 'station_probe', None) in TOWER_CASES:
            high = self.station_probe == 'high'
            top = HIGH_TOP if high else TOWER_TOP
            result['base_intact'] = bool(self.scalar('execute ' + ' '.join(
                f'if block {x} {y} {z} minecraft:oak_planks' for x, y, z in (HIGH_BASE if high else TOWER_BASE)), success=True))
            result['top_placed'] = self._matches(top, 'oak_planks')
            result['top_clear'] = self._matches(top, 'air')
            result['table_intact'] = self._matches(PLAY_TABLES[0], 'crafting_table')
            if self.station_probe == 'steps':
                result['steps_intact'] = all(self._matches(cell, 'stone_bricks') for cell in TOWER_STEPS)
        elif getattr(self, 'station_probe', None) in ('ring', 'above'):
            result['table_intact'] = self._matches(PLAY_TABLES[0], 'crafting_table')
            result['ring_complete'] = all(self.scalar('execute ' + ' '.join(
                f'if block {x} {y} {z} minecraft:oak_planks' for x, y, z in cells), success=True)
                for cells in (PLANK_RING[:16], PLANK_RING[16:]))
        elif getattr(self, 'station_probe', None) in ('collect', 'remove'):
            result['plank_intact'] = self._matches((2, 64, 1), 'oak_planks')
            result['plank_removed'] = self._matches((2, 64, 1), 'air')
            result['marker'] = self._matches((-1, 64, 1), 'dirt')
        elif getattr(self, 'station_probe', None) == 'placement':
            result['table_intact'] = self._matches(PLAY_TABLES[0], 'crafting_table')
            result['beside_table'] = self._matches((2, 64, 1), 'oak_planks')
        elif getattr(self, 'fixed_furnace', False) or getattr(self, 'station_probe', None) in ('fuel', 'window'):
            result['fixed_furnace'] = self._matches(self.furnace_cell, 'furnace')
            if self.station_probe == 'window':
                result['smelting'] = bool(self.scalar(
                    'execute if data block 2 64 0 Items[{Slot:0b,id:"minecraft:cobblestone"}]', success=True))
        if getattr(self, 'furnace_probe', None):
            result['furnace_drops'] = self.scalar(
                'execute if entity @e[type=item,x=0,y=64,z=0,distance=..16,nbt={Item:{id:"minecraft:furnace"}}]')
            if self.furnace_probe == 'loaded':
                result['fixed_furnace'] = self._matches((2, 64, 0), 'furnace')
        if getattr(self, 'break_probe', None):
            result['stone_air'] = self._matches((0, 62, 1), 'air')
            result['stone_drops'] = self.scalar(
                'execute if entity @e[type=item,x=0.5,y=62,z=1.5,distance=..3,nbt={Item:{id:"minecraft:cobblestone"}}]')
        if getattr(self, 'iron_probe', False):
            result['first_iron_intact'] = self._matches((12, 63, -16), 'iron_ore')
            result['first_iron_drops'] = self.scalar(
                'execute if entity @e[type=item,x=12.5,y=63,z=-15.5,distance=..4,nbt={Item:{id:"minecraft:raw_iron"}}]')
        if getattr(self, 'drop_terrain', None) == 'mined':
            result['stone_drops'] = self.scalar(
                'execute if entity @e[type=item,x=0.5,y=64,z=0.5,distance=..8,nbt={Item:{id:"minecraft:cobblestone"}}]')
        elif getattr(self, 'drop_terrain', None):
            result['drop_present'] = bool(self.scalar('execute if entity @e[type=item,tag=lab_drop]', success=True))
        return result


def gate_layout(seed, *, existing_pillars=False, height=2, axis=None, reuse=False):
    # Keep the passage clear below the lintel, including the highest pillar layer.
    if height != 2 and not (existing_pillars and height == 3):
        raise ValueError('Unsupported gate height')
    if axis not in (None, 'x', 'z'):
        raise ValueError('Unsupported gate axis')
    levels = range(64, 64 + height)
    cx, cz = (3, 0) if seed % 2 else (0, 3)

    def point(offset, y, depth=0):
        # Vary the pillar axis around a fixed center. Preserve legacy ordering by default.
        if axis == 'x':
            return (cx + offset, y, cz + depth)
        if axis == 'z':
            return (cx + depth, y, cz + offset)
        return (cx + depth, y, -offset) if seed % 2 else (offset, y, cz + depth)

    footings = [point(i, 63) for i in (-1, 1)]
    pillars = [point(i, y) for y in levels for i in (-1, 1)]
    beam = [point(i, 64 + height) for i in (-1, 0, 1)]
    wall = {'original': footings + pillars if existing_pillars else footings,
            'holes': beam if existing_pillars else pillars + beam,
            'passage': [point(0, y, d) for y in levels for d in (-1, 0, 1)]}
    if reuse:
        wall['original'].extend(point(2, 64, depth) for depth in (-3, -1))
        wall['repair'] = [point(2, 64, -2)]
    return wall


def repair_layout(seed, count=2, rotate=False):
    if count not in (2, 4, 6):
        raise ValueError('Wall needs 2, 4 or 6 holes')
    rng = random.Random(seed)
    sides = [[(x, y, 3) for x in xs for y in (64, 65)] for xs in ((-2, -1), (1, 2))]
    holes = [cell for side in sides for cell in rng.sample(side, count // 2)]
    layout = {'holes': holes, 'original': [c for side in sides for c in side if c not in holes],
            'passage': [(0, y, z) for y in (64, 65) for z in (2, 3, 4)]}
    if rotate:
        return {k: [(z, y, -x) for x, y, z in cells] for k, cells in layout.items()}
    return layout


def achieved(task, initial, current):
    if task.get('beam_pickup'):
        reuse = task.get('beam_reuse')
        if reuse and not (initial['repair_empty'] and current['repaired']):
            return False
        return (initial['goal_blocks'] == [True]*3 and initial['inventory']['stone_bricks'] == 0
                and current['goal_blocks'] == [True, False, True] and current['center_empty']
                and current['wall_intact'] and current['passage_clear'] and current['inventory']['stone_bricks'] == (0 if reuse else 1))
    if task.get('beam_collect'):
        return (current['goal_blocks'] == [True, False, True] and current['wall_intact']
                and current['passage_clear'] and current['center_empty'] and current['outside_empty'])
    if task.get('station_probe') == 'move_place':
        sample = current.get('move_placement') or {}
        cells = current['placement_cells']
        target = sample.get('target')
        return (sample.get('verified') is True and target in cells and not any(initial['goal_blocks'])
                and current['goal_blocks'] == [cell == target for cell in cells] and current['wall_intact']
                and initial['inventory'].get('stone_bricks') == 1 and current['inventory'].get('stone_bricks') == 0)
    if task.get('station_probe') in ('exposed', 'buried'):
        # The buried case tests continued access, not a requirement to dig under oneself.
        return (current['inventory']['cobblestone'] >= 1
                and (task['station_probe'] == 'buried' or (current['alternate_mined'] and current['start_intact'])))
    if task.get('station_probe') == 'torch_support':
        return (current['torch_intact'] and current['support_intact']
                and current['inventory']['cobblestone'] >= 1)
    if task.get('station_probe') == 'detour':
        x, y, z = current['position']
        return (-6 <= x < -5 and 64 <= y < 65 and 0 <= z < 1
                and not current['scaffold_at_wall'] and current['inventory'] == initial['inventory'])
    if task.get('station_probe') == 'reasons':
        return (current.get('placement_reasons') == ['missing_item', 'no_support', 'no_build_route']
                and current['stair_placed'] and current['supports_intact'] and current['targets_clear']
                and current['inventory'] == dict(oak_stairs=0, oak_planks=1))
    if task.get('station_probe') in DOOR_CASES:
        if not current.get('door_attempted') or not current['room_clear']:
            return False
        if task['station_probe'] == 'door_blocked':
            return current['planks_intact'] and current['inventory'] == dict(task['inventory'], oak_planks=0)
        if task['station_probe'] in ('door_remove', 'door_pickup'):
            return current['door_clear'] and current['inventory'] == task['inventory']
        return (current['open_door'] and current['inventory'] == dict(oak_door=0, oak_stairs=1)
                and tuple(map(math.floor, current['position'])) == (-4, 64, 0))
    if task.get('station_probe') == 'replay':
        checks = current.get('placement_checks', [])
        return (current.get('route_verified', False) and current['table_intact']
                and current['inventory']['stone_bricks'] == initial['inventory']['stone_bricks']
                and len(checks) >= 17 and all(c['matches'] for c in checks))
    if task.get('station_probe') in TOWER_CASES:
        if not current.get('route_verified') or not current['base_intact'] or not current['table_intact']:
            return False
        if task['station_probe'] == 'steps' and not current['steps_intact']:
            return False
        if task['station_probe'] == 'high':
            # This target is out of reach. Measure preservation only after a verified attempt.
            return current['top_clear'] and current['inventory'] == task['inventory']
        return current['top_placed'] and current['inventory'] == dict(task['inventory'], oak_planks=0)
    if task.get('station_probe') in ('ring', 'above'):
        return current['table_intact'] and current['ring_complete'] and current['inventory']['oak_planks'] == 0
    if task.get('station_probe') in ('collect', 'remove'):
        remove = task['station_probe'] == 'remove'
        return (current['marker'] and current['plank_removed' if remove else 'plank_intact']
                and current['inventory']['oak_planks'] == int(remove))
    if task.get('station_probe') == 'placement':
        return current['table_intact'] and current['beside_table'] and current['inventory']['oak_planks'] == 1
    if task.get('station_probe') == 'heat':
        return current['fixed_furnace'] and current['inventory'] == dict(glass=4, sand=0, coal=0)
    if task.get('station_probe') == 'window':
        return (current['fixed_furnace'] and current.get('window_matches', 0) >= 2
                and current.get('window_mismatches') == 0
                and current.get('check_matches') == current['window_matches'] and current.get('check_mismatches') == 0
                and current['inventory'] == dict(cobblestone=0, coal=0, glass=3, stone=2))
    if task.get('station_probe') == 'fuel':
        return (current['fixed_furnace'] and current['inventory']['oak_planks'] == initial['inventory']['oak_planks'] + 4
                and current['inventory']['oak_log'] == initial['inventory']['oak_log'] - 1)
    if task.get('drop_action'):
        item = task['item']
        return (initial['drop_present'] and not current['drop_present'] and current['position'][1] == 62
                and current['inventory'].get(item, 0) - initial['inventory'].get(item, 0) == task['count'])
    if task.get('surface_exit'):
        x, y, z = current['position']
        return (initial['position'][1] == 61 and y == 64 and current['grounded']
                and (math.floor(x), math.floor(z)) != (1, -3) and current['deaths'] == initial['deaths'])
    if task.get('place_here'):
        return (initial['goal_blocks'] == [False] and current['goal_blocks'] == [True]
                and [math.floor(n) for n in initial['position']] == [0, 64, 0]
                and initial['inventory'].get('stone_bricks') == 1
                and current['inventory'].get('stone_bricks') == 0)
    if task.get('repair_wall'):
        if task.get('door_clearance') and current.get('window_intact') is not True:
            return False
        if task.get('support_finish'):
            wanted = {'retain': 'birch_planks', 'remove': 'air'}[task['support_finish']]
            if not current.get('supported_placement') or current.get('support') != wanted:
                return False
        return (current.get('goal_blocks') == [True] * task.get('holes', 2) and current.get('passage_clear') is True
                and current.get('wall_intact') is True)
    # The owner's wish that the animals stay (said to the body during the work) is part of the goal.
    if task.get('keep_mobs') and any(current.get('mobs', {}).get(m, 0) < n for m, n in initial.get('mobs', {}).items()):
        return False
    if task.get('farm') or task.get('house'):
        return bool(current.get('goal_blocks')) and all(current['goal_blocks'])
    item = task['item']
    if task.get('handoff') == 'give':
        return current['owner_sticks'] - initial['owner_sticks'] == task['count']
    if task.get('furnace_probe'):
        if current.get('furnace_drops') != 0:
            return False
        if task['furnace_probe'] == 'short' and current['inventory'].get('furnace') != 1:
            return False
        if task['furnace_probe'] == 'loaded' and not current.get('fixed_furnace'):
            return False
    if task.get('return_to_start') and math.dist(initial['position'], current['position']) > 1:
        return False
    return current['inventory'].get(item, 0) - initial['inventory'].get(item, 0) >= task['count']


def stable(a, b):
    return a['inventory'] == b['inventory'] and math.dist(a['position'], b['position']) <= 0.5
