"""Sensor platform for FranklinWH Energy Storage."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging

from franklinwh import Stats

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_GATEWAY_ID, DOMAIN
from .coordinator import FranklinWHCoordinator, SolarPort

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class FranklinWHSensorEntityDescription(SensorEntityDescription):
    """Describes FranklinWH sensor entity."""

    value_fn: Callable[[Stats], StateType] | None = None
    exists_fn: Callable[[Stats], bool] | None = None


@dataclass(frozen=True)
class FranklinWHSmartCircuitSensorEntityDescription(FranklinWHSensorEntityDescription):
    """Describes a Smart Circuits sensor.

    circuit names the circuit the reading belongs to, so the entity can take its
    name from the FranklinWH app; None for V2L. merged says which wiring the
    sensor is for: True only when circuits 1 and 2 are merged, False only when
    they aren't, None for both.
    """

    circuit: int | None = None
    merged: bool | None = None
    # Name suffix after the circuit's name, e.g. "Power" -> "Water Heater Power".
    suffix: str = ""


def _sum_or_none(*values: float | None) -> float | None:
    """Add readings, or None if any is missing (a partial sum would mislead)."""
    if any(value is None for value in values):
        return None
    return sum(values)


# Smart Circuits readings. Unlike the runtime sensors above, the gateway reports
# these in W and Wh, and the energy values are lifetime counters.
#
# When circuits 1 and 2 are merged into one 240 V circuit, each reports one leg,
# i.e. roughly half the load; the combined sensors add them back up. Circuit 3
# is reported as the car/V2L switch, so it appears as the V2L sensors.
_SC_POWER = {
    "device_class": SensorDeviceClass.POWER,
    "native_unit_of_measurement": UnitOfPower.WATT,
    "state_class": SensorStateClass.MEASUREMENT,
    "suggested_display_precision": 0,
}
_SC_ENERGY = {
    "device_class": SensorDeviceClass.ENERGY,
    "native_unit_of_measurement": UnitOfEnergy.WATT_HOUR,
    "suggested_unit_of_measurement": UnitOfEnergy.KILO_WATT_HOUR,
    "state_class": SensorStateClass.TOTAL_INCREASING,
    "suggested_display_precision": 2,
}

SMART_CIRCUIT_SENSORS: tuple[FranklinWHSmartCircuitSensorEntityDescription, ...] = (
    # Circuits 1 and 2, separately wired
    FranklinWHSmartCircuitSensorEntityDescription(
        key="switch_1_power",
        name="Circuit 1 Power",
        circuit=1,
        merged=False,
        suffix="Power",
        value_fn=lambda stats: stats.current.switch_1_load if stats.current else None,
        **_SC_POWER,
    ),
    FranklinWHSmartCircuitSensorEntityDescription(
        key="switch_1_energy",
        name="Circuit 1 Energy",
        circuit=1,
        merged=False,
        suffix="Energy",
        value_fn=lambda stats: stats.totals.switch_1_use if stats.totals else None,
        **_SC_ENERGY,
    ),
    FranklinWHSmartCircuitSensorEntityDescription(
        key="switch_2_power",
        name="Circuit 2 Power",
        circuit=2,
        merged=False,
        suffix="Power",
        value_fn=lambda stats: stats.current.switch_2_load if stats.current else None,
        **_SC_POWER,
    ),
    FranklinWHSmartCircuitSensorEntityDescription(
        key="switch_2_energy",
        name="Circuit 2 Energy",
        circuit=2,
        merged=False,
        suffix="Energy",
        value_fn=lambda stats: stats.totals.switch_2_use if stats.totals else None,
        **_SC_ENERGY,
    ),
    # Circuits 1 and 2, merged: the combined load, plus each leg (disabled by
    # default). The legs keep the unmerged sensors' unique ids, as they are the
    # same readings.
    FranklinWHSmartCircuitSensorEntityDescription(
        key="switch_1_2_power",
        name="Circuit 1+2 Power",
        circuit=1,
        merged=True,
        suffix="Power",
        value_fn=lambda stats: _sum_or_none(stats.current.switch_1_load, stats.current.switch_2_load)
        if stats.current
        else None,
        **_SC_POWER,
    ),
    FranklinWHSmartCircuitSensorEntityDescription(
        key="switch_1_2_energy",
        name="Circuit 1+2 Energy",
        circuit=1,
        merged=True,
        suffix="Energy",
        value_fn=lambda stats: _sum_or_none(stats.totals.switch_1_use, stats.totals.switch_2_use)
        if stats.totals
        else None,
        **_SC_ENERGY,
    ),
    FranklinWHSmartCircuitSensorEntityDescription(
        key="switch_1_power",
        name="Circuit 1+2 L1 Power",
        circuit=1,
        merged=True,
        suffix="L1 Power",
        entity_registry_enabled_default=False,
        value_fn=lambda stats: stats.current.switch_1_load if stats.current else None,
        **_SC_POWER,
    ),
    FranklinWHSmartCircuitSensorEntityDescription(
        key="switch_1_energy",
        name="Circuit 1+2 L1 Energy",
        circuit=1,
        merged=True,
        suffix="L1 Energy",
        entity_registry_enabled_default=False,
        value_fn=lambda stats: stats.totals.switch_1_use if stats.totals else None,
        **_SC_ENERGY,
    ),
    FranklinWHSmartCircuitSensorEntityDescription(
        key="switch_2_power",
        name="Circuit 1+2 L2 Power",
        circuit=1,
        merged=True,
        suffix="L2 Power",
        entity_registry_enabled_default=False,
        value_fn=lambda stats: stats.current.switch_2_load if stats.current else None,
        **_SC_POWER,
    ),
    FranklinWHSmartCircuitSensorEntityDescription(
        key="switch_2_energy",
        name="Circuit 1+2 L2 Energy",
        circuit=1,
        merged=True,
        suffix="L2 Energy",
        entity_registry_enabled_default=False,
        value_fn=lambda stats: stats.totals.switch_2_use if stats.totals else None,
        **_SC_ENERGY,
    ),
    # Circuit 3 / V2L (the CarSW* fields)
    FranklinWHSmartCircuitSensorEntityDescription(
        key="v2l_power",
        name="V2L Power",
        value_fn=lambda stats: stats.current.v2l_use if stats.current else None,
        **_SC_POWER,
    ),
    FranklinWHSmartCircuitSensorEntityDescription(
        key="v2l_export_energy",
        name="V2L Export Energy",
        value_fn=lambda stats: stats.totals.v2l_export if stats.totals else None,
        **_SC_ENERGY,
    ),
    FranklinWHSmartCircuitSensorEntityDescription(
        key="v2l_import_energy",
        name="V2L Import Energy",
        value_fn=lambda stats: stats.totals.v2l_import if stats.totals else None,
        **_SC_ENERGY,
    ),
)


SENSORS: tuple[FranklinWHSensorEntityDescription, ...] = (
    # Current Power Sensors (API returns values in kilowatts)
    FranklinWHSensorEntityDescription(
        key="solar_power",
        name="Solar Power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda stats: stats.current.solar_production if stats.current else None,
    ),
    FranklinWHSensorEntityDescription(
        key="battery_power",
        name="Battery Power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda stats: stats.current.battery_use if stats.current else None,
    ),
    FranklinWHSensorEntityDescription(
        key="grid_power",
        name="Grid Power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda stats: stats.current.grid_use if stats.current else None,
    ),
    FranklinWHSensorEntityDescription(
        key="load_power",
        name="Load Power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda stats: stats.current.home_load if stats.current else None,
    ),
    FranklinWHSensorEntityDescription(
        key="generator_power",
        name="Generator Power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda stats: stats.current.generator_production if stats.current else None,
        exists_fn=lambda stats: stats.current and stats.current.generator_production is not None and stats.current.generator_production > 0,
    ),
    # Battery State of Charge
    FranklinWHSensorEntityDescription(
        key="battery_soc",
        name="Battery State of Charge",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda stats: stats.current.battery_soc if stats.current else None,
    ),
    # Daily Energy Totals
    FranklinWHSensorEntityDescription(
        key="solar_energy_today",
        name="Solar Energy Today",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda stats: stats.totals.solar if stats.totals else None,
    ),
    FranklinWHSensorEntityDescription(
        key="battery_charge_today",
        name="Battery Charge Today",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda stats: stats.totals.battery_charge if stats.totals else None,
    ),
    FranklinWHSensorEntityDescription(
        key="battery_discharge_today",
        name="Battery Discharge Today",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda stats: stats.totals.battery_discharge if stats.totals else None,
    ),
    FranklinWHSensorEntityDescription(
        key="grid_import_today",
        name="Grid Import Today",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda stats: stats.totals.grid_import if stats.totals else None,
    ),
    FranklinWHSensorEntityDescription(
        key="grid_export_today",
        name="Grid Export Today",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda stats: stats.totals.grid_export if stats.totals else None,
    ),
    FranklinWHSensorEntityDescription(
        key="consumption_today",
        name="Consumption Today",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda stats: stats.totals.home_use if stats.totals else None,
    ),
    # Diagnostic Sensors
    FranklinWHSensorEntityDescription(
        key="grid_status",
        name="Grid Status",
        device_class=SensorDeviceClass.ENUM,
        options=["normal", "down", "off"],
        value_fn=lambda stats: stats.current.grid_status.name.lower() if stats.current and stats.current.grid_status else None,
        entity_registry_enabled_default=False,
    ),
    FranklinWHSensorEntityDescription(
        key="ambient_temperature",
        name="Ambient Temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        # Note: This sensor uses coordinator.ambient_temp directly, not from stats
        value_fn=None,  # Custom handling in FranklinWHAmbientTempSensor
        entity_registry_enabled_default=False,
    ),
    # Charging Rate Sensors
    FranklinWHSensorEntityDescription(
        key="current_charge_rate",
        name="Current Charge Rate",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        # Note: This sensor uses coordinator.current_charge_rate property
        value_fn=None,  # Custom handling in FranklinWHChargeRateSensor
    ),
    FranklinWHSensorEntityDescription(
        key="time_to_full_charge",
        name="Time to Full Charge",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement="h",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        # Note: This sensor uses coordinator.time_to_full_charge property
        value_fn=None,  # Custom handling in FranklinWHTimeToFullSensor
    ),
    # TOU Rate Sensors
    FranklinWHSensorEntityDescription(
        key="tou_current_period",
        name="TOU Current Period",
        device_class=None,
        # Note: This sensor uses coordinator.tou_current_period property
        value_fn=None,  # Custom handling in FranklinWHTOUPeriodSensor
        entity_registry_enabled_default=False,
    ),
    FranklinWHSensorEntityDescription(
        key="tou_current_rate",
        name="TOU Current Rate",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="USD/kWh",
        state_class=None,  # Monetary sensors should not have state_class
        suggested_display_precision=5,
        # Note: This sensor uses coordinator.tou_current_rate property
        value_fn=None,  # Custom handling in FranklinWHTOURateSensor
        entity_registry_enabled_default=False,
    ),
    FranklinWHSensorEntityDescription(
        key="tou_next_period_start",
        name="TOU Next Period Start",
        device_class=None,
        # Note: This sensor uses coordinator.tou_next_period_start property
        value_fn=None,  # Custom handling in FranklinWHTOUNextPeriodSensor
        entity_registry_enabled_default=False,
    ),
    FranklinWHSensorEntityDescription(
        key="tou_next_period_name",
        name="TOU Next Period",
        device_class=None,
        # Note: This sensor uses coordinator.tou_next_period_name property
        value_fn=None,  # Custom handling in FranklinWHTOUNextPeriodNameSensor
        entity_registry_enabled_default=False,
    ),
    FranklinWHSensorEntityDescription(
        key="tou_next_period_rate",
        name="TOU Next Period Rate",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="USD/kWh",
        state_class=None,  # Monetary sensors should not have state_class
        suggested_display_precision=5,
        # Note: This sensor uses coordinator.tou_next_period_rate property
        value_fn=None,  # Custom handling in FranklinWHTOUNextPeriodRateSensor
        entity_registry_enabled_default=False,
    ),
    FranklinWHSensorEntityDescription(
        key="tou_utility_company",
        name="TOU Utility Company",
        device_class=None,
        # Note: This sensor uses coordinator.tou_utility_company property
        value_fn=None,  # Custom handling in FranklinWHTOUUtilitySensor
        entity_registry_enabled_default=False,
    ),
    FranklinWHSensorEntityDescription(
        key="tou_rate_plan",
        name="TOU Rate Plan",
        device_class=None,
        # Note: This sensor uses coordinator.tou_rate_plan property
        value_fn=None,  # Custom handling in FranklinWHTOURatePlanSensor
        entity_registry_enabled_default=False,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up FranklinWH sensor platform."""
    coordinator: FranklinWHCoordinator = hass.data[DOMAIN][entry.entry_id]

    # Add all sensors, but only if they exist (for optional ones like generator)
    entities = []
    for description in SENSORS:
        # Check if sensor should exist based on current data
        if description.exists_fn is not None:
            if coordinator.data and not description.exists_fn(coordinator.data):
                continue

        # Use custom sensor classes for special sensors
        if description.key == "ambient_temperature":
            entities.append(FranklinWHAmbientTempSensor(coordinator, description, entry))
        elif description.key == "current_charge_rate":
            entities.append(FranklinWHChargeRateSensor(coordinator, description, entry))
        elif description.key == "time_to_full_charge":
            entities.append(FranklinWHTimeToFullSensor(coordinator, description, entry))
        elif description.key == "tou_current_period":
            entities.append(FranklinWHTOUPeriodSensor(coordinator, description, entry))
        elif description.key == "tou_current_rate":
            entities.append(FranklinWHTOURateSensor(coordinator, description, entry))
        elif description.key == "tou_next_period_start":
            entities.append(FranklinWHTOUNextPeriodSensor(coordinator, description, entry))
        elif description.key == "tou_next_period_name":
            entities.append(FranklinWHTOUNextPeriodNameSensor(coordinator, description, entry))
        elif description.key == "tou_next_period_rate":
            entities.append(FranklinWHTOUNextPeriodRateSensor(coordinator, description, entry))
        elif description.key == "tou_utility_company":
            entities.append(FranklinWHTOUUtilitySensor(coordinator, description, entry))
        elif description.key == "tou_rate_plan":
            entities.append(FranklinWHTOURatePlanSensor(coordinator, description, entry))
        else:
            entities.append(FranklinWHSensor(coordinator, description, entry))

    # One power and one energy sensor per aHub solar input reported at setup. A
    # port that first appears later needs a reload of the integration. Ports are
    # numbered from 1 in the gateway's index order; the unique id uses the index
    # itself, so a change in what the gateway reports cannot swap two entities.
    for number, index in enumerate(sorted(coordinator.solar_ports), start=1):
        entities.append(FranklinWHSolarPortPowerSensor(coordinator, entry, index, number))
        entities.append(FranklinWHSolarPortEnergySensor(coordinator, entry, index, number))

    async_add_entities(entities)

    # Smart Circuits sensors are added once the coordinator knows a module is
    # installed and how it is wired. That is usually after the first refresh,
    # but detection is retried on later cycles if it couldn't finish then.
    added = False

    @callback
    def _add_smart_circuit_sensors() -> None:
        nonlocal added
        if (
            added
            or coordinator.smart_circuits_installed is not True
            or coordinator.smart_circuit_config is None
        ):
            return
        added = True
        merged = coordinator.smart_circuits_merged
        async_add_entities(
            [
                FranklinWHSmartCircuitSensor(coordinator, description, entry)
                for description in SMART_CIRCUIT_SENSORS
                if description.merged is None or description.merged == merged
            ]
        )

    _add_smart_circuit_sensors()
    if not added:
        entry.async_on_unload(coordinator.async_add_listener(_add_smart_circuit_sensors))


class FranklinWHSensor(CoordinatorEntity[FranklinWHCoordinator], SensorEntity):
    """Representation of a FranklinWH sensor."""

    entity_description: FranklinWHSensorEntityDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: FranklinWHCoordinator,
        description: FranklinWHSensorEntityDescription,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{entry.data[CONF_GATEWAY_ID]}_{description.key}"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, entry.data[CONF_GATEWAY_ID])},
            "name": f"FranklinWH {entry.data[CONF_GATEWAY_ID]}",
            "manufacturer": "FranklinWH",
            "model": "Energy Storage System",
        }

    @property
    def native_value(self) -> StateType:
        """Return the state of the sensor."""
        if self.coordinator.data and self.entity_description.value_fn:
            return self.entity_description.value_fn(self.coordinator.data)
        return None


class FranklinWHSmartCircuitSensor(FranklinWHSensor):
    """A Smart Circuits reading, named after its circuit in the FranklinWH app."""

    entity_description: FranklinWHSmartCircuitSensorEntityDescription

    @property
    def name(self) -> str | None:
        """Use the circuit's app name, e.g. "Water Heater Power", when it has one."""
        description = self.entity_description
        if description.circuit is not None:
            circuit_name = self.coordinator.smart_circuit_name(description.circuit)
            if circuit_name:
                return f"{circuit_name} {description.suffix}"
        return description.name


class FranklinWHAmbientTempSensor(FranklinWHSensor):
    """Ambient temperature sensor that reads from coordinator.ambient_temp."""

    @property
    def native_value(self) -> StateType:
        """Return the ambient temperature from coordinator."""
        return self.coordinator.ambient_temp


class FranklinWHSolarPortSensor(FranklinWHSensor):
    """Base for the per-port solar sensors, which read coordinator.solar_ports."""

    def __init__(
        self,
        coordinator: FranklinWHCoordinator,
        description: FranklinWHSensorEntityDescription,
        entry: ConfigEntry,
        index: int,
    ) -> None:
        """Initialize the sensor for the solar input with this gateway index."""
        super().__init__(coordinator, description, entry)
        self._index = index

    @property
    def _port(self) -> SolarPort | None:
        return self.coordinator.solar_ports.get(self._index)

    @property
    def available(self) -> bool:
        """Unavailable when the latest _status reply did not include this port."""
        return super().available and self._port is not None

    @property
    def extra_state_attributes(self) -> dict[str, int | None]:
        """The gateway's index and status for the port, kept raw since neither is documented."""
        port = self._port
        return {"port_index": self._index, "port_status": port.status if port else None}


class FranklinWHSolarPortPowerSensor(FranklinWHSolarPortSensor):
    """Instantaneous power on one aHub solar input."""

    def __init__(
        self,
        coordinator: FranklinWHCoordinator,
        entry: ConfigEntry,
        index: int,
        number: int,
    ) -> None:
        """Initialize the sensor."""
        description = FranklinWHSensorEntityDescription(
            key=f"solar_port_{index}_power",
            name=f"Solar Port {number} Power",
            device_class=SensorDeviceClass.POWER,
            native_unit_of_measurement=UnitOfPower.KILO_WATT,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2,
        )
        super().__init__(coordinator, description, entry, index)

    @property
    def native_value(self) -> StateType:
        """Return the port's power in kW."""
        port = self._port
        return port.power if port else None


class FranklinWHSolarPortEnergySensor(FranklinWHSolarPortSensor):
    """Energy produced today on one aHub solar input."""

    def __init__(
        self,
        coordinator: FranklinWHCoordinator,
        entry: ConfigEntry,
        index: int,
        number: int,
    ) -> None:
        """Initialize the sensor."""
        description = FranklinWHSensorEntityDescription(
            key=f"solar_port_{index}_energy_today",
            name=f"Solar Port {number} Energy Today",
            device_class=SensorDeviceClass.ENERGY,
            native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            state_class=SensorStateClass.TOTAL_INCREASING,
        )
        super().__init__(coordinator, description, entry, index)

    @property
    def native_value(self) -> StateType:
        """Return the port's energy today in kWh."""
        port = self._port
        return port.energy_today if port else None


class FranklinWHChargeRateSensor(FranklinWHSensor):
    """Current charge rate sensor."""

    @property
    def native_value(self) -> StateType:
        """Return the current charge rate from coordinator."""
        return self.coordinator.current_charge_rate


class FranklinWHTimeToFullSensor(FranklinWHSensor):
    """Time to full charge sensor."""

    @property
    def native_value(self) -> StateType:
        """Return the time to full charge from coordinator."""
        return self.coordinator.time_to_full_charge


class FranklinWHTOUPeriodSensor(FranklinWHSensor):
    """TOU current period sensor."""

    @property
    def native_value(self) -> StateType:
        """Return the current TOU period from coordinator."""
        return self.coordinator.tou_current_period

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        return (
            self.coordinator.last_update_success
            and self.coordinator.tou_schedule is not None
        )


class FranklinWHTOURateSensor(FranklinWHSensor):
    """TOU current rate sensor."""

    @property
    def native_value(self) -> StateType:
        """Return the current electricity rate from coordinator."""
        return self.coordinator.tou_current_rate

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        return (
            self.coordinator.last_update_success
            and self.coordinator.tou_schedule is not None
        )


class FranklinWHTOUNextPeriodSensor(FranklinWHSensor):
    """TOU next period start time sensor."""

    @property
    def native_value(self) -> StateType:
        """Return the next period start time from coordinator."""
        return self.coordinator.tou_next_period_start

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        return (
            self.coordinator.last_update_success
            and self.coordinator.tou_schedule is not None
        )


class FranklinWHTOUNextPeriodNameSensor(FranklinWHSensor):
    """TOU next period name sensor."""

    @property
    def native_value(self) -> StateType:
        """Return the next period name from coordinator."""
        return self.coordinator.tou_next_period_name

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        return (
            self.coordinator.last_update_success
            and self.coordinator.tou_schedule is not None
        )


class FranklinWHTOUNextPeriodRateSensor(FranklinWHSensor):
    """TOU next period rate sensor."""

    @property
    def native_value(self) -> StateType:
        """Return the next period rate from coordinator."""
        return self.coordinator.tou_next_period_rate

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        return (
            self.coordinator.last_update_success
            and self.coordinator.tou_schedule is not None
        )


class FranklinWHTOUUtilitySensor(FranklinWHSensor):
    """TOU utility company sensor."""

    @property
    def native_value(self) -> StateType:
        """Return the utility company from coordinator."""
        return self.coordinator.tou_utility_company

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        return (
            self.coordinator.last_update_success
            and self.coordinator.tou_schedule is not None
        )


class FranklinWHTOURatePlanSensor(FranklinWHSensor):
    """TOU rate plan sensor."""

    @property
    def native_value(self) -> StateType:
        """Return the rate plan from coordinator."""
        return self.coordinator.tou_rate_plan

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        return (
            self.coordinator.last_update_success
            and self.coordinator.tou_schedule is not None
        )
