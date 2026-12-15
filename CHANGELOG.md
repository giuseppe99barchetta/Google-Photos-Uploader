# Changelog

## 1.0.0 (2026-12-15)


### Features

* add concurrent batch uploads and versioned SQLite migrations ([8abadc7](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/8abadc734de3db1040c1602c3802993eca2d0b67))
* add concurrent batch uploads and versioned SQLite migrations ([6156045](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/61560456f57f0ea2e4055522722f126e9cf0c95f))
* add MKV support for uploads and tests ([aad30e6](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/aad30e6b812845a3e90dc29ab174877a624d93d0))
* add multi-folder monitoring, recursive toggle, and path exclusions ([b71e241](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/b71e241c3b4e7edd6cabf62a9035dab8ed82a024))
* add multi-folder monitoring, recursive toggle, and path exclusions ([71b0e15](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/71b0e15a12cff5c35a0b2b35234b692930d7ec5c))
* add redacted operational logs and graceful signal shutdown ([2056c24](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/2056c241eb32bd0aed4d245ea185605c20a9bd64))
* enhance file handling by skipping hidden/system files and improving stability checks ([7c5863a](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/7c5863a36405e859c725a2b83ea0ac70cd0e9870))
* expand supported media types and improve MIME type registration [#9](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/issues/9) ([5f0451d](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/5f0451ddf9099d85cd18b6cac7fe1a4ffe0a8b0f))
* improve media file detection by refining path handling and skipping logic ([1339ac4](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/1339ac4b7ac7070f165a02cf73ff3b198400b5b0))
* persist upload queue and retry uploads or cleanup independently ([e3c2d82](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/e3c2d8244df7a6521a0baaa54586e8e847b4fea6))
* reconcile existing media and handle renamed or modified files ([c46327d](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/c46327dcdd4a07f723af5c59c5817f92219855d6))
* recover folder monitoring and report runtime health ([57df3f8](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/57df3f878dbe0a1ac617907827b5269929e4c47d))
* validate configuration and support private credentials with persistent state ([47700c8](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/47700c8ca218e68b212d37988c9a8d4a2798ffea))


### Bug Fixes

* add runtime dependency check and local build instructions [#5](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/issues/5) ([a8cc051](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/a8cc0515d0e45180414b46773b2684ec203b0a9f))
* preserve originals unless upload is confirmed and deletion enabled ([ac12b7f](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/ac12b7f5b1553bd3c95d02eeb36084bf966789f9))
* scope durable work to account source and deletion policy ([749968c](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/749968cee58eafd0e0424f21cb23bf7d4f27579e))
* wait for stable files and retain sources changed during upload ([47d389f](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/47d389f6453a7c673fb644b64d9aa9f366cf665f))


### Documentation

* add contributing guide, security policy and dev image for early testing ([#15](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/issues/15)) ([6c591d6](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/6c591d61e2d92dd7b93c09edfc37a8c70f1ffe01))
* add MIT license, issue and PR templates and Dependabot ([#16](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/issues/16)) ([0a3bca5](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/0a3bca5b2f42f4a0cc703ce814b228e44eff8211))
* add README hero image and generation prompt ([85b0618](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/85b06188ddf378535a55b61a485f6f598290bdd8))
* explain safe file handling recovery and configurable Compose options ([1279662](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/127966234ecf9b8b4cac665249b92f9f423db5ef))
* load private Compose overrides explicitly and ignore local settings ([d797b93](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/d797b93f66f97886f9b4805394a3463332913924))
* note that changing WATCHED_FOLDERS resets the queue scope ([1786896](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/1786896f885ab26642cb5679b922b4b56d1a254f))
* note that changing WATCHED_FOLDERS resets the queue scope ([79b9ed8](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/79b9ed8fd886f2dfb522945f928f14995d5973de))
* update README [skip bump] ([3c54dd0](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/3c54dd02d1a752cb311ec370c4343bc141a5916a))


### Build

* **deps:** bump python from 3.11-alpine to 3.13-alpine ([#17](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/issues/17)) ([23bd460](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/23bd4607d40fed646c43257117f48f5e457a4a02))
* **deps:** bump the python-deps group with 6 updates ([#19](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/issues/19)) ([3d5a6c1](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/3d5a6c19a42a61db73af154a8eb911be8f7117fa))
* **deps:** bump watchdog from 6.0.0 to 7.1.1 ([#20](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/issues/20)) ([81156f7](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/81156f79910cc02dadee4968735c6e7426f569cd))
* trim runtime tools and restrict image context to application files ([d137b3c](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/commit/d137b3c3257685fc37e7c5df1eb926a28c006f95))
