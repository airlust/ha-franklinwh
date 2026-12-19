# FranklinWH Energy Storage Integration for Home Assistant

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://github.com/custom-components/hacs)

This custom integration allows you to monitor and control your FranklinWH Whole Home battery system through Home Assistant.

## Features

- **Real-time Power Monitoring**
  - Solar power production
  - Battery charge/discharge power
  - Grid import/export power
  - Home load consumption
  - Generator power (if equipped)
  - Per-circuit power and energy for Smart Circuits and V2L (if equipped)

- **Battery Monitoring**
  - State of charge (SOC)
  - Daily charge/discharge statistics

- **Energy Statistics**
  - Daily solar generation
  - Daily grid import/export
  - Daily consumption totals
  - Energy dashboard integration

- **System Control**
  - Switch between operating modes (Time of Use, Self Consumption, Backup)
  - Turn smart circuits on and off (if equipped)

- **Diagnostic Sensors**
  - Grid status monitoring
  - Connection health

## Installation

### HACS (Recommended)

1. Open HACS in Home Assistant
2. Click on "Integrations"
3. Click the three dots in the top right corner
4. Select "Custom repositories"
5. Add the URL: `https://github.com/airlust/ha-franklinwh`
6. Select category: "Integration"
7. Click "Add"
8. Find "FranklinWH Energy Storage" in HACS and click "Download"
9. Restart Home Assistant

### Manual Installation

1. Copy the `custom_components/franklinwh` directory to your Home Assistant `custom_components` directory
2. Restart Home Assistant

## Configuration

1. Go to Settings → Devices & Services
2. Click "Add Integration"
3. Search for "FranklinWH Energy Storage"
4. Enter your credentials:
   - **Email**: Your FranklinWH account email
   - **Password**: Your FranklinWH account password
   - **Gateway ID**: Your gateway Serial Number (found in the FranklinWH app under More → Site Address)

## Entities

### Sensors

#### Power Sensors (Instantaneous)
- `sensor.franklinwh_XXXXXX_solar_power` - Current solar production (W)
- `sensor.franklinwh_XXXXXX_battery_power` - Current battery power (W, negative = charging, positive = discharging)
- `sensor.franklinwh_XXXXXX_grid_power` - Current grid power (W, negative = importing, positive = exporting)
- `sensor.franklinwh_XXXXXX_load_power` - Current home consumption (W)
- `sensor.franklinwh_XXXXXX_generator_power` - Current generator output (W, if equipped)

#### Battery Sensors
- `sensor.franklinwh_XXXXXX_battery_soc` - Battery state of charge (%)

#### Energy Sensors (Daily Totals)
- `sensor.franklinwh_XXXXXX_solar_energy_today` - Solar energy generated today (kWh)
- `sensor.franklinwh_XXXXXX_battery_charge_today` - Battery energy charged today (kWh)
- `sensor.franklinwh_XXXXXX_battery_discharge_today` - Battery energy discharged today (kWh)
- `sensor.franklinwh_XXXXXX_grid_import_today` - Energy imported from grid today (kWh)
- `sensor.franklinwh_XXXXXX_grid_export_today` - Energy exported to grid today (kWh)
- `sensor.franklinwh_XXXXXX_consumption_today` - Total energy consumed today (kWh)

#### Per-Port Solar Sensors (aHub)
On a system with an aHub, each solar input gets its own pair of sensors, numbered from 1:
- `sensor.franklinwh_XXXXXX_solar_port_1_power` - Solar power on that input (kW)
- `sensor.franklinwh_XXXXXX_solar_port_1_energy_today` - Solar energy on that input today (kWh)

They separate two inverters that the Solar Power total combines. Each carries the gateway's own `port_index` and `port_status` as attributes. They appear only when the gateway reports per-port data, which an aGate does not, and a port added later appears after the integration is reloaded. Tested on one aHub with two inverters, where each port's daily total matched its inverter's own figure to within 1%.

#### Diagnostic Sensors
- `sensor.franklinwh_XXXXXX_grid_status` - Grid connection status (normal/down/offline)

### Controls

#### Operating Mode
- `select.franklinwh_XXXXXX_operating_mode` - Switch between operating modes:
  - **Time of Use**: Optimize based on utility rate schedules
  - **Self Consumption**: Maximize use of solar energy
  - **Backup**: Reserve battery for outages
  - **Energy Optimizer**: FranklinWH's AI-assisted mode, formerly called Smart
    Energy Dispatch. Reported when active, but can only be *set* in the
    FranklinWH app — the API provides no way to select it. Its state value is
    still `smart_energy_dispatch`, so existing automations keep working.

  The entity also exposes a `profile_name` attribute holding the gateway's own
  name for the active profile, which is usually the rate plan (e.g. `EV2A`).

#### Smart Circuits
One switch per circuit, named after the circuit in the FranklinWH app (falling
back to "Circuit 1" etc.). When circuits 1 and 2 are merged into a single 240 V
circuit, they get one switch, since they must always be switched together.
Circuit 3 (the car/V2L switch) gets a switch only once it is named in the app
or reports V2L readings, so two-circuit modules don't get a switch that does
nothing.

### Smart Circuits Sensors

Created only when the gateway has a Smart Circuits module. Like the switches,
they take their names from the FranklinWH app, so a circuit named "Water Heater"
gets `Water Heater Power` and `Water Heater Energy`.

Unlike the other sensors, the gateway reports these in **W and Wh**, and the
energy sensors are **lifetime** totals rather than daily ones. They use
`total_increasing`, so they work as individual devices in the Energy dashboard.

| Sensor | Created when | Unit |
|---|---|---|
| Circuit 1 Power / Energy | circuits not merged | W / Wh |
| Circuit 2 Power / Energy | circuits not merged | W / Wh |
| Circuit 1+2 Power / Energy | circuits 1 and 2 merged | W / Wh |
| Circuit 1+2 L1 / L2 Power / Energy | circuits 1 and 2 merged (disabled by default) | W / Wh |
| V2L Power | always | W |
| V2L Export Energy / V2L Import Energy | always | Wh |

When circuits 1 and 2 are merged, each reports one leg of the 240 V circuit, so
each carries roughly half the load. The `Circuit 1+2` sensors add them back
together. The per-leg readings are still available if you enable them.

The gateway reports **circuit 3 as the V2L (car) switch**: there is no separate
circuit 3 reading. Whatever is on circuit 3 appears in the V2L sensors, and its
consumption counts as V2L Export.

## Energy Dashboard Integration

This integration is fully compatible with Home Assistant's Energy Dashboard. The energy sensors are automatically configured with the correct device classes and state classes.

To add FranklinWH to your Energy Dashboard:

1. Go to Settings → Dashboards → Energy
2. Configure the following:
   - **Solar Production**: Select `sensor.franklinwh_XXXXXX_solar_energy_today`
   - **Grid Consumption**: Select `sensor.franklinwh_XXXXXX_grid_import_today`
   - **Return to Grid**: Select `sensor.franklinwh_XXXXXX_grid_export_today`
   - **Battery Systems**:
     - Energy in: `sensor.franklinwh_XXXXXX_battery_charge_today`
     - Energy out: `sensor.franklinwh_XXXXXX_battery_discharge_today`

## Update Interval

The integration polls the FranklinWH API every 30 seconds by default to fetch updated data.

## Troubleshooting

### Authentication Errors
- Verify your email and password are correct
- Check if your account is locked (try logging into the FranklinWH app)
- Ensure your Gateway ID is correct (check in the app under More → Site Address)

### Connection Errors
- Verify your Home Assistant has internet access
- Check if the FranklinWH service is operational
- Review Home Assistant logs for detailed error messages

### Smart Circuits Not Appearing
Smart circuit switches and sensors only appear if the gateway reports a Smart
Circuits module, either in its accessory list or with a named circuit. Check
**Settings → Device Info → Accessories** in the FranklinWH app. The log records
`Smart Circuits module detected` or `not installed` at startup.

If you rewire the circuits (merge or unmerge circuits 1 and 2), reload the
integration so the entities match the new layout.

## Known Limitations

- **Energy Optimizer**: Reported when active, but cannot be selected from Home Assistant — the `franklinwh` library has no way to set it. Use the FranklinWH app.
- **Smart Circuits**: Circuit 3 is reported by the gateway as the V2L switch, so it has no separately named sensors. Its switch is created only when circuit 3 is named in the app or reports V2L readings; an unnamed, idle circuit 3 may therefore have no switch until it first reports a reading.
- **SOC Parameter**: When changing modes, the state-of-charge parameter is set to 100% by default

## Credits

This integration uses the [franklinwh-python](https://github.com/richo/franklinwh-python) library by [@richo](https://github.com/richo).

## License

This project is licensed under the MIT License.

## Support

For issues and feature requests, please use the [GitHub issue tracker](https://github.com/airlust/ha-franklinwh/issues).
