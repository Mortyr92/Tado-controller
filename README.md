# Tado LAN

A Home Assistant integration that controls tado V3+ thermostats and radiator valves over the local network. It talks to the tado Internet Bridge directly. It does not use the tado cloud or an internet connection, and it needs no extra hardware.

It is built for two problems of the existing local integrations:

- **After a power cut the connection stays lost.** This integration never discards its pairing. It reconnects, reads the device list again, and pairs again by itself when the bridge lost the pairing.
- **The "heating" state is unreliable.** This integration listens for changes and also reads all values at an interval and after each command, so a missed change is corrected. It adds one sensor that tells whether any room asks for heat.

> **Not tested on a real tado bridge.** I had no tado hardware. The integration is tested against a simulated HomeKit bridge. See [What was tested](docs/INVESTIGATION.md#what-was-tested-for-this-repository).

## Read this first: HomeKit

You asked for control without HomeKit. On an unmodified bridge that is not possible: its HomeKit server is the only local interface it has. This integration uses that server. You need no Apple device and no Apple account, and nothing leaves your network.

Control without HomeKit needs a hardware step: patch the firmware of the bridge, or replace the bridge with a radio dongle. Open-source projects for both exist, and both give a real heat demand value, which HomeKit cannot give. [docs/INVESTIGATION.md](docs/INVESTIGATION.md) explains how tado works, compares the options and says when to choose which.

## What you get

For each thermostat or radiator valve:

| Entity | Content |
| --- | --- |
| Climate | Room temperature, target temperature, humidity, mode (off, heat, auto), and whether it heats now |
| Binary sensor Heating | On while the bridge reports this device as heating |
| Sensor Temperature, sensor Humidity | The measured values |

For the bridge:

| Entity | Content |
| --- | --- |
| Binary sensor Heat demand | On while at least one device heats. The attribute `heating` lists the names. |
| Binary sensor Connection | On while the connection to the bridge is up |
| Sensor Link | The state of the connection, with the last error and the number of automatic pairings |

The bridge reports "heating" as on or off for each device. It does not report a valve position, a demand in percent or the state of the boiler. Heat demand is therefore "a room asks for heat", not "the burner is on".

## Requirements

- A tado Internet Bridge with a HomeKit setup code on its label (V3 or V3+). tado X is not supported: use the Matter integration of Home Assistant.
- Home Assistant 2026.2 or later, in the same network as the bridge. The integration was tested with Home Assistant 2026.2.3 only.
- The bridge accepts one HomeKit controller. Remove it first from Apple Home, from the HomeKit Device integration of Home Assistant and from any other tado add-on that uses HomeKit.

## Install

With HACS:

1. Open HACS, then the menu, then **Custom repositories**.
2. Enter `https://github.com/Mortyr92/Tado-controller`, select the type **Integration** and add it.
3. Download **Tado LAN** and restart Home Assistant.

By hand: copy the directory `custom_components/tado_lan` to `<config>/custom_components/tado_lan` and restart Home Assistant.

## Set up

1. Go to **Settings > Devices & services**. Home Assistant may already show the bridge as discovered. If not, select **Add integration** and search for **Tado LAN**.
2. Enter the HomeKit setup code: the 8 digits on the label of the bridge.
3. Leave **Store the setup code** on. With the stored code, Home Assistant pairs again by itself when the bridge loses the pairing.

The setup code is stored in the configuration storage of Home Assistant, as plain text, next to the keys of the pairing.

With a stored code, the integration also takes the bridge back after you reset HomeKit on it. To give the bridge to another controller, disable or delete this integration first.

If the bridge refuses the pairing, another controller holds it. Hold the reset button on the back of the bridge for 10 seconds, until the LEDs flash. This removes the HomeKit data only. The rooms and devices stay.

Home Assistant may also offer the bridge under **HomeKit Device** or under the cloud integration **tado**. Ignore those: the bridge accepts one controller.

After a restart, the bridge can take up to 40 minutes to list all devices. A device is unavailable until the bridge lists it.

## What happens after a power cut

| The bridge | The integration |
| --- | --- |
| Is off or unreachable | Entities become unavailable. It keeps trying. |
| Returns, also on another port | It reconnects and reads all values. |
| Lists its devices one at a time, or gives them other internal numbers | A device is identified by its serial number. Each entity returns when its device does. |
| Lost the pairing | It pairs again with the stored setup code and stores the new pairing. Entities are kept. |
| Lost the pairing, and no code is stored or the code is refused | Home Assistant asks for the setup code. A refused code is not sent a second time. |
| Reports that it is paired and refuses this pairing | It keeps the pairing and keeps trying. After 5 minutes a repair issue tells you what to do. |

If the connection does not return, find out what the bridge does. This tool listens to what the bridge advertises and changes nothing:

```
pip install zeroconf
python tools/tado_probe.py
```

Start it, cut the power of the bridge, restore it and wait a few minutes. [The investigation](docs/INVESTIGATION.md#the-connection-is-lost-after-a-power-cut) explains the three possible results.

## Options

**Interval between reads of all values** (15 to 600 seconds, default 60). The bridge sends changes by itself. The read corrects a value when a change did not arrive.

## Remove

Delete the integration in Home Assistant. It removes its pairing from the bridge, so another controller can pair. If the bridge is unreachable at that moment, reset HomeKit on the bridge with the button.

## Development

The client in `custom_components/tado_lan/hap` has no Home Assistant imports. `tests/fake_bridge.py` is a HomeKit bridge on 127.0.0.1 that the tests pair with.

Client tests, without Home Assistant:

```
python -m venv .venv
.venv\Scripts\python -m pip install aiohomekit HAP-python pytest pytest-asyncio
.venv\Scripts\python -m pytest
```

All tests need the Home Assistant test package, which supports Linux and macOS:

```
pip install pytest-homeassistant-custom-component aiohomekit HAP-python
pytest
```

I did not run them that way. This repository was developed on Windows, which Home Assistant does not support, with Python 3.13:

```
py -3.13 -m venv .venv-ha
.venv-ha\Scripts\python -m pip install uv
"lru-dict==1.4.1" | Set-Content overrides.txt
.venv-ha\Scripts\uv pip install --python .venv-ha\Scripts\python.exe --override overrides.txt pytest-homeassistant-custom-component==0.13.316 aiohomekit HAP-python
$env:PYTHONPATH = (Resolve-Path tests\win_shims).Path
.venv-ha\Scripts\python -m pytest
```

The override replaces `lru-dict` 1.3.0, which has no Windows build for Python 3.13. `tests/win_shims` holds stand-ins for two Unix modules that Home Assistant imports and does not use in a test.

`tests/test_ha_zeroconf.py` and `tests/test_mdns.py` advertise the simulated bridge over real mDNS on the network of the machine. They are skipped where multicast does not work.

## Not affiliated with tado

This project is not affiliated with tado. tado is a trademark of its owner. The name is used only to say which devices the integration works with.
