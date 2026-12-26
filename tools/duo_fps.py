#!/usr/bin/env python3
"""The frame rate test's result (tools/duo-fps.jobs) out of kernel logs, one line a part, one column block a log.

Reads the display driver's own lines: "fps:" (a second with movement in it: frames, and the time they moved) and the
five-second ones (what a frame took in the driver, and how long it waited for the GPU). No device access.

    python3 tools/duo_fps.py LOG [LOG ...]
"""
from pathlib import Path
import re
import sys

PART = re.compile(r'rwtouch: notification duo\.fps\.(\w+): posted')
FPS = re.compile(r'fps: [\d.]+: \d+ frames, [\d.]+ a second while moving \((\d+) in (\d+) ms\), longest (\d+) ms, (\d+) over 20 ms')
COST = re.compile(r'(\d+) frames in \d+ ms \(\d+ a second\), (\d+) us each in the driver, after (\d+) us waiting for the GPU')


def parts(log):
    """{part: {frames, ms, late, longest, shown, driver, gpu}}, the parts between their names and duo.fps.end."""
    found, part = {}, None
    for line in log.splitlines():
        if name := PART.search(line):
            part = None if name[1] == 'end' else name[1]
        if part is None:
            continue
        sums = found.setdefault(part, dict.fromkeys(('frames', 'ms', 'late', 'longest', 'shown', 'driver', 'gpu'), 0))
        if m := FPS.search(line):
            frames, ms, longest, late = map(int, m.groups())
            sums['frames'] += frames
            sums['ms'] += ms
            sums['late'] += late
            sums['longest'] = max(sums['longest'], longest)
        if m := COST.search(line):
            shown, driver, gpu = map(int, m.groups())
            sums['shown'] += shown
            sums['driver'] += shown * driver
            sums['gpu'] += shown * gpu
    return found


def table(log):
    rows, found = [], parts(log)
    if found:
        found['all'] = {key: (max if key == 'longest' else sum)(p[key] for p in found.values())
                        for key in next(iter(found.values()))}
    for part, s in found.items():
        if s['ms']:
            shown = s['shown'] or 1
            rows.append(f'{part:14} {s["frames"] * 1000 / s["ms"]:5.1f} fps over {s["ms"] / 1000:5.1f} s, '
                        f'{100 * s["late"] / s["frames"]:3.0f}% over 20 ms, longest {s["longest"]:3} ms; '
                        f'driver {s["driver"] / shown / 1000:5.1f} ms, GPU wait {s["gpu"] / shown / 1000:5.1f} ms a frame')
    return rows


if __name__ == '__main__':
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    for name in sys.argv[1:]:
        rows = table(Path(name).read_text(errors='replace'))
        print(name, *(rows or ['no frame rate test in it (duo.fps...)']), sep='\n  ')
