<p align="center">
  <img src="docs/banner.png" alt="Entity Failover: one entity, several ways to reach the device" width="100%">
</p>

<p align="center">
  <a href="https://hacs.xyz/docs/faq/custom_repositories/"><img src="https://img.shields.io/badge/Marketplace-custom%20repository-41BDF5?logo=homeassistantcommunitystore&logoColor=white" alt="Marketplace custom repository"></a>
  <a href="https://github.com/Bluscream/ha-entity-failover/releases"><img src="https://img.shields.io/github/v/release/Bluscream/ha-entity-failover?include_prereleases&sort=semver" alt="Release"></a>
  <img src="https://img.shields.io/badge/Home%20Assistant-2026.12%2B-18BCF2?logo=homeassistant&logoColor=white" alt="Home Assistant 2026.12 or newer">
  <img src="https://img.shields.io/badge/python-3.14-3776AB?logo=python&logoColor=white" alt="Python 3.14">
  <a href="LICENSE"><img src="https://img.shields.io/github/license/Bluscream/ha-entity-failover" alt="License MIT"></a>
  <br>
  <img src="https://img.shields.io/badge/type-helper-c2410c" alt="Helper">
  <img src="https://img.shields.io/badge/IoT%20class-calculated-2ea44f" alt="Calculated">
  <a href="https://docs.astral.sh/ruff/"><img src="https://img.shields.io/badge/lint-ruff%20ALL-D7FF64?logo=ruff&logoColor=black" alt="ruff"></a>
  <img src="https://img.shields.io/badge/types-mypy%20strict-2A6DB2" alt="mypy strict">
</p>

# <img src="custom_components/entity_failover/brand/icon.png" alt="" width="40" align="top"> Entity Failover

A Home Assistant helper that puts **one entity in front of several ways to reach the same
device**, tried in order. Your dashboards and automations use the one entity; when the first
route fails, the next one is used, and you see which one is active.

```mermaid
flowchart LR
    A["Dashboard or automation"] --> F["Desk Lamp"]
    F -->|1| W["Wi-Fi light"]
    F -. "2: Wi-Fi fails" .-> B["Bluetooth light"]
    F -. "3: both fail, on/off only" .-> S["Socket it is plugged into"]
```

## What it is for

| Failover entity | Sources, in order |
| :--- | :--- |
| A Wi-Fi bulb that can also be reached over Bluetooth ([TP-Link Bluetooth](https://github.com/Bluscream/ha-tplink-ble)) | `light.desk_lamp_wifi` → `light.desk_lamp_bluetooth` |
| A device in a local and a cloud integration (localtuya and Tuya, say) | `light.ceiling_light_local` → `light.ceiling_light_cloud` |
| A lamp, with the socket it is plugged into as the last resort | `light.lamp` → `switch.lamp_socket` |
| A smart bulb behind a relay | `light.ceiling_light_local` → `light.ceiling_light_cloud`, power switch `switch.ceiling_relay` |
| A TV or radio, falling back to cutting or restoring its power | `media_player.tv` → `switch.tv_socket` |
| A thermostat in a local and a cloud integration | `climate.office_lan` → `climate.office_cloud` |

## How it works

**State.** The entity shows the first source that is not unavailable or unknown. The
`active_entity_id` attribute names it; `sources` lists them all in order.

**Commands.** Each command goes to the first source that can carry it out. A source is
passed over when it

- raises an error,
- does not answer within the **command timeout** (45 s by default, enough for a Bluetooth
  connection), or
- with a **confirmation timeout** set, does not show the new on/off state in time; this
  catches devices that accept a command and do nothing.

The last failover and its reason are in the `last_failover` attribute and the log. When
every source fails, the error lists each source and why.

**After a failure.** A source that just failed a command is passed over for 5 minutes, or
until its state changes: the entity shows the source that did the work, and the next command
goes there first instead of waiting out the same timeout again. If a source timed out but
may still act late (some integrations cannot cancel a command already sent), the entity puts
the commanded on/off state back once if the device flips away from it within twice the
command timeout. When several on/off commands queue up behind a slow one, only the newest is
carried out.

**On and off.** Lights, switches and the like are on when their state is `on`; media players
when they are on, playing, paused, idle or buffering. A device that goes `unavailable` when
switched off (many TVs) counts as off. Sources whose state is `unknown`, such as optimistic
switches after a restart, still take commands.

**Limits.** The confirmation check cannot tell a stale state from a fresh one: a source that
already shows the target state counts as confirmed. When the command falls back to an on/off
source, brightness and colour are dropped (logged).

**Types.** The first source decides the type: a light, a thermostat, or a switch for
anything else that turns on and off. A light or switch can use any on/off entity (switch,
light, input boolean, fan, media player, siren, humidifier) as a later source; through
those, only on and off get through, without brightness or colour.

**Controls.** A light offers the colour modes and colour temperature range all its light
sources share; a thermostat the modes, target range and step all its thermostats share, with
each thermostat's step converted to Home Assistant's unit. When a source starts reporting or
changes what it supports, the shared controls are worked out again and the entity reloads.

**Power switch.** A device behind a relay or socket gets that as its optional power switch.
While none of its sources is reachable and the power switch is off, the entity shows the
device as **off** rather than unavailable. Turning it on switches the power on, waits (30 s
by default) for a source to come up and then sends the full command there, with brightness
and colour; if none comes up in time, the device stays on without them. The power switch is
also the last resort for turning off. Its settings can be changed while the device is off.

**Device.** Each failover entity is its own device, named after it and placed in the first
source's area when it is created. It shares its sources' and its power switch's hardware connections (MAC and
Bluetooth addresses) and device identifiers, so their devices are listed under **Linked devices**
on its page.

**Loops.** A source that leads back to the failover entity itself, such as a group or
template containing it, fails at once with an explanation instead of waiting for the
timeout, and the next source is tried.

> [!TIP]
> For thermostats we recommend [Better Thermostat](https://better-thermostat.org/). It
> controls one or more thermostats of a room together with an external temperature sensor
> and window sensors, and calibrates them. Failover thermostats still work here; the setup
> points to Better Thermostat before creating one.

## Installation

Requires **Home Assistant 2026.12.0** or newer.

1. Add this repository as a custom repository in the Marketplace (category: integration),
   install **Entity Failover** and restart Home Assistant.
2. Go to **Settings → Devices & services → Add integration → Entity Failover**, give it a
   name and choose the sources in the order they should be tried.

Sources of the entity's own type (the lights of a failover light, say) must be available
during setup, so their shared controls can be read; on/off sources may be offline.

## Options

| Option | Default | What it does |
| :--- | :--- | :--- |
| Sources, in order | as set up | The entities tried for each command, first to last. Drag to reorder. |
| Power switch | none | A relay or socket in front of the device, see above. |
| Power-on wait | 30 s | How long a device gets to boot after its power switch is switched on. |
| Command timeout | 45 s | How long a source gets to accept a command before the next one is tried. |
| Confirmation timeout | 0 (off) | After turning a source on or off, wait this long for it to show the new state, otherwise try the next source. |

**Configure** on the integration entry changes the sources, their order and the timeouts.
**Reconfigure** in the entry's menu changes only the sources.

## Development

Tests start a real Home Assistant instance, so they check the installed release rather than
the one the pytest-homeassistant-custom-component harness pins.

```bash
python -m pip install homeassistant==2026.12.0 pytest pytest-asyncio ruff mypy
ruff format --check . && ruff check . && mypy custom_components
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -p asyncio
```

The icon, logos and banner are drawn as SVG in `docs/`; Home Assistant reads the PNGs from
`custom_components/entity_failover/brand/`. Re-render them with `resvg` on the PATH:

```bash
python scripts/render_brand.py
```

## Credits

Started as a fork of [Entity Proxy](https://github.com/meshaabi/ha-entity-proxy) by
meshaabi, which pairs one preferred and one fallback entity of the same type.

## License

MIT.
