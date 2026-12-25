#!/bin/bash
# iOS 27.2 for a Surface Duo 1: fetches the kit and starts its guide. In Terminal, in the folder where it may go:
#
#   /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/rvbcrs/hakios-surface-duo/main/start.sh)"
#
# The same line goes on where it stopped, and brings a newer kit when there is one. Written for macOS's own bash 3.2.
RELEASE=v0.1-test
FROM=https://github.com/rvbcrs/hakios-surface-duo/releases/download/$RELEASE
LINE='/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/rvbcrs/hakios-surface-duo/main/start.sh)"'
BREW=/opt/homebrew/bin/brew
PYTHON=/opt/homebrew/opt/python@3.12/bin/python3.12

die() {
	echo "$*" >&2
	exit 1
}

yes() {
	local answer
	read -r -p "$1 [y/N] " answer
	case "$answer" in y | Y | yes | YES | Yes) return 0 ;; *) return 1 ;; esac
}

# The kit of the release, unless it is here already. SHA256SUMS goes in last: it says that the kit beside it is whole.
fetch() (
	new=$(mktemp -d) || exit 1
	trap 'rm -rf "$new"' EXIT
	curl -fsSL -o "$new/SHA256SUMS" "$FROM/SHA256SUMS" ||
		die "The kit does not come from $FROM. Is this Mac online? Then run the same line again."
	cmp -s "$new/SHA256SUMS" duo-kit/SHA256SUMS && exit 0
	echo "Fetching the kit, $RELEASE"
	curl -fL --progress-bar -o "$new/duo-kit.zip" "$FROM/duo-kit.zip" ||
		die "The kit does not come from $FROM. Is this Mac online? Then run the same line again."
	(cd "$new" && shasum -a 256 -c SHA256SUMS >/dev/null 2>&1) ||
		die "The kit came over damaged: its checksum is wrong. Nothing was unpacked. Run the same line again."
	rm -f duo-kit/SHA256SUMS
	unzip -qo "$new/duo-kit.zip" -d . && cp "$new/SHA256SUMS" duo-kit/SHA256SUMS ||
		die "The kit could not be unpacked in $PWD. Is there room on the disk?"
)

main() {
	[ -t 0 ] || die "This asks you things, so it has to be run in Terminal itself, like this: $LINE"
	[ "$(sysctl -n hw.optional.arm64 2>/dev/null)" = 1 ] || die "This needs a Mac with an Apple chip."
	case "$PWD" in *" "*) die "This folder has a space in its name: $PWD. Go to one without (cd ~), and run the line again." ;; esac
	if [ -x duo ] && [ -f kit/images.json ]; then           # (the kit's own folder: the kit goes beside itself, not in itself)
		[ "${PWD##*/}" = duo-kit ] || die "This folder is a kit already. Run ./duo here, or this line in another folder."
		cd ..
	fi
	if [ ! -x "$BREW" ]; then
		echo "The kit uses programs from Homebrew (https://brew.sh), which is not on this Mac. Its installer asks for your Mac's password."
		yes "Install Homebrew now?" || die "Nothing was installed. With Homebrew from https://brew.sh on this Mac, run the same line again."
		/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
		[ -x "$BREW" ] || die "Homebrew was not installed. See https://brew.sh, then run the same line again."
	fi
	if [ ! -x "$PYTHON" ]; then
		yes "The kit needs Python 3.12. Install it with Homebrew now?" || die "Nothing was installed. The same line goes on from here."
		"$BREW" install python@3.12
		[ -x "$PYTHON" ] || die "Python 3.12 was not installed. What Homebrew said is above. Then run the same line again."
	fi
	fetch || exit 1
	cd duo-kit && exec ./duo
}

main
