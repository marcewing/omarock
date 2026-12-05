# omarock's audio bus

An optional PipeWire output, **omarock**, that all of omarock's sound goes into:
mpd's, and Spotify's (Soloist). omarock's settings call it **omarock's sound
output**. The bus plays into one output you choose, and nowhere else. It gives
you:
- **One volume for every source,** omarock's knob, whatever is playing.
- **One pinned output.** omarock's sound never falls back to another output when
  yours goes away, and nothing can move it. That matters on a machine with
  outputs that must never carry music, such as a radio transmitter's audio
  interface, or a TV's HDMI input in another room. If your output goes away, the
  bus waits, silent.

Without it, mpd plays wherever its config says, with its own volume, and Soloist
into the default output, with its own: omarock's knob sets whichever is playing.

```
mpd ─────────┐
             ├──► omarock (bus) ──► your output
Soloist ─────┘
```

## Set it up

The easy way: **Set up…** on the Sound tab of omarock's settings: pick the output in
its window, then a terminal does what follows (asking before it changes
mpd.conf), and restarts Spotify's player (if you have it) to play into the bus.
`./install sound` from your clone asks which output itself. By hand:

1. **Pick the output** the bus plays into. Its node name is the second column of:
   ```bash
   pactl list sinks short
   ```
2. **Install the bus,** from your omarock clone (the plugin's folder,
   `~/.config/omarchy/plugins/marcewing.omarock`, or a clone of your own):
   ```bash
   tools/install-audio --start --output alsa_output.usb-Your_Card-00.analog-stereo
   ```
   It remembers the output in `~/.config/omarock/audio-output`, so later installs
   need no `--output`, and the guard (below) holds the bus to that output: an
   edit to the bus's own settings alone doesn't move omarock's sound. It also
   remembers which device the output is (`audio-output-device.json`: the port
   it's plugged into, its serial number), so plug it in first: two devices of
   the same model with no serial number can swap names when one is plugged in
   again, and the guard lets the bus play only into the device it was. With
   another of the same model plugged in, install-audio says so: keep yours in
   the same port, or install again after moving it. Check: `wpctl status` lists
   an output called "omarock", and `pw-link -l` shows `omarock.output` going to
   your output, and only there.
3. **Point mpd at the bus,** with its own volume at full. Add this to
   `~/.config/mpd/mpd.conf`, in place of any `audio_output` block it has (keep a
   copy of that, to go back):
   ```
   audio_output {
       type        "pipewire"
       name        "omarock"
       target      "omarock"
       mixer_type  "none"
   }
   ```
   Then set the bus's volume (`tools/omarock-volume 40`, say) and
   `systemctl --user restart mpd`. Check: `mpc outputs` shows "omarock", and
   `pw-link -l` shows `mpd.omarock` going into `omarock`.
4. **If you have Spotify,** restart its player, which picks its output as it
   starts: `systemctl --user restart omarock-soloist`. Until then it plays
   into your default output, and the guard cuts that, so Spotify is silent.

omarock finds the bus by itself: its knob, `+` and `-` then set the bus's volume.

**Volume afterwards:**
- `mpc volume` and MPRIS volume no longer change anything, since mpd has no mixer.
  Use omarock, or `tools/omarock-volume [N|+N|-N]`.
- Omarchy's volume keys still set your output's own volume, so there are two in a
  row: your output's, then the bus's.

## What's in it

| File | What it does |
| --- | --- |
| `omarock-bus.conf` | The bus, as its own `pipewire -c` process (as PipeWire's filter-chain.service runs), so it starts and stops without restarting PipeWire. Its output is pinned (`@OUTPUT@`, filled in by `tools/install-audio`): no fallback, no move, and silent while the output is missing. |
| `omarock-bus.service` | Runs it (bound to pipewire.service). |
| `omarock-players.conf` | PipeWire client config, for `~/.config/pipewire/client.conf.d/`. mpd's stream and Soloist's stay on the bus, wait silently while it's missing, and keep their own volume at full. |
| `omarock-guard.py`, `.service` | Watches PipeWire's links, and cuts any made by hand (`pw-link`, a patchbay) that would take omarock's sound off its path, or the bus's own link into any output but the one `install-audio` pinned, and into any device but the one it was then (another device given its name). PipeWire reuses a removed link's number, so it cuts a link only while it's still the one it judged. A link it couldn't check or cut (PipeWire didn't answer, or refused) is tried again each second until it's gone. It logs each cut, and each one it couldn't make, and shows a notification, at most once every ten minutes for the same pair. Recorders may listen in. |
| `test-bus.py` | All of the above, on a throwaway PipeWire with silent fake outputs, never your real one. |
| `test-device.c` | For `test-bus.py`: a stand-in sound card on its throwaway PipeWire (a device with a port and a model, and its silent output), to plug in and take out. |

The installer copies these from a commit, never from your working tree, so a
half-done edit can't change where the sound goes on the next restart.

## Remove it, in reverse

**Remove…** on the Sound tab of omarock's settings, `./install --remove sound`, and
`./install --uninstall` do this, asking first, and put back the output mpd had
before. By hand:

1. Take omarock's `audio_output` block out of mpd.conf (put your old one back, if
   you had one), and `systemctl --user restart mpd`.
2. Then:
   ```bash
   systemctl --user disable --now omarock-bus omarock-guard
   rm -f ~/.config/systemd/user/omarock-bus.service ~/.config/systemd/user/omarock-guard.service
   systemctl --user daemon-reload
   rm -rf ~/.local/share/omarock/audio
   rm -f ~/.config/pipewire/client.conf.d/50-omarock-players.conf ~/.config/omarock/audio-output \
     ~/.config/omarock/audio-output-device.json
   ```
