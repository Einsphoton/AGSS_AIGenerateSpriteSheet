"""Project character-local pixel effects onto Studio's final, picked atlas.

One timeline, four orthographic views. Keep the original character pixels and
emit independent back/front layers for the engine. See references/consistency.md.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import re

from PIL import Image, ImageColor, ImageDraw

VIEWS = ('front', 'back', 'right', 'left')


def project(view, right, forward, up):
    """Return screen x, screen y, depth toward the camera, in body heights."""
    x, depth = {'front': (-right, forward), 'back': (right, -forward),
                'right': (forward, right), 'left': (-forward, -right)}[view]
    return x, -up, depth


def number(x):
    return type(x) in (int, float) and math.isfinite(x)


def validate(effects):
    if not isinstance(effects, list) or not effects:
        raise ValueError('effects must be a non-empty list')
    for i, effect in enumerate(effects):
        if not isinstance(effect, dict) or not isinstance(effect.get('path'), list) or len(effect['path']) < 2:
            raise ValueError(f'effects[{i}] needs a path with at least two keys')
        last = -1
        for key in effect['path']:
            if (not isinstance(key, list) or len(key) != 4 or not all(map(number, key))
                    or not 0 <= key[0] <= 1 or key[0] <= last):
                raise ValueError(f'effects[{i}]: expected strictly increasing [phase 0..1, right, forward, up]')
            last = key[0]
        pins = effect.get('pins', {})
        if not isinstance(pins, dict) or set(pins) - set(VIEWS):
            raise ValueError('pins must be keyed by view')
        for view, anchors in pins.items():
            if not isinstance(anchors, list) or not anchors:
                raise ValueError(f'empty pin track: {view}')
            last = -1
            for key in anchors:
                if (not isinstance(key, list) or len(key) != 3 or not all(map(number, key))
                        or not effect['path'][0][0] <= key[0] <= effect['path'][-1][0] or key[0] <= last):
                    raise ValueError(f'{view}: pins must be ordered [phase, cell x, cell y] inside the path')
                last = key[0]
        radius, trail = effect.get('radius', .04), effect.get('trail', 0)
        if not number(radius) or not 0 < radius <= .5 or not number(trail) or not 0 <= trail <= 1:
            raise ValueError('radius must be in (0,0.5], trail in [0,1]')
        if not re.fullmatch(r'#[a-fA-F0-9]{6}', str(effect.get('color', '#54ddff'))):
            raise ValueError('effect color must be #RRGGBB')


def sample(path, phase):
    for a, b in zip(path, path[1:]):
        if a[0] <= phase <= b[0]:
            u = (phase - a[0]) / (b[0] - a[0])
            return tuple(x + u * (y - x) for x, y in zip(a[1:], b[1:]))
    return None


def corrections(effect, view, origin, height):
    """Sparse observed socket positions, in exported cell pixels, as offsets from the path."""
    offsets = []
    for t, x, y in effect.get('pins', {}).get(view, []):
        u, v, _ = project(view, *sample(effect['path'], t))
        offsets.append((t, x - origin[0] - u*height, y - origin[1] - v*height))
    return offsets


def draw_cell(size, view, origin, height, effects, phase, scale, loop):
    layers = [Image.new('RGBA', size) for _ in range(2)]
    dots = []
    for effect in effects:
        trail = effect.get('trail', 0)
        path = effect['path']
        offsets = corrections(effect, view, origin, height)
        count = 16 if trail else 1
        for j in reversed(range(count)):
            t = phase - trail * j / count
            if loop and t < 0 and path[0][0] == 0 and path[-1][0] == 1:
                t += 1
            xyz = sample(path, t)
            if xyz is None:
                continue
            u, v, depth = project(view, *xyz)
            dx = dy = 0
            if offsets:
                # Hold the release offset, not the hand position, during free flight.
                dx, dy = (offsets[0][1:] if t <= offsets[0][0] else offsets[-1][1:]
                          if t >= offsets[-1][0] else sample(offsets, t))
            x = round((origin[0] + u*height + dx) / scale)
            y = round((origin[1] + v*height + dy) / scale)
            r = max(0, round(effect.get('radius', .04) * height / scale * (1 - j / count)))
            if x-r < 0 or y-r < 0 or (x+r+1)*scale > size[0] or (y+r+1)*scale > size[1]:
                raise ValueError(f'{view} phase {phase:.3f}: effect clipped; increase Studio padding')
            rgb = ImageColor.getrgb(effect.get('color', '#54ddff'))
            color = tuple(round(c * (1 - .65 * j / count)) for c in rgb)
            dots.append((depth, j, x, y, r, color))
    # Rasterize on the original pixel grid and only then upscale. Each trail
    # sample has its own depth; crossing the torso does not flip the entire arc.
    for depth, j, x, y, r, color in sorted(dots, key=lambda d: (d[0], -d[1])):
        draw = ImageDraw.Draw(layers[int(depth >= 0)])
        for k in range(-r, r+1):
            w = math.isqrt(r*r - k*k)
            draw.rectangle(((x-w)*scale, (y+k)*scale, (x+w+1)*scale-1, (y+k+1)*scale-1), color)
        if not j:
            draw.rectangle((x*scale, y*scale, (x+1)*scale-1, (y+1)*scale-1), '#ffffff')
    return layers


def compose(sheet, atlas, board):
    effects = board.get('effects')
    validate(effects)
    rows = atlas['animations']
    if not rows or set(rows) != set(board['views']) or set(rows) - set(VIEWS):
        raise ValueError('direction mismatch between storyboard and atlas')
    timings = {tuple(f.get('duration') for f in row['frames']) for row in rows.values()}
    if len(timings) != 1 or len(next(iter(timings))) < 2:
        raise ValueError('all directions need the same slot count and durations, at least 2 slots')
    scale = atlas['meta'].get('scale', 1)
    if type(scale) is not int or scale < 1:
        raise ValueError('invalid atlas scale')
    layers = [Image.new('RGBA', sheet.size) for _ in range(2)]
    loop = board.get('kind') == 'loop'
    for view, row in rows.items():
        origin, height = row.get('origin'), row.get('bodyHeight')
        if not origin or len(origin) != 2 or not all(map(number, origin)) or not number(height) or height <= 0:
            raise ValueError(f'{view}: re-export with a floor anchor or supply origin and bodyHeight')
        frames = row['frames']
        for i, f in enumerate(frames):
            phase = i / (len(frames) if loop else len(frames) - 1)
            x, y, w, h = (f[k] for k in ('x', 'y', 'w', 'h'))
            if not (0 <= x < x+w <= sheet.width and 0 <= y < y+h <= sheet.height):
                raise ValueError(f'{view}: cell {i} outside source sheet')
            cells = draw_cell((w, h), view, origin, height, effects, phase, scale, loop)
            for layer, cell in zip(layers, cells):
                layer.paste(cell, (x, y))
    back, front = layers
    return back, front, Image.alpha_composite(Image.alpha_composite(back, sheet.convert('RGBA')), front)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('sheet', type=Path)
    ap.add_argument('atlas', type=Path)
    ap.add_argument('board', type=Path)
    ap.add_argument('--out', type=Path, required=True, help='new output directory')
    a = ap.parse_args()
    try:
        atlas, board = (json.loads(p.read_text(encoding='utf-8')) for p in (a.atlas, a.board))
        with Image.open(a.sheet) as sheet:
            images = compose(sheet, atlas, board)
        a.out.mkdir(parents=True, exist_ok=False)
        for im, name in zip(images, ['behind.png', 'above.png', 'combined.png']):
            im.save(a.out / name)
        atlas['meta'].update(image='combined.png', effects=['behind.png', 'above.png'])
        (a.out / 'combined_atlas.json').write_text(json.dumps(atlas, indent=2, ensure_ascii=False), encoding='utf-8')
    except (ValueError, KeyError, OSError) as exc:
        ap.error(str(exc))


if __name__ == '__main__':
    main()
