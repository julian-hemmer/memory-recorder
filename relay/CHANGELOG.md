# Changelog

## 1.0.0 (2026-12-18)


### Features

* **firmware:** encode the capture into 10 s ADPCM chunks ([#45](https://github.com/julian-hemmer/memory-recorder/issues/45)) ([17232c8](https://github.com/julian-hemmer/memory-recorder/commit/17232c82779e9d71ccddc514c10cd291a3135a54))
* **firmware:** serve the chunks over a BLE GATT service ([#47](https://github.com/julian-hemmer/memory-recorder/issues/47)) ([0e2d40a](https://github.com/julian-hemmer/memory-recorder/commit/0e2d40a6a5d85d1cf95ecbba11fb81ea08a00b6f))
* **relay:** `relay run` with a config file and reconnection ([#61](https://github.com/julian-hemmer/memory-recorder/issues/61)) ([2f2f8c8](https://github.com/julian-hemmer/memory-recorder/commit/2f2f8c85e5c5932a01172a1cee46afea7c8c62a5))
* **relay:** `relay send FILE` to test the server without a pin ([#57](https://github.com/julian-hemmer/memory-recorder/issues/57)) ([b4ddbb4](https://github.com/julian-hemmer/memory-recorder/commit/b4ddbb41f60b361692b53eaa4ae25e5650c9805a))
* **relay:** forward chunks to the server and ACK after 200 ([#55](https://github.com/julian-hemmer/memory-recorder/issues/55)) ([3b6125d](https://github.com/julian-hemmer/memory-recorder/commit/3b6125d7c7f0820fc1f65402633824ffdd814499))
* **relay:** pin session over BLE (GET, reassemble, ACK) ([#49](https://github.com/julian-hemmer/memory-recorder/issues/49)) ([c00c69b](https://github.com/julian-hemmer/memory-recorder/commit/c00c69b001f6cc804d14cc3adc7a44d706bb8a6c))


### Bug Fixes

* let a muted pin learn that it was unmuted ([#69](https://github.com/julian-hemmer/memory-recorder/issues/69)) ([6bb824b](https://github.com/julian-hemmer/memory-recorder/commit/6bb824bc4e113905fa8443edb0f5a7a609188806))
* **relay:** do not wait for ever when the link drops while connecting ([#62](https://github.com/julian-hemmer/memory-recorder/issues/62)) ([2e9f30c](https://github.com/julian-hemmer/memory-recorder/commit/2e9f30cfeae6ad804bf8b7343da0bd92478018bc))
