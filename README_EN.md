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
  <a href="docs/design/architecture.md">Architecture</a> ·
  <a href="docs/README.md">Documentation index</a> ·
  <a href="docs/design/ui-rules.md">UI Rules</a> ·
  <a href="docs/assets/device-screenshots/">Device Screenshots</a>
</p>

Decky Music targets SteamOS Gaming Mode without requiring Steam Deck hardware. It provides a
controller-first full-screen UI, while music service access, queue management, and audio output run
in separate processes so network requests, decoding, or backend failures do not block the Steam UI.

> Stable releases are available; see
> [Releases](https://github.com/jinzhongjia/decky-music/releases) for the latest build. Read the
> prerequisites and known limitations below before installing it.

## Device Screenshots

| QQ Music | NetEase Cloud Music |
| :---: | :---: |
| ![QQ Music home](docs/assets/device-screenshots/qq/01-home.png) | ![NetEase Cloud Music home](docs/assets/device-screenshots/ncm/01-home.png) |

## Features

Building on dual-provider playback, QR-code login, personalized recommendations, personal libraries,
and immersive playback, the current implementation adds categorized search, content detail pages,
queue management, radio modes, quality selection, system media controls, and complete controller
navigation.

### Provider Features

| Feature | QQ Music | NetEase Cloud Music |
| :--- | :--- | :--- |
| QR-code login | Scan with Mobile QQ or WeChat | Scan with the NetEase Cloud Music app |
| Recommendations | Recommended playlists, new releases, Guess You Like, Radar, and charts | Daily recommendations, recommended playlists, Private FM, and charts |
| Search | Hot searches; paginated song, playlist, album, and artist results | Hot searches; paginated song, playlist, album, and artist results |
| My Music | Liked songs, created playlists, and followed playlists | Liked songs, listening ranking, created playlists, and followed playlists |
| Radio | Guess You Like and Radar | Private FM with like and discard actions |
| Now Playing | Synchronized lyrics and translations | Word-by-word lyrics, translations, and popular comments |

### Playback and Steam Deck Experience

- **Complete playback controls:** background continuous playback, queue management, previous/next,
  pause/resume, seeking, volume, list loop, single-track loop, and shuffle.
- **Selectable quality:** Standard 128k / High 320k / Lossless caps with automatic step-down (tracks
  without rights or requiring a subscription still play at a lower quality). Lossless means FLAC;
  tracks without a lossless file play at 320k. Applies from the next track.
- **System media controls:** the player exposes an MPRIS2 D-Bus service, so Bluetooth headset buttons
  and desktop media widgets control playback. Every external control action is routed back through
  the bridge, so state never forks.
- **Favorites and queue actions:** like songs, add songs to created playlists, follow other users'
  playlists, and open contextual actions with the controller `X` button.
- **Controller-first navigation:** complete focus navigation, `L1/R1` top-level tabs, `L2/R2`
  secondary tabs, `Y` for the queue, and `Start` for global pause/resume. SteamOS Footer Legend shows
  the current button actions.
- **Entry points:** always available from the Decky Quick Access Menu; once a provider is selected, a
  **Music** item is also injected into Steam's left main menu (an optional enhancement that silently
  falls back to the quick menu if injection fails).
- **Chinese and English UI:** automatically follows the Steam client language.
- **Failure isolation:** the player and provider components run on separate threads inside the
  single `backend` process. Network or data failures degrade to an in-plugin error state instead of
  taking down the Steam UI; a component thread exiting or the backend being judged dead restarts
  `backend` and interrupts playback; the bridge records the breakpoint and the next play press
  continues from there.
  Playback errors surface both as an in-plugin banner and a Steam system toast, so you see them while
  playing a game.
- **Stream resume:** if the stream is cut off, the next press of play resumes from where it stopped;
  it only falls back to restarting the track when seeking fails.
- **Storage management:** the quick menu shows disk usage, clears it, and offers a one-tap data reset
  (log out, clear the queue, restore default preferences).

## Installation

### Requirements

- An `x86_64` device running SteamOS Gaming Mode, with a user-session PipeWire server, ALSA
  compatibility layer, and `libasound.so.2`.
- Current binaries require glibc **2.39 or newer**. This is an ABI requirement, not a claim that
  every device meeting it has been verified.
- [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader) installed.
- Steam client `1784934043` and newer require Decky Loader `v3.2.8-pre1` or later. Decky `v3.2.6`
  crashes before importing plugins, which removes both the Decky Quick Access tab and the left-side
  **Music** entry.
- Access to the download source during installation — GitHub for the normal build, a Cloudflare
  mirror for the CN build. Decky downloads and SHA-256 verifies one binary, `backend`, which
  contains the player component and serves both QQ Music and NetEase through its provider
  component. The offline "full" build bundles it, so it downloads nothing.

### Install Manually

1. Open the project's [Releases](https://github.com/jinzhongjia/decky-music/releases) page and select
   the latest stable release.
2. Copy the download URL of the `Decky.Music.zip` asset. Do not use GitHub's automatically generated
   `Source code` archives.
3. Open **Manual Plugin Install** in Decky settings, paste the ZIP URL, and install it.
4. Open **Decky Music** from the Decky Quick Access Menu, select a provider, and enter the player.

Decky's manual installer currently accepts only a ZIP URL. See the
[official Decky documentation](https://wiki.deckbrew.xyz/en/user-guide/settings#manual-plugin-install).

### China (CN) install

If GitHub is slow or unreliable on your network, use the CN build — the plugin zip
and the `backend` binary are served from a Cloudflare mirror.

1. In Decky's **Manual Plugin Install**, paste:
   `https://dl.nvimer.org/decky_music/decky-music-cn.zip`
2. After install it behaves exactly like the normal build; `backend` is
   downloaded and SHA-256 verified from the same mirror.

> The CN build is functionally identical to the normal build — only the download
> source differs (Cloudflare vs GitHub); the binaries are byte-for-byte the same.

### Offline install (full build)

When the network is restricted, or you would rather Decky not fetch binaries during installation,
use `Decky.Music.full.zip`: `backend` ships inside `bin/` and `remote_binary` is stripped
from `package.json`, so installation performs zero downloads. Install it exactly like the normal
build (paste that asset's URL into Manual Plugin Install). The trade-off is a larger download, and
binaries that are not refreshed by Decky's remote verification — reinstall the whole zip to upgrade.

## First Use

1. Select **QQ Music** or **NetEase Cloud Music** from the Decky Music Quick Access Menu.
2. QQ Music requires QR-code login through Mobile QQ or WeChat, including for free tracks.
3. Some free NetEase Cloud Music tracks play anonymously. Daily recommendations, personal assets,
   and membership quality tiers require QR-code login.
4. Select **Open Player** to enter the `/music` full-screen page. Use `L1/R1` to switch top-level
   pages and `L2/R2` for secondary tabs, `A` to select, `B` to go back, `X` for contextual actions,
   `Y` for the queue, and `Start` to pause or resume playback.
5. The quality cap and storage cleanup also live in the quick menu (visible on the provider-picker
   and account views).

## Known Limitations

- Whether a track plays, and which quality tier you get, depends on account rights, copyright,
  region, and service status. The project does not provide proxies or region bypasses; selecting
  Lossless does not guarantee every track has it.
- Switching between QQ Music and NetEase Cloud Music stops playback and clears the queue because
  their track IDs are incompatible.
- Radio content is not persisted across sessions. A normal queue is restored, but playback does not
  start automatically after a plugin restart.
- There is no local audio cache; every play re-streams. "Clear cache" in the quick menu clears the
  plugin logs.
- General SteamOS compatibility is the target; existing device verification records are from
  Steam Deck. **Non-Deck SteamOS hardware has not yet been verified on-device.**
  ARM, Desktop Mode, and other distributions such as Bazzite/ChimeraOS are outside the currently
  verified scope.
- Search suggestions, recent-play history, and cross-provider fallback are not currently available.

## Architecture

```mermaid
graph LR
  UI[React UI<br/>QAM + /music] <-->|Decky callable / emit| BR[Python bridge<br/>Single source of truth]
  BR <-->|UDS + NDJSON v2| BACKEND[backend<br/>Rust single binary: player + provider components]
  BACKEND -->|reqwest + rodio| AUDIO[ALSA / PipeWire]
  BACKEND <-->|MPRIS2 D-Bus| MEDIA[System media widgets<br/>Bluetooth headset keys]
```

- The UI communicates only with the bridge through `src/api.ts`; it never receives playback URLs or
  audio streams.
- `main.py` is the Decky callable facade: a `CALLABLES` allowlist plus `__getattr__` forwarding to
  the bridge. `py_modules/bridge.py` manages state, persistence, events, and child processes.
- One resident `backend` process: its provider component serves both QQ Music and NetEase;
  requests are routed by `target` and source tag, so switching sources never restarts a process.
  The player component runs on its own thread and directly streams, decodes, and outputs audio
  through the system audio stack.
- The bridge runs inside Decky's frozen CPython runtime, so it uses only the Python standard library.
- The bridge and `backend` use Unix domain sockets and NDJSON protocol v2 without opening a
  local TCP port; both Rust components share the `wire` crate for the protocol.
- Only the player component of `backend` exposes MPRIS; external control actions are forwarded to
  the bridge, which remains the single source of truth.
- Decky downloads the one external program (`backend`) through `remote_binary` and verifies it with the
  SHA-256 hash in `package.json` (except for the full offline build, which ships it inside the
  zip).

See [`docs/design/`](docs/README.md) for the full constraints, protocol, and technology decisions.

## Local Development

### Environment

- Node.js and `pnpm 11.3.0`
- Python 3.11+ and [uv](https://docs.astral.sh/uv/) for QQ provider development
- A Rust toolchain for local checks
- Docker for building SteamOS-compatible Rust `backend` release artifacts
- A Steam Deck reachable over SSH for device deployment and verification

### Install Frontend Dependencies

```bash
git clone https://github.com/jinzhongjia/decky-music.git
cd decky-music
pnpm install
pnpm build
```

### Common Commands

| Command | Purpose |
| :--- | :--- |
| `pnpm watch` | Watch and rebuild the frontend |
| `pnpm build` | Build the frontend into `dist/` |
| `pnpm test:ui` | Run the frontend Node tests |
| `pnpm lint` | Run TypeScript checks and Prettier validation |
| `python3 -m unittest discover -s tests` | Run bridge/protocol Python tests |
| `cargo test --workspace` | Run Rust workspace tests |
| `cargo fmt --all && cargo clippy --workspace` | Run Rust formatting and static checks |

### Build SteamOS Binaries

Release and device deployment use compatible toolchains inside Docker to avoid building against a
newer glibc than SteamOS:

```bash
bash scripts/build-rust.sh -p backend
```

Artifacts are written to `target/release/backend`.

Build images are pinned by digest. The build scripts automatically run `scripts/check-binaries.py`
to check x86-64 ELF files, glibc requirements no newer than 2.39, and the executable's dynamic
dependency allowlist.
These checks establish ABI boundaries, not on-device audio, controller, scaling, or suspend/resume compatibility.

### Deploy to a SteamOS Development Device

```bash
DECK_HOST=<user>@<steamos-ip> bash scripts/deploy.sh
```

`scripts/deploy.sh` builds the frontend, packages the plugin, copies existing binaries, and restarts
`plugin_loader`. It **does not rebuild** `backend`. After changing `backend/`, `player/`,
`provider/`, or `wire/`, run the build command above before deploying.

`DECK_HOST` is required; the SSH login does not have to be named `deck`. Before building, the script
discovers the installed plugins directory from the remote `plugin_loader` service configuration.
If it cannot reliably discover it, it stops rather than guessing `/home/deck`. Override with
`DECK_PLUGIN_PATH=/absolute/path/to/plugins` if needed; safety checks still apply.
Writable directories belong to the service's `UNPRIVILEGED_USER` (or the uniquely matching user home),
not the SSH login. A directory override does not override account resolution: indirect environment
files or an ambiguous account require explicit, literal service configuration first.
The prebuilt `backend` binary must be present; ABI checks run before packaging.
If remote sudo needs a password, provide it through the `DECK_PASS` environment variable, never in scripts or the repository.

Record compatibility checks separately: actual user/UID and install path, SteamOS/Steam/Decky versions,
built-in and external audio, suspend/resume, display aspect ratio/scaling, and controller navigation.
Steam Deck regression results do not verify non-Deck devices; those checks remain pending because
no such device is currently available.

## Project Structure

| Path | Responsibility |
| :--- | :--- |
| `src/` | React UI, player screens, provider screens, and the only frontend API layer |
| `main.py` | Decky `Plugin` facade: `CALLABLES` allowlist plus `__getattr__` forwarding to the bridge |
| `py_modules/` | Standard-library-only bridge, playback queue, protocol, and logging code |
| `backend/` | Rust bin crate, the only released binary: connects the socket, single-writes frames, dispatches by `target` to both components |
| `player/` | Rust lib component (inside `backend`) for streaming, decoding, playback, controls, and MPRIS |
| `wire/` | Rust implementation of bridge↔`backend` protocol v2, shared by the player and provider components |
| `provider/` | Provider component (lib crate inside `backend`): QQ Music backend on `QQMusicApi-rs` + NetEase backend on `ncm-api-rs` |
| `tests/` | Bridge, protocol, settings, and frontend behavior tests |
| `docs/` | `design/`, `plan/`, and `record/` documents; see [`docs/README.md`](docs/README.md) |
| `scripts/` | SteamOS-compatible builds, device deployment, and full / CN release packaging |
| `website/` | Project website (Steam store-page style, deployed on Cloudflare Workers); see `website/README.md` |

## Design and Development Documentation

- [Documentation index](docs/README.md)
- [Architecture](docs/design/architecture.md) · [Protocol](docs/design/protocol.md)
- [Playback queue semantics](docs/design/queue.md)
- [Provider API capability matrix](docs/design/provider-apis.md)
- [Steam Deck UI rules](docs/design/ui-rules.md)
- [Steam left-menu injection mechanism](docs/design/steam-menu-inject.md)
- [Backlog](docs/plan/backlog.md) · [Verification records](docs/record/)

## Contributing

Read [`AGENTS.md`](AGENTS.md) and the relevant design documents before submitting changes. Key
constraints:

- Changes to the callable/emit contract must update both the bridge and `src/api.ts`.
- Changes to the bridge-to-child protocol must update all four protocol modules and their tests.
- Maintain all user-facing copy in both Chinese and English, and keep every interactive UI reachable
  through controller focus navigation.
- Never include playback URLs, cookies, credentials, or other sensitive data in logs.
- Changes that affect UI visuals, copy, layout, or focus must update the corresponding provider's
  device screenshots.
- Use Conventional Commits; subjects should preferably be written in Chinese.

## Acknowledgments

- [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader)
- [QQMusicApi](https://github.com/L-1124/QQMusicApi) and its Rust port
  [QQMusicApi-rs](https://github.com/jinzhongjia/QQMusicApi-rs)
- [ncm-api-rs](https://github.com/SPlayer-Dev/ncm-api-rs)
- [rodio](https://github.com/RustAudio/rodio) and
  [reqwest](https://github.com/seanmonstar/reqwest)

## Disclaimer

Decky Music is an unofficial project and is not affiliated with Tencent, NetEase, QQ Music,
NetEase Cloud Music, or the Decky Loader project. All related names, trademarks, and content rights
belong to their respective owners. Use this project only where legally authorized and follow the
applicable service terms.

## License

This project is licensed under the [MIT License](LICENSE).
