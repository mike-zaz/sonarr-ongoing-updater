# sonarr-ongoing-updater

[![Tests and Docker image](https://github.com/mike-zaz/sonarr-ongoing-updater/actions/workflows/docker.yml/badge.svg)](https://github.com/mike-zaz/sonarr-ongoing-updater/actions/workflows/docker.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Gets new episodes of airing shows when your tracker keeps the whole season in **one torrent and updates it with every episode** (`S01E01-05` becomes `S01E01-06`). Works with Sonarr and qBittorrent, and announces each new episode in Telegram. The log and messages can be in English, Spanish or Ukrainian.

Sonarr cannot do this on its own. It rejects the updated release with "Existing file on disk is of equal or higher preference", because the earlier episodes are already on disk, and it never imports a download a second time. Seerr only announces a season once all of it is available.

> **Українською:** сервіс докачує нові серії онгоїнгів, коли трекер (наприклад, Toloka) тримає весь сезон в одному торренті й оновлює його з кожною новою серією. Sonarr такі оновлення відхиляє. Про кожну нову серію приходить повідомлення в Telegram. Логи й повідомлення можуть бути українською.
>
> **En español:** descarga los episodios nuevos de series en emisión cuando el tracker mantiene toda la temporada en un solo torrent y lo actualiza con cada episodio. Sonarr rechaza esas actualizaciones. Cada episodio nuevo se anuncia en Telegram. El registro y los mensajes pueden estar en español.

**Contents:** [Quick start](#quick-start) · [Telegram](#telegram) · [Language](#language) · [Updates](#updates) · [Settings](#settings) · [Troubleshooting](#troubleshooting) · [How it works](#how-it-works) · [Limitations](#limitations) · [Security](#security) · [Build your own image](#build-your-own-image)

## Quick start

You need Docker on `amd64` or `arm64` (a NAS is fine), Sonarr v4, and qBittorrent with its WebUI turned on. Telegram and Seerr are optional.

### 1. Prepare

1. **Check that it suits your tracker.** In Sonarr, open an airing show, run Interactive Search for the season and grab the updated release despite the red mark. If the new episode gets imported, the service will work too.
2. **In qBittorrent, turn off "Keep incomplete torrents in".** Otherwise the new torrent won't find the existing files and downloads the whole season again.
3. **Copy the Sonarr API key** from Settings → General → API Key.

### 2. Add the service

Add this to the compose file that runs `sonarr` and `qbittorrent`, and fill in your own values. There is nothing to build: the image is public.

```yaml
services:
  sonarr-ongoing-updater:
    image: ghcr.io/mike-zaz/sonarr-ongoing-updater:latest
    container_name: sonarr-ongoing-updater
    restart: unless-stopped
    environment:
      TZ: Etc/UTC                               # your time zone
      SONARR_URL: http://sonarr:8989
      SONARR_API_KEY: "your-sonarr-api-key"
      QBIT_URL: http://qbittorrent:8080
      QBIT_USERNAME: admin
      QBIT_PASSWORD: "your-webui-password"
      DRY_RUN: "true"                           # only log for now
    volumes:
      - ./sonarr-ongoing-updater-data:/data
```

- `sonarr` and `qbittorrent` in the addresses are the service names in your compose file. If qBittorrent runs behind gluetun, use `http://gluetun:8080`.
- If you run it as a separate compose project, the names won't resolve. Use the server's IP address and the published ports instead, for example `http://192.0.2.10:8989`.
- It doesn't need your media or download folders, only `/data` for its own state.

[`docker-compose.yml`](docker-compose.yml) has the same service with the Telegram settings included.

### 3. Look at the dry run

```bash
docker compose up -d sonarr-ongoing-updater
docker logs -f sonarr-ongoing-updater
```

With `DRY_RUN: "true"` it changes nothing. The log lists every release it found and why it would take or skip it.

### 4. Turn it on

When the log looks right, set `DRY_RUN: "false"` and run `docker compose up -d sonarr-ongoing-updater` again. A normal log looks like this:

```
Test Show S01: missing E06, looking for an updated release…
Test Show S01: grabbing "Test Show S01E01-06 of 10 1080p" [Toloka (Prowlarr)] — has E06 (from: read by Sonarr; same tracker topic)
Test Show S01: old torrent version "Test.Show.S01.1080p" removed from qBittorrent, files kept
Test Show S01: sent a Telegram notification about E06
Test Show S01: new episodes imported (E06), "Import blocked" entry removed from the queue, the torrent keeps seeding
```

## Telegram

Add these to `environment`:

```yaml
      TELEGRAM_BOT_TOKEN: "123456:ABC..."
      TELEGRAM_CHAT_ID: "-1001234567890"
      TELEGRAM_TOPIC_ID: "42"                   # optional, for a group with topics
      SEERR_URL: https://seerr.example.com      # optional, adds an "Open in Seerr" button
```

- **You already get Telegram messages from Seerr:** copy both values from Settings → Notifications → Telegram, fields Bot Authorization Token and Chat ID.
- **You have no bot yet:** create one with [@BotFather](https://t.me/BotFather), which gives you the token, and add the bot to your group.
- **Chat and topic IDs from a link:** copy the link of a message. In `https://t.me/c/1234567890/42/57` the chat ID is `-100` followed by the first number (`-1001234567890`), and the topic ID is the middle number (`42`). A link with only two numbers, copied from a message, means the message is in General: leave `TELEGRAM_TOPIC_ID` out.

A message goes out for every episode Sonarr imports into a season that still has episodes to air, whoever grabbed it: this service, or Sonarr itself (for example the first episodes right after a Seerr request). It contains the poster, the show, episode numbers and titles, and the button.

No message goes out for:

- the season finale and seasons that have already finished airing, because Seerr announces the complete season;
- quality upgrades of an episode you already had;
- anything imported before the service first started.

To get a message for every episode of every season, set `NOTIFY_ALL_SEASONS=true`. Seerr will then announce complete seasons as well.

The message is sent right after Sonarr imports the file. If Jellyfin shows the episode later than that, enable Settings → Connect → **Emby / Jellyfin** in Sonarr to refresh the library on import, or Real-time monitoring in the Jellyfin library settings.

## Language

The log and the Telegram messages come in English (`en`), Spanish (`es`) and Ukrainian (`uk`). To choose one, set `LANGUAGE`, for example `LANGUAGE: "es"`.

Without it, the service uses the display language of Seerr (Settings → General), if `SEERR_URL` is set and the container can reach it. If that is English or not one of these languages, it uses the UI language of Sonarr, and otherwise English. It checks again before every search, so a change there needs no restart.

To add a language, see [CONTRIBUTING.md](CONTRIBUTING.md#translations).

## Updates

```bash
docker compose pull sonarr-ongoing-updater && docker compose up -d sonarr-ongoing-updater
```

The first log line shows the running version, and [CHANGELOG.md](CHANGELOG.md) lists what changed. To stay on one version, use its number instead of `latest`, for example `:1.4.0`. If you manage the project in a NAS interface, a restart or redeploy may reuse the image it already has. Run `docker pull ghcr.io/mike-zaz/sonarr-ongoing-updater:latest` over SSH first.

To update every night, add a line with `crontab -e` on the server, using the folder of your compose file:

```
30 4 * * * cd /path/to/stack && docker compose pull -q sonarr-ongoing-updater && docker compose up -d sonarr-ongoing-updater
```

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `SONARR_URL`, `SONARR_API_KEY` | required | Sonarr address and API key |
| `QBIT_URL`, `QBIT_USERNAME`, `QBIT_PASSWORD` | empty | qBittorrent WebUI, used to remove old torrent versions |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | empty | Bot and chat for notifications, the same as in Seerr. Several chats separated by commas |
| `TELEGRAM_TOPIC_ID` | empty | Topic to post in, if the group has topics. Empty = General. See [Telegram](#telegram) for finding the ID. For several chats, list the topics in the same order, separated by commas |
| `SEERR_URL` | empty | Seerr address for the "Open in Seerr" button, so use the one that opens on your phone. Also used to read Seerr's language (see [Language](#language)) |
| `LANGUAGE` | automatic | Language of the log and messages: `en`, `es` or `uk` |
| `NOTIFY_ALL_SEASONS` | false | Also announce episodes of seasons that have finished airing |
| `OTHER_RELEASE_AFTER_HOURS` | 0 | 0 = never take a different release. N = take it once an episode is N hours late |
| `INTERVAL_MINUTES` | 120 | How often to search the trackers for updated releases |
| `CHECK_MINUTES` | 10 | How often to check imports, send notifications and clean the queue |
| `DRY_RUN` | false | Only log; grab, delete and send nothing |
| `ONGOING_DAYS` | 30 | A season counts as airing for searches if it has future episodes or its last episode aired within N days |
| `MIN_HOURS_SINCE_AIR` | 1 | Don't search for an episode that aired less than N hours ago |
| `MAX_SEARCHES_PER_RUN` | 10 | Maximum searches per pass, to go easy on the trackers |
| `REMOVE_OLD_TORRENT` | true | Remove the previous torrent version (files stay) |
| `CLEANUP_QUEUE` | true | Remove the "Import blocked" entry once the episodes of a download are imported |
| `GUESS_BY_PUBLISH_DATE` | true | If the title doesn't say which episodes a release holds, assume it holds every episode aired before it was published |
| `EXTRA_OVERRIDABLE_REJECTIONS` | empty | Extra Sonarr rejection texts to ignore, comma separated |
| `SEARCH_TIMEOUT_SECONDS` | 300 | Timeout for a search through Prowlarr |
| `GRAB_WAIT_SECONDS` | 90 | How long to wait for the torrent to appear in qBittorrent |
| `STARTUP_WAIT_SECONDS` | 300 | How long to wait at startup for Sonarr, and then for qBittorrent, to answer |
| `LOG_LEVEL` | INFO | DEBUG shows every decision |

## Troubleshooting

| In the log | What to do |
|---|---|
| `Sonarr is not reachable` or `qBittorrent is not reachable` | The service can't reach that address. Check `SONARR_URL` or `QBIT_URL`, and that the containers share a network. Right after a server restart this is normal: it waits up to `STARTUP_WAIT_SECONDS` |
| `Sonarr GET /…: HTTP 401` | Wrong `SONARR_API_KEY` |
| `qBittorrent: login failed` | Wrong `QBIT_USERNAME` or `QBIT_PASSWORD` |
| `qBittorrent: logins are blocked for a while` | Too many failed logins. Correct the password, then wait or restart qBittorrent |
| `group chat was upgraded to a supergroup chat` | Telegram gave the group a new chat ID, for example after topics were turned on. Take the new one from a message link (see [Telegram](#telegram)) and change it in Seerr too |
| `message thread not found` | Wrong `TELEGRAM_TOPIC_ID` |
| `chat not found` | Wrong `TELEGRAM_CHAT_ID`, or the bot is not in the group |

A Telegram message that couldn't be sent is not lost: the service tries again at the next check.

If it skips a release you expected it to take, run one pass with every decision in the log:

```bash
docker compose run --rm sonarr-ongoing-updater --once --dry-run --verbose
```

If that doesn't explain it, [open an issue](https://github.com/mike-zaz/sonarr-ongoing-updater/issues/new/choose) with that log. Remove keys, tokens and private tracker links from it first.

## How it works

Every `INTERVAL_MINUTES`, for each season that is still airing and has aired episodes missing:

1. Runs a season search in Sonarr, the same as Interactive Search.
2. Picks a torrent that contains the missing episodes. Only releases whose sole rejections are "file already on disk" or "season not finished yet" qualify. The release the season was already downloaded from always wins (see below).
3. Force-grabs it through Sonarr, the same as clicking download on a rejected release. Sonarr tracks the download and imports the new episode itself.
4. Removes the previous version of the torrent from qBittorrent, keeping the files. The new torrent picks the files up and downloads only the new episode.
5. After the import, removes the "Import blocked" entry from Sonarr's queue. Sonarr marks the old episodes as "not an upgrade"; the torrent keeps seeding.

Every `CHECK_MINUTES` it also looks after downloads of these seasons that Sonarr grabbed on its own and left as "Import blocked":

- Imports an episode that Sonarr refused only because it misread the release name (`Episode 1x02 was not found in the grabbed release`, see [Limitations](#limitations)).
- Once every file of the download is in the library, removes the entry from Sonarr's queue. Otherwise Sonarr would reject each newer version with "Release in queue" until the season ends. The torrent and its files stay.

On the same schedule it sends a Telegram message for each newly imported episode of a season that is still airing (see [Telegram](#telegram)).

### Release priority (dubs)

Different releases of the same season usually carry different dubs, so the service sticks to the one the season came from:

1. The same tracker topic as the latest download of this season.
2. Any topic this season was downloaded from before.
3. A release from the same release group, if Sonarr recognised one.

By default it never takes a different release and waits for the current one to be updated. As a fallback for an abandoned topic, set `OTHER_RELEASE_AFTER_HOURS`, for example `72`: a different release is then taken once an episode is more than 72 hours late.

The first download of a new season has nothing to stick to, so Sonarr's own quality and Custom Format rules decide.

### What it won't do

- Override rejections for quality, language, size, seeders, the blocklist, the queue or grab history.
- Exceed Sonarr's size limit per episode. When Sonarr counts too few episodes in a release (see [Limitations](#limitations)), its limit is scaled to the real number.
- Grab the same version of a release twice. It compares the size with Sonarr's history and its own `state.json`, so nothing happens until the tracker actually updates the release.
- Touch seasons that have finished airing. Sonarr grabs those as full season packs on its own.

## Limitations

- Episode numbers come from Sonarr's parser. For releases Sonarr sees as a full season they are read from the title: `S01E01-06`, `Серии: 1-6 из 10`, `серії 1-8 з 12`, `[1-4 of 8]` and similar. Absolute anime numbering is not recognised in titles.
- Sonarr reads `S1E1-2`, the form Prowlarr gives Toloka torrents, as episode 1 only. The service takes the full range from the title and names every episode when it grabs, because Sonarr imports only the episodes listed in the grab. If Sonarr grabbed such a release itself, the service imports the episodes it left out.
- Releases Sonarr can't match to a series (`Unknown Series`) are skipped, for example titles that start with the Ukrainian name. For Toloka and Mazepa, turn on **Strip Cyrillic Letters** in the Prowlarr indexer.
- If the uploader renames the root folder when updating the torrent, qBittorrent downloads the whole season again. The service then leaves the old version alone and logs a warning.
- Tested against mock Sonarr v4, qBittorrent and Telegram APIs. Run it with `DRY_RUN` on a real server first.

## Security

- It opens no ports and needs neither the Docker socket nor your media folders. It only makes requests to Sonarr, qBittorrent, Telegram and, for its language, Seerr.
- The API key, password and bot token come from environment variables. They are not written to the log or to `/data`. `state.json` in `/data` does hold links to tracker pages, so don't share it if your tracker is private.
- It uses the Python standard library only, with no third-party packages.
- Keep your compose file private: it holds the credentials. [SECURITY.md](SECURITY.md) explains what to do if one leaks and how to report a vulnerability.

## Build your own image

You only need this to run a changed version.

1. Fork the repository and enable workflows on the **Actions** tab.
2. Push to `main`. [`docker.yml`](.github/workflows/docker.yml) runs the tests, builds the image for `amd64` and `arm64` and publishes it as `ghcr.io/<user>/sonarr-ongoing-updater`, with your username in lowercase.
3. If `docker pull` asks for a login, open the package on your profile's **Packages** tab → Package settings → Change visibility → Public.

Image tags: `latest` follows `main`, a pushed git tag such as `v1.2.0` publishes `1.2.0`, and every commit also gets `sha-<short hash>`.

Docker can also build it on the server, without a registry. In compose, replace `image:` with:

```yaml
build: https://github.com/<user>/sonarr-ongoing-updater.git#main
```

and update with `docker compose up -d --build sonarr-ongoing-updater`.

## Development

```bash
python3 -m unittest discover -s tests -v
```

The tests start local mock Sonarr, qBittorrent and Telegram servers and never touch real ones.

See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines and [CHANGELOG.md](CHANGELOG.md) for release history. Report security problems privately, as described in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE)
