"""Switch platform for FranklinWH Energy Storage."""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_GATEWAY_ID, DOMAIN
from .coordinator import FranklinWHCoordinator

_LOGGER = logging.getLogger(__name__)


def _circuit_layout(coordinator: FranklinWHCoordinator) -> list[tuple[int, ...]]:
    """Return the circuits each circuit 1/2 switch entity controls.

    Merged circuits 1 and 2 form one 240 V circuit and must always be switched
    together, so they get a single entity. Circuit 3 is handled separately; see
    FranklinWHCoordinator.smart_circuit_3_present.
    """
    if coordinator.smart_circuits_merged:
        return [(1, 2)]
    return [(1,), (2,)]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up FranklinWH switch platform."""
    coordinator: FranklinWHCoordinator = hass.data[DOMAIN][entry.entry_id]

    # Circuits 1 and 2 are added once the coordinator knows a Smart Circuits
    # module is installed and how it is wired; see the matching logic in
    # sensor.py. Circuit 3 (the car/V2L switch) is added only once it is named
    # or reports V2L readings, so two-circuit modules don't get a switch that
    # does nothing. That can happen on a later update, e.g. when the first 353
    # query came back empty, so the listener stays registered until it has been
    # added (and is a no-op after that).
    added_main = False
    added_circuit_3 = False

    @callback
    def _add_smart_circuits() -> None:
        nonlocal added_main, added_circuit_3
        if (
            coordinator.smart_circuits_installed is not True
            or coordinator.smart_circuit_config is None
        ):
            return
        new: list[FranklinWHSmartCircuit] = []
        if not added_main:
            added_main = True
            new.extend(
                FranklinWHSmartCircuit(coordinator, entry, circuits)
                for circuits in _circuit_layout(coordinator)
            )
        if not added_circuit_3 and coordinator.smart_circuit_3_present:
            added_circuit_3 = True
            new.append(FranklinWHSmartCircuit(coordinator, entry, (3,)))
        if new:
            async_add_entities(new)

    _add_smart_circuits()
    if not added_circuit_3:
        entry.async_on_unload(coordinator.async_add_listener(_add_smart_circuits))


class FranklinWHSmartCircuit(CoordinatorEntity[FranklinWHCoordinator], SwitchEntity):
    """A FranklinWH smart circuit, or merged circuits 1 and 2 as one switch."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: FranklinWHCoordinator,
        entry: ConfigEntry,
        circuits: tuple[int, ...],
    ) -> None:
        """Initialize the switch entity."""
        super().__init__(coordinator)
        self._circuits = circuits
        suffix = "_".join(str(circuit) for circuit in circuits)
        self._attr_unique_id = f"{entry.data[CONF_GATEWAY_ID]}_circuit_{suffix}"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, entry.data[CONF_GATEWAY_ID])},
            "name": f"FranklinWH {entry.data[CONF_GATEWAY_ID]}",
            "manufacturer": "FranklinWH",
            "model": "Energy Storage System",
        }

    @property
    def name(self) -> str:
        """Use the circuit's name from the FranklinWH app when it has one."""
        app_name = self.coordinator.smart_circuit_name(self._circuits[0])
        if app_name:
            return app_name
        return "Circuit " + "+".join(str(circuit) for circuit in self._circuits)

    @property
    def is_on(self) -> bool | None:
        """Return true if the circuit is on.

        For merged circuits, both halves must agree; if they don't, the state is
        reported as unknown rather than guessed.
        """
        states = {self.coordinator.smart_circuit_is_on(circuit) for circuit in self._circuits}
        if len(states) != 1:
            return None
        return states.pop()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the circuit on."""
        await self.coordinator.async_set_smart_switch_state(self._circuits, True)
        _LOGGER.info("Turned on smart circuit(s) %s", self._circuits)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the circuit off."""
        await self.coordinator.async_set_smart_switch_state(self._circuits, False)
        _LOGGER.info("Turned off smart circuit(s) %s", self._circuits)
