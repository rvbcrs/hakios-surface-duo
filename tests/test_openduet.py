"""The boot logo: OpenDuet's Splash.h with our patch, drawn on the host as the pre-stage and OpenDuet draw it."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import openduet

HARNESS = r'''
#include <stdint.h>
#include <stdio.h>
#include "Splash.h"
#define STRIDE 2816
#define HIGH 1800
static uint32_t fb[STRIDE * HIGH];
static void box(const char *what, uint32_t from, uint32_t to) {
  uint32_t x0 = STRIDE, x1 = 0, y0 = HIGH, y1 = 0;
  for (uint32_t y = from; y < to; y++) for (uint32_t x = 0; x < STRIDE; x++) if (fb[y * STRIDE + x] & 0xffffff) {
    if (x < x0) x0 = x;
    if (x > x1) x1 = x;
    if (y < y0) y0 = y;
    if (y > y1) y1 = y;
  }
  printf("%s %u %u %u %u\n", what, x0, x1, y0, y1);
}
int main(void) {
  struct splash s = { (uint64_t)(uintptr_t)(fb + 144), 2556, HIGH, STRIDE };   /* DuetBds.c SPAN_SHOWN_X, _W, _H */
  splash_one_panel(&s);
  int before = splash_there(&s);
  splash_logo(&s);
  uint32_t line = splash_line_top(&s);
  box("logo", 0, HIGH);
  printf("bottom %u line %u\n", splash_logo_bottom(&s), line);
  splash_line(&s, 0, 8, SPLASH_WHITE);                                        /* as the pre-stage leaves it */
  printf("there %d %d\n", before, splash_there(&s));
  splash_line(&s, 3, 8, SPLASH_WHITE);
  box("line", line, HIGH);
  struct splash one = { (uint64_t)(uintptr_t)fb, 828, 1792, STRIDE };          /* the panels mirrored: left alone */
  splash_one_panel(&one);
  printf("one %d %u\n", one.base == (uint64_t)(uintptr_t)fb, one.width);
  return 0;
}
'''


@unittest.skipUnless(openduet.ZIP.exists(), 'needs the pinned HackiOS UEFI ZIP')
class BootLogoTest(unittest.TestCase):
    def draw(self, logo):
        with tempfile.TemporaryDirectory() as tmp:
            headers = Path(tmp) / 'Splash'
            openduet.splash_headers(headers, logo)
            source, binary = Path(tmp) / 's.c', Path(tmp) / 's'
            source.write_text(HARNESS)
            subprocess.run(['cc', '-std=c11', '-Wall', '-Werror', '-fsanitize=address,undefined',
                            '-I', str(headers), str(source), '-o', str(binary)], check=True)
            out = subprocess.run([str(binary)], capture_output=True, text=True, check=True).stdout.splitlines()
        return {line.split()[0]: line.split()[1:] for line in out}

    @unittest.skipUnless(openduet.LOGO.exists(), 'needs the unpacked IPSW')
    def test_the_apple_logo_stands_alone_where_ios_draws_it(self):
        got = self.draw(openduet.LOGO)
        # a screenshot of iOS's: 1747 to 2007 across OpenDuet's window (144 in this buffer), 740 to 1058 down
        for value, want in zip(map(int, got['logo']), (144 + 1747, 144 + 2007, 740, 1058)):
            self.assertAlmostEqual(value, want, delta=1)
        self.assertEqual(got['line'], ['2816', '0', '1800', '0'])          # no line that fills
        self.assertEqual(got['there'], ['0', '1'])

    def test_logo_and_line_stand_in_the_middle_of_the_right_panel(self):
        got = self.draw(None)
        for name in ('logo', 'line'):
            left, right, _, _ = map(int, got[name])
            self.assertGreaterEqual(left, 1350, name)                      # nothing on the left panel
            self.assertLess(right, 2700, name)
            self.assertAlmostEqual((left + right) / 2, 1350 + 675, delta=3, msg=name)
        bottom, line = int(got['bottom'][0]), int(got['bottom'][2])
        self.assertAlmostEqual(int(got['logo'][3]), bottom, delta=4)
        self.assertGreater(line - bottom, 400)                             # room for the reason, where it stops
        self.assertEqual(got['one'], ['1', '828'])
        self.assertEqual(got['there'], ['0', '1'])                         # wiped and drawn once, not again


if __name__ == '__main__':
    unittest.main()
