"""./duo: iOS 27.2 for a Surface Duo 1, from your own computer. Without a command it goes through the whole installation.
README.md says what each command does."""
import argparse
import subprocess
import sys

import kit_build
import kit_guide
import kit_install


COMMANDS = {
    'check': (kit_install.check, 'is this computer ready, and is the phone in fastboot the right one? Changes nothing'),
    'build': (kit_build.build, 'fetches iOS and the firmware and makes the images. Needs no phone'),
    'install': (kit_install.install, 'puts iOS on the phone. ERASES ANDROID, after asking'),
    'update': (kit_install.update, 'puts a newer build on a phone that has iOS already. Your data on it stays'),
    'log': (kit_install.log, 'starts iOS once over USB and saves its log, fit to post'),
    'restore': (kit_install.restore, 'puts back the boot partition as it was, the first step back to Android'),
}


def main(argv):
    parser = argparse.ArgumentParser(prog='./duo', description=__doc__)
    commands = parser.add_subparsers(dest='command')
    parsers = {name: commands.add_parser(name, help=text) for name, (_, text) in COMMANDS.items()}
    parsers['install'].add_argument('--other-firmware', action='store_true',
                                    help='go on with modem firmware the port was never tried with')
    options = vars(parser.parse_args(argv))
    command = options.pop('command')
    try:
        (COMMANDS[command][0] if command else kit_guide.guide)(**options)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
    except KeyboardInterrupt:
        print('\nStopped.' + ' The same command goes on from here.' * bool(command), file=sys.stderr)
    else:
        return 0
    if not command:                             # (who pasted the line in Terminal is not in the kit's folder)
        print(f'\nTo go on from here, paste the same line again, or: cd {kit_build.ROOT} && ./duo', file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
