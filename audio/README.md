# omarock's audio bus

An optional PipeWire output, **omarock**, that all of omarock's sound goes into:
mpd's, and Spotify's (Soloist). omarock's settings call it **omarock's sound
output**. It gives you **one volume for every source,** omarock's knob,
whatever is playing.

The bus itself is an ordinary app as far as PipeWire is concerned: its output
(`omarock.output`) plays into your default output, follows it when that
changes, and can be moved to another output as you'd move any app's
(Omarchy's audio output switch, pavucontrol, a routing panel); PipeWire
remembers where you moved it. If that output goes away, it falls back to the
default. What stays fixed is the other side: mpd and Soloist play into the bus
and nowhere else.

Without it, mpd plays wherever its config says, with its own volume, and Soloist
into the default output, with its own: omarock's knob sets whichever is playing.

```
mpd ─────────┐
             ├──► omarock (bus) ──► your default output, or where you move it
Soloist ─────┘
```

## Set it up

The easy way: **Set up…** on the Sound tab of omarock's settings: a terminal
does what follows (asking before it changes mpd.conf), and restarts Spotify's
player (if you have it) to play into the bus. `./install sound` from your clone
does the same. By hand:

1. **Install the bus,** from your omarock clone (the plugin's folder,
   `~/.config/omarchy/plugins/marcewing.omarock`, or a clone of your own):
   ```bash
   tools/install-audio --start
   ```
   Check: `wpctl status` lists an output called "omarock", and `pw-link -l`
   shows `omarock.output` going to your default output.
2. **Point mpd at the bus,** with its own volume at full. Add this to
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
3. **If you have Spotify,** restart its player, which picks its output as it
   starts: `systemctl --user restart omarock-soloist`. Until then it plays
   into your default output, with its own volume.

omarock finds the bus by itself: its knob, `+` and `-` then set the bus's volume.

**Volume afterwards:**
- `mpc volume` and MPRIS volume no longer change anything, since mpd has no mixer.
  Use omarock, or `tools/omarock-volume [N|+N|-N]`.
- Omarchy's volume keys still set your output's own volume, so there are two in a
  row: your output's, then the bus's.

## What's in it

| File | What it does |
| --- | --- |
| `omarock-bus.conf` | The bus, as its own `pipewire -c` process (as PipeWire's filter-chain.service runs), so it starts and stops without restarting PipeWire. Its output is an ordinary stream: no target, nothing keeping it from being moved. |
| `omarock-bus.service` | Runs it (bound to pipewire.service). |
| `omarock-players.conf` | PipeWire client config, for `~/.config/pipewire/client.conf.d/`. mpd's stream and Soloist's stay on the bus, wait silently while it's missing, and keep their own volume at full. |
| `test-bus.py` | All of the above, on a throwaway PipeWire with silent fake outputs, never your real one: the players held to the bus, the bus following the default, moved by hand, put back where it was moved after a restart, falling back when its output goes, and `install-audio`. |

The installer copies these from a commit, never from your working tree, so a
half-done edit can't change the bus on its next restart.

**Earlier versions** pinned the bus to one output you picked, and ran a second
service, `omarock-guard`, to hold it there. Installing this version
(`./install sound`, or **Update…** on the Sound tab) takes those out: the guard's
unit and script, and the records of the output (`~/.config/omarock/audio-output`,
`audio-output-device.json`). A unit of your own named `omarock-guard` is left
alone.

## Remove it, in reverse

**Remove…** on the Sound tab of omarock's settings, `./install --remove sound`, and
`./install --uninstall` do this, asking first, and put back the output mpd had
before. By hand:

1. Take omarock's `audio_output` block out of mpd.conf (put your old one back, if
   you had one), and `systemctl --user restart mpd`.
2. Then:
   ```bash
   systemctl --user disable --now omarock-bus
   rm -f ~/.config/systemd/user/omarock-bus.service
   systemctl --user daemon-reload
   rm -rf ~/.local/share/omarock/audio
   rm -f ~/.config/pipewire/client.conf.d/50-omarock-players.conf
   ```
   An earlier version's guard and records, if it left them, go the same way:
   `omarock-guard` (its unit), `~/.config/omarock/audio-output` and
   `audio-output-device.json`.
