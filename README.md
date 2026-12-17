# tapo-kasa-mcp

An [MCP](https://modelcontextprotocol.io) server that lets AI agents (Claude Code,
Claude Desktop, any MCP client) control **TP-Link Kasa and Tapo** smart devices on
your local network: plugs, power strips, bulbs, light strips, wall switches and
hub sensors.

It builds on [python-kasa](https://github.com/python-kasa/python-kasa) and adds
light-strip extras recovered by reverse-engineering the Tapo app: custom animated
effects, still color bands, and music sync from your PC. The research is in
[tapo-l920-reverse-engineering](https://github.com/Jishnuraj07/tapo-l920-reverse-engineering).

Everything runs on your LAN. No TP-Link cloud calls are made at runtime.

## Tools

| Tool | What it does |
|---|---|
| `list_devices` | Devices on the network with live state (`refresh=true` rescans) |
| `device_status` | One device's power, light state, capabilities, energy, and features |
| `list_features` / `set_feature` | Read or change any setting a device exposes (works for every device type) |
| `set_power` | On/off for one or many devices, power-strip sockets, or the groups `all` / `lights` / `plugs` |
| `set_light` | Brightness, color (name, `#hex`, `[h,s,b]`) or white temperature (`2700K`) in one call |
| `list_effects` / `set_effect` | Built-in effects on strips and bulbs; `off` clears any effect or bands |
| `custom_effect` | Your own animated effect: `flow` (colors travel along the strip) or `twinkle` |
| `segment_colors` | Still color bands along a light strip, one per color, in order (verified by eye on an L920) |
| `music_sync` / `stop_music_sync` | A light strip pulses to whatever this PC plays (Spotify, YouTube, games); stopping puts the light back |
| `energy_usage` | Watts and kWh for energy-monitoring plugs |
| `scene_save` / `scene_apply` / `scene_list` / `scene_delete` | Snapshot and restore the state of several devices |

Devices are addressed by the name you gave them in the app (case-insensitive; a
unique part of the name is enough), by IP, or by group.

## Setup

Requires Python 3.11+.

```powershell
git clone https://github.com/Jishnuraj07/tapo-kasa-mcp
cd tapo-kasa-mcp
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

**1. Store your TP-Link login** (the one you use in the Tapo or Kasa app). It goes
to your system credential store (Windows Credential Manager, macOS Keychain, Secret
Service), never to a file:

```powershell
.\.venv\Scripts\tapo-kasa-mcp.exe login
```

**2. Check discovery:**

```powershell
.\.venv\Scripts\tapo-kasa-mcp.exe discover
```

**3. Register with your MCP client.** For Claude Code, from this folder:

```powershell
claude mcp add tapo-kasa --scope user -- "$PWD\.venv\Scripts\tapo-kasa-mcp.exe"
```

Or edit the client's JSON config: the command is the `tapo-kasa-mcp` executable
inside `.venv`, with no arguments.

## Music sync

Light strips with a music mode (Tapo L920 and similar) can pulse to the music this PC
plays. It needs two extra packages:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[music]"
```

Then ask your agent ("make Bat Light dance to my Spotify"), or run it from a terminal
until Ctrl+C:

```powershell
.\.venv\Scripts\tapo-kasa-mcp.exe music "Bat Light"
```

The strip flashes on each beat and glows with the loudness in between. Colors follow
the song's mood (calm: blue, building: purple, intense: red/orange), swinging a little
on each beat. Options:

| Option | Meaning |
|---|---|
| `--colors red blue purple` | Step through your own colors, one per beat, instead of the mood colors |
| `--sensitivity 1-5` | Default 3. 1 is the plain pulse; 5 also flashes on strong off-beat kicks |
| `--brightness 1-100` | Peak brightness of a beat |
| `--delay 0-1000` | Hold the light back (ms) if your speaker plays noticeably late |

How it works: the PC records its own speaker output (a loopback, not a microphone).
It finds bass onsets, works out the tempo and where the beat falls, then keeps flashing
on that grid. A beat the audio hides for a moment is filled in, and an off-beat kick
doesn't pull the grid out of phase. Frames go to the strip's built-in music mode over UDP,
the same channel the Tapo app feeds from a phone's microphone, at most about five a
second (faster frames make the strip flicker). It follows whichever output is playing,
so headphones and Bluetooth speakers work.
Windows only for now (WASAPI loopback). Another change to the light (a color, an
effect, power) ends music sync; `stop_music_sync` or Ctrl+C restores what the strip
showed before, bands included.

## Newer Tapo firmware (TPAP)

Recent Tapo firmware can switch local login to a newer protocol, TPAP, that
python-kasa doesn't support yet. `discover` lists such devices as unreachable. In
the Tapo app, turning on **Third-Party Compatibility** switches the device back to
KLAP, which works.

## Configuration (environment variables, all optional)

| Variable | Purpose |
|---|---|
| `TAPO_KASA_HOSTS` | Comma-separated IPs to always include (for devices that miss broadcast discovery) |
| `TAPO_KASA_DISCOVERY_TARGETS` | Comma-separated broadcast addresses to scan (default: every local private subnet) |
| `TAPO_KASA_MCP_HOME` | State folder (default `~/.tapo-kasa-mcp`: device cache and scenes, no credentials) |
| `KASA_USERNAME` / `KASA_PASSWORD` | Login fallback if the credential store isn't available |

## Safety

- Credentials are read from the credential store at connect time and never returned
  to agents, logged, or cached. The device cache holds addresses and connection types only.
- Network identifiers (device id, Wi-Fi SSID, MAC) are not exposed to agents.
- Only switches, numbers and choices can be set: no reboot, factory reset or
  firmware actions, and firmware auto-update can't be turned off.

## Status

Verified end to end over MCP stdio on a Tapo L920 light strip (firmware 1.4.4): discovery,
status and features, color, white temperature, built-in effects, both custom effect
styles, color bands, scenes, groups, and the guard-rails. Music sync was checked by eye
with Spotify playing through a Bluetooth speaker: the strip pulses in time with the beat.

- Other device types (plugs, power strips, bulbs, switches, hub sensors) go through
  python-kasa's generic feature and module APIs, but haven't been tested on hardware here.
- `segment_colors` sends a `static` lighting effect (a type from the Tapo app's effect
  enum). Checked by eye on an L920: red, white and blue show as three still bands, and
  stay when dimmed. An earlier version used the app's "star" segment preset instead;
  that is a twinkling effect, not bands.
- `twinkle` uses the field layout captured from the app's "Christmas" effect; how the
  hue/brightness ranges combine is inferred.

## Light-strip patterns

How bands and effects interact, as observed on an L920 (firmware 1.4.4) and handled by
the tools:

| Action | Effect on bands or a running effect |
|---|---|
| `segment_colors` | Turns the strip on and replaces a running effect |
| `set_light` with a color or white temperature, or `set_effect` with a name | Replaces them |
| `set_light` with only `brightness` | Keeps them and dims them (sent as `bAdjusted: 1`; a plain brightness change would drop them) |
| `set_effect(device, "off")` | Clears them; the strip stays on in its plain color |

The app's segment effects (animated presets such as "star", set from the Tapo app) are
reported as `light.segment_effect`, are stopped by `set_effect(device, "off")`, and are
saved and restored by scenes. Bands and other custom effects can't be read back, so a
scene restores them as the plain color.

## Development

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest
```
