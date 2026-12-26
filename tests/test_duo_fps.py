import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import duo_fps

LOG = '''fps: 100.000: 60 frames, 10.0 a second while moving (10 in 1000 ms), longest 88 ms, 10 over 20 ms, 10 over 34
rwtouch: notification duo.fps.pages: posted
fps: 101.000: 60 frames, 60.0 a second while moving (60 in 1000 ms), longest 26 ms, 6 over 20 ms, 0 over 34
fps: 102.000: 30 frames, 30.0 a second while moving (30 in 1000 ms), longest 40 ms, 30 over 20 ms, 2 over 34
MiniIOMobileFramebuffer: dispsec: 90 frames in 5010 ms (18 a second), 13000 us each in the driver, after 2000 us waiting for the GPU and, 0
rwtouch: notification duo.fps.settings: posted
fps: 103.000: 50 frames, 50.0 a second while moving (50 in 1000 ms), longest 30 ms, 5 over 20 ms, 0 over 34
rwtouch: notification duo.fps.end: posted
fps: 104.000: 5 frames, 5.0 a second while moving (5 in 1000 ms), longest 80 ms, 5 over 20 ms, 5 over 34
'''


def test_parts_are_what_lies_between_their_names():
    found = duo_fps.parts(LOG)
    assert set(found) == {'pages', 'settings'}
    assert (found['pages']['frames'], found['pages']['ms'], found['pages']['late'], found['pages']['longest']) == (90, 2000, 36, 40)
    assert found['pages']['driver'] == 90 * 13000 and found['pages']['gpu'] == 90 * 2000


def test_table_weighs_the_whole_by_time():
    rows = duo_fps.table(LOG)
    assert rows[0].split()[:3] == ['pages', '45.0', 'fps'] and rows[-1].split()[:3] == ['all', '46.7', 'fps']
    assert duo_fps.table('nothing') == []
