"""Parts that are not ours, cut out of an image and filled in again (tools/kit_fill.py)."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import kit_fill

DATA = b'ours' + b'THEIRS-1' + b'more of ours' + b'THEIRS-2!' + b'end'
PARTS = {'logo': b'THEIRS-1', 'driver:X.efi': b'THEIRS-2!'}


def test_what_is_cut_out_is_gone_and_comes_back():
    cut, holes = kit_fill.punch(DATA, PARTS)
    assert len(cut) == len(DATA) and b'THEIRS' not in cut
    assert [(h.source, h.at, h.size) for h in holes] == [('logo', 4, 8), ('driver:X.efi', 24, 9)]
    assert kit_fill.fill(cut, holes, PARTS) == DATA


def test_a_part_that_is_missing_or_there_twice_stops_the_release():
    for data in (b'ours', DATA + b'THEIRS-1'):
        with pytest.raises(ValueError, match='logo'):
            kit_fill.punch(data, PARTS)


def test_a_part_that_belongs_there_twice_is_cut_out_twice():
    twice = DATA + b'THEIRS-1'
    cut, holes = kit_fill.punch(twice, PARTS, {'logo': 2})
    assert b'THEIRS' not in cut and [h.source for h in holes] == ['logo', 'driver:X.efi', 'logo']
    assert kit_fill.fill(cut, holes, PARTS) == twice


def test_parts_that_overlap_are_refused():
    with pytest.raises(ValueError, match='overlap'):
        kit_fill.punch(DATA, {'logo': b'THEIRS-1', 'driver:X.efi': b'-1more'})


def test_another_version_of_a_part_is_named():
    cut, holes = kit_fill.punch(DATA, PARTS)
    with pytest.raises(ValueError, match='driver:X.efi'):
        kit_fill.fill(cut, holes, {**PARTS, 'driver:X.efi': b'THEIRS-3!'})


def test_a_part_that_was_not_fetched_is_named():
    cut, holes = kit_fill.punch(DATA, PARTS)
    with pytest.raises(ValueError, match='logo'):
        kit_fill.fill(cut, holes, {'driver:X.efi': b'THEIRS-2!'})
