# <img src="custom_components/annas_lights/brand/icon@2x.png" alt="" width="40" align="top"> Anna's Lights for Home Assistant

<!-- ha-marketplace:exclude-start -->
[![Release](https://img.shields.io/github/v/release/christianvaes/homeassistant-annas_lights)](https://github.com/christianvaes/homeassistant-annas_lights/releases)
[![CI](https://github.com/christianvaes/homeassistant-annas_lights/actions/workflows/ci.yml/badge.svg)](https://github.com/christianvaes/homeassistant-annas_lights/actions/workflows/ci.yml)
[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2026.12%2B-18BCF2)](https://www.home-assistant.io)
[![Maintained](https://img.shields.io/badge/Maintained-yes-brightgreen)](https://github.com/christianvaes/homeassistant-annas_lights/commits/main)
[![Donate](https://img.shields.io/badge/Donate-PayPal-00457C)](https://www.paypal.com/donate/?business=FAQ9J5JDQY7NW&no_recurring=1&currency_code=EUR)
<!-- ha-marketplace:exclude-end -->

Control the Christmas lights of Anna's Collection in Home Assistant, locally
over Bluetooth. For lights that work with the *Annas Lights* app of Golden Power
(GP).

<img src="images/light.png" alt="The light in Home Assistant with the on and off switch, the dimmer and the effect" width="360">

- **On and off**, by hand or in an automation.
- **Dimmer**, from 1 to 100%.
- **Light functions**: the eight functions of the app.
- **Easy setup**: Home Assistant finds the lights and their code by itself.
- **Several sets**: each set with its own Bluetooth controller is a separate light.

Unofficial, not affiliated with Anna's Collection or Golden Power. The logo is a
trademark of Anna's Collection.

## What you need

- Lights that work with the *Annas Lights* app.
- A Bluetooth adapter in Home Assistant, or a Bluetooth proxy that allows
  connections, in reach of the lights.
- Home Assistant 2026.12.0 or newer.

## Installation

<!-- ha-marketplace:exclude-start -->
[![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=christianvaes&repository=homeassistant-annas_lights&category=integration)
<!-- ha-marketplace:exclude-end -->

1. Turn off Bluetooth on phones with the app. The lights take one connection at a
   time, so Home Assistant cannot find them while a phone is connected.
   <!-- ha-marketplace:exclude-start -->
2. Open the repository in the Marketplace with the button above and choose
   *Install*. Home Assistant opens the setup right away.
   <!-- ha-marketplace:exclude-end -->
3. Choose your lights. With more sets in reach, the nearest is at the top.

Home Assistant only asks for a code when it cannot find the right one itself.

Repeat the setup for every other set. After a restart, Home Assistant also shows
new sets by itself under *Settings → Devices & services*.

If you closed the setup, start it again here:

[![Open your Home Assistant instance and start setting up Anna's Lights.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=annas_lights)

## Light functions

Choose a light function under *Effect* on the light, or with `effect` in an
automation.

| Effect | Number in the app |
|---|---|
| Combination | 1 |
| In waves | 2 |
| Sequential | 3 |
| Slo-glo | 4 |
| Chasing/flash | 5 |
| Slow fade | 6 |
| Twinkle/flash | 7 |
| Steady on | 8 |

## Known limitations

- The lights do not report their state. Home Assistant shows what it sent last, so
  a change in the app or a reset is not visible. Turn the lights on again in Home
  Assistant to make them match.
- Home Assistant stays connected, so that the lights react quickly. The app cannot
  connect in the meantime. To use the app, disable the integration first.
- With a Bluetooth proxy, each set uses one of its connections.
- The lights send out their code as their Bluetooth name when nothing is connected.
  Anyone near them can read it, so choose a code that you do not use elsewhere.
- The timer of the app is not supported.

## Troubleshooting

| Problem | What to do |
|---|---|
| The lights are not found or are unavailable | Check that they have power, and turn off Bluetooth on phones with the app |
| The lights are often unavailable | Place a Bluetooth proxy closer to the lights |
| Home Assistant asks for a new code | The code was changed in the app. Enter the verification code from the app |

To report a problem, choose *Download diagnostics* in the menu of the integration
and add the file to an
[issue](https://github.com/christianvaes/homeassistant-annas_lights/issues). It
does not contain the address or the code of your lights.

## Removing the integration

Delete it under *Settings → Devices & services*. The lights keep working with the
app.

## Credits

The protocol is based on the description by
[MWestenberg](https://github.com/MWestenberg/Anna-lights-Home-Assistant-integration),
checked on real lights.

## Support the project

Star this repository or [buy me a coffee](https://www.paypal.com/donate/?business=FAQ9J5JDQY7NW&no_recurring=1&currency_code=EUR).
