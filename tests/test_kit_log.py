"""A log made fit to post, and how far a start came (tools/kit_log.py). Every value here is made up."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import kit_log

GUID = b'12345678-9ABC-4DEF-8123-456789ABCDEF'
KEPT = b'''panic(cpu 0 caller 0xfffffff0): test
hakios: something is BROKEN
[    1.234567] systrace: SpringBoard[32] access(0x1, 0x0) "/x" = 0
[    1.234568] identity: something
ssc: posture 2: 9
CA::OGL::MetalContext and std::__1::vector 09:47:12.123
spihid: serial engine at 0x9a000; reset gpio4
net_test: en0: inet <address> netmask 255.255.255.0
bt: the serial engine's protocol 2
adsp: audio adsp: something
hakios: the boot logo goes, 9 looks at the wallpaper after SpringBoard asked: it has its content
'''
PRIVATE = b'''lx: heard: channel  11 (2462 MHz)  -61 dBm  aa:bb:cc:dd:ee:ff  RSN, 3 times  "MyNetwork"
    <WiFiScanObserverNetwork : 0x1 SSID='MyNetwork' BSSID='aa:bb:cc:dd:ee:ff' RSSI=-61>,
apple80211: in this run: get 1 (SSID) MyNetwork
apple80211: a join: "MyNetwork"
2026-12-23 09:47:12.123 wifid[34:677] -[WiFiManager join]: MyNetwork
loc: position report 3: 52.3702, 4.8952
wlan: mac AA-BB-CC-DD-EE-FF
wlan: mac aabbccddeeff
net_test: en0: inet 192.168.7.23 netmask 255.255.255.0
en0: fe80::1c2d:3eff:fe4a:5b6c%en0 and 2001:db8:1:2:3:4:5:6
locationd: <+52.37021611,+4.89516790> +/- 5.00m
weather: latitude=52.3702 longitude: 4.8952
androidboot.serialno=0123456789ABCDEF androidboot.mode=normal
identity: serial number F2LXK0ABCDEF, ECID 0x1a2b3c4d5e6f (a random one)
modem: IMEI 490154203237518
own partition: unique 12345678-9ABC-4DEF-8123-456789ABCDEF
mail: someone@example.org
wpa: ssid=MyNetwork psk=no
sim: ICCID 8931440400000012345
sms: from +31612345678
gnss: $GPGGA,094712.00,5222.2126,N,00453.7123,E,1,08
mDNSResponder: Annas-iPhone.local.
2026-12-28 09:47:12.123 bluetoothd[71:677] Device found: name 'Annas Headphones'
bt: <#12 17 bytes: 04 3e 0f 02 01 00 00 ff ee dd cc bb aa 41 6e 6e 61
logkeep| bt: ~#13 9 bytes: 04 0f 02 ff ee dd cc bb aa
audioaccessoryd[90]: nearby 'Annas Headphones'
'''
SECRETS = (b'MyNetwork', b'aa:bb:cc', b'AA-BB-CC', b'aabbccddeeff', b'192.168.7.23', b'fe80::', b'1c2d', b'2001:db8', b'52.37',
           b'4.89', b'0123456789ABCDEF', b'F2LXK0ABCDEF', b'1a2b3c4d5e6f', b'490154203237518', GUID, b'someone@',
           b'8931440400000012345', b'31612345678', b'5222.2126', b'Annas', b'ff ee dd', b'41 6e 6e')


def test_nothing_private_is_left():
    for log in (PRIVATE, b'logkeep| ' + PRIVATE.replace(b'\n', b'\nlogkeep| ')):
        out = kit_log.clean(KEPT + log)
        for secret in SECRETS:
            assert secret not in out and secret.lower() not in out.lower(), secret


def test_what_a_reader_needs_is_left():
    out = kit_log.clean(PRIVATE + KEPT)
    for line in KEPT.splitlines():
        assert line in out.splitlines()
    assert b'androidboot.mode=normal' in out


def test_how_far_it_came():
    assert kit_log.reached(KEPT) == 'lockscreen'
    assert kit_log.reached(b'hakios: the boot logo goes, 300 looks at the wallpaper after SpringBoard asked: it still has no content\n') == 'lockscreen'
    assert kit_log.reached(b'MiniIOSurface: opened by SpringBoard[32], type 0\n') == 'springboard'
    assert kit_log.reached(b'com.apple.xpc.launchd|2026-12-23 09:44:51.078404 <Notice>: hello, launchd\n') == 'launchd'
    assert kit_log.reached(b'Darwin Kernel Version 12377.121.6: Fri Dec 11\n') == 'kernel'
    assert kit_log.reached(b'') == 'nothing'


@pytest.mark.parametrize('kept', [b'logkeep| ' + KEPT.replace(b'\n', b'\nlogkeep| ')])
def test_the_log_of_an_earlier_start_does_not_count(kept):
    assert kit_log.reached(kept) == 'nothing'
    assert kit_log.reached(b'Darwin Kernel Version 1\n' + kept) == 'kernel'
