"""BLE transport (bleak on BlueZ)."""

from __future__ import annotations

from dataclasses import dataclass

from bleak import BleakScanner

from .protocol import SERVICE_UUID, device_id


@dataclass(frozen=True)
class FoundPin:
    address: str
    name: str | None
    rssi: int

    @property
    def device_id(self) -> str:
        return device_id(self.address)


async def scan(timeout_s: float = 5.0) -> list[FoundPin]:
    """Pins advertising the memory-recorder service, strongest signal first."""
    found = await BleakScanner.discover(timeout=timeout_s, return_adv=True, service_uuids=[SERVICE_UUID])
    pins = [
        FoundPin(address=dev.address, name=adv.local_name or dev.name, rssi=adv.rssi)
        for dev, adv in found.values()
        if SERVICE_UUID in (u.lower() for u in adv.service_uuids)
    ]
    return sorted(pins, key=lambda p: p.rssi, reverse=True)
