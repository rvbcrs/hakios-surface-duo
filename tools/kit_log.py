"""A start's log: how far it came, and the same log fit to post.

What is taken out is what the port's own lines and iOS's say of the place and the people around the phone: network names,
addresses, positions, serial numbers. It goes by the shape of a line or a value, so read a log before you post it.
"""
import re

# Whole lines: they are about networks, places and devices nearby, and a name in them has no shape of its own.
LINES = re.compile(rb'WiFiScanObserver|(?i:ssid)|\$G[A-Z]{4},|\b(?:wifid|bluetoothd|audioaccessoryd|sharingd|rapportd|nearbyd)\['
                   rb'|(?:^|\| )(?:lx|loc|apple80211): |\bbt: [<>=~]#')          # (the last: Bluetooth's packets, in bytes)
HEX2 = rb'[0-9a-fA-F]{2}'
VALUES = [(re.compile(pattern), instead) for pattern, instead in (
    (rb'\b[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\b', b'<guid>'),
    (rb'(?<![0-9a-fA-F:-])' + HEX2 + rb'(?:([:-])' + HEX2 + rb')(?:\1' + HEX2 + rb'){4}(?![0-9a-fA-F:-])', b'<address>'),
    (rb'(?i)(\bmac(?: address)?[ :=]+)[0-9a-f]{12}\b', rb'\1<address>'),
    # (not a netmask, and not the four numbers of a version)
    (rb'(?<![\w.])(?!255\.)(?!0\.0\.0\.0)(?!127\.)(?:\d{1,3}\.){3}\d{1,3}(?![\w.]*\d)', b'<address>'),
    # IPv6: with :: between hexadecimal groups, or all eight (a time has three, C++ names are no groups)
    (rb'(?i)(?<![\w:])(?:[0-9a-f]{1,4}:)+(?::[0-9a-f]{1,4})+(?![\w:])', b'<address>'),
    (rb'(?i)(?<![\w:])(?:[0-9a-f]{1,4}:){7}[0-9a-f]{1,4}(?![\w:])', b'<address>'),
    (rb'[+-]?\d{1,3}\.\d{3,}\s*,\s*[+-]?\d{1,3}\.\d{3,}', b'<place>'),
    (rb'(?i)((?:latitude|longitude|\blat|\blon)\W{1,4})[+-]?\d{1,3}\.\d+', rb'\1<place>'),
    (rb'(?i)(serial(?:no| ?number)?[=: ]+)(?=[a-z]*\d)[0-9a-z]{8,}', rb'\1<serial>'),
    (rb'(\bECID[=: ]+)\w+', rb'\1<serial>'),
    (rb'(?<!\d)\d{15}(?!\d)', b'<serial>'),
    (rb'(?<!\d)89\d{16,20}(?!\d)', b'<serial>'),              # a SIM card's
    (rb'\+\d{8,15}(?![\d.])', b'<number>'),
    (rb'[\w-]+\.local\b', b'<name>.local'),
    (rb'[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.(?!cpp\b|mm?\b|c\b|h\b)[a-z]{2,}\b', b'<mail>'),
)]

# The last of these that a start's own lines have is how far it came. SpringBoard takes the boot logo away itself: with
# the wallpaper's picture, or after 15 s without (a first start needs minutes for that picture).
STAGES = (('kernel', b'Darwin Kernel Version '), ('launchd', b'com.apple.xpc.launchd|'),
          ('springboard', b' SpringBoard['), ('lockscreen', b'hakios: the boot logo goes, '))
KEPT = b'logkeep| '                 # an earlier start's log, printed by this one (boot-arg logkeep_show=1)


def clean(log):
    out = []
    for line in log.split(b'\n'):
        if LINES.search(line):
            continue
        for pattern, instead in VALUES:
            line = pattern.sub(instead, line)
        out.append(line)
    return b'\n'.join(out)


def reached(log):
    own = b'\n'.join(line for line in log.split(b'\n') if not line.startswith(KEPT))
    return next((name for name, mark in reversed(STAGES) if mark in own), 'nothing')
