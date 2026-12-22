# How tado works, and what local control is possible

This is the result of the investigation behind this repository. It covers the tado V3+ generation: the white Internet Bridge (model IB01) with 868 MHz thermostats and radiator valves. See [Which generation do you have?](#which-generation-do-you-have) if you are not sure.

Each statement has one of three sources:

- **Checked here**: I read the code or ran it on this machine.
- **Documented**: stated by tado or by one of the open-source projects below. I did not test it.
- **Not known**: nobody I found has established it. I say what would settle it.

I had no tado hardware. Nothing in this repository has run against a real tado bridge.

## Summary

1. The stock bridge has one local interface: a HomeKit server. It has no other local API, hidden or otherwise, that software can switch on. (Documented)
2. Control without HomeKit is possible, and it needs one of two hardware steps: patch the firmware of the bridge with an ST-Link programmer, or replace the bridge with an ESP32 radio dongle. Both already exist as open-source projects with their own Home Assistant support. (Documented)
3. Only those two routes give a real heat demand value. HomeKit gives one on/off flag for each thermostat and nothing else. (Documented)
4. Home Assistant's own HomeKit integration deletes its configuration when a bridge reports that it lost the pairing. That matches what you see after a power cut. (Checked here, on the Home Assistant side. Whether your bridge loses the pairing is not known.)
5. The integration in this repository needs no hardware. It uses the HomeKit server of the bridge and is built to survive the failures in point 4. It runs fully local.

## Which generation do you have?

| Generation | Bridge | Radio | Local interface |
| --- | --- | --- | --- |
| V3+ (since 2018), V3 (2016-2018) | Internet Bridge IB01, white, with a HomeKit code on the label | 868 MHz, tado's own protocol | HomeKit |
| V2 (2014-2016) | Bridge GW02 | 868 MHz | None |
| tado X (since 2024) | Bridge X IB02 | Thread | Matter |

This repository is for V3 and V3+. If you have tado X, none of it applies: add the devices to Home Assistant with the Matter integration, which is local.

## How a V3+ system works

```
thermostats, valves  <-- 868 MHz -->  Internet Bridge  <-- internet -->  tado cloud  <-->  tado app
											|
											+-- HomeKit server on the local network
```

**The devices.** Thermostats and radiator valves run on batteries and sleep most of the time. They talk to the bridge over 868 MHz with 6LoWPAN and CoAP, encrypted with a network key. A device holds a copy of its schedule, so it keeps following the schedule when the bridge is away. (Documented: [tanoclo](https://github.com/tanoclo/tanoclo), [freedo](https://github.com/CappyT/freedo))

**The bridge.** The IB01 is a small microcontroller board: an STM32F411, a CC110L 868 MHz radio, an ENC28J60 Ethernet chip, 2 MB of flash, and an Apple authentication chip for HomeKit. The USB socket carries power only. (Documented: [hardware notes](https://github.com/aavdiere/tado-bridge-firmware/blob/main/docs/hardware.md), [teardown](https://github.com/sdegeorgio/Tado_Hardware_Teardown))

The bridge is a relay. It opens one encrypted WebSocket connection to `ingress.tado.com` and forwards the CoAP messages of the devices through it. The schedules, the room logic and the app live in the cloud. (Documented: [tanoclo WebSocket specification](https://github.com/tanoclo/tanoclo/blob/main/docs/websocket.md))

**The local interface.** The bridge also runs a HomeKit server. Each thermostat or valve appears as one accessory with these values:

| Value | Read | Write |
| --- | --- | --- |
| Room temperature | Yes | |
| Humidity | Yes | |
| Target temperature | Yes | Yes |
| Mode: off, heat, auto | Yes | Yes |
| Heating now: yes or no | Yes | |

Battery level, valve position, heat demand in percent, boiler data, schedules, open window and child lock are not there. (Documented: [TadoLocal](https://github.com/AmpScm/TadoLocal), which reads the battery level from the cloud for that reason, and the comparison table of [freedo](https://github.com/CappyT/freedo#compared-with-the-tado-cloud-and-homekit))

The bridge accepts one HomeKit controller. A second one is refused. (Documented: TadoLocal README, [tado_ce release notes](https://github.com/hiall-fyi/tado_ce/discussions/324))

**Is there another local API in the firmware?** The projects that took the firmware apart describe debug functions, and all of them are CoAP paths that arrive through the radio or the cloud connection. None of them describes a second server on the local network. I found no evidence of one. (Documented: [debug endpoints](https://github.com/tanoclo/tanoclo/blob/main/docs/coap_debug_endpoints.md))

## Your two problems

### The connection is lost after a power cut

Three facts are established:

1. **Home Assistant removes the pairing by itself.** When a HomeKit device advertises that it has no pairing, and it refuses the stored one, the HomeKit Device integration deletes its config entry. You then have to add the device again by hand. (Checked here: `homeassistant/components/homekit_controller/config_flow.py` in Home Assistant 2026.2.3, the block with the log text "is unpaired. Removing invalid pairing for this device".)
2. **A bridge that restarts lists its devices slowly.** tado says it can take up to 40 minutes before a device shows up in HomeKit. (Documented: [tado support](https://support.tado.com/en/articles/3387341-my-tado-devices-are-not-connecting-to-my-apple-home-app-what-can-i-do))
3. **One controller only.** If anything else pairs with the bridge first, Home Assistant is locked out until HomeKit is reset on the bridge.

What is not known: what your bridge does when it gets power again. The tool `tools/tado_probe.py` shows it. Start the tool, cut the power of the bridge, restore it and wait a few minutes:

| The tool shows | Meaning | What this integration does |
| --- | --- | --- |
| `paired` throughout | The bridge kept the pairing. The fault was on the side of Home Assistant. | It reconnects and reads the device list again. |
| `paired -> NOT PAIRED` | The bridge lost the pairing. Stock Home Assistant deletes its entry at this point. | It pairs again by itself with the stored setup code and keeps all entities. |
| `GONE`, and no `FOUND` afterwards | The bridge does not start its HomeKit server. One possible cause is that it waits for the tado cloud. | Nothing can be done over HomeKit. This needs one of the hardware routes below. |

I do not know what "activate HomeKit in the tado app" does inside the bridge. If the third row is what you see, that is the likely link: the app makes the cloud tell the bridge to start HomeKit.

### "Heating on" is unreliable

Over HomeKit, the only signal is one flag for each thermostat, computed inside the bridge. Its rule is not documented. An integration cannot make that flag more correct than the bridge makes it. It can only avoid adding its own errors: a missed event, or a state that is stale after a reconnect.

The real values exist on the radio: heat demand in percent for each room, valve position, and the burner state and modulation of an OpenTherm boiler. Both hardware routes expose them. (Documented: the entity lists of [tanoclo](https://github.com/tanoclo/tanoclo#1-home-assistant-via-mqtt) and [freedo](https://github.com/CappyT/freedo/blob/main/custom_components/freedo/README.md))

If you need to know for certain whether the boiler burns, choose a hardware route.

## The options

| | This repository | tanoclo | freedo |
| --- | --- | --- | --- |
| What it is | Home Assistant integration for the HomeKit server of the stock bridge | Patched bridge firmware plus a server that replaces the tado cloud | A radio dongle plus a daemon that replace the bridge |
| Uses HomeKit | Yes | No | No |
| Needs internet | Not in normal operation. Whether the bridge needs the cloud after a power cut is not known; the probe tool shows it. | No, after a one-time import of your home from the tado cloud | No |
| Hardware to buy | None | ST-Link V2 programmer and a 10-pin pogo clip | ESP32 board and CC1101 868 MHz module |
| Work on the bridge | None | Open the case, clip on the programmer, run one script | None. The bridge is switched off. |
| Devices pair again | No | No, as far as its documentation describes | Yes, every device |
| tado app | Works while the bridge has internet | Not the original. tanoclo has its own web app. | Stops working |
| Heat demand, valve position, boiler data | No | Yes | Yes |
| Battery level | No | Yes | Yes |
| Schedules | Not over HomeKit. The tado app changes them while the bridge has internet. Without internet the last schedule keeps running. | Yes | Yes |
| Extra services to run | None | MariaDB, an MQTT broker and a local DNS rewrite | One add-on |
| Limits stated by the project | | Bridge firmware 92.1 only. Flashing can brick the bridge; the script keeps a backup and can revert. | The wireless receiver (BR02, BP02) and the extension kit are not supported. |
| Maturity | New. Tested against a simulated bridge only. | Experimental | Experimental, tested by its author on one installation |

The tanoclo and freedo columns are Documented. I did not run either project.

**tanoclo** is the answer to "open the firmware and start a local API". The stock firmware stays; the patch replaces the certificate that the bridge trusts and the server name it connects to. The bridge then talks to a server in your house, which publishes climate entities, heat demand and boiler data to Home Assistant over MQTT. The patch script has a PowerShell version for Windows. Start with [its patch guide](https://github.com/tanoclo/tanoclo/blob/main/patch_ib_firmware/README.md) and [its Home Assistant guide](https://github.com/tanoclo/tanoclo/blob/main/tanoclo-ws-server/DOCS.md).

**freedo** leaves the bridge closed. An ESP32 with a CC1101 radio on a USB port of the Home Assistant machine takes over the radio network. Its integration has a Heating sensor for each room, on when the demand is above 0 %. Read [its Status section](https://github.com/CappyT/freedo#status) first.

A third project, [tado-bridge-firmware](https://github.com/aavdiere/tado-bridge-firmware), replaces the bridge firmware completely. Its author describes it as verified on one bench unit only.

I did not write a fourth implementation of the radio protocol. Without tado hardware I could not test a single frame of it, and two projects that were tested on hardware exist.

### Which one

- **You want no hardware work now:** install the integration from this repository and run the probe tool during one power cut. If the first or second row of the table above is what you see, the power-cut problem is solved.
- **You need a heat demand that you can trust, or the probe shows the third row:** choose tanoclo or freedo. tanoclo keeps the bridge and the pairings and costs more setup work. freedo is simpler to run, makes you pair every device again and does not support the wireless receiver.

Heating is safety-relevant. Both projects tell you to keep a way to control the heating by hand while you test, and so do I.

## What was tested for this repository

The integration was tested against a HomeKit bridge that runs on the same machine (HAP-python), not against a tado bridge. The pairing, the encryption and the HomeKit messages are real. The behaviour of the bridge after a power cut is simulated from the three cases above.

| Test | Environment | Result |
| --- | --- | --- |
| Bridge client: 16 scenarios | aiohomekit 4.0.1 | Pass |
| Bridge client: the same 16 scenarios | aiohomekit 3.2.20 | Pass |
| Home Assistant integration: 17 scenarios | Home Assistant 2026.2.3 | Pass |
| Real mDNS, the discovery of Home Assistant, the config flow, the entities | Home Assistant 2026.2.3 | Pass |
| Discovery over real mDNS, pairing, loss of the pairing | aiohomekit 4.0.1 | Pass |
| Probe tool against a bridge advertised over real mDNS | this machine | Pass |

Limits of these tests:

- **No real tado bridge.** The values that a tado bridge reports, its mDNS name and its behaviour after a power cut may differ from the simulation.
- **A new IP address of the bridge was not simulated.** A new port was. Both use the same code in aiohomekit.
- **Home Assistant 2026.2.3 on Windows, not a current release.** Home Assistant does not support Windows. The tests ran with stand-ins for two Unix modules that Home Assistant imports and never uses in a test (`tests/win_shims`), and with `lru-dict` 1.4.1 where Home Assistant pins 1.3.0, which has no Windows build for Python 3.13. The newest test package needs Python 3.14, which this machine does not have.
- **Discovery was tested with the model name that I expect, not with the real one.** Home Assistant offers the bridge as discovered when the model name in its advertisement starts with "tado". The simulated bridge advertises "tado Internet Bridge". Home Assistant's own list of HomeKit models uses the same prefix for tado, which is why I expect it. The probe tool shows the real name. Adding the integration by hand does not depend on it.
