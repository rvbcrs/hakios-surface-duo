"""Holes: the parts of an image that are not ours to give, cut out by us and filled in on the user's computer.

A hole is zeros of the part's own length, so nothing after it moves. The list of holes travels with the image and says
where each part goes, what it is called and which SHA-256 it must have.
"""
from dataclasses import dataclass
import hashlib


@dataclass(frozen=True)
class Hole:
    at: int
    size: int
    source: str
    sha256: str


def punch(data, parts, times=None):
    """DATA without PARTS ({name: bytes}), and the holes in order. Each part has to be there exactly once, or as often
    as TIMES ({name: count}) says."""
    holes = []
    for source, part in parts.items():
        found, at = [], data.find(part) if part else -1
        while at >= 0:
            found.append(at)
            at = data.find(part, at + 1)
        wanted = (times or {}).get(source, 1)
        if len(found) != wanted:
            raise ValueError(f'{source} is in the image {len(found)} times, not {wanted}')
        holes.extend(Hole(at, len(part), source, hashlib.sha256(part).hexdigest()) for at in found)
    holes.sort(key=lambda hole: hole.at)
    for one, following in zip(holes, holes[1:]):
        if one.at + one.size > following.at:
            raise ValueError(f'{one.source} and {following.source} overlap')
    cut = bytearray(data)
    for hole in holes:
        cut[hole.at:hole.at + hole.size] = bytes(hole.size)
    return bytes(cut), holes


def fill(data, holes, parts):
    """DATA with every hole filled in from PARTS, each part checked first."""
    whole = bytearray(data)
    for hole in holes:
        part = parts.get(hole.source)
        if part is None:
            raise ValueError(f'{hole.source} is missing')
        if len(part) != hole.size or hashlib.sha256(part).hexdigest() != hole.sha256:
            raise ValueError(f'{hole.source} is another version than the one this image was built with')
        if any(whole[hole.at:hole.at + hole.size]) or hole.at + hole.size > len(whole):
            raise ValueError(f'The place of {hole.source} is not empty')
        whole[hole.at:hole.at + hole.size] = part
    return bytes(whole)
