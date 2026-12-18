# Changelog

## 1.0.0 (2026-12-18)


### Features

* **relay:** `relay send FILE` to test the server without a pin ([#57](https://github.com/julian-hemmer/memory-recorder/issues/57)) ([b4ddbb4](https://github.com/julian-hemmer/memory-recorder/commit/b4ddbb41f60b361692b53eaa4ae25e5650c9805a))
* **server:** database schema and migrations ([#50](https://github.com/julian-hemmer/memory-recorder/issues/50)) ([00c7f8b](https://github.com/julian-hemmer/memory-recorder/commit/00c7f8b1a63e6682e7485c7daf9e894f855b12cf))
* **server:** enroll the owner's voice, and name voices ([#72](https://github.com/julian-hemmer/memory-recorder/issues/72)) ([4e4686f](https://github.com/julian-hemmer/memory-recorder/commit/4e4686fc2d6f2fbe7a0ca95e20d80456f9d9e996))
* **server:** persistent voices ([#68](https://github.com/julian-hemmer/memory-recorder/issues/68)) ([47c010a](https://github.com/julian-hemmer/memory-recorder/commit/47c010afb514ef25121c568513262d9b1d8655e4))
* **server:** receive chunks with POST /ingest ([#54](https://github.com/julian-hemmer/memory-recorder/issues/54)) ([e1a581c](https://github.com/julian-hemmer/memory-recorder/commit/e1a581c61a8667fa36a86d8469f0b26c332403ac))
* **server:** speaker diarisation ([#65](https://github.com/julian-hemmer/memory-recorder/issues/65)) ([38e1dd5](https://github.com/julian-hemmer/memory-recorder/commit/38e1dd5c26d595345150bda76f5e7d9410757821))
* **server:** split transcripts into conversations ([#59](https://github.com/julian-hemmer/memory-recorder/issues/59)) ([f0db1d0](https://github.com/julian-hemmer/memory-recorder/commit/f0db1d09ea5e44ef358a11cb800c380d8ab26dc7))
* **server:** suggest names for voices from what people say ([#74](https://github.com/julian-hemmer/memory-recorder/issues/74)) ([0551741](https://github.com/julian-hemmer/memory-recorder/commit/0551741d7719e32dc58d46ae38e72b80e47ef3ed))
* **server:** transcription worker (windows + Whisper) ([#58](https://github.com/julian-hemmer/memory-recorder/issues/58)) ([a9fe72f](https://github.com/julian-hemmer/memory-recorder/commit/a9fe72f38acd4394919585883abb6e5b41c6fa92))
* **server:** vocabulary that Whisper gets as a hint ([#64](https://github.com/julian-hemmer/memory-recorder/issues/64)) ([d0c507d](https://github.com/julian-hemmer/memory-recorder/commit/d0c507ddcd760d64bcb91649e64df8e188166053))
* **web:** device page with mute and sleep ([#67](https://github.com/julian-hemmer/memory-recorder/issues/67)) ([8bf8b53](https://github.com/julian-hemmer/memory-recorder/commit/8bf8b53c57273c983a74464ba8e26c59d4c8a4d9))
* **web:** login with a password and a signed session cookie ([#66](https://github.com/julian-hemmer/memory-recorder/issues/66)) ([f2ffc1c](https://github.com/julian-hemmer/memory-recorder/commit/f2ffc1cf5c3ed0352cdd1ae0be6d0e0909c02688))
* **web:** timeline of the day ([#60](https://github.com/julian-hemmer/memory-recorder/issues/60)) ([dd6dd32](https://github.com/julian-hemmer/memory-recorder/commit/dd6dd32c68bfd12301f72d46a06d1ac161a1d07a))
* **web:** voices page: name, merge, delete, consent ([#73](https://github.com/julian-hemmer/memory-recorder/issues/73)) ([6b2b81e](https://github.com/julian-hemmer/memory-recorder/commit/6b2b81e2e66c1b02f0e7a668f1f9653a33a4f12b))


### Bug Fixes

* let a muted pin learn that it was unmuted ([#69](https://github.com/julian-hemmer/memory-recorder/issues/69)) ([6bb824b](https://github.com/julian-hemmer/memory-recorder/commit/6bb824bc4e113905fa8443edb0f5a7a609188806))
