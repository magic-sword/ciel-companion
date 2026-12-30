"""Opt-in free-play conditions shared by the runner and home-server CLI."""
import hashlib

DIAGNOSTICS = {'show_materials': 'materials', 'recent_materials': 'materials-recent', 'trace_pickups': 'pickup'}

FLAGS = {
    'recent_materials': 'include visible materials and keep the last placement in view when visible',
    'show_materials': 'include visible building material coordinates in play observations',
    'trace_pickups': 'record drop and pickup timing without changing play instructions',
    'single_wait': 'reserve body wait for skill scripts during play',
    'carry_history': 'carry bounded decision history at the inline play step limit',
    'repeat_layout': 'reset the arena to the initial seed on every play round',
    'keep_arena': 'retain the world and inventory across reflections',
    'no_play_examples': 'omit the activity examples from the cue',
}


def add_options(parser):
    from world_play import STYLES
    parser.add_argument('--play-style', choices=STYLES, default='baseline')
    for name, help_text in FLAGS.items():
        parser.add_argument('--' + name.replace('_', '-'), action='store_true', help=help_text)


def diagnostics(args):
    return [mode for name, mode in DIAGNOSTICS.items() if getattr(args, name, False)]


def selected(args, mode, parser):
    flags = ['--' + name.replace('_', '-') for name in FLAGS if getattr(args, name, False)]
    style = getattr(args, 'play_style', 'baseline')
    if style != 'baseline':
        flags.extend(['--play-style', style])
    if '--carry-history' in flags and style != 'inline':
        parser.error('carry-history requires inline play')
    if len(diagnostics(args)) > 1:
        parser.error('choose a single world diagnostic')
    if '--repeat-layout' in flags and '--keep-arena' in flags:
        parser.error('repeat-layout resets the arena and cannot be combined with keep-arena')
    if flags and mode != 'play':
        parser.error('play variants require play')
    return flags


# Pin the reviewed example sentence. Recheck the experiment if the text changes.
EXAMPLE_SHA256 = 'a5792dd7d691b7a8e9a04e3af026367e484f2958c9ce3db26d1e4749de12c1e8'


def play_cue(note, omit_examples):
    if not omit_examples:
        return note
    sentences = note.split('。')
    matches = [s for s in sentences if hashlib.sha256(s.encode()).hexdigest() == EXAMPLE_SHA256]
    if len(matches) != 1:
        raise ValueError('Check world_play.md before using the no-examples condition')
    sentences.remove(matches[0])
    return '。'.join(sentences)


def canopies(trees):
    """Add landmarks outside the shared ore, mob and workbench footprints."""
    for x, z in trees:
        # Start above head height. Leaves only replace air, never the trunk.
        for y, radius in ((66, 2), (67, 2), (68, 1)):
            yield (x-radius, y, z-radius), (x+radius, y, z+radius), 'oak_leaves[persistent=true]'


def grove_features(trees):
    yield from canopies(trees)
    for step in range(4):
        yield (-13+step, 64+step, -31+step), (8-step, 64+step, -19-step), 'grass_block'
    # Shallow pool, one block deep, with a rim and a solid floor.
    yield (-8, 62, 18), (8, 63, 29), 'sandstone'
    yield (-6, 63, 20), (6, 63, 27), 'water'


def place_features(world, features):
    for start, end, block in features:
        coords = ' '.join(map(str, (*start, *end)))
        mode = ' replace minecraft:air' if block.startswith('oak_leaves') else ''
        world._write(f'fill {coords} minecraft:{block}{mode}')


def build_grove(world, trees):
    features = list(grove_features(trees))
    place_features(world, features)
    checks = [((0, 67, -25), 'grass_block'), ((0, 63, 23), 'water'),
              ((0, 62, 23), 'sandstone'), *[((x, 68, z), 'oak_leaves') for x, z in trees]]
    if not all(world._matches(cell, block) for cell, block in checks):
        raise RuntimeError('Grove fixture missing a landmark')
    return features


def run_limit(args, mode):
    """Allow long, unrecorded observation only in one retained research arena."""
    if (mode == 'play' and args.keep_arena and not args.record_view
            and args.task == ['lab_valley'] and not getattr(args, 'all', False)):
        return 3 * 3600 + 300
    return 3600


def valley_features():
    # A winding, one-block deep stream. The bed and banks contain the water.
    for x, z in [(-36, 19), (-24, 21), (-12, 23), (0, 23), (12, 21), (24, 19)]:
        yield (x, 62, z-1), (x+11, 63, z+5), 'sandstone'
        yield (x, 63, z), (x+11, 63, z+4), 'water'
    # Grass-covered hill with a walk-in stone cave facing the starting point.
    for h in range(7):
        lo, hi = -13+h, 14-h
        yield (lo, 64+h, -38+h), (hi, 64+h, -19-h), 'grass_block'
        if h:
            yield (lo, 63+h, -38+h), (hi, 63+h, -19-h), 'stone'
    yield (-2, 64, -30), (2, 66, -19), 'air'
    yield (-4, 64, -32), (4, 67, -27), 'air'
    # An empty hut, without utilities or loot.
    yield (18, 63, 11), (24, 63, 17), 'oak_planks'
    yield (18, 64, 11), (24, 66, 17), 'stone_bricks'
    yield (19, 64, 12), (23, 66, 16), 'air'
    yield (18, 64, 14), (18, 65, 14), 'air'
    yield (20, 65, 11), (22, 65, 11), 'air'
    yield (17, 67, 10), (25, 67, 18), 'oak_planks'


VALLEY_TREES = [(-29, -11), (-25, -16), (-32, -18), (-20, -13),
                (-30, 6), (-23, 12), (-17, 14), (25, -12), (29, -18), (32, -9)]


def build_valley(world, trees):
    features = list(valley_features())
    for x, z in VALLEY_TREES:
        features.append(((x, 64, z), (x, 67, z), 'oak_log'))
    features.extend(canopies(trees + VALLEY_TREES))
    place_features(world, features)
    checks = [((0, 63, 24), 'water'), ((0, 70, -26), 'grass_block'),
              ((0, 65, -30), 'air'), ((0, 68, -30), 'stone'),
              ((21, 67, 14), 'oak_planks'), ((18, 65, 14), 'air'),
              *(((x, 64, z), 'oak_log') for x, z in VALLEY_TREES),
              *(((x, 68, z), 'oak_leaves') for x, z in trees + VALLEY_TREES)]
    if not all(world._matches(cell, block) for cell, block in checks):
        raise RuntimeError('Valley fixture missing a landmark')
    return features
