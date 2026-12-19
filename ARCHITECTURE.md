# FranklinWH Integration Architecture

## High-Level Architecture Diagram

```
┌─────────────────────────────────────────────────────────────────────────┐
│                          Home Assistant Core                            │
└─────────────────────────────────────────────────────────────────────────┘
                                    │
                                    │ Config Entry
                                    ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                     FranklinWH Integration                               │
│  ┌───────────────────────────────────────────────────────────────────┐  │
│  │  __init__.py (Entry Point)                                        │  │
│  │  - Sets up config entry                                           │  │
│  │  - Creates coordinator instance                                   │  │
│  │  - Forwards setup to platforms                                    │  │
│  └──────────────────────────┬────────────────────────────────────────┘  │
│                             │                                            │
│                             │ Creates & Stores                           │
│                             ▼                                            │
│  ┌───────────────────────────────────────────────────────────────────┐  │
│  │  coordinator.py (FranklinWHCoordinator)                           │  │
│  │  ┌─────────────────────────────────────────────────────────────┐ │  │
│  │  │  Core Responsibilities:                                      │ │  │
│  │  │  - Manages data fetching on UPDATE_INTERVAL (60s)           │ │  │
│  │  │  - Handles authentication via TokenFetcher                  │ │  │
│  │  │  - Maintains FranklinWHClient (franklinwh.Client subclass)  │ │  │
│  │  │  - Implements retry logic (3 attempts, 3s delay)            │ │  │
│  │  │  - Exposes data via coordinator.data (Stats object)         │ │  │
│  │  │  - Stores current_mode, ambient_temp, charging_limited,     │ │  │
│  │  │    solar_ports, tou_schedule, smart_circuits_installed,     │ │  │
│  │  │    smart_circuit_config                                     │ │  │
│  │  └─────────────────────────────────────────────────────────────┘ │  │
│  │                                                                     │  │
│  │  Key Methods:                                                       │  │
│  │  • _async_update_data() - Main update loop                         │  │
│  │  • _fetch_current_mode() - Gets operating mode via _switch_status │  │
│  │  • _fetch_charging_limited() - Gets BMS limiting status           │  │
│  │  • _fetch_status() - Gets temperature, aHub solar via _status     │  │
│  │  • _fetch_battery_capacity() - Sums aPower ratedCapacity (once)   │  │
│  │  • _fetch_smart_circuits_installed() - Detects module (once)      │  │
│  │  • _fetch_tou_schedule_if_needed() - Gets TOU (hourly)            │  │
│  │  • async_refresh_tou_schedule() - Manual TOU refresh              │  │
│  │  • async_set_mode() - Changes mode; confirms it after an error   │  │
│  │  • async_set_smart_switch_state(circuits, on) - Smart circuits    │  │
│  │                                                                     │  │
│  │  Properties:                                                        │  │
│  │  • current_charge_rate - Calculated from battery_use              │  │
│  │  • time_to_full_charge - Hours, 0 when full, None when idle       │  │
│  │  • tou_current_period - Current rate period name                  │  │
│  │  • tou_current_rate - Current electricity rate                    │  │
│  │  • tou_next_period_start - Next period start time                 │  │
│  │  • smart_circuits_merged - Circuits 1+2 wired as one (SwMerge)    │  │
│  │  • smart_circuit_3_present - Circuit 3 named or has V2L readings  │  │
│  │  • smart_circuit_name(n) (311) / smart_circuit_is_on(n) (pro_load)│  │
│  └──────────────────┬──────────────────────────────────────────────────┘  │
│                     │                                                     │
│                     │ Data Distribution                                  │
│                     ▼                                                     │
│  ┌─────────────────────────────────────────────────────────────────────┐ │
│  │                    Entity Platforms                                 │ │
│  │                                                                     │ │
│  │  ┌──────────────────┐  ┌──────────────────┐  ┌─────────────────┐  │ │
│  │  │  sensor.py       │  │ binary_sensor.py │  │  select.py      │  │ │
│  │  │                  │  │                  │  │                 │  │ │
│  │  │ • Solar Power    │  │ • Charging Power │  │ • Operating     │  │ │
│  │  │ • Battery Power  │  │   Limited        │  │   Mode          │  │ │
│  │  │ • Grid Power     │  │   (BMS status)   │  │   - TOU         │  │ │
│  │  │ • Load Power     │  │                  │  │   - Self Use    │  │ │
│  │  │ • Generator      │  │  Available when: │  │   - Backup      │  │ │
│  │  │ • Battery SOC    │  │  - coordinator   │  │                 │  │ │
│  │  │ • Energy Totals  │  │    success       │  │  Allows mode    │  │ │
│  │  │   (7 sensors)    │  │  - charging_     │  │  selection even │  │ │
│  │  │ • Grid Status    │  │    limited != None  │ when current   │  │ │
│  │  │ • Ambient Temp   │  │                  │  │  mode unknown   │  │ │
│  │  │ • Charge Rate    │  └──────────────────┘  │                 │  │ │
│  │  │ • Time to Full   │                        └─────────────────┘  │ │
│  │  │ • Solar Port N   │                                             │ │
│  │  │   Power, Energy  │                                             │ │
│  │  │   (aHub only)    │                                             │ │
│  │  │ • TOU Sensors:   │  ┌─────────────────┐                        │ │
│  │  │   - Current Per. │  │  button.py      │                        │ │
│  │  │   - Current Rate │  │                 │                        │ │
│  │  │   - Next Start   │  │ • Refresh TOU   │                        │ │
│  │  │   - Utility Co.  │  │   Schedule      │                        │ │
│  │  │   - Rate Plan    │  │                 │                        │ │
│  │  │                  │  └─────────────────┘                        │ │
│  │  │ Total: 22, +2 per│  ┌─────────────────┐                        │ │
│  │  │ aHub solar port  │  │  switch.py      │                        │ │
│  │  │                  │  │                 │                        │ │
│  │  │ Smart Circuits   │  │                 │                        │ │
│  │  │ (if installed):  │  │ • One switch    │                        │ │
│  │  │ • Circuit power  │  │   per circuit,  │                        │ │
│  │  │   & energy (W,Wh)│  │   named from    │                        │ │
│  │  │ • Merged 1+2     │  │   the app       │                        │ │
│  │  │   combined + legs│  │ • Merged 1+2 →  │                        │ │
│  │  │ • V2L power,     │  │   one switch    │                        │ │
│  │  │   export, import │  │ • Circuit 3 if  │                        │ │
│  │  │                  │  │   named or V2L  │                        │ │
│  │  │                  │  │   readings      │                        │ │
│  │  │ +7 (or +9 merged)│  │ Only if Smart   │                        │ │
│  │  └──────────────────┘  │ Circuits found  │                        │ │
│  │                        └─────────────────┘                        │ │
│  └─────────────────────────────────────────────────────────────────────┘ │
└───────────────────────────────┬─────────────────────────────────────────┘
                                │
                                │ Uses
                                ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                    franklinwh Library (v2026.3.0+)                       │
│  ┌───────────────────────────────────────────────────────────────────┐  │
│  │  Client (Async)                                                   │  │
│  │  • async def get_stats() -> Stats  (runtime data + cmdType 353)  │  │
│  │  • async def _switch_status() -> dict  (cmdType 311)             │  │
│  │  • async def _switch_usage() -> dict  (cmdType 353, overridden)  │  │
│  │  • async def _mqtt_send(payload) -> dict                         │  │
│  │  • async def get_accessories() -> list                           │  │
│  │  • async def set_mode(mode: Mode) -> None                        │  │
│  │  • async def set_smart_switch_state(SwitchState) -> dict         │  │
│  └───────────────────────────────────────────────────────────────────┘  │
│  ┌───────────────────────────────────────────────────────────────────┐  │
│  │  TokenFetcher                                                     │  │
│  │  • Manages authentication                                         │  │
│  │  • Handles token refresh                                          │  │
│  └───────────────────────────────────────────────────────────────────┘  │
│  ┌───────────────────────────────────────────────────────────────────┐  │
│  │  Data Models                                                      │  │
│  │  • Stats (current + totals)                                       │  │
│  │  • Mode enum (TOU=9322, SELF=9323, BACKUP=9324)                  │  │
│  │  • SwitchState (3-tuple: True / False / None = unchanged)         │  │
│  └───────────────────────────────────────────────────────────────────┘  │
└───────────────────────────────┬─────────────────────────────────────────┘
                                │
                                │ MQTT over WSS
                                ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                    FranklinWH Cloud API                                  │
│                    (wss://...)                                           │
└─────────────────────────────────────────────────────────────────────────┘
                                │
                                │ Data from Gateway
                                ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                    FranklinWH Gateway (Physical Device)                  │
│                    • Battery management                                  │
│                    • Solar/Grid/Load monitoring                          │
│                    • Smart switch control                                │
└─────────────────────────────────────────────────────────────────────────┘
```

## Data Flow Diagram

```
┌──────────────────────────────────────────────────────────────────────────┐
│  Every 60 seconds (UPDATE_INTERVAL)                                      │
└──────────────────────────────────────────────────────────────────────────┘
                                │
                                ▼
        ┌────────────────────────────────────────────┐
        │  coordinator._async_update_data()          │
        └────────────────────────────────────────────┘
                                │
                ┌───────────────┴───────────────┬──────────────────┬──────────────┐
                ▼                               ▼                  ▼              ▼
    ┌──────────────────────┐      ┌──────────────────────┐  ┌──────────────┐  ┌─────────────┐
    │ get_stats()          │      │ _fetch_current_mode()│  │ _fetch_      │  │ _fetch_tou_ │
    │                      │      │                      │  │ charging_    │  │ schedule()  │
    │ Returns Stats:       │      │ Calls:               │  │ limited()    │  │             │
    │ • current.solar_     │      │   _switch_status()   │  │              │
    │   production         │      │                      │  │ Gets BMS     │
    │ • current.battery_   │      │ Returns:             │  │ limiting     │
    │   use                │      │ • runingMode (int)   │  │ status       │
    │ • current.grid_use   │      │ • t_amb (float)      │  │              │
    │ • current.home_load  │      │                      │  │ Sets:        │
    │ • current.battery_   │      │ Resolves via:        │  │ coordinator. │
    │   soc                │      │   TOU profile list   │  │ charging_    │
    │ • current.grid_      │      │                      │  │ power_       │
    │   status             │      │ Sets:                │  │ limited      │
    │ • current.generator_ │      │ coordinator.         │  │              │
    │   production         │      │   current_mode       │  └──────────────┘
    │ • totals.solar       │      │ coordinator.         │
    │ • totals.battery_    │      │   ambient_temp       │
    │   charge/discharge   │      │                      │
    │ • totals.grid_       │      │ Resolves via:        │
    │   import/export      │      │  getGatewayTouListV2 │
    │ • totals.home_use    │      │  → profile workMode  │
    │                      │      │                      │
    │ Stored in:           │      │ Sets:                │
    │ coordinator.data     │      │ coordinator.         │
    └──────────────────────┘      │   current_mode       │
                                  │   current_mode_name  │
                                  │                      │
                                  │ Unresolved → None,   │
                                  │ state shows unknown  │
                                  └──────────────────────┘
                                │
                                ▼
                    ┌────────────────────────┐
                    │  Retry Logic           │
                    │  (MAX_RETRIES=2)       │
                    │                        │
                    │  On timeout/offline:   │
                    │  1. Log warning        │
                    │  2. Sleep 3s           │
                    │  3. Retry              │
                    │                        │
                    │  After 3 attempts:     │
                    │  - Stats: Raise        │
                    │    UpdateFailed        │
                    │  - Mode: Set to None   │
                    │  - Charging: Set None  │
                    └────────────────────────┘
                                │
                                ▼
                    ┌────────────────────────┐
                    │  coordinator.data      │
                    │  updated               │
                    └────────────────────────┘
                                │
                                ▼
                    ┌────────────────────────┐
                    │  All entities receive  │
                    │  update notification   │
                    │  via CoordinatorEntity │
                    └────────────────────────┘
                                │
                                ▼
                    ┌────────────────────────┐
                    │  Entity.native_value   │
                    │  properties called     │
                    │                        │
                    │  Return data from:     │
                    │  - coordinator.data    │
                    │  - coordinator props   │
                    └────────────────────────┘
                                │
                                ▼
                    ┌────────────────────────┐
                    │  Home Assistant UI     │
                    │  updates               │
                    └────────────────────────┘
```

## Mode Resolution

The gateway identifies its active mode by a numeric `runingMode`. That number is
**not** a stable constant: it is a per-account database id for a TOU profile row.
The same account reports different ids for the same mode on two different
gateways, and ids from separate accounts interleave numerically, which is what a
row id from a shared sequence looks like. No table of such numbers can ever be
complete.

What *is* stable across accounts is `workMode`, the gateway's own mode enum, which
`getGatewayTouListV2` returns alongside every profile. The integration asks the
gateway and reads that enum; it keeps no table of ids at all.

```
┌─────────────────────────────────────────────────────────────────┐
│  FranklinWH Gateway Reports                                     │
└─────────────────────────────────────────────────────────────────┘
                            │
                            │ runingMode (int) — a per-account profile id
                            ▼
    ┌────────────────────────────────────────────────────────┐
    │  _resolve_mode_from_tou_list()                         │
    │                                                        │
    │  GET hes-gateway/terminal/tou/getGatewayTouListV2      │
    │    → list of profiles, each with id + workMode + name  │
    │    → currendId names the active profile                │
    │                                                        │
    │  Match runingMode against the profile ids; if it does  │
    │  not appear, use currendId. Then read that profile's   │
    │  workMode:                                             │
    │                                                        │
    │    workMode 1 → MODE_TIME_OF_USE                       │
    │    workMode 2 → MODE_SELF_CONSUMPTION                  │
    │    workMode 3 → MODE_BACKUP                            │
    │    workMode 7 → MODE_SMART_ENERGY_DISPATCH             │
    │                                                        │
    │  Needs no per-account constants, so it works on any    │
    │  account without a code change.                        │
    └────────────────────────────────────────────────────────┘
                            │
              ┌─────────────┼─────────────────┐
         resolved      transient error    gateway answered,
              │        (backend down)     mode unrecognized
              │             │                     │
              ▼             ▼                     ▼
  ┌──────────────────────┐ ┌──────────────┐ ┌──────────────────────┐
  │ coordinator.         │ │ Re-raised to │ │ current_mode = None  │
  │   current_mode       │ │ the update   │ │ warning logged, HA   │
  │   current_mode_name  │ │ cycle: keep  │ │ state shows unknown  │
  │   (e.g. "EV2A")      │ │ last known,  │ │ (issue #6: never     │
  └──────────────────────┘ │ then go      │ │ guess a real mode)   │
              │            │ unavailable  │ └──────────────────────┘
              │            └──────────────┘
              ▼
        ┌──────────────────────────────────┐
        │  FranklinWHModeSelect entity     │
        │  displays in Home Assistant UI   │
        │  profile_name as an attribute    │
        └──────────────────────────────────┘
```

### Availability: the mode is treated like the stats

The TOU profile list is fetched fresh on every update cycle, with no caching of its
own. It is one more value the cycle retrieves, so it inherits the coordinator's
existing machinery rather than duplicating any of it:

| Concern | Mechanism |
|---|---|
| Retry on transient failure | `_async_update_data()`'s loop (`MAX_RETRIES`, `UPDATE_RETRY_DELAYS`) |
| Reduce polling during an outage | Adaptive backoff, up to `MAX_BACKOFF_INTERVAL` |
| Survive brief backend blips | Last known values served for up to `MAX_STALE_CYCLES` |

`_fetch_current_mode()` therefore has **no retry loop of its own**. It re-raises
transient errors so the update cycle handles them, which is what keeps the mode
available: previously it swallowed those errors and set `current_mode = None`, so a
blip that the power sensors rode out silently dropped the operating mode to
"unknown". A gateway that answers `get_stats()` but times out on `_switch_status()`
is the common case, and it used to produce exactly that split.

The cost of no caching is one extra API call per poll — about +20% on a base of
five calls, on the more reliable of the two paths involved (`getGatewayTouListV2`
is a plain cloud read, whereas `_switch_status()` needs the physical gateway to
answer over MQTT). Adaptive backoff makes that self-limiting: during an outage the
interval stretches and the call volume falls. In exchange, a mode changed in the
app appears on the next poll rather than after a cache expiry.

Note that no cache would be safe here anyway. On a gateway whose `runingMode` does
not match a profile id, `runingMode` reads the same value in every mode — so
caching "what that value means" pins the display to whichever mode happened to be
active when the cache was filled.

### Energy Optimizer

`workMode` 7 is the AI-assisted mode the FranklinWH app added in mid-2026, first
named Smart Energy Dispatch. The app now calls it Energy Optimizer, and so does
the UI here, but the option key stays `smart_energy_dispatch`: it is the select
entity's state, so renaming it would break automations. The gateway still
reports the old name over the API. It is
read-only here: the `franklinwh` library's `Mode` class has no constructor for it,
so selecting it in Home Assistant raises an error directing the user to the app.
Note that one observed aHub reports a `runingMode` for this mode that matches
none of its profile ids, so the two disagree. That is exactly the case the
`currendId` fallback above handles.

## Smart Circuits

The Smart Circuits module is optional. When it is installed, the integration adds
power and energy sensors for each circuit and a switch to turn each one on and
off. None of this needs extra API calls per poll:

| Data | Source | Already fetched for |
|---|---|---|
| Power and lifetime energy per circuit | cmdType 353, inside `get_stats()` | stats |
| Live on/off state (`runtimeData.pro_load`, 1 = on) | `getDeviceCompositeInfo`, inside `get_stats()` | stats |
| Names (`SwNName`), merge flag (`SwMerge`) | cmdType 311, `_switch_status()` | operating mode |
| Whether a module is installed | `getAccessoryList` | — (once, at startup) |

```
  cmdType 353 reply              Stats field           Sensor
  ─────────────────              ───────────           ──────
  SW1ExpPower      (W)   ──▶  current.switch_1_load ──▶ Circuit 1 Power
  SW2ExpPower      (W)   ──▶  current.switch_2_load ──▶ Circuit 2 Power
  CarSWPower       (W)   ──▶  current.v2l_use       ──▶ V2L Power
  SW1ExpEnergy     (Wh)  ──▶  totals.switch_1_use   ──▶ Circuit 1 Energy
  SW2ExpEnergy     (Wh)  ──▶  totals.switch_2_use   ──▶ Circuit 2 Energy
  CarSWExpEnergy   (Wh)  ──▶  totals.v2l_export     ──▶ V2L Export Energy
  CarSWImpEnergy   (Wh)  ──▶  totals.v2l_import     ──▶ V2L Import Energy
```

- **Units differ from the rest of the integration.** These readings are W and
  Wh, where the runtime data is kW and kWh. The energy readings are lifetime
  counters, not daily totals, and use `total_increasing`.
- **There is no circuit 3 field.** The gateway reports circuit 3 as the car/V2L
  switch, so its readings are the V2L sensors.
- **Merged circuits.** When `SwMerge` is 1, circuits 1 and 2 form one 240 V
  circuit and each reports one leg, roughly half the load. The integration adds
  a combined sensor that sums them and keeps the per-leg readings, disabled by
  default. It also creates a single switch, since the two must never be set to
  different states.
- **Placeholder values.** Unused circuits report `65534`. `FranklinWHClient`
  replaces it with `None`; otherwise it would show up as a 65 kWh jump in the
  Energy dashboard.
- **No module, or refused queries.** `get_stats()` gathers the 353 query with
  the runtime data, so a failure there would take every sensor unavailable.
  `FranklinWHClient._switch_usage()` turns code 181 ("Operation without
  permission") into empty readings for that cycle, and skips the query entirely
  once detection says there is no module. Transient errors still propagate to
  the update cycle as usual.
- **Detection.** `getAccessoryList` is checked for a Smart Circuits
  `accessoryType` (4, 202, 204 or 302 have been reported). Some AU accounts
  don't list the module there, so a named circuit in the 311 reply counts too.
  Detection is retried each cycle until it succeeds. The sensor and switch
  platforms add their entities as soon as it does, which is normally during the
  first refresh.
- **On/off state comes from `pro_load`, not the 311 reply.** The 311 reply also
  has `SwNMode` fields, but they are not the live state: a gateway with every
  circuit on has been seen reporting `Sw1Mode` 0, `Sw2Mode` 1, `Sw3Mode` 0,
  alongside `pro_load` `[1, 1, 1]`. `FranklinWHClient` keeps the runtime data
  from `get_stats()`, which `Stats` does not expose, so this costs no extra call.
- **Circuit 3 switch only when in use.** Two-circuit modules still report a
  circuit 3 slot, so the switch platform adds circuit 3 only when
  `coordinator.smart_circuit_3_present` is true: the app names it (`Sw3Name`)
  or the 353 reply carries a real V2L reading (placeholders are already None).
  It keeps its coordinator listener until then, so circuit 3 still appears if
  readings first arrive on a later update.
- **Wiring changes.** Which entities exist depends on the merge flag at setup.
  Reload the integration after the circuits are rewired.

## Async/Await Pattern

```
┌─────────────────────────────────────────────────────────────────┐
│  Why We Use Direct Await (Not Executor)                         │
└─────────────────────────────────────────────────────────────────┘

The franklinwh library methods are ASYNC:

┌─────────────────────────────────────────────────────────────────┐
│  franklinwh Library                                             │
│                                                                 │
│  async def get_stats(self) -> Stats:                           │
│      # MQTT communication (already async)                      │
│      return await self._fetch_data()                           │
│                                                                 │
│  async def _switch_status(self) -> dict:                       │
│      # MQTT communication (already async)                      │
│      return await self._fetch_mode()                           │
└─────────────────────────────────────────────────────────────────┘
                            │
                            │ CORRECT USAGE
                            ▼
┌─────────────────────────────────────────────────────────────────┐
│  FranklinWHCoordinator                                          │
│                                                                 │
│  async def _async_update_data(self) -> Stats:                  │
│      # Await async library methods directly                    │
│      stats = await self._client.get_stats()                    │
│      await self._fetch_current_mode()                          │
│      return stats                                              │
│                                                                 │
│  async def _fetch_current_mode(self) -> None:                  │
│      # Await async library methods directly                    │
│      status = await self._client._switch_status()              │
│      self.current_mode = self._map_mode(status)                │
└─────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────┐
│  INCORRECT (Previous Implementation)                            │
│                                                                 │
│  async def _async_update_data(self) -> Stats:                  │
│      # ❌ Using executor on async method returns coroutine     │
│      stats = await self.hass.async_add_executor_job(           │
│          self._client.get_stats  # Returns coroutine object!   │
│      )                                                          │
│      # Result: 'coroutine' object has no attribute 'current'   │
└─────────────────────────────────────────────────────────────────┘

Rule: If library method is "async def" → use "await"
      If library method is "def" (sync) → use executor_job
```

## Entity Availability Logic

```
┌─────────────────────────────────────────────────────────────────┐
│  Sensor Entities                                                │
│                                                                 │
│  Available when:                                                │
│  • coordinator.last_update_success == True                      │
│    (inherited from CoordinatorEntity)                           │
│                                                                 │
│  Special cases:                                                 │
│  • Ambient Temp: Also requires ambient_temp is not None        │
│  • Solar Port: Also requires the port in the latest _status    │
│  • Charge Rate: Always available when coordinator succeeds     │
│  • Time to Full: Always available when coordinator succeeds    │
└─────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────┐
│  Binary Sensor (Charging Limited)                               │
│                                                                 │
│  Available when:                                                │
│  • coordinator.last_update_success == True                      │
│  • coordinator.charging_power_limited is not None              │
└─────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────┐
│  Select Entity (Operating Mode)                                 │
│                                                                 │
│  Available when:                                                │
│  • coordinator.last_update_success == True                      │
│    (mode selection works even if current_mode is None)          │
│                                                                 │
│  This allows users to change mode even when the current         │
│  mode cannot be read from the gateway.                          │
│                                                                 │
│  Options come from MODES, which must contain every mode the      │
│  gateway can report: HA renders a current_option outside         │
│  options as "unknown". Energy Optimizer is therefore             │
│  listed but not settable — selecting it raises an error          │
│  pointing at the FranklinWH app.                                │
│                                                                 │
│  Display names come from the entity translations, not from       │
│  MODES: _attr_translation_key = "operating_mode" resolves each   │
│  option key against entity.select.operating_mode.state in        │
│  strings.json. Without that, options render as raw keys          │
│  ("smart_energy_dispatch").                                     │
└─────────────────────────────────────────────────────────────────┘
```

## File Structure

```
custom_components/franklinwh/
│
├── __init__.py              # Integration entry point
│   └── async_setup_entry() - Creates coordinator, sets up platforms
│
├── manifest.json            # Integration metadata
│   └── Requires: franklinwh>=2026.3.0
│
├── config_flow.py           # Configuration UI (not shown in detail)
│   └── Retries server errors; reports them as service_unavailable,
│       separately from cannot_connect and invalid_auth
│
├── cloud.py                 # Riding out FranklinWH cloud outages
│   ├── RetryingTokenFetcher (login retried 3 times, 2s then 5s)
│   ├── LoginUnavailable (raised when every attempt failed)
│   └── is_cloud_outage() (5xx, timeouts, refused or dropped connections)
│
├── const.py                 # Constants
│   ├── DOMAIN = "franklinwh"
│   ├── UPDATE_INTERVAL = 60s
│   ├── Mode constants (MODE_TIME_OF_USE, etc.)
│   └── WORK_MODE_TO_KEY (gateway workMode enum → mode key)
│
├── coordinator.py           # ⭐ Core data management
│   ├── FranklinWHClient (soft-fails / skips the 353 smart-circuit query)
│   ├── FranklinWHCoordinator
│   ├── _resolve_mode_from_tou_list() (mode lookup, no id table)
│   ├── Retry logic (MAX_RETRIES=2, RETRY_DELAY=3s)
│   └── Properties: current_charge_rate, time_to_full_charge
│
├── sensor.py                # 17 sensor entities
│   ├── SENSORS (descriptions)
│   ├── FranklinWHSensor (base)
│   ├── FranklinWHAmbientTempSensor
│   ├── FranklinWHSolarPortPowerSensor, ...EnergySensor (per aHub port)
│   ├── FranklinWHChargeRateSensor
│   ├── FranklinWHTimeToFullSensor
│   ├── SMART_CIRCUIT_SENSORS (added once a module is detected)
│   └── FranklinWHSmartCircuitSensor (named from the app)
│
├── binary_sensor.py         # 1 binary sensor
│   └── FranklinWHChargingLimitedSensor
│
├── select.py                # 1 select entity
│   └── FranklinWHModeSelect
│       ├── translation_key = "operating_mode" (option display names)
│       └── Calls coordinator.async_set_mode()
│           └── On a transient error, re-reads the mode before
│               retrying or failing (the change often applied)
│
├── switch.py                # Smart circuit switches (if installed)
│   └── FranklinWHSmartCircuit (merged 1+2 → one entity)
│       └── Calls coordinator.async_set_smart_switch_state()
│
├── strings.json             # Source translations
│   ├── config.* - Config flow text
│   ├── entity.select.operating_mode.state - Mode display names
│   └── exceptions.* - User-facing error messages
│
└── translations/en.json     # Must mirror strings.json
```

## Error Handling Strategy

```
┌─────────────────────────────────────────────────────────────────┐
│  Error Type                  │  Handling Strategy               │
├──────────────────────────────┼──────────────────────────────────┤
│  TRANSIENT_ERRORS            │  • Retry up to 3 times           │
│  (DeviceTimeout, Gateway-    │  • Wait 5s then 15s              │
│   Offline, httpx timeouts,   │  • Log warnings                  │
│   refused/dropped connec-    │                                  │
│   tions, LoginUnavailable)   │                                  │
│                              │  • Then serve cached values for  │
│                              │    up to MAX_STALE_CYCLES        │
│                              │  • Applies to stats AND mode:    │
│                              │    both survive a blip together  │
├──────────────────────────────┼──────────────────────────────────┤
│  Login server error, timeout │  • RetryingTokenFetcher retries  │
│  or refused connection       │    3 times (2s, then 5s)         │
│  (FranklinWH's login has     │  • Then LoginUnavailable, a      │
│   returned intermittent 502s │    TRANSIENT_ERROR: the update   │
│   for hours)                 │    cycle handles it as above     │
│                              │  • First refresh: UpdateFailed   │
│                              │    becomes ConfigEntryNotReady,  │
│                              │    so HA retries setup itself    │
│                              │  • Config flow: retried, then    │
│                              │    "service_unavailable"         │
│                              │  • Bad credentials and a locked  │
│                              │    account are never retried     │
├──────────────────────────────┼──────────────────────────────────┤
│  Mode unresolvable, gateway  │  • Log warning with value        │
│  reachable (e.g. a mode      │  • Set current_mode = None       │
│  newer than this release)    │    (HA state shows "unknown")    │
│                              │  • Never guess a real mode:      │
│                              │    see issue #6                  │
│                              │  • Ask user to report it         │
├──────────────────────────────┼──────────────────────────────────┤
│  Unrecognized workMode       │  • Log warning with profile name │
│                              │  • Set current_mode = None       │
│                              │  • Ask user to report it         │
├──────────────────────────────┼──────────────────────────────────┤
│  Mode fetch failure          │  • Log error                     │
│                              │  • Set current_mode = None       │
│                              │  • Continue with sensor updates  │
│                              │  • Mode selection still works    │
├──────────────────────────────┼──────────────────────────────────┤
│  Charging limited fetch fail │  • Log debug message             │
│                              │  • Set charging_limited = None   │
│                              │  • Binary sensor unavailable     │
├──────────────────────────────┼──────────────────────────────────┤
│  Smart circuit query refused │  • Readings None for that cycle  │
│  (code 181)                  │  • Rest of the update unaffected │
│                              │  • Query skipped entirely once   │
│                              │    no module is detected         │
├──────────────────────────────┼──────────────────────────────────┤
│  Authentication errors       │  • Raise ConfigEntryAuthFailed   │
│                              │  • Trigger re-authentication     │
└──────────────────────────────┴──────────────────────────────────┘
```

## Key Design Decisions

### 1. **Coordinator Pattern**
- Centralized data fetching prevents multiple API calls
- All entities share the same data source
- Update interval (60s) applies to all sensors

### 2. **Mode Resolution via the Gateway, Not a Table**
- `runingMode` values are per-account database ids, not constants, so a lookup
  table can never cover every account
- Resolve through `getGatewayTouListV2` and read the profile's `workMode`, which
  is stable across accounts
- **No id table is kept at all.** An earlier one grew an entry per bug report and
  helped only the users who had reported theirs. It was also a hazard: because an
  unrecognized `workMode` and a failed request both mean "unresolved", a table
  consulted on failure answers a *new* mode with whatever that id used to mean —
  the mis-mapping of issue #6
- Uses `_switch_status()` to avoid KeyError from library's `get_mode()`

### 3. **Graceful Degradation**
- Mode fetch failure doesn't break sensors
- Unresolvable modes set `current_mode = None` so the HA state reads "unknown";
  they are never guessed at, since a wrong-but-plausible mode hides the problem
  for weeks (issue #6)
- Mode selection works even when current mode is unknown

### 4. **Retry Logic**
- Transient network issues are retried automatically
- **The same handling for stats and mode.** They previously diverged — the mode had
  its own retry loop with different delays, no backoff, and no stale-data grace, so
  a blip the sensors rode out dropped the mode to "unknown". The mode now shares
  the update cycle's retry, backoff and cached-value handling
- User sees fewer "unavailable" states
- **The login retries too.** The franklinwh library logs in once and raises on the
  first bad response, and FranklinWH's login has returned intermittent 502s for
  hours at a time. `RetryingTokenFetcher` (`cloud.py`) retries server errors,
  timeouts and refused connections, never bad credentials. A login that still
  fails raises `LoginUnavailable`, which is in `TRANSIENT_ERRORS`, so a token
  refresh during an outage keeps cached values like any other blip instead of
  taking every entity unavailable at once

### 5. **Pure Async Pattern**
- Library methods are async, awaited directly
- No executor jobs for async methods
- Faster, more efficient, no coroutine errors

### 6. **Calculated Sensors**
- Charge rate calculated from battery_use (negative = charging)
- Time to full charge uses `battery_capacity`, summed from the gateway's per-unit `ratedCapacity` (falls back to `DEFAULT_BATTERY_CAPACITY` until first fetched)
- Reads `0` at or above `BATTERY_FULL_SOC` (99), since a gateway need not ever report exactly 100, and `unknown` below `MIN_MEANINGFUL_CHARGE_RATE` (0.1 kW), since a balancing trickle is not a charge worth estimating from
- Real-time values more useful than predictions
