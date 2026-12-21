# Decky Music

<p align="center">
  <a href="README.md">简体中文</a> · <strong>English</strong>
</p>

<p align="center">
  <img
    src="https://raw.githubusercontent.com/jinzhongjia/decky-music/95e06cf98bd7f56c817d16ed6fab53a24871e595/assets/decky_music_logo_small.png"
    alt="Decky Music"
    width="600"
  />
</p>

<p align="center">
  <strong>Enjoy QQ Music and NetEase Cloud Music in SteamOS Gaming Mode.</strong>
</p>

<p align="center">
  <a href="https://decky-music.nvimer.org/?lang=en"><strong>Website</strong></a> ·
  <a href="https://github.com/jinzhongjia/decky-music/releases">Releases</a> ·
  <a href="docs/design/development.md">Development</a> ·
  <a href="docs/README.md">Documentation Index</a> ·
  <a href="docs/assets/device-screenshots/">Device Screenshots</a>
</p>

Decky Music targets `x86_64` SteamOS Gaming Mode (not limited to Steam Deck hardware) with a controller-first big-picture UI. Music service access, queue management, and audio output run in an isolated Rust `backend` process so slow networks, decoding, or backend failures never freeze the Steam UI.

## Device Screenshots

| QQ Music | NetEase Cloud Music |
| :---: | :---: |
| ![QQ Music home](docs/assets/device-screenshots/qq/01-home.png) | ![NetEase Cloud Music home](docs/assets/device-screenshots/ncm/01-home.png) |

## Features

| Feature | QQ Music | NetEase Cloud Music |
| :--- | :--- | :--- |
| QR-code login | Scan with Mobile QQ or WeChat | Scan with the NetEase Cloud Music app |
| Recommendations | Recommended playlists, new releases, Guess You Like, Radar, and charts | Daily recommendations, recommended playlists, Private FM, and charts |
| Search | Hot searches; paginated song, playlist, album, and artist results | Hot searches; paginated song, playlist, album, and artist results |
| My Music | Liked songs, created playlists, and followed playlists | Liked songs, listening ranking, created playlists, and followed playlists |
| Radio | Guess You Like and Radar | Private FM with like and discard actions |
| Now Playing | Synchronized lyrics and translations | Word-by-word lyrics, translations, and popular comments |

- **Background playback & resume:** queue, list loop, single-track loop, shuffle, seeking, and volume controls; if a stream is cut off, pressing play resumes from the breakpoint (falling back to restarting the track only if seeking fails).
- **Quality & media controls:** Standard 128k / High 320k / Lossless (FLAC only) caps with automatic step-down, taking effect on the next track; player exposes an MPRIS2 D-Bus service so Bluetooth headset buttons and system media controls route back through the bridge.
- **Controller-first navigation:** complete focus navigation with SteamOS Footer Legend — `L1/R1` top-level tabs, `L2/R2` secondary tabs, `X` context menu (like / add to playlist / follow), `Y` queue, and `Start` global pause/resume.
- **Dual entry points & bilingual UI:** always available in the Decky Quick Access Menu, plus an optional **Music** item injected into Steam's left main menu after selecting a provider (falls back silently on failure); follows Steam client language (Chinese / English).
- **Failure isolation & storage management:** player and provider run on separate threads inside `backend`, surfacing errors via an in-plugin banner and Steam toast without crashing the Steam UI; the quick menu displays disk usage, clears logs, and offers a one-tap data reset.

## Installation

### Requirements

- `x86_64` SteamOS Gaming Mode with glibc ≥ 2.39 and a user-session PipeWire server, ALSA compatibility layer, and `libasound.so.2`.
- [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader) installed (Steam client `1784934043` and newer require **v3.2.8-pre1+**; `v3.2.6` crashes before importing plugins).

### Install Options

Paste the matching ZIP URL into Decky settings → **Manual Plugin Install**:

- **Standard (GitHub):** copy the `Decky.Music.zip` asset URL from the latest stable release on [Releases](https://github.com/jinzhongjia/decky-music/releases) (do not use `Source code` archives); Decky downloads and SHA-256 verifies `backend` during install.
- **China mirror (CN):** paste `https://dl.nvimer.org/decky_music/decky-music-cn.zip`; both the plugin zip and binary are served from a Cloudflare mirror, with identical features and byte-identical binaries.
- **Offline (full):** copy the `Decky.Music.full.zip` asset URL from the latest release; `backend` is bundled inside for zero-download installs (reinstall the full zip to upgrade).

See the [official Decky manual install guide](https://wiki.deckbrew.xyz/en/user-guide/settings#manual-plugin-install) for details.

## First Use

1. Open **Decky Music** in the Decky Quick Access Menu and select **QQ Music** or **NetEase Cloud Music**.
2. Scan the QR code to log in: QQ Music requires login even for free tracks; some free NetEase tracks play anonymously, while recommendations, personal assets, and membership quality tiers require login.
3. Select **Open Player** to enter the `/music` full-screen page; quality cap and storage cleanup live on the quick menu's provider-picker and account views.

## Known Limitations

- Track availability and quality depend on account rights, copyright, region, and server status; the project provides no proxies or region bypasses, and selecting Lossless does not guarantee every track has FLAC.
- Switching between QQ Music and NetEase Cloud Music stops playback and clears the queue; radio state is not persisted across sessions, and a restored queue does not auto-play after restart.
- There is no local audio cache — every play re-streams; "Clear cache" in the quick menu only clears plugin logs.
- Existing on-device verification records are from Steam Deck only; non-Deck SteamOS devices, ARM, Desktop Mode, and other distributions (e.g. Bazzite / ChimeraOS) remain unverified.
- Search suggestions, recent-play history, and cross-provider fallback are not currently available.

## Documentation & Development

- [Local Development & Contributing (ZH)](docs/design/development.md) · [Steam Deck Plugin Development Guide](docs/design/plugin-dev-guide.md): environment setup, commands, Docker SteamOS builds, deployment, and directory layout.
- [Architecture](docs/design/architecture.md) · [Protocol](docs/design/protocol.md) · [UI Rules](docs/design/ui-rules.md): core design and contract rules.
- [Documentation Index](docs/README.md) · [`AGENTS.md`](AGENTS.md): all design docs, plans, verification records, and contributor conventions.

## Acknowledgments

- [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader)
- [QQMusicApi](https://github.com/L-1124/QQMusicApi) and its Rust port [QQMusicApi-rs](https://github.com/jinzhongjia/QQMusicApi-rs)
- [ncm-api-rs](https://github.com/SPlayer-Dev/ncm-api-rs)
- [rodio](https://github.com/RustAudio/rodio) and [reqwest](https://github.com/seanmonstar/reqwest)

## Disclaimer & License

Decky Music is an unofficial project and is not affiliated with Tencent, NetEase, QQ Music, NetEase Cloud Music, or the Decky Loader project. All related names, trademarks, and content rights belong to their respective owners; use this project only where legally authorized and follow the applicable service terms.

This project is licensed under the [MIT License](LICENSE).
