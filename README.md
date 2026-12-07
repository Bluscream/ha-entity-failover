# Entity Failover

**One Home Assistant entity, several ways to reach the same device, tried in order.**

A failover entity shows the first of its sources that is available, and sends each
command to the first source that carries it out. If that source fails, does not answer
in time, or (optionally) does not reach the commanded state, the next one is tried.

```mermaid
flowchart LR
    A["Dashboard or automation"] --> F["Desk Lamp (failover light)"]
    F -->|1| W["Wi-Fi light"]
    F -. 2: Wi-Fi fails .-> B["Bluetooth light"]
    F -. 3: both fail, on/off only .-> S["Socket it is plugged into"]
```

Examples:

| Failover entity | Sources, in order |
| :--- | :--- |
| Desk lamp (light) | `light.desk_lamp_wifi` → `light.desk_lamp_bluetooth` → `switch.desk_socket` |
| Radio (switch) | `media_player.radio` → `switch.radio_socket` |
| Office thermostat (climate) | `climate.office_lan` → `climate.office_cloud` |

## How it works

- **Type:** the first source decides the type: a light, a thermostat, or a switch for
  anything else that switches on and off. A light or switch can use any on/off entity
  (switch, light, input boolean, fan, media player, siren, humidifier) as a later
  source; through those only on and off get through, without brightness or colour.
- **State:** the entity shows the first source that is not unavailable or unknown. Its
  `active_entity_id` attribute names it, `sources` lists them in order.
- **Commands:** tried source by source. A source is passed over when it raises an
  error, does not answer within the **command timeout** (45 s by default, enough for a
  Bluetooth connection), or, with a **confirmation timeout** set, does not show the new
  on/off state in time. The last such failover is in the `last_failover` attribute and
  the log; when every source fails, the error lists each reason.
- **Controls:** a light offers the colour modes and colour temperature range all its
  light sources share, a thermostat the modes and target range all its thermostats share.
- **Device:** each failover entity is its own device, named after it and placed in the
  first source's area.

> [!TIP]
> For thermostats we recommend [Better Thermostat](https://better-thermostat.org/). It
> controls one or more thermostats of a room together with an external temperature
> sensor and window sensors, and calibrates them. Failover thermostats still work here;
> the setup points to Better Thermostat before creating one.

## Install

Requires **Home Assistant 2026.12.0** or newer.

Add this repository as a custom repository in the Marketplace (category: integration),
install **Entity Failover** and restart Home Assistant. Then add it under **Settings →
Devices & services → Add integration → Entity Failover**: give it a name and choose the
sources in the order they should be tried.

Sources of the entity's own type (the lights of a failover light, say) must be available
while setting it up, so their shared controls can be read; on/off sources may be offline.
Change the sources or their order with **Reconfigure**, the timeouts with **Configure**.

## Development

Tests run against a real Home Assistant instance, so they check the installed version
rather than the release the pytest-homeassistant-custom-component harness pins.

```bash
python -m pip install homeassistant==2026.12.0 pytest pytest-asyncio ruff mypy
ruff format --check . && ruff check . && mypy custom_components
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -p asyncio
```

## Credits

Started as a fork of [Entity Proxy](https://github.com/meshaabi/ha-entity-proxy) by
meshaabi (MIT), which pairs one preferred and one fallback entity of the same type.

## License

MIT.
