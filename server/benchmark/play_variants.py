"""Opt-in free-play conditions shared by the runner and home-server CLI."""
import hashlib

FLAGS = {
    'keep_arena': 'retain the world and inventory across reflections',
    'no_play_examples': 'omit the activity examples from the cue',
}


def add_options(parser):
    for name, help_text in FLAGS.items():
        parser.add_argument('--' + name.replace('_', '-'), action='store_true', help=help_text)


def selected(args, mode, parser):
    flags = ['--' + name.replace('_', '-') for name in FLAGS if getattr(args, name)]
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


def grove_features(trees):
    """Add landmarks outside the shared ore, mob and workbench footprints."""
    for x, z in trees:
        # Start above head height. Leaves only replace air, never the trunk.
        for y, radius in ((66, 2), (67, 2), (68, 1)):
            yield (x-radius, y, z-radius), (x+radius, y, z+radius), 'oak_leaves[persistent=true]'
    for step in range(4):
        yield (-13+step, 64+step, -31+step), (8-step, 64+step, -19-step), 'grass_block'
    # Shallow pool, one block deep, with a rim and a solid floor.
    yield (-8, 62, 18), (8, 63, 29), 'sandstone'
    yield (-6, 63, 20), (6, 63, 27), 'water'


def build_grove(world, trees):
    features = list(grove_features(trees))
    for start, end, block in features:
        coords = ' '.join(map(str, (*start, *end)))
        mode = ' replace minecraft:air' if block.startswith('oak_leaves') else ''
        world._write(f'fill {coords} minecraft:{block}{mode}')
    checks = [((0, 67, -25), 'grass_block'), ((0, 63, 23), 'water'),
              ((0, 62, 23), 'sandstone'), *[((x, 68, z), 'oak_leaves') for x, z in trees]]
    if not all(world._matches(cell, block) for cell, block in checks):
        raise RuntimeError('Grove fixture missing a landmark')
    return features
