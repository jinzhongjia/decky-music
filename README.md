# Decky Music

<p align="center">
  <strong>简体中文</strong> · <a href="README_EN.md">English</a>
</p>

<p align="center">
  <img
    src="https://raw.githubusercontent.com/jinzhongjia/decky-music/95e06cf98bd7f56c817d16ed6fab53a24871e595/assets/decky_music_logo_small.png"
    alt="Decky Music"
    width="600"
  />
</p>

<p align="center">
  <strong>在 SteamOS 游戏模式中享受 QQ 音乐与网易云音乐。</strong>
</p>

<p align="center">
  <a href="https://decky-music.nvimer.org"><strong>官网</strong></a> ·
  <a href="https://github.com/jinzhongjia/decky-music/releases">Releases</a> ·
  <a href="docs/design/architecture.md">架构设计</a> ·
  <a href="docs/README.md">文档索引</a> ·
  <a href="docs/design/ui-rules.md">UI 规则</a> ·
  <a href="docs/assets/device-screenshots/">完整实机截图</a>
</p>

Decky Music 面向 SteamOS 游戏模式，不以 Steam Deck 品牌为运行条件。前端采用手柄优先的大屏
界面；音乐服务访问、播放队列和音频输出运行在独立进程中，避免网络请求、解码或后端异常阻塞
Steam UI。

> 已发布稳定版，最新版本见 [Releases](https://github.com/jinzhongjia/decky-music/releases)。
> 安装前请阅读下方的前置条件与已知限制。

## 实机界面

| QQ 音乐 | 网易云音乐 |
| :---: | :---: |
| ![QQ 音乐首页](docs/assets/device-screenshots/qq/01-home.png) | ![网易云音乐首页](docs/assets/device-screenshots/ncm/01-home.png) |

## 功能特性

在原有双平台、扫码登录、个性化推荐、我的音乐和沉浸播放基础上，当前实现补齐了分类搜索、
内容详情、播放队列、电台、音质选择、系统媒体控制与完整手柄交互。

### 双平台内容

| 功能 | QQ 音乐 | 网易云音乐 |
| :--- | :--- | :--- |
| 扫码登录 | 手机 QQ 或微信扫码 | 网易云音乐 APP 扫码 |
| 推荐与发现 | 推荐歌单、新歌首发、猜你喜欢、雷达推荐、榜单 | 每日推荐、推荐歌单、私人 FM、榜单 |
| 搜索 | 热搜；歌曲、歌单、专辑、歌手分类搜索与分页 | 热搜；歌曲、歌单、专辑、歌手分类搜索与分页 |
| 我的音乐 | 喜欢的歌曲、自建歌单、收藏歌单 | 喜欢的歌曲、听歌排行、自建歌单、收藏歌单 |
| 电台 | 猜你喜欢、雷达推荐 | 私人 FM，支持红心与垃圾桶 |
| 播放页 | 同步歌词与翻译 | 逐字歌词、翻译与热评 |

### 播放与 Steam Deck 体验

- **完整播放控制**：后台连续播放、播放队列、上一首/下一首、暂停/继续、进度跳转、音量，
  支持列表循环、单曲循环和随机播放。
- **音质可选**：标准 128k / 高品质 320k / 无损三档上限，按上限逐档降级（无版权或非会员的
  歌曲仍以较低音质播放），切歌后生效。无损只取 FLAC，没有无损文件的歌曲以 320k 播放。
- **系统媒体控制**：player 暴露 MPRIS2 D-Bus 服务，蓝牙耳机按键与桌面媒体控件可直接控制
  播放；所有控制动作统一回到 bridge 执行，不产生状态分叉。
- **收藏与队列操作**：红心歌曲、添加到自建歌单、收藏他人歌单，以及手柄 `X` 键上下文菜单。
- **手柄优先**：全程焦点导航，`L1/R1` 顶层切页、`L2/R2` 二级页签、`Y` 播放队列、
  `Start` 全局暂停/继续，并由 SteamOS Footer Legend 显示当前按键语义。
- **入口**：Decky 快捷菜单常驻；选定音乐源后，Steam 左侧主菜单也会注入「音乐」入口
  （可选增强，注入失败自动退回快捷菜单入口）。
- **中英双语**：根据 Steam 客户端语言自动切换中文或英文。
- **故障隔离**：backend 内 player 与 provider 组件各跑独立线程，网络、数据异常在插件内
  降级为错误态，避免拖垮 Steam UI；组件线程退出或整体判死会重启 backend 并中断播放，
  bridge 记下断点，再按播放即从断点续播。播放出错时同时给出插件内横幅与 Steam 系统通知
  （玩游戏时也能看到）。
- **断流续传**：流被掐断后，下次按播放键从中断位置接上，seek 失败才降级从头播。
- **存储管理**：快捷菜单内可查看占用、清理，以及一键清除数据（登出、清空队列、偏好归默认）。

## 安装

### 前置条件

- `x86_64` 设备，运行 SteamOS 游戏模式；需要用户会话中的 PipeWire、ALSA 兼容层和 `libasound.so.2`。
- 当前二进制要求 glibc **2.39 或更高**。这是 ABI 最低要求，不代表所有满足要求的设备均已验证。
- 已安装 [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader)。
- Steam client `1784934043` 及更新版本需要 Decky Loader `v3.2.8-pre1` 或更高版本；`v3.2.6`
  会在导入插件前崩溃，表现为 Decky 快捷菜单与左侧「音乐」入口同时消失。
- 安装时可访问下载源：普通版走 GitHub、CN 版走 Cloudflare 镜像，Decky 会下载并按 SHA-256
  校验 backend 一个二进制（内含 player 组件，并以 provider 组件同时承载 QQ 音乐与网易云）。
  full 离线版已自带这个二进制，安装期间不再下载。

### 手动安装

1. 打开项目的 [Releases](https://github.com/jinzhongjia/decky-music/releases) 页面，选择最新的
   正式版本。
2. 复制该版本中 `Decky.Music.zip` 资产的下载链接。不要使用 GitHub 自动生成的
   `Source code` 压缩包。
3. 在 Decky 设置中找到 **Manual Plugin Install**，粘贴 ZIP 下载链接并安装。
4. 安装完成后打开 Decky 快捷菜单中的 **Decky Music**，选择音乐源并进入播放器。

Decky 当前的手动安装器只接受 ZIP 的 URL，详见
[Decky 官方说明](https://wiki.deckbrew.xyz/en/user-guide/settings#manual-plugin-install)。

### 国内(CN)安装

国内网络访问 GitHub 较慢/不稳时，使用 CN 版：插件包与 backend 二进制全部走 Cloudflare 镜像。

1. 在 Decky 设置的 **Manual Plugin Install** 中，粘贴：
   `https://dl.nvimer.org/decky_music/decky-music-cn.zip`
2. 安装后与普通版完全一致；backend 会从同一镜像自动下载并按 SHA-256 校验。

> CN 版与普通版功能相同，仅下载源不同（Cloudflare vs GitHub）；二进制字节一致。

### 离线安装（full 包）

网络受限、或不希望 Decky 在安装时联网拉二进制时，用 `Decky.Music.full.zip`：backend 已
打进 `bin/`，`remote_binary` 已从 `package.json` 剥离，安装过程零下载。装法与普通版相同
（Manual Plugin Install 粘贴该资产的下载链接）。代价是包体更大，且二进制不随 Decky 的
远端校验更新——升级时请整包重装。

## 首次使用

1. 在 Decky Music 快捷菜单中选择 **QQ 音乐**或**网易云音乐**。
2. QQ 音乐必须先用手机 QQ/微信扫码登录，免费歌曲也需要有效登录态。
3. 网易云音乐的部分免费歌曲可匿名播放；每日推荐、私人资产、会员音质等功能需要扫码登录。
4. 点击“打开播放器”进入 `/music` 大屏页面。使用 `L1/R1` 切换顶层页面、`L2/R2` 切换二级页签，
   `A` 选择，`B` 返回，`X` 打开上下文操作，`Y` 打开队列，`Start` 暂停或继续播放。
5. 音质上限与存储清理也在快捷菜单里（选源页与账号页可见）。

## 已知限制

- 歌曲是否可播、能拿到哪档音质，取决于账号权益、版权、地区和服务端状态；项目不提供代理或
  地区绕过能力。设成无损也不保证每首都有无损。
- 切换 QQ 音乐与网易云音乐会停止播放并清空当前队列，因为两端的歌曲 ID 不兼容。
- 电台内容不会跨会话持久化；普通队列会恢复，但插件重启后不会自动开始播放。
- 不做本地音频缓存，每次播放都重新拉流；快捷菜单里的「清理缓存」清的是插件日志。
- 通用 SteamOS 是适配目标；已有真机验收记录来自 Steam Deck，**非 Deck SteamOS 设备尚未真机验证**。
  ARM、桌面模式及 Bazzite/ChimeraOS 等其他发行版不包含在当前已验证范围内。
- 当前未提供搜索建议、最近播放历史与跨平台音源兜底。

## 架构

```mermaid
graph LR
  UI[React UI<br/>QAM + /music] <-->|Decky callable / emit| BR[Python bridge<br/>唯一真相源]
  BR <-->|UDS + NDJSON v2| BACKEND[backend<br/>Rust 单二进制：player + provider 组件]
  BACKEND -->|reqwest + rodio| AUDIO[ALSA / PipeWire]
  BACKEND <-->|MPRIS2 D-Bus| MEDIA[系统媒体控件<br/>蓝牙耳机按键]
```

- UI 只通过 `src/api.ts` 与 bridge 通信，不接触播放 URL 或音频流。
- `main.py` 是 Decky callable 门面：`CALLABLES` 白名单 + `__getattr__` 转发给 bridge；
  `py_modules/bridge.py` 组合 IPC、配置持久化、进程监督及 RPC 模块，播放/队列/电台仍由 bridge 持有。
- backend 是一个常驻进程：provider 组件同时承载 QQ 音乐与网易云两个后端，请求按 `target`
  与音源标签路由，切换音源不重启进程；player 组件在自己的线程内直接拉流、解码并输出到系统音频栈。
- bridge 运行在 Decky 冻结的 CPython 中，因此只使用 Python 标准库。
- bridge 与 backend 使用 Unix domain socket 和 NDJSON 协议 v2，不开放本地 TCP 端口；Rust 两组件
  共用 `wire` crate 实现协议。
- MPRIS 只由 backend 的 player 组件暴露；外部控制动作全部上送 bridge 处理，bridge 仍是唯一真相源。
- 一个外部程序（backend）通过 Decky `remote_binary` 下载，并由 `package.json` 中的 SHA-256 校验
  （full 离线包例外：二进制随包分发）。

更完整的约束、协议和技术选型见 [`docs/design/`](docs/README.md)。

## 本地开发

### 环境

- Node.js 与 `pnpm 11.3.0`
- Python 3.11+ 与 [uv](https://docs.astral.sh/uv/)（QQ provider 开发）
- Rust toolchain（本地检查）
- Docker（构建 SteamOS 兼容的 Rust backend 发布产物）
- 可通过 SSH 访问的 Steam Deck（真机部署与验收）

### 安装前端依赖

```bash
git clone https://github.com/jinzhongjia/decky-music.git
cd decky-music
pnpm install
pnpm build
```

### 常用命令

| 命令 | 用途 |
| :--- | :--- |
| `pnpm watch` | 监听并构建前端 |
| `pnpm build` | 构建前端到 `dist/` |
| `pnpm test:ui` | 运行前端 Node 测试 |
| `pnpm lint` | TypeScript 类型检查与 Prettier 校验 |
| `python3 -m unittest discover -s tests` | 运行 bridge/protocol Python 测试 |
| `cargo test --workspace` | 运行 Rust workspace 测试 |
| `cargo fmt --all && cargo clippy --workspace` | Rust 格式与静态检查 |

### 构建 SteamOS 二进制

发布和真机部署使用 Docker 内的兼容工具链，避免本机 glibc 版本高于 SteamOS：

```bash
bash scripts/build-rust.sh -p backend
```

产物位于 `target/release/backend`。

构建镜像固定到 digest，构建脚本自动运行 `scripts/check-binaries.py`：检查 x86-64 ELF、
glibc 需求不超过 2.39，以及该可执行文件的动态依赖白名单。
此检查只能证明二进制 ABI 边界，不能代替音频、手柄、屏幕缩放和睡眠恢复的真机验收。

### 自动检查与固定构建工具

PR 和分支 push 会运行 [Checks](.github/workflows/checks.yml)：stdlib bridge 单测、
pnpm 9/11 两套 UI 测试/类型检查/构建，以及 Rust fmt/test/clippy（含 provider 的 QQ / 网易云后端）。
运行时和第三方 Actions 使用固定版本或提交；工作流失败不会被忽略，不自动修改分支保护规则。

插件打包统一使用 `bash scripts/decky-build.sh`。它校验固定版本 Decky CLI 的 SHA-256，
从固定 digest 准备官方 builder，并使用 Git 可见的当前工作区源码建立临时输入目录：
未提交的新源码仍会纳入，`target/` 与被忽略的密钥文件不会被复制进构建输入。
默认使用 Docker + sudo；已有 rootless Podman 时可用
`DECKY_BUILD_SUDO=0 DECKY_BUILD_ENGINE=podman bash scripts/decky-build.sh --build-as-root`。

### 部署到开发机

```bash
DECK_HOST=<user>@<steamos-ip> bash scripts/deploy.sh
```

`scripts/deploy.sh` 会构建前端、打包插件、复制已有二进制并重启 `plugin_loader`。它**不会重新构建**
backend；修改 `daemon/`、`player/`、`provider/` 或 `wire/` 后，必须先运行上面的构建命令。

`DECK_HOST` 必填，SSH 登录用户不必名为 `deck`。脚本在构建前从远端 `plugin_loader` 服务配置
发现实际插件目录；无法可靠发现时停止，不猜测 `/home/deck`。可用
`DECK_PLUGIN_PATH=/absolute/path/to/plugins` 显式指定，目录仍须通过安全检查。
写权限按服务的 `UNPRIVILEGED_USER` 配置（或可唯一对应的用户 home）设置，不使用 SSH 登录用户。
目录覆盖不能替代账号解析；使用间接环境文件或无法确定账号时，需要先明确服务的非特权用户配置。
侧载前须备齐预构建 backend 二进制；脚本会先检查 ABI，再开始打包。
远端 sudo 如需口令，通过环境变量 `DECK_PASS` 提供，勿写入脚本或仓库。

兼容性验收须分别记录：实际用户名/UID 与安装目录、SteamOS/Steam/Decky 版本、内置与外接音频、
睡眠唤醒、屏幕比例/缩放和控制器操作。现有 Steam Deck 回归不等于非 Deck 设备已验收；
后者目前因缺少设备而待验证。

## 目录

| 路径 | 职责 |
| :--- | :--- |
| `src/` | React UI、播放器页面、provider 页面和唯一前端 API 层 |
| `main.py` | Decky `Plugin` facade：`CALLABLES` 白名单 + `__getattr__` 转发给 bridge |
| `py_modules/` | bridge、播放队列、协议和日志实现，只使用 Python 标准库 |
| `daemon/` | Rust bin crate，唯一发布的二进制：连 socket、单写出、按 `target` 分发到两组件 |
| `player/` | Rust lib 组件（backend 内），流式拉取、解码、播放、控制与 MPRIS |
| `wire/` | bridge ↔ backend 协议 v2 的 Rust 实现，player 与 provider 组件共用 |
| `provider/` | backend 内 provider 组件（lib crate）：`QQMusicApi-rs` 的 QQ 音乐后端 + `ncm-api-rs` 的网易云后端 |
| `tests/` | bridge、协议、设置和前端行为测试 |
| `docs/` | `design/` 设计、`plan/` 计划、`record/` 记录，见 [`docs/README.md`](docs/README.md) |
| `scripts/` | SteamOS 兼容构建、真机部署，以及 full / CN 发布打包 |
| `website/` | 项目官网（Steam 商店页风格，Cloudflare Workers 部署），见 `website/README.md` |

## 设计与开发文档

- [文档索引](docs/README.md)
- [Steam Deck Plugin Development Guide (English)](docs/design/plugin-dev-guide.md)
- [总体架构](docs/design/architecture.md) · [通信协议](docs/design/protocol.md)
- [播放队列语义](docs/design/queue.md)
- [Provider API 能力对照](docs/design/provider-apis.md)
- [Steam Deck UI 规则](docs/design/ui-rules.md)
- [Steam 左侧菜单注入机制](docs/design/steam-menu-inject.md)
- [待办](docs/plan/backlog.md) · [验收记录](docs/record/)

## 贡献

提交改动前请先阅读 [`AGENTS.md`](AGENTS.md) 和相关设计文档。关键约束：

- callable/emit 契约变化必须同步修改 bridge 与 `src/api.ts`。
- bridge ↔ 子进程协议变化必须同步修改四端 protocol 模块和配套测试。
- 所有用户文案同时维护中文和英文；所有可交互 UI 必须支持手柄焦点导航。
- 日志不得包含播放 URL、Cookie、凭证或其他敏感信息。
- 影响 UI 视觉、文案、布局或焦点的改动必须更新对应 provider 的真机截图。
- Commit 使用 Conventional Commits，主题优先使用中文。

## 致谢

- [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader)
- [QQMusicApi](https://github.com/L-1124/QQMusicApi) 与其 Rust 实现
  [QQMusicApi-rs](https://github.com/jinzhongjia/QQMusicApi-rs)
- [ncm-api-rs](https://github.com/SPlayer-Dev/ncm-api-rs)
- [rodio](https://github.com/RustAudio/rodio) 与
  [reqwest](https://github.com/seanmonstar/reqwest)

## 声明

Decky Music 是非官方项目，与腾讯、网易、QQ 音乐、网易云音乐或 Decky Loader 官方均无隶属关系。
相关名称、商标和内容版权归各自权利人所有。请仅在合法授权范围内使用本项目，并遵守对应服务条款。

## 许可证

本项目基于 [MIT License](LICENSE) 开源。
hello
