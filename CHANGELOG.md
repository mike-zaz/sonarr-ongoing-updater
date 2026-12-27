# Changelog

Notable changes to this project. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.5.0] - 2026-12-27

### Added

- Log lines, command-line help and Telegram messages in English and Spanish, besides Ukrainian. Choose with `LANGUAGE` (`en`, `es` or `uk`). Without it, the language of Seerr is used, then that of Sonarr, then English.

### Changed

- Messages are no longer always in Ukrainian. To keep that whatever Seerr and Sonarr are set to, add `LANGUAGE=uk`.

## [1.4.0] - 2026-12-27

### Added

- `TELEGRAM_TOPIC_ID`: post in a topic of the Telegram group instead of General.

## [1.3.1] - 2026-12-27

### Fixed

- Importing an episode that Sonarr had refused moved its file out of the download folder if the torrent had already reached its seeding limit. The file is now always copied or hardlinked, so the torrent stays complete and its next version doesn't download the episode again.

## [1.3.0] - 2026-12-27

### Added

- Episodes that Sonarr downloaded but refused to import because it misread the release name (`Episode 1x02 was not found in the grabbed release`) are now imported.

### Fixed

- A season torrent that Sonarr had grabbed itself stayed in its queue as "Import blocked", and Sonarr rejected every newer version with "Release in queue" until the season ended. The entry is now removed once all files of the download are in the library. `CLEANUP_QUEUE=false` turns this off.

## [1.2.1] - 2026-12-27

### Added

- `STARTUP_WAIT_SECONDS`: wait for Sonarr and qBittorrent at startup, since containers of one compose project start together.
- The log names the indexer of every release, and Sonarr's reason when it can't match a release to a series.

### Fixed

- Season torrents named `S1E1-2`, as Prowlarr names Toloka releases, were skipped because Sonarr reads them as episode 1 only. They are now grabbed with all their episodes, and Sonarr's size limit is applied per episode.
- Login to qBittorrent 5.2 and later was reported as failed even with the right password.
- A connection dropped while waiting for a reply crashed the service at startup, or ended the whole pass later on.
- After a search failed because Sonarr was unreachable, the next one waited for the full `INTERVAL_MINUTES`. It now runs at the next check.

## [1.2.0] - 2026-10-11

First version published on GitHub.

### Added

- Season search for airing seasons with missing episodes, and a force-grab through Sonarr of the updated season torrent.
- Release priority that sticks to the tracker topic, earlier topics and release group the season came from. `OTHER_RELEASE_AFTER_HOURS` allows a different release once an episode is late.
- Removal of the previous torrent version from qBittorrent, keeping its files.
- Removal of the "Import blocked" queue entry after the new episodes are imported.
- A Telegram message with poster and "Open in Seerr" button for every new episode of an airing season.
- Docker image for `amd64` and `arm64`, published to GitHub Container Registry.

[Unreleased]: https://github.com/mike-zaz/sonarr-ongoing-updater/compare/v1.5.0...HEAD
[1.5.0]: https://github.com/mike-zaz/sonarr-ongoing-updater/releases/tag/v1.5.0
[1.4.0]: https://github.com/mike-zaz/sonarr-ongoing-updater/releases/tag/v1.4.0
[1.3.1]: https://github.com/mike-zaz/sonarr-ongoing-updater/compare/7d2091c...77067f9
[1.3.0]: https://github.com/mike-zaz/sonarr-ongoing-updater/compare/24fdf64...7d2091c
[1.2.1]: https://github.com/mike-zaz/sonarr-ongoing-updater/compare/87bc1cb...24fdf64
[1.2.0]: https://github.com/mike-zaz/sonarr-ongoing-updater/commit/87bc1cb
