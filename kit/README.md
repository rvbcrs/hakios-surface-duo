# iOS 27.2 on a Microsoft Surface Duo (the first one)

This kit makes a Surface Duo 1 start the iPhone Duo's own iOS 27.2 (`24B91020`), on both screens. It is built on
[HakiOS and HackiOS UEFI](https://github.com/oosexgang) by oosexgang. Your Mac fetches iOS from Apple and the firmware from
Microsoft and makes the images. Nothing of either is in the kit.

![The lock screen over both screens, the home screen over both screens, and the home screen on one with the phone folded
back](screenshots.jpg)

[Watch it start, fold and unfold](https://github.com/user-attachments/assets/1113146a-40eb-4d9f-9590-a72378af31ae): one minute, one
take, with the waiting sped up.

This is a **test release**: it runs on one phone, ours. Read "Before you begin", for some of it cannot be done afterwards.

It is also still a **first raw version**: we made it work, and are still making it fast. In our test release 0.3 shows about 52
frames a second on average while something moves, on a screen that can do 60; release 0.2 showed 50 and release 0.1 showed 38. Where the
picture moves without a stop it now reaches 60. Opening and closing an app is where it still falls behind most, and you see that
as a hitch. (Counted in the log on 26 and 27 December 2026, with iOS started from the computer: the home screen, its pages and the
notifications, and for 0.3 Settings as well. Two runs of one version differ by a few frames a second.) The graphics chip runs at
its full speed for it, and the phone may get warmer before it slows down: 78 °C inside, where that was 70 in release 0.1. What
this costs the battery is not measured.

New in 0.3: sound from the speaker, Bluetooth as far as the table below says, and fewer hitches.

## Before you begin

**1. Install Microsoft's last update first: `2022.902.48`.** On the phone in Android: Settings, System, System update; the
build number under "About phone" ends in `2022.902.48`. iOS uses the modem, Wi-Fi and sensor firmware that update leaves on
the phone. Once Android is gone you cannot install it any more.

**2. Everything on the phone is erased.** Android's apps, photos and messages are gone as soon as iOS is written. Save what
you want to keep. If the bootloader is still locked, unlocking it erases the phone as well.

**3. Not everything works.**

| Seen working on our phone | Not working |
| --- | --- |
| Both screens, unfolded and folded back; turning | Camera |
| Touch | Calls, SMS and mobile data |
| Wi-Fi, Safari | The microphones and the earpiece |
| 3D graphics (Metal) | |
| Sound from the speaker, and the volume keys | |
| Bluetooth: it finds devices. A connection is not confirmed yet, and sound over Bluetooth is untried | |
| Power button, closing the phone, Auto-Lock, turning iOS off | |
| Battery level, charging | |

Expect crashes and slow moments. Do not use it as your only phone.

The speaker is quieter than under Android. Nothing measures its temperature yet, so we keep its power low instead.

**4. Your data is not protected.** The data volume is not encrypted, and most of Apple's security is switched off. Put
nothing on it that others may not see.

**5. iOS has 15 GB for your data**, however large your phone is.

**6. Apple's licence allows iOS on Apple's devices only.** Whether you run it on this one is your own decision and at your
own risk.

**7. Nobody has seen these yet.** If you do one of them you are the first; please tell us how it went.

- Sound, folding and Bluetooth in one start, as this release has them. We have seen sound and Bluetooth with the fold sensor
  off, and folding with the sound off. If the display stops folding or turning by itself, that is why: tell us.
- A first installation over Android with this kit, guided or by hand. On our phone the guide has brought iOS up to date, which
  goes the same way but for the erasing.
- A phone that uses slot a. Ours uses slot b.
- `./duo restore`, and the way back to Android after it.

## What you need

- A Surface Duo 1 with an **unlocked bootloader**, charged to at least half, and a USB cable that carries data.
- A Mac with an Apple chip and 65 GB of free disk space on a disk in macOS's own format (APFS). The download is 16 GB. The
  images were made on macOS 27.3 alone so far: an older macOS may not be able to open Apple's disk images of iOS 27.

The programs it uses come from [Homebrew](https://brew.sh); the installation asks before it installs any. It also asks you to
download TWRP for the Surface Duo, the file `twrp_duo_011.img`, from
[this thread on XDA](https://xdaforums.com/t/recovery-12l-11-unofficial-twrp-for-the-microsoft-surface-duo.4436237/). The kit starts
it from memory and does not install it.

**Unlocking the bootloader** erases the phone. In Android: tap "Build number" in "About phone" seven times, switch on "OEM
unlocking" and "USB debugging" in the developer options, connect the phone, and run `adb reboot bootloader` and then
`fastboot flashing unlock`. Confirm on the phone. Both programs come with `brew install --cask android-platform-tools`; if
Terminal does not know `brew` or `adb`, run `eval "$(/opt/homebrew/bin/brew shellenv)"` first.

**Fastboot** is where the installation wants the phone to be. Switch the phone off (hold the power button until the
screen is black), then hold Volume Down and the power button until it says fastboot.

## Installing

Open Terminal on your Mac and paste this line:

```
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/rvbcrs/hakios-surface-duo/main/start.sh)"
```

It fetches the kit, checks it, puts it in the folder `duo-kit` and guides you through everything. ([This is the script](start.sh),
if you want to read it first.) What it asks of you:

- a yes before it installs programs on your Mac, and your Mac's password if Homebrew itself is missing;
- to download TWRP: it opens the page, and goes on when the file is in Downloads;
- to put the phone in fastboot, twice: for a first look, before hours of downloading, and for the installation;
- to allow the phone, if macOS asks whether an accessory may connect;
- to type `ERASE`, or `UPDATE` when iOS is on the phone already and you keep it. Until then nothing on the phone has changed.

The rest it does by itself. Making the images takes hours, most of it for the download. **If it stops, or you stop it with
Ctrl-C, paste the same line again:** it goes on where it was.

The installation itself goes like this, and stops at the first thing that is not right:

1. It looks whether this is a Surface Duo 1 with the firmware the port was tried with.
2. It copies the phone's own small partitions to `backup/`. **Keep that folder, and share it with nobody:** it holds your
   phone's calibration and serial numbers, and it is the way back.
3. It asks you to type `ERASE`.
4. It writes iOS to the phone's data partition.
5. It starts iOS from memory once and waits for the lock screen, up to five minutes.
6. Only then does it write the boot partition, and reads it back.

Then the phone restarts into iOS, and does so without the computer from then on. After the Apple logo the first start takes
longer than later ones.

What it never writes: the bootloader, the partition table, the modem's firmware, and the calibration partitions.

### By hand

The same in separate steps. Install the programs:

```
brew install bash coreutils gnu-sed grep findutils gnu-tar python@3.12 sevenzip ldid e2fsprogs blacktop/tap/ipsw
brew install --cask android-platform-tools
```

Get `duo-kit.zip` and `SHA256SUMS` from the Releases of the kit's repository, look whether the kit came over whole, and unpack it
in a folder without spaces in its name:

```
shasum -a 256 -c SHA256SUMS
unzip duo-kit.zip
cd duo-kit
xattr -dr com.apple.quarantine .
```

The last line is needed when a browser downloaded the kit. Without it macOS keeps two of its programs from running. Put
`twrp_duo_011.img` in this folder, beside `duo`. Then:

| | |
| --- | --- |
| `./duo check` | Looks whether all is there, and at the phone if it is in fastboot. Changes nothing, and restarts the phone. |
| `./duo build` | Makes the images. Needs no phone. |
| `./duo install` | Installs, as above. |

## A newer kit

Paste the same line in the same folder, and type `1` when it asks what to do with the iOS that is on the phone, and
later `UPDATE`. By hand: unpack
the newer kit over the old folder, so that what was downloaded stays, and run `./duo build` and `./duo update`.

Your data on the phone stays. The iOS that was on it cannot be put back, unless you kept a copy of the older kit's folder.

**Never choose "Wipe" or "Format Data" in TWRP.** iOS is on that partition.

## When it goes wrong

The phone always starts fastboot with Volume Down and the power button: this kit does not touch what that needs. The commands
below are run in the kit's folder: `cd duo-kit` first.

- **It stopped during `./duo install` or `./duo update`:** it says what is on the phone at that point and what to do. Mostly
  that is: put the phone in fastboot and run the same command again. **If it says to leave the phone on, leave it on:** the
  boot partition may be half written then, and the same command goes on from there.
- **iOS does not start, or something in it fails:** put the phone in fastboot and run

  ```
  ./duo log
  ```

  It starts iOS over USB. Do on the phone what goes wrong, press Enter, and attach the file it names to an issue in this
  repository. Say which kit it was, whether the phone uses slot a or b, and what you saw. Names of networks, addresses,
  serial numbers and places are taken out of the log by their shape: read it before you post it.

## Going back to Android

```
./duo restore
```

This writes back the boot partition from the first good copy in `backup/`, after you typed a word. Android's system was never overwritten, but its
data is gone, so it has to begin anew: in the recovery it starts, choose "Factory data reset". If that does not help,
Microsoft has a
[recovery image for the whole phone](https://support.microsoft.com/en-us/surface/recover-surface-duo-if-it-won-t-start).
As said above: we have not gone this way ourselves yet.

## Whose work this is

`NOTICE.md` names everything in the kit, its authors and its licence. Most of it is HakiOS's and HackiOS's work. The
source of our part is in the repository the kit was released from; `docs/building.md` there says how it is built, and
`docs/hakios-epsilon.md` what was found on the way.
