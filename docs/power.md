# Power

Goal: a full day (≥ 14 h) of continuous recording on a small LiPo. With a 500 mAh battery, that is an average of
about **35 mA**. The numbers below are estimates until measured (milestone M4); replace them with measurements.

## Budget (estimates)

| Consumer | Estimate | Notes |
|---|---|---|
| CPU at 80 MHz, mostly idle (DFS) | 15–25 mA | the I2S driver holds a power-management lock while capturing, so the chip cannot light-sleep between DMA interrupts |
| PDM microphone | ~0.6 mA | off when muted |
| BLE, connected, bursts | 2–8 mA average | depends on how often and how fast chunks are sent |
| BLE advertising, 1 s interval | < 1 mA | |
| PSRAM | ~1–3 mA | |
| LED | 0 | off except for errors and pairing |
| Wi-Fi | 0 | never initialised |

## Strategy

1. **Measure first** (milestone M4): current while capturing only, then capturing + BLE, at 80 and 160 MHz.
2. CPU at 80 MHz with dynamic frequency scaling (`esp_pm`), and large I2S DMA buffers (fewer interrupts).
3. Send in bursts: let a few chunks pile up, send them quickly (2M PHY, 251-byte data length, MTU 247), then keep
   the connection idle with a long connection interval and peripheral latency.
4. Codec: IMA ADPCM costs almost no CPU but sends 64 kbit/s. Opus at 16–24 kbit/s sends 3–4 × less over the radio
   but costs CPU. Measure both before choosing ([ADR 0003](adr/0003-adpcm-first.md)).
5. Mute turns off the microphone clock and the I2S channel. Sleep uses deep sleep with a timer wake-up (~14 µA).

## How to measure

- **Before the battery is soldered**: a USB-C power meter between the PC and the board. It includes the charger and
  regulator losses, so it gives an upper bound.
- **With the battery**: a current meter in series with the battery (Nordic PPK2, an INA219 board, or a multimeter
  for averages). The USB cable must be unplugged, or the board runs from USB.
- Record each measurement here: date, firmware version, CPU frequency, codec, BLE settings, average and peak mA.

| Date | Firmware | Setup | Average | Peak | Notes |
|---|---|---|---|---|---|
| | | | | | |
