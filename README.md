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
  <a href="docs/design/development.md">开发文档</a> ·
  <a href="docs/README.md">文档索引</a> ·
  <a href="docs/assets/device-screenshots/">实机截图</a>
</p>

Decky Music 面向 `x86_64` SteamOS 游戏模式（不限定 Steam Deck 硬件），提供手柄优先的大屏界面。音乐服务访问、播放队列与音频输出运行在独立的 Rust `backend` 进程中，避免网络请求、解码或后端异常阻塞 Steam UI。

## 实机界面

| QQ 音乐 | 网易云音乐 |
| :---: | :---: |
| ![QQ 音乐首页](docs/assets/device-screenshots/qq/01-home.png) | ![网易云音乐首页](docs/assets/device-screenshots/ncm/01-home.png) |

## 功能特性

| 功能 | QQ 音乐 | 网易云音乐 |
| :--- | :--- | :--- |
| 扫码登录 | 手机 QQ 或微信扫码 | 网易云音乐 APP 扫码 |
| 推荐与发现 | 推荐歌单、新歌首发、猜你喜欢、雷达推荐、榜单 | 每日推荐、推荐歌单、私人 FM、榜单 |
| 搜索 | 热搜；歌曲、歌单、专辑、歌手分类搜索与分页 | 热搜；歌曲、歌单、专辑、歌手分类搜索与分页 |
| 我的音乐 | 喜欢的歌曲、自建歌单、收藏歌单 | 喜欢的歌曲、听歌排行、自建歌单、收藏歌单 |
| 电台 | 猜你喜欢、雷达推荐 | 私人 FM，支持红心与垃圾桶 |
| 播放页 | 同步歌词与翻译 | 逐字歌词、翻译与热评 |

- **后台播放与续播**：支持队列、列表循环、单曲循环、随机播放、进度跳转与音量调节；流中断后下次按播放从断点接上（seek 失败时从头播）。
- **音质与媒体控制**：标准 128k / 高品质 320k / 无损（仅 FLAC）三档上限自动降级，切歌生效；player 暴露 MPRIS2 D-Bus 服务，蓝牙耳机与系统媒体控件动作统一回到 bridge 执行。
- **手柄优先交互**：全程焦点导航与 SteamOS Footer Legend，`L1/R1` 顶层切页、`L2/R2` 二级页签、`X` 上下文菜单（红心/加入歌单/收藏）、`Y` 播放队列、`Start` 全局暂停/继续。
- **双入口与双语**：Decky 快捷菜单常驻，选定音源后自动在 Steam 左侧主菜单注入「音乐」入口（失败自动回退）；界面随 Steam 客户端语言自动切换中英文。
- **故障隔离与存储管理**：player 与 provider 在 `backend` 内分跑独立线程，异常降级为插件内横幅与 Steam 系统通知，不拖垮 Steam UI；快捷菜单可查看占用、清理日志及一键清除数据。

## 安装

### 前置条件

- `x86_64` SteamOS 游戏模式，glibc ≥ 2.39，用户会话提供 PipeWire、ALSA 兼容层与 `libasound.so.2`。
- 已安装 [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader)（Steam 客户端 `1784934043` 及更新版本需 **v3.2.8-pre1+**；`v3.2.6` 会在导入插件前崩溃）。

### 安装方式

在 Decky 设置 → **Manual Plugin Install** 中粘贴对应 ZIP 链接安装：

- **标准版（GitHub）**：从 [Releases](https://github.com/jinzhongjia/decky-music/releases) 复制最新正式版的 `Decky.Music.zip` 链接（勿使用 `Source code` 压缩包）；安装时自动下载并校验 `backend` 二进制。
- **国内镜像（CN）**：粘贴 `https://dl.nvimer.org/decky_music/decky-music-cn.zip`；插件包与二进制全部走 Cloudflare 镜像，功能与二进制字节与标准版一致。
- **离线版（full）**：复制最新 Release 的 `Decky.Music.full.zip` 链接；已内置 `backend` 二进制，安装零额外下载，升级时需整包重装。

详见 [Decky 手动安装说明](https://wiki.deckbrew.xyz/en/user-guide/settings#manual-plugin-install)。

## 首次使用

1. 打开 Decky 快捷菜单中的 **Decky Music**，选择 **QQ 音乐** 或 **网易云音乐**。
2. 按提示扫码登录：QQ 音乐（含免费曲目）必须登录；网易云音乐部分免费曲目可匿名播放，推荐/个人资产/会员音质需登录。
3. 点击「打开播放器」进入 `/music` 大屏页；音质上限与存储清理位于快捷菜单的选源页与账号页。

## 已知限制

- 可播性与音质取决于账号权益、版权、地区与服务端状态；不提供代理或地区绕过，设成无损也不保证每首都有 FLAC。
- 切换 QQ 音乐与网易云音乐会停止播放并清空当前队列；电台不跨会话持久化，普通队列重启后不会自动开播。
- 不做本地音频缓存，每次播放重新拉流；快捷菜单里的「清理缓存」仅清理插件日志。
- 目前仅有 Steam Deck 真机验收记录；非 Deck SteamOS 设备、ARM、桌面模式及 Bazzite/ChimeraOS 等发行版均未验证。
- 暂未提供搜索建议、最近播放记录与跨平台音源兜底。

## 文档与开发

- [本地开发与贡献](docs/design/development.md)：环境依赖、常用命令、Docker SteamOS 构建、部署与目录说明。
- [总体架构](docs/design/architecture.md) · [通信协议](docs/design/protocol.md) · [UI 规则](docs/design/ui-rules.md)：核心设计与契约约束。
- [文档索引](docs/README.md) · [`AGENTS.md`](AGENTS.md)：全部设计、计划、验收记录与协作约定。

## 致谢

- [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader)
- [QQMusicApi](https://github.com/L-1124/QQMusicApi) 与其 Rust 实现 [QQMusicApi-rs](https://github.com/jinzhongjia/QQMusicApi-rs)
- [ncm-api-rs](https://github.com/SPlayer-Dev/ncm-api-rs)
- [rodio](https://github.com/RustAudio/rodio) 与 [reqwest](https://github.com/seanmonstar/reqwest)

## 声明与许可证

Decky Music 是非官方项目，与腾讯、网易、QQ 音乐、网易云音乐或 Decky Loader 官方均无隶属关系；相关名称、商标与内容版权归各自权利人所有，请仅在合法授权范围内使用并遵守对应服务条款。

本项目基于 [MIT License](LICENSE) 开源。
