# Changelog

## 1.0.0 (2026-12-18)


### Features

* **firmware:** capture the PDM microphone and dump recent audio over USB ([#43](https://github.com/julian-hemmer/memory-recorder/issues/43)) ([a1b0626](https://github.com/julian-hemmer/memory-recorder/commit/a1b062626635d5104e877e0125a84141db3e82cb))
* **firmware:** encode the capture into 10 s ADPCM chunks ([#45](https://github.com/julian-hemmer/memory-recorder/issues/45)) ([17232c8](https://github.com/julian-hemmer/memory-recorder/commit/17232c82779e9d71ccddc514c10cd291a3135a54))
* **firmware:** keep chunks in a PSRAM buffer until they are acknowledged ([#46](https://github.com/julian-hemmer/memory-recorder/issues/46)) ([4500987](https://github.com/julian-hemmer/memory-recorder/commit/450098731f5b97701d8b1a359d336f48724cee12))
* **firmware:** require bonding, with a pairing window and bonds in NVS ([#48](https://github.com/julian-hemmer/memory-recorder/issues/48)) ([cb1471c](https://github.com/julian-hemmer/memory-recorder/commit/cb1471c787b37d3de3cf7a34d926bc039a913d87))
* **firmware:** serve the chunks over a BLE GATT service ([#47](https://github.com/julian-hemmer/memory-recorder/issues/47)) ([0e2d40a](https://github.com/julian-hemmer/memory-recorder/commit/0e2d40a6a5d85d1cf95ecbba11fb81ea08a00b6f))


### Bug Fixes

* **firmware:** let a Just Works bonded relay use the service ([#63](https://github.com/julian-hemmer/memory-recorder/issues/63)) ([dde5f13](https://github.com/julian-hemmer/memory-recorder/commit/dde5f1366d4c9d4f6cb4f152deb90c1329117583))
