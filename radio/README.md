# omarock-radio: the stations, through public servers only

omarock's internet radio comes from [Radio Browser](https://www.radio-browser.info),
a free directory anyone can add a station to or edit. A station's entry names
its stream's address, so it can name any server at all: your router's admin
page, a NAS, a cloud's metadata service, a service on this machine. mpd would
connect wherever it said, follow any redirect, and play the entries of a
playlist from wherever they point.

So mpd plays omarock's stations through omarock-radio, a small service on your
machine (`omarock-radio.py`, Python's own library and omarock-art's checks, no
packages). It listens on 127.0.0.1:8740, and mpd's queue and your favorites
hold its address for each station:

    http://127.0.0.1:8740/s/<the station's address, base64url>#omarock-radio=<uuid>

For each station mpd plays, it connects to the station itself:
- only an http or https address, with no login in it;
- only to a server on the public internet: every address the station's name
  gives must be public (not a private, shared, link-local, loopback,
  multicast or reserved one, nor one of those inside an IPv6 address), and
  none on this machine. The name is looked up once, and the connection goes
  to the address checked, so the name can't answer differently in between;
- at most 5 redirects, each checked the same way;
- no playlist (M3U, HLS, PLS, XSPF, ASX), by its type or by its first bytes.

The stream's type, its ICY headers (the station's name, and its titles' spacing)
and its bytes pass through as they come. Of mpd's request, only its
User-Agent and Icy-MetaData go to the station. Nothing else does, so no
login: mpd sends `~/.netrc`'s default login to any server it connects to.

Only your account can use it: the kernel's socket table says who owns the
other end of each connection, and another account's is refused as it's
accepted, before anything of it is read, however many it opens. Web pages
can't either: a request must be for 127.0.0.1 or localhost by name, with no
`Origin` or `Sec-Fetch-` header (which every browser sends). And omarock uses
it only while your account holds its port. Another account could take the port
while it's down, and would then choose what mpd plays. Then omarock tunes
nothing, and stops mpd if it's playing a station from it.

Station logos and a station's song art are fetched by `tools/omarock-art` with
the same checks, never by mpd or the shell.

## Set it up

`./install` installs it with the radio, and `./install radio` does it alone.
When omarock is updated and the relay has changes, the settings' radio group
shows **Update…**, which runs `./install radio` in a terminal. By hand, from
your omarock clone:

```bash
tools/install-radio --start
```

That copies `omarock-radio.py` and `tools/omarock-art` from the clone's
committed HEAD (never the working tree) into `~/.local/share/omarock/radio/`
(yours alone), puts the unit `omarock-radio.service` in
`~/.config/systemd/user/`, and starts it at every login. omarock-radio plays
nothing itself, and keeps no files.

Stations queued, or kept as favorites, before omarock-radio (mpd's playlist
"Radio") have the station's own address. omarock moves them to omarock-radio's
the first time it finds omarock-radio running, each in its place. One that
mpd plays before then is stopped, and tuned again through it.

## Check it

```bash
systemctl --user status omarock-radio
journalctl --user -u omarock-radio      # each station refused, and why
tools/omarock-doctor                    # "Internet radio"
python3 -I radio/test_relay.py          # its checks, with stand-in stations
```

## Take it off

`./install --remove radio` stops it and deletes it, and switches the radio off.
Your favorites stay in mpd's playlist "Radio". `./install --uninstall` takes it
off with the rest.
