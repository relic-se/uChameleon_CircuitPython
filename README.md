# μChameleon Pedal
CircuitPython guitar effects pedal based around the Raspberry Pi Pico 2 and the TLV320AIC3204.

## Hardware

This firmware is designed to be used with the latest version of [this hardware](https://github.com/relic-se/uChameleon_Hardware). If you would like to use your own hardware device, follow the pin mapping provided by the aforementioned repository.

It needs CircuitPython 11.0.1 or later, which `build/flash.sh` installs. On an older version the distortion program doesn't start, because it uses the anti-aliasing that `audiofilters.Distortion` has since that release.

## Remote control

With a Raspberry Pi Pico 2 W, the settings of the pedal can be changed from a phone or computer over wifi. A plain Pico 2 doesn't have a radio and runs the same firmware without it. Bluetooth isn't used, because CircuitPython doesn't support it on the radio of the Pico W boards.

To use it, flash the board with the `raspberry_pi_pico2_w` build of CircuitPython (`build/flash.sh raspberry_pi_pico2_w`, and the same board id for `build/install.sh`), and install the firmware as usual.

### First connection

1. Join the network `uChameleon_XXXX` with the password `uchameleon_XXXX`. XXXX is the last four characters of the id of your board, so each pedal has its own.
2. The page of the pedal opens by itself as the sign-in page of the network, as it does for the wifi of a hotel. If it doesn't, open http://uchameleon.internal or http://uchameleon-XXXX.local (XXXX is the id of your board, in lowercase). The pedal answers for those names and for the connectivity checks of phones and computers, and for no other name. The address of the pedal, http://192.168.4.1, works too.
3. Choose a pedal password and a new network password. The default network password can't be kept. You can also have the pedal join your wifi network instead of making its own.
4. When both LEDs of the pedal blink, press the left footswitch within 30 seconds. This shows that you have the pedal in your hands, and it is why the pedal can't be taken over by someone in range who knows the default password.
5. The pedal restarts. Join the network again with the new password, open the page and unlock it with the pedal password.

If the pedal joins your own wifi network, `uchameleon.internal` doesn't exist there, because the pedal's own network answers it. The pedal is at `http://uchameleon-XXXX.local` instead, which works on most phones and computers, and it tells your router the name `uchameleon-XXXX`, so the router may show and resolve it too. The page says which name to open before the pedal restarts. The wifi form also has an optional fixed address, such as `192.168.1.50`: the pedal takes it instead of the one that the router chooses, so you know the address before the restart. Choose one that no other device has, outside the range that your router hands out. Set `REMOTE_IP` in `settings.toml` to do the same by hand. The name can be changed too, in the "Pedal name" field (`REMOTE_NAME` in `settings.toml`): `stage-left` makes the pedal `http://stage-left.local`, which helps when you have more than one. Empty keeps `uchameleon-XXXX`.

### Finding the pedal: the Connect page

`connect/index.html` is a page for a website: serve the folder as `/connect/`, or paste what is between its two `EMBED` lines into a "Custom HTML" block of a WordPress page (it has no dependencies, and inside a page it takes the font of the page).

For WordPress there is also a plugin, μChameleon Connect: `python wordpress/build_plugin.py` makes `dist/uchameleon-connect.zip` from the same page (a release has it as an asset). Upload it under Plugins, then add the shortcode `[uchameleon_connect]` to a page, or the block "μChameleon Connect" in the block editor.

- **Look on my network.** A page on https can ask a device of your own network only if the browser lets it, which Chrome and Edge do after asking the person once (Local Network Access). The page asks the addresses that homes use for `/api/hello`, which the pedal answers to any page (and nothing else), and lists the pedals that answer, each with an Open button. Nothing is registered anywhere. Safari, Firefox and every browser on an iPhone don't allow this yet, and the page says so and points to `http://uchameleon-XXXX.local`.
- **Set up with USB.** In Chrome or Edge on a computer, choose the pedal's `CIRCUITPY` drive and the page writes `settings.toml` (wifi, pedal password, optional name and fixed address), restarts the pedal over its serial port and reads the address that the pedal prints (`uChameleon remote: {...}`), so it can open it for you. Having the drive in hand takes the place of the footswitch.
- A new pedal on its own network: `http://uchameleon.internal`.

The page of the pedal uses the look of the website (Montserrat in `www/montserrat.woff2`, a Latin subset of the weights 300 to 600 of the font under the SIL Open Font License, see `www/montserrat-OFL.txt`). Without the file it falls back to the fonts of the device.

The page changes the program, the input and output gain, the input impedance (10, 20 or 40 kΩ, `INPUT_IMPEDANCE` in `settings.toml`), the sample rate, mono and USB audio, and the wifi settings. The program, the gains and the impedance apply right away. The rest are written to `settings.toml` and apply when the pedal restarts, which the page does for you. Set `REMOTE = false` in `settings.toml` to turn wifi off.

### What protects it

- The network of the pedal is protected with WPA2, which encrypts everything that is sent between the pedal and your device.
- The pedal password is never sent. The page proves that it knows it with HMAC-SHA256 on a number that the pedal chooses, and every request is signed with a counter. A request that is copied or changed is refused. After five wrong tries the pedal doesn't answer for 30 seconds.
- Passwords that you change later are hidden before they are sent.
- Nothing can be read or changed before the pedal is set up, other than the setup itself, which needs the footswitch.
- The page is served over plain HTTP, as the Pico doesn't have the memory for HTTPS. Someone who is on the same network and can change the traffic could change the page. On the network that the pedal makes this is only you, as long as you have chosen the network password. Pick a pedal password that is hard to guess, because someone who listens to a signed request can try to guess the password with it.
- The first setup is sent before any password exists. Do it somewhere that you trust.

If you forget the password, hold the left footswitch while powering on the pedal to open the drive over USB, and delete `REMOTE_PASSWORD` from `settings.toml`. The pedal can then be set up again.

### Labelling a program

The page draws the pedal with the knobs, switches and footswitches named for the program that is loaded. Each program holds these names in the docstring at the top of its file, after the license header. The pedal reads that text without running the program, so it doesn't use any memory while the program plays.

```python
"""Distortion

Clip, overdrive, waveshape or lo-fi distortion with a boost and a noise gate.

knobs: TONE, LEVEL, DRIVE
modes: CLIP, OVERDRIVE, WAVESHAPE, LOFI
footswitches: BOOST, BYPASS
"""
```

The first line is the name of the program, and the paragraph after it is the description. The other lines are `key: value, value`, and all of them are optional:

| Key | Values |
|-----|--------|
| `knobs` | The names of the left, middle and right knob |
| `left switch`, `right switch` | The name of the switch, then what it says when it is off and when it is on |
| `modes` | Instead of the two switches above, the name of each of the four positions of the two switches together (both off, right on, left on, both on) |
| `footswitches` | The names of the left and right footswitch |
| `knob steps` | The number of positions of the middle knob, if it picks one of a few things |

A program without a docstring is drawn with the names of the parts of the pedal (`POT0`, `SW0`, `BTN0`), and `"""` has to be used for the quotes, not `'''`. Only the first 40 lines of a file are read.

### Updating the firmware

The page has a Firmware button. It lists the versions on GitHub, and Update downloads the one that is chosen, sends the pedal the files that differ from the ones that it has, and restarts it. This needs a device with internet, which is the case when the pedal has joined your wifi network. When you are on the network that the pedal makes, which has no internet, download the `uChameleon_CircuitPython.zip` of a release first, and choose that file on the same screen. The zip is also the only way to update the libraries.

How it is kept safe:

- Nothing is replaced while the files are sent. They wait in `/update`, and each one is checked against its SHA-256 as soon as it is complete. A file that doesn't match is thrown away.
- The pedal replaces the files when it starts (`updater.py`, called by `boot.py`), one file at a time, and keeps the old ones in `/backup`. If the power goes away halfway, it carries on at the next start.
- The new files are on trial until the pedal has run for 15 seconds. A program that stops with an error, or a pedal that doesn't get that far in three starts, puts the old files back by itself.
- `boot.py`, `code.py` and `settings.toml` are never replaced: the first two have to work for all of the above, and the last one is what you set up. Changes to them need the USB drive.
- The pedal needs room for the files that differ and the old copies of them, and refuses an update that doesn't fit.

The SHA-256 of each file comes with the update, so it finds a download that was damaged but doesn't prove who made it. The update is as trustworthy as the place it was downloaded from, which is the GitHub repository of this project, over HTTPS.

A release zip has `update.json`, which `build/build.py` writes: the version and the size and SHA-256 of each file. The version is also written to `version.txt` on the pedal.
