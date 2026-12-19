"""Tests for Smart Circuits support: per-circuit sensors, switches, and the
client wrapper that keeps the smart-circuit query from failing whole updates."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from franklinwh import Client, SwitchState
from franklinwh.client import DeviceTimeoutException
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import UnitOfEnergy, UnitOfPower
import pytest

from custom_components.franklinwh import sensor as sensor_platform
from custom_components.franklinwh import switch as switch_platform
from custom_components.franklinwh.const import DOMAIN
from custom_components.franklinwh.coordinator import FranklinWHCoordinator
from custom_components.franklinwh.sensor import FranklinWHSmartCircuitSensor
from custom_components.franklinwh.switch import FranklinWHSmartCircuit

from .conftest import COMPOSITE_INFO, GATEWAY_ID, SWITCH_USAGE, switch_config


def _patch_switch_usage(monkeypatch, result=None, error=None) -> AsyncMock:
    """Make the library's own _switch_usage() return result or raise error."""
    mock = AsyncMock(return_value=result, side_effect=error)
    monkeypatch.setattr(Client, "_switch_usage", mock)
    return mock


async def _stats(client, monkeypatch, usage):
    """Build Stats through the real get_stats() with stubbed API replies."""
    _patch_switch_usage(monkeypatch, result=dict(usage))
    client.get_composite_info = AsyncMock(return_value=COMPOSITE_INFO)
    return await client.get_stats()


# --- FranklinWHClient._switch_usage -----------------------------------------------


async def test_switch_usage_passes_readings_through(client, monkeypatch):
    _patch_switch_usage(monkeypatch, result=dict(SWITCH_USAGE))
    assert await client._switch_usage() == SWITCH_USAGE


async def test_switch_usage_replaces_placeholder_values(client, monkeypatch):
    _patch_switch_usage(
        monkeypatch, result={**SWITCH_USAGE, "SW2ExpEnergy": 65534, "CarSWExpEnergy": 65535}
    )
    data = await client._switch_usage()
    assert data["SW2ExpEnergy"] is None
    assert data["CarSWExpEnergy"] is None
    assert data["SW1ExpEnergy"] == SWITCH_USAGE["SW1ExpEnergy"]


async def test_switch_usage_fills_missing_fields(client, monkeypatch):
    _patch_switch_usage(monkeypatch, result={"SW1ExpPower": 5})
    data = await client._switch_usage()
    assert data["SW1ExpPower"] == 5
    assert data["CarSWImpEnergy"] is None


async def test_switch_usage_code_181_yields_no_readings(client, monkeypatch):
    _patch_switch_usage(monkeypatch, error=AssertionError("181: Operation without permission"))
    data = await client._switch_usage()
    assert set(data) == set(SWITCH_USAGE)
    assert all(value is None for value in data.values())


async def test_switch_usage_other_assertions_still_raise(client, monkeypatch):
    _patch_switch_usage(monkeypatch, error=AssertionError("500: Server error"))
    with pytest.raises(AssertionError):
        await client._switch_usage()


async def test_switch_usage_transient_errors_still_raise(client, monkeypatch):
    # These must reach the update cycle's retry / stale-data handling.
    _patch_switch_usage(monkeypatch, error=DeviceTimeoutException("timeout"))
    with pytest.raises(DeviceTimeoutException):
        await client._switch_usage()


async def test_switch_usage_skipped_without_module(client, monkeypatch):
    library_call = _patch_switch_usage(monkeypatch, result=dict(SWITCH_USAGE))
    client.skip_switch_usage = True
    data = await client._switch_usage()
    library_call.assert_not_called()
    assert all(value is None for value in data.values())


async def test_composite_info_runtime_data_is_kept(client, monkeypatch):
    monkeypatch.setattr(Client, "get_composite_info", AsyncMock(return_value=COMPOSITE_INFO))
    _patch_switch_usage(monkeypatch, result=dict(SWITCH_USAGE))
    await client.get_stats()
    assert client.last_runtime_data is COMPOSITE_INFO["runtimeData"]


async def test_get_stats_survives_code_181(client, monkeypatch):
    _patch_switch_usage(monkeypatch, error=AssertionError("181: Operation without permission"))
    client.get_composite_info = AsyncMock(return_value=COMPOSITE_INFO)
    stats = await client.get_stats()
    assert stats.current.home_load == 1.2
    assert stats.current.switch_1_load is None
    assert stats.totals.v2l_export is None


# --- Coordinator: detection and 311 config -------------------------------------


async def test_detects_module_from_accessory_list(coordinator):
    coordinator._client.get_accessories = AsyncMock(return_value=[{"accessoryType": 4}])
    await coordinator._fetch_smart_circuits_installed()
    assert coordinator.smart_circuits_installed is True
    assert coordinator._client.skip_switch_usage is False


@pytest.mark.parametrize("accessory_type", [202, 204, 302])
async def test_detects_other_reported_accessory_types(coordinator, accessory_type):
    coordinator._client.get_accessories = AsyncMock(
        return_value=[{"accessoryType": 3}, {"accessoryType": accessory_type}]
    )
    await coordinator._fetch_smart_circuits_installed()
    assert coordinator.smart_circuits_installed is True


async def test_falls_back_to_named_circuit_in_311(coordinator):
    coordinator._client.get_accessories = AsyncMock(return_value=[])
    coordinator.smart_circuit_config = switch_config()
    await coordinator._fetch_smart_circuits_installed()
    assert coordinator.smart_circuits_installed is True


async def test_no_module_skips_future_usage_queries(coordinator):
    coordinator._client.get_accessories = AsyncMock(return_value=[{"accessoryType": 3}])
    coordinator.smart_circuit_config = switch_config(Sw1Name="", Sw2Name="", Sw3Name="")
    await coordinator._fetch_smart_circuits_installed()
    assert coordinator.smart_circuits_installed is False
    assert coordinator._client.skip_switch_usage is True


async def test_detection_waits_for_311_when_list_is_empty(coordinator):
    coordinator._client.get_accessories = AsyncMock(return_value=[])
    await coordinator._fetch_smart_circuits_installed()
    assert coordinator.smart_circuits_installed is None


async def test_detection_failure_is_retried_later(coordinator):
    coordinator._client.get_accessories = AsyncMock(side_effect=DeviceTimeoutException("timeout"))
    await coordinator._fetch_smart_circuits_installed()
    assert coordinator.smart_circuits_installed is None

    coordinator._client.get_accessories = AsyncMock(return_value=[{"accessoryType": 4}])
    await coordinator._fetch_smart_circuits_installed()
    assert coordinator.smart_circuits_installed is True


async def test_detection_runs_once(coordinator):
    coordinator._client.get_accessories = AsyncMock(return_value=[{"accessoryType": 4}])
    await coordinator._fetch_smart_circuits_installed()
    await coordinator._fetch_smart_circuits_installed()
    coordinator._client.get_accessories.assert_awaited_once()


async def test_mode_fetch_stores_311_reply(coordinator):
    config = switch_config()
    coordinator._client._switch_status = AsyncMock(return_value=config)
    coordinator._resolve_mode_from_tou_list = AsyncMock(return_value="time_of_use")
    await coordinator._fetch_current_mode()
    assert coordinator.smart_circuit_config is config


def _stub_other_fetches(coordinator) -> None:
    """Stub the update cycle's fetches that aren't under test."""
    coordinator._resolve_mode_from_tou_list = AsyncMock(return_value="time_of_use")
    coordinator._fetch_charging_limited = AsyncMock()
    coordinator._fetch_ambient_temp = AsyncMock()
    coordinator._fetch_battery_capacity = AsyncMock()
    coordinator._fetch_tou_schedule_if_needed = AsyncMock()


async def test_update_cycle_detects_module_on_first_refresh(coordinator, client, monkeypatch):
    # Accessory list doesn't show the module (as on some AU accounts), so the
    # 311 reply fetched earlier in the same cycle has to settle it.
    stats = await _stats(client, monkeypatch, SWITCH_USAGE)
    coordinator._client.get_stats = AsyncMock(return_value=stats)
    coordinator._client._switch_status = AsyncMock(return_value=switch_config())
    coordinator._client.get_accessories = AsyncMock(return_value=[])
    _stub_other_fetches(coordinator)

    coordinator._client.last_runtime_data = {"pro_load": [1, 1, 1]}

    assert await coordinator._async_update_data() is stats
    assert coordinator.smart_circuits_installed is True
    assert coordinator.smart_circuit_name(1) == "Water Heater"
    assert coordinator.smart_circuit_relays == [1, 1, 1]


async def test_update_cycle_without_module_stops_querying_353(monkeypatch):
    coordinator = FranklinWHCoordinator(MagicMock(), "user@example.com", "secret", GATEWAY_ID)
    await coordinator._ensure_client()
    client = coordinator._client
    usage = _patch_switch_usage(monkeypatch, error=AssertionError("181: Operation without permission"))
    monkeypatch.setattr(Client, "get_composite_info", AsyncMock(return_value=COMPOSITE_INFO))
    client._switch_status = AsyncMock(return_value={"runingMode": 9322, "Sw1Name": ""})
    client.get_accessories = AsyncMock(return_value=[])
    _stub_other_fetches(coordinator)

    first = await coordinator._async_update_data()
    assert first.current.home_load == 1.2  # 181 didn't fail the update
    assert coordinator.smart_circuits_installed is False

    await coordinator._async_update_data()
    usage.assert_awaited_once()  # only the first cycle asked


def test_circuit_properties(coordinator):
    assert coordinator.smart_circuits_merged is False
    assert coordinator.smart_circuit_name(1) is None
    assert coordinator.smart_circuit_is_on(1) is None

    coordinator.smart_circuit_config = switch_config(merged=True, Sw3Name="  ")
    assert coordinator.smart_circuits_merged is True
    assert coordinator.smart_circuit_name(1) == "Water Heater"
    assert coordinator.smart_circuit_name(2) is None
    assert coordinator.smart_circuit_name(3) is None


def test_circuit_state_comes_from_pro_load_not_swmode(coordinator):
    # Real gateway, every circuit on: 311 said Sw1Mode 0 / Sw2Mode 1 / Sw3Mode 0,
    # runtimeData.pro_load said [1, 1, 1].
    coordinator.smart_circuit_config = switch_config(merged=True)
    coordinator.smart_circuit_relays = [1, 1, 1]
    assert [coordinator.smart_circuit_is_on(n) for n in (1, 2, 3)] == [True, True, True]

    coordinator.smart_circuit_relays = [0, 1, None]
    assert coordinator.smart_circuit_is_on(1) is False
    assert coordinator.smart_circuit_is_on(2) is True
    assert coordinator.smart_circuit_is_on(3) is None

    coordinator.smart_circuit_relays = [1]
    assert coordinator.smart_circuit_is_on(3) is None


# --- Coordinator: control --------------------------------------------------------


async def test_set_merged_circuits_together(coordinator):
    coordinator.smart_circuit_config = switch_config(merged=True)
    coordinator.smart_circuit_relays = [0, 0, 1]
    coordinator._client.set_smart_switch_state = AsyncMock()
    coordinator.async_request_refresh = AsyncMock()
    coordinator.async_update_listeners = MagicMock()

    await coordinator.async_set_smart_switch_state((1, 2), True)

    coordinator._client.set_smart_switch_state.assert_awaited_once_with(
        SwitchState([True, True, None])
    )
    assert coordinator.smart_circuit_relays == [1, 1, 1]
    coordinator.async_update_listeners.assert_called_once()
    coordinator.async_request_refresh.assert_awaited_once()


async def test_set_single_circuit_leaves_others_unchanged(coordinator):
    coordinator.smart_circuit_config = switch_config()
    coordinator._client.set_smart_switch_state = AsyncMock()
    coordinator.async_request_refresh = AsyncMock()
    coordinator.async_update_listeners = MagicMock()

    await coordinator.async_set_smart_switch_state((3,), False)

    coordinator._client.set_smart_switch_state.assert_awaited_once_with(
        SwitchState([None, None, False])
    )


# --- Sensor platform -------------------------------------------------------------


async def _setup_sensors(coordinator, entry) -> tuple[list, MagicMock]:
    """Run the sensor platform setup; return smart circuit sensors and the adder."""
    hass = MagicMock()
    hass.data = {DOMAIN: {entry.entry_id: coordinator}}
    coordinator.async_add_listener = MagicMock(return_value=lambda: None)
    add_entities = MagicMock()
    await sensor_platform.async_setup_entry(hass, entry, add_entities)
    return _smart_sensors(add_entities), add_entities


def _smart_sensors(add_entities: MagicMock) -> list[FranklinWHSmartCircuitSensor]:
    return [
        entity
        for call in add_entities.call_args_list
        for entity in call.args[0]
        if isinstance(entity, FranklinWHSmartCircuitSensor)
    ]


async def test_no_smart_circuit_sensors_without_module(coordinator, entry):
    coordinator.smart_circuits_installed = False
    coordinator.smart_circuit_config = switch_config()
    sensors, _ = await _setup_sensors(coordinator, entry)
    assert sensors == []


async def test_unmerged_sensors(coordinator, entry, client, monkeypatch):
    coordinator.smart_circuits_installed = True
    coordinator.smart_circuit_config = switch_config()
    coordinator.data = await _stats(client, monkeypatch, SWITCH_USAGE)

    sensors, _ = await _setup_sensors(coordinator, entry)
    by_key = {sensor.entity_description.key: sensor for sensor in sensors}

    assert set(by_key) == {
        "switch_1_power",
        "switch_1_energy",
        "switch_2_power",
        "switch_2_energy",
        "v2l_power",
        "v2l_export_energy",
        "v2l_import_energy",
    }
    assert by_key["switch_1_power"].name == "Water Heater Power"
    assert by_key["switch_2_energy"].name == "Dryer Energy"
    assert by_key["v2l_power"].name == "V2L Power"
    assert by_key["switch_1_power"].native_value == 410
    assert by_key["v2l_export_energy"].native_value == 71053
    assert by_key["switch_1_power"].unique_id == f"{GATEWAY_ID}_switch_1_power"


async def test_merged_sensors(coordinator, entry, client, monkeypatch):
    coordinator.smart_circuits_installed = True
    coordinator.smart_circuit_config = switch_config(merged=True)
    coordinator.data = await _stats(client, monkeypatch, SWITCH_USAGE)

    sensors, _ = await _setup_sensors(coordinator, entry)
    by_name = {sensor.name: sensor for sensor in sensors}

    assert set(by_name) == {
        "Water Heater Power",
        "Water Heater Energy",
        "Water Heater L1 Power",
        "Water Heater L1 Energy",
        "Water Heater L2 Power",
        "Water Heater L2 Energy",
        "V2L Power",
        "V2L Export Energy",
        "V2L Import Energy",
    }
    # Each leg carries half the load; the combined sensor adds them up.
    assert by_name["Water Heater Power"].native_value == 410 + 395
    assert by_name["Water Heater Energy"].native_value == 12000 + 11500
    assert by_name["Water Heater Power"].unique_id == f"{GATEWAY_ID}_switch_1_2_power"
    # Legs keep the unmerged sensors' unique ids, and are off by default.
    leg = by_name["Water Heater L1 Power"]
    assert leg.unique_id == f"{GATEWAY_ID}_switch_1_power"
    assert leg.entity_description.entity_registry_enabled_default is False
    assert by_name["Water Heater Power"].entity_description.entity_registry_enabled_default


async def test_merged_sum_is_unknown_when_a_leg_is_missing(coordinator, entry, client, monkeypatch):
    coordinator.smart_circuits_installed = True
    coordinator.smart_circuit_config = switch_config(merged=True)
    coordinator.data = await _stats(client, monkeypatch, {**SWITCH_USAGE, "SW2ExpEnergy": 65534})

    sensors, _ = await _setup_sensors(coordinator, entry)
    combined = next(s for s in sensors if s.entity_description.key == "switch_1_2_energy")
    assert combined.native_value is None


async def test_sensors_fall_back_to_circuit_numbers(coordinator, entry):
    coordinator.smart_circuits_installed = True
    coordinator.smart_circuit_config = switch_config(merged=True, Sw1Name="")
    sensors, _ = await _setup_sensors(coordinator, entry)
    names = {sensor.name for sensor in sensors}
    assert "Circuit 1+2 Power" in names
    assert "Circuit 1+2 L2 Energy" in names


async def test_sensor_units_and_classes(coordinator, entry):
    coordinator.smart_circuits_installed = True
    coordinator.smart_circuit_config = switch_config()
    sensors, _ = await _setup_sensors(coordinator, entry)
    for sensor in sensors:
        description = sensor.entity_description
        if description.key.endswith("_power"):
            assert description.device_class == SensorDeviceClass.POWER
            assert description.native_unit_of_measurement == UnitOfPower.WATT
            assert description.state_class == SensorStateClass.MEASUREMENT
        else:
            assert description.device_class == SensorDeviceClass.ENERGY
            assert description.native_unit_of_measurement == UnitOfEnergy.WATT_HOUR
            assert description.state_class == SensorStateClass.TOTAL_INCREASING


async def test_sensors_added_when_detection_finishes_later(coordinator, entry):
    coordinator.smart_circuits_installed = None
    sensors, add_entities = await _setup_sensors(coordinator, entry)
    assert sensors == []
    listener = coordinator.async_add_listener.call_args.args[0]

    coordinator.smart_circuits_installed = True
    coordinator.smart_circuit_config = switch_config()
    listener()
    listener()  # later updates must not add them again

    assert len(_smart_sensors(add_entities)) == 7


# --- Switch platform -------------------------------------------------------------


async def _setup_switches(coordinator, entry) -> tuple[list[FranklinWHSmartCircuit], MagicMock]:
    hass = MagicMock()
    hass.data = {DOMAIN: {entry.entry_id: coordinator}}
    coordinator.async_add_listener = MagicMock(return_value=lambda: None)
    add_entities = MagicMock()
    await switch_platform.async_setup_entry(hass, entry, add_entities)
    switches = [entity for call in add_entities.call_args_list for entity in call.args[0]]
    return switches, add_entities


async def test_unmerged_switches(coordinator, entry):
    coordinator.smart_circuits_installed = True
    coordinator.smart_circuit_config = switch_config()
    coordinator.smart_circuit_relays = [1, 0, 0]
    switches, _ = await _setup_switches(coordinator, entry)

    assert [switch.name for switch in switches] == ["Water Heater", "Dryer", "EV Charger"]
    assert [switch.unique_id for switch in switches] == [
        f"{GATEWAY_ID}_circuit_1",
        f"{GATEWAY_ID}_circuit_2",
        f"{GATEWAY_ID}_circuit_3",
    ]
    assert [switch.is_on for switch in switches] == [True, False, False]


async def test_merged_circuits_are_one_switch(coordinator, entry):
    coordinator.smart_circuits_installed = True
    coordinator.smart_circuit_config = switch_config(merged=True)
    coordinator.smart_circuit_relays = [1, 1, 1]
    switches, _ = await _setup_switches(coordinator, entry)

    assert [switch.name for switch in switches] == ["Water Heater", "EV Charger"]
    assert switches[0].unique_id == f"{GATEWAY_ID}_circuit_1_2"
    # On, despite the 311 reply's disagreeing Sw1Mode / Sw2Mode.
    assert switches[0].is_on is True
    assert switches[1].is_on is True

    # Relays that disagree are reported as unknown, not guessed.
    coordinator.smart_circuit_relays = [1, 0, 1]
    assert switches[0].is_on is None


def _v2l_stats(use=None, export=None, imported=None) -> SimpleNamespace:
    """Just enough of a Stats object for smart_circuit_3_present."""
    return SimpleNamespace(
        current=SimpleNamespace(v2l_use=use),
        totals=SimpleNamespace(v2l_export=export, v2l_import=imported),
    )


async def test_switch_names_fall_back_to_circuit_numbers(coordinator, entry):
    coordinator.smart_circuits_installed = True
    coordinator.smart_circuit_config = switch_config(merged=True, Sw1Name="", Sw3Name="")
    coordinator.data = _v2l_stats(use=0, export=71053, imported=0)
    switches, _ = await _setup_switches(coordinator, entry)
    assert [switch.name for switch in switches] == ["Circuit 1+2", "Circuit 3"]


async def test_two_circuit_module_has_no_circuit_3_switch(coordinator, entry):
    # Unnamed circuit 3 and only placeholder V2L values (mapped to None).
    coordinator.smart_circuits_installed = True
    coordinator.smart_circuit_config = switch_config(Sw3Name="")
    coordinator.data = _v2l_stats()
    switches, _ = await _setup_switches(coordinator, entry)
    assert [switch.unique_id for switch in switches] == [
        f"{GATEWAY_ID}_circuit_1",
        f"{GATEWAY_ID}_circuit_2",
    ]


async def test_circuit_3_switch_from_v2l_readings_alone(coordinator, entry):
    coordinator.smart_circuits_installed = True
    coordinator.smart_circuit_config = switch_config(Sw3Name="")
    coordinator.data = _v2l_stats(use=85)
    switches, _ = await _setup_switches(coordinator, entry)
    assert switches[-1].unique_id == f"{GATEWAY_ID}_circuit_3"
    assert switches[-1].name == "Circuit 3"


async def test_circuit_3_switch_added_when_readings_arrive_later(coordinator, entry):
    coordinator.smart_circuits_installed = True
    coordinator.smart_circuit_config = switch_config(Sw3Name="")
    coordinator.data = _v2l_stats()
    switches, add_entities = await _setup_switches(coordinator, entry)
    assert len(switches) == 2
    listener = coordinator.async_add_listener.call_args.args[0]

    listener()  # still no readings: nothing new
    assert add_entities.call_count == 1

    coordinator.data = _v2l_stats(export=71053)
    listener()
    listener()  # later updates must not add it again
    assert add_entities.call_count == 2
    added = add_entities.call_args.args[0]
    assert [switch.unique_id for switch in added] == [f"{GATEWAY_ID}_circuit_3"]


async def test_switch_turns_all_its_circuits(coordinator, entry):
    coordinator.smart_circuits_installed = True
    coordinator.smart_circuit_config = switch_config(merged=True)
    coordinator.async_set_smart_switch_state = AsyncMock()
    switches, _ = await _setup_switches(coordinator, entry)

    await switches[0].async_turn_off()
    coordinator.async_set_smart_switch_state.assert_awaited_with((1, 2), False)
    await switches[1].async_turn_on()
    coordinator.async_set_smart_switch_state.assert_awaited_with((3,), True)


async def test_no_switches_without_module(coordinator, entry):
    coordinator.smart_circuits_installed = False
    switches, add_entities = await _setup_switches(coordinator, entry)
    assert switches == []
    listener = coordinator.async_add_listener.call_args.args[0]
    listener()
    add_entities.assert_not_called()
