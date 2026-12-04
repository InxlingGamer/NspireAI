# Changelog

This file follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [2.1.1] - 2026-12-04

First public release.

### Security

- Update Pillow to 13.0.0, which fixes known image-decoding vulnerabilities in earlier versions.

## [2.1.0] - 2026-12-04

Tagged but not released.

### Added

- Calculator setup checklist, compatibility check, and in-app file installation.
- OpenAI API key option in Settings.

### Changed

- The calculator page closes itself after 20 minutes without use, with a warning a minute before. Left open and idle for about an hour, the calculator could freeze.
- Use wordfreq for the English word suggestions base.
- Harden chat isolation, request limits and release build checks.

## [2.0] - 2026-12-01

### Added

- Windows desktop app with Home, Context, Settings, Log and a tray icon.

### Changed

- Replaced the Start, Stop and Status scripts for everyday use with `NspireAI.exe`.

## [1.2] - 2026-12-01

### Added

- English word suggestions and chats with context packs.
- Versioned Windows laptop ZIPs.

### Removed

- Chinese input.

## 1.0 - 2026-10-23

### Added

- Native Windows host and calculator build.
- ChatGPT plan sign-in and TI-Nspire CX II CAS OS 6.4.0.74 support.

[Unreleased]: https://github.com/InxlingGamer/NspireAI/compare/v2.1.1...main
[2.1.1]: https://github.com/InxlingGamer/NspireAI/compare/v2.1.0...v2.1.1
[2.1.0]: https://github.com/InxlingGamer/NspireAI/compare/v2.0...v2.1.0
[2.0]: https://github.com/InxlingGamer/NspireAI/compare/v1.2...v2.0
[1.2]: https://github.com/InxlingGamer/NspireAI/releases/tag/v1.2
