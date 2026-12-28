"""Render a silent, timestamped review copy of the dedicated play camera."""
import argparse
from bisect import bisect_right
import csv
from fractions import Fraction
import json
from pathlib import Path

import av
from PIL import Image


def render(run, observations, output):
    manifest = json.loads((run / 'report.json').read_text(encoding='utf8'))['manifest']
    view = manifest['view']
    folder = view['folder']
    if not folder.startswith('view-') or not folder[5:].isdigit():
        raise ValueError('Invalid camera folder')
    frames = sorted((observations / folder).glob('*.jpg'), key=lambda f: int(f.stem))
    if not frames:
        raise ValueError('No captured frames')
    times = [int(f.stem) for f in frames]
    origin = times[0]
    timeline = output.with_suffix('.csv')
    if output.suffix.lower() != '.mp4' or output.exists() or timeline.exists():
        raise ValueError('Choose a new .mp4 and companion .csv path')

    # Use actual capture times. Leave each sample on screen until the next one.
    with av.open(str(output), 'w', options={'movflags': '+faststart'}) as movie:
        stream = movie.add_stream('libx264', rate=1)
        stream.pix_fmt = 'yuv420p'
        stream.codec_context.time_base = Fraction(1, 1000)
        stream.options = {'crf': '18', 'preset': 'fast', 'bf': '0'}
        for i, path in enumerate(frames):
            with Image.open(path) as image:
                if i == 0:
                    stream.width, stream.height = image.size
                frame = av.VideoFrame.from_image(image.convert('RGB'))
            frame.pts = times[i] - origin
            frame.time_base = Fraction(1, 1000)
            movie.mux(stream.encode(frame))
        movie.mux(stream.encode())

    with timeline.open('x', encoding='utf-8-sig', newline='') as out:
        writer = csv.writer(out)
        writer.writerow(['trace_line', 'event', 'choice', 'seconds_from_first_frame', 'frame_ms', 'age_ms'])
        with (run / 'trace.jsonl').open(encoding='utf8') as log:
            for line, raw in enumerate(log, 1):
                event = json.loads(raw)
                kind = event['kind']
                if kind == 'world_event' and event['event']['kind'] == 'skill_done':
                    kind = 'skill_done'
                if kind not in {'play', 'decision', 'skill_written', 'skill_done', 'reflect', 'reflect_timeout', 'fixture'}:
                    continue
                choice = event.get('do', {})
                t = round(event['t'] * 1000)
                i = bisect_right(times, t) - 1
                inside = origin <= t <= times[-1]
                writer.writerow([line, kind, choice.get('action') or choice.get('kind'), (t - origin) / 1000,
                                 times[i] if inside else '', t - times[i] if inside else ''])
    print(f'{len(times)} frames, start offset {origin / 1000 - view["start"]:.3f}s, '
          f'span {(times[-1] - origin) / 1000:.3f}s, max gap {max([b-a for a,b in zip(times,times[1:])] or [0])}ms')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    parser.add_argument('observations', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    render(args.run, args.observations, args.output)
