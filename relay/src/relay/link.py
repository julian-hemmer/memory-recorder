"""The GATT link to one pin, behind an interface so that the session can run on BlueZ or on the fake pin.

A `PinLink` is already connected. It knows the negotiated MTU, reads Status, writes Control requests and passes
every notification or indication to a `LinkListener`. It does not interpret the bytes: that is the session's job
(relay/session.py), following docs/protocol/ble.md.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Protocol

from .fake_pin import FakePin
from .protocol import CONTROL_UUID, DATA_UUID, FRAME_HEADER, SERVICE_UUID, STATUS_UUID

log = logging.getLogger(__name__)


class LinkListener(Protocol):
    def on_control(self, data: bytes) -> None: ...
    def on_data(self, data: bytes) -> None: ...
    def on_status(self, data: bytes) -> None: ...
    def on_disconnect(self) -> None: ...


class PinLink(Protocol):
    @property
    def address(self) -> str: ...
    @property
    def mtu(self) -> int: ...
    async def read_status(self) -> bytes: ...
    async def subscribe(self, listener: LinkListener) -> None:
        """Turn on Control indications and Data and Status notifications, all delivered to `listener`."""
        ...

    async def write_control(self, request: bytes) -> None: ...
    async def disconnect(self) -> None: ...


# ---------------------------------------------------------------------------------------------------------------
# BlueZ


class BleakPinLink:
    """A pin over BlueZ. The pin must already be bonded once it requires encryption (`relay pair`, #16)."""

    def __init__(self, client: object, address: str) -> None:
        from bleak import BleakClient

        assert isinstance(client, BleakClient)
        self._client = client
        self._address = address
        self._listener: LinkListener | None = None

    @classmethod
    async def connect(cls, address: str, *, timeout_s: float = 20.0, mtu_timeout_s: float = 10.0) -> BleakPinLink:
        from bleak import BleakAdapter, BleakClient

        # BlueZ keeps the connection of a relay that was killed. The pin then no longer advertises, so a scan would
        # never find it: take that connection over.
        adapter = await BleakAdapter.get()
        connected = await adapter.get_connected_devices([SERVICE_UUID])
        device = next((d for d in connected if d.address.upper() == address.upper()), None)

        link: BleakPinLink | None = None

        def disconnected(_: BleakClient) -> None:
            if link is not None and link._listener is not None:
                link._listener.on_disconnect()

        client = BleakClient(device or address, disconnected_callback=disconnected, timeout=timeout_s)
        await client.connect()
        link = cls(client, address)
        # BlueZ negotiates the MTU on its own but only tells it through AcquireNotify/AcquireWrite: without this
        # call bleak reports the default 23, below the protocol's minimum. BlueZ never answers if the link drops during
        # the call, hence the timeout; disconnecting then frees the characteristic for the next attempt.
        acquire = getattr(client._backend, "_acquire_mtu", None)
        if acquire is not None:
            try:
                async with asyncio.timeout(mtu_timeout_s):
                    await acquire()
            except TimeoutError:
                await client.disconnect()
                raise TimeoutError("the pin did not answer after connecting") from None
            except BaseException:
                await client.disconnect()
                raise
        return link

    @property
    def address(self) -> str:
        return self._address

    @property
    def mtu(self) -> int:
        return int(self._client.mtu_size)

    async def read_status(self) -> bytes:
        return bytes(await self._client.read_gatt_char(STATUS_UUID))

    async def subscribe(self, listener: LinkListener) -> None:
        self._listener = listener
        await self._client.start_notify(CONTROL_UUID, lambda _, data: listener.on_control(bytes(data)))
        await self._client.start_notify(DATA_UUID, lambda _, data: listener.on_data(bytes(data)))
        await self._client.start_notify(STATUS_UUID, lambda _, data: listener.on_status(bytes(data)))

    async def write_control(self, request: bytes) -> None:
        await self._client.write_gatt_char(CONTROL_UUID, request, response=True)

    async def disconnect(self) -> None:
        await self._client.disconnect()


# ---------------------------------------------------------------------------------------------------------------
# In memory

FrameFault = Callable[[int, int, bytes], bytes | None]
"""(seq, frame_index, frame) → the frame to deliver, a changed one, or None to lose it."""


class FakePinLink:
    """A `PinLink` to a `FakePin`, delivering its answers on the event loop as BlueZ would.

    Faults can be injected: `frame_faults` are applied, one per transfer, to the next transfers (to lose or corrupt
    frames); `disconnect_after_frames` drops the link in the middle of a transfer.
    """

    def __init__(self, pin: FakePin, *, address: str = "AA:BB:CC:DD:EE:FF") -> None:
        self.pin = pin
        self._address = address
        self._listener: LinkListener | None = None
        self.connected = True
        self.frame_faults: list[FrameFault] = []
        self.disconnect_after_frames: int | None = None
        self.requests: list[bytes] = []

    @property
    def address(self) -> str:
        return self._address

    @property
    def mtu(self) -> int:
        return self.pin.mtu

    async def read_status(self) -> bytes:
        self._check_connected()
        return self.pin.status().pack()

    async def subscribe(self, listener: LinkListener) -> None:
        self._check_connected()
        self._listener = listener

    async def write_control(self, request: bytes) -> None:
        self._check_connected()
        self.requests.append(request)
        out = self.pin.write_control(request)
        fault = self.frame_faults.pop(0) if out.data and self.frame_faults else None
        loop = asyncio.get_running_loop()
        for indication in out.control:
            loop.call_soon(self._deliver, "control", indication)
        for frame in out.data:
            if fault is not None:
                seq, index = FRAME_HEADER.unpack_from(frame)
                changed = fault(seq, index, frame)
                if changed is None:
                    continue
                frame = changed
            loop.call_soon(self._deliver, "data", frame)

    def notify_status(self) -> None:
        """The pin notifies its Status (e.g. a chunk completed while the buffer was empty)."""
        asyncio.get_running_loop().call_soon(self._deliver, "status", self.pin.status().pack())

    def drop(self) -> None:
        """The link is lost (pin out of range, reset…)."""
        if self.connected:
            self.connected = False
            if self._listener is not None:
                self._listener.on_disconnect()

    async def disconnect(self) -> None:
        self.drop()

    def _deliver(self, kind: str, data: bytes) -> None:
        if not self.connected or self._listener is None:
            return
        if kind == "control":
            self._listener.on_control(data)
        elif kind == "status":
            self._listener.on_status(data)
        else:
            if self.disconnect_after_frames is not None:
                if self.disconnect_after_frames == 0:
                    self.drop()
                    return
                self.disconnect_after_frames -= 1
            self._listener.on_data(data)

    def _check_connected(self) -> None:
        if not self.connected:
            raise ConnectionError(f"{self._address} is not connected")
