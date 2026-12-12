# 性能设计

**唯一标准:这是手持机,音乐与游戏抢同一份 CPU / 内存 / 电。每项优化都为"别从游戏嘴里抢食"。** gapless 预取、二进制 IPC、多层缓存现在是 YAGNI,不做。实测数字见 [性能记录](../record/performance.md)。

## 控制面与编码

**前提:音频 PCM 不经过 bridge。** backend 的 player 组件直接拉流、直接推 PipeWire,bridge 只承载**控制面**——控制命令 + 状态事件。因此"高性能"的着力点不在序列化格式,而在**减少 CPU 唤醒与抖动**(游戏正在抢 CPU/GPU)。

实际流量(全是小消息、低频):

| 链路 | 消息 | 频率 | 大小 |
|---|---|---|---|
| UI→bridge | play/pause/seek/volume/选 provider | 人手触发,几次/分钟 | ~30B |
| bridge→backend(provider 组件) | song_url/搜索/歌词 | 人手触发 | 请求 ~30B,搜索结果 5-50KB |
| backend(player 组件)→bridge | playing/ended/error 事件 | 状态变化时 | ~30B |

`{"ev":"player","type":"playing","data":{"pos":42,"wall_ms":...}}` 也只是百字节级,stdlib `json.loads` 解它约 **1-3 微秒**;50KB 搜索结果约 0.5-1ms 且每次人手搜索才发生一次。**这点量 JSON 绰绰有余,序列化不是瓶颈。**

**编码决策(逐跳):**

| 链路 | 编码 | 库 | 理由 |
|---|---|---|---|
| UI ↔ bridge | JSON | Decky 底层已定 | `callable`/`emit` 走 websocket JSON,无选择权 |
| bridge ↔ 子进程 | NDJSON | **Python: stdlib `json`** | **硬约束**:bridge 跑在冻结解释器,`orjson`/`msgpack`/`protobuf` 皆编译扩展,不能可靠加载。bridge 必须零第三方依赖 |
| 子进程侧 | NDJSON | Rust: `serde_json` | backend 是纯 Rust,serde_json 随依赖进来,静态无碍 |

**性能真正的着力点(与序列化无关):**

1. **进度本地插值(最大一笔)。** player 在状态变化时发 `{"ev":"playing","pos":42.0,"wall_ms":<epoch>}`,播放中每 3 秒由音频线程的唤醒超时补发位置锚点(位置真的前进才发,见下);UI 用 `pos + (now - wall_ms)` 本地插值。进度显示只住在叶子组件里以 1 秒一拍自刷(`usePlayingTick`,时间文本就是 1 秒分辨率,拖动靠 store 变化即时传入),页面根组件不挂 tick。正在播放页歌词在内部用约 300ms 定时器计算当前行/锚点/已唱字数,三者不变时不更新状态,行组件 `memo` 后只有当前行重渲染。窗口失焦时跳过刷新。锚点只在实际音频样本被消耗时产生,暂停或缓冲停摆不产出假进度。稳态播放期控制面 IPC 约每 3 秒一帧。
2. **全链路 event-driven,禁止轮询忙等。** bridge 阻塞在 `asyncio` `readline` 上,无消息即睡。
3. **解码效率交给 rodio/symphonia**(原生码,压缩流解码 ~1-2% 单核),见[技术选型](tech-stack.md)。
4. **播放器 store 有明确生命周期。** 插件入口调用 `startPlayer`，卸载调用幂等 `stopPlayer`；
   保存并执行事件退订，清除音量 debounce 与拖动进度提交 timer，以代次/版本号拒绝旧 hydrate 和异步错误。宿主替换 listener map 不等于清理这些 timer/promise。
5. **窗口化几何一致。** 歌曲内容行高 64px（48px 封面 + 上下各 8px）、行间距 6.4px，使用统一 stride；外层不额外施加 gap。
   首尾 spacer 与可见行共用同一总高度模型，包含底部部分可见行；布局变化时测量实际 stride，避免 CEF 缩放下分数间距的累计取整偏差。
6. **拖动进度只发一次 seek。** player 对 seek 入队即应答、在音频线程里逐个执行，跳到未缓冲处还要重新发 Range 请求；
   按住方向键时每次连发都 seek,会排出一串请求，执行完逐个回报旧目标，把进度条拽回去。前端改为本地移动目标，
   停手 500ms(或离开进度条 / 页面)才提交一次；持续拖动期间暂停、提交后从目标续播，单次快进不打断播放；
   提交后 5s 内与目标不符的位置回报视为 seek 前的旧值，不回写。

**何时才换二进制格式(YAGNI 闸门):** 仅当 profiling 实测 JSON 成为瓶颈——对纯控制面流量不会发生。现在上 msgpack/protobuf 是纯负债:bridge 侧还用不了(编译扩展),白白牺牲可调试性。

## 高杠杆项

| 项 | 做法 | 代价/旋钮 |
|---|---|---|
| **进程调度让游戏赢 CPU** | backend 各组件线程在起点经 `wire::lower_priority` 作用于调用线程降优先级(player 线程 nice 5、provider 线程 nice 10) | 不给音频上 RT(会跟游戏抢),改用**大音频缓冲**吸收:设备缓冲 8192 帧(48 kHz 约 170 ms,rodio 默认约 50 ms)。真机 8 核满载压测 PipeWire 节点 ERR 保持 0、进度按真实时间推进 |
| **线程与内存** | backend 主线程与 player / provider 组件线程各用 tokio 单线程运行时,组件间经有界/无界 channel 传递请求与写出帧;bridge 给子进程注入 `MALLOC_ARENA_MAX=2` | 单进程只保留一份运行时、TLS 与 HTTP 栈和 glibc arena;合并后的线程数与常驻内存以真机验收为准 |
| **二进制体积** | release `opt-level="z"` + `codegen-units=1` + LTO + strip;单个 backend 二进制用 ring 作 rustls 加密实现(去掉 aws-lc / graviola 两份重复),两组件的 reqwest、RustCrypto、rand 在同一二进制内去重;rodio 只开播放与实际收到的格式;音频热路径的包(rodio、symphonia-core 与各格式/解码包、cpal、dasp_sample)在全局 `opt-level="z"` 之外单独开 `opt-level=3`(全局 z 会让逐样本小函数不内联,其迭代链是播放期 CPU 大头,代价是这些包代码变大,名单以 `Cargo.lock` 实际存在的包为准;真机实测播放 CPU 占单核:全 `z` 1.03%、`z`+逐包 3 为 0.98%、thin LTO 0.92%、全局 2 为 0.83%、全局 3 为 0.82%——fat LTO 已跨包内联大半,逐包抬升只省约 0.05 个百分点;全局 2/3 再省约 0.15 个百分点但二进制约 +2.5MB,判定不值得,维持全 `z`+逐包 3);symphonia 的 lazy_static 大表改走 spin 实现,未初始化的表落进 `.bss` 而非 `.data`;idna 不带 Unicode 后端 | 合并后体积为两组件并集减去重复运行时与 TLS/HTTP 栈,以 release 资产为准。不用 `panic="abort"`:任务内 panic 只影响该任务,abort 会整进程退出(含正在出声的 player 组件)。idna 只接受 ASCII 域名(两家音源域名均为 ASCII) |
| **Steam UI 侧不空转** | 正在播放 / 沉浸页的进度定时器在所属窗口失焦(回到游戏、QAM 盖住)时跳过重绘(`usePlayingTick`;插件跑在 SharedJSContext,须用组件 DOM 的 `ownerDocument` 判断焦点),且只挂在进度叶子组件上,歌词定时器在选择不变时不更新状态;页面不跑 CSS 动画(真机数字与硬规则见 [UI 规则](ui-rules.md)「播放中不持续产帧」);左侧菜单注入的每秒重试在已包裹且仍挂载时走微秒级快路径 | 避免游戏中每秒扫 DOM + 深搜约 3000 个 fiber(约 2 ms),也避免动画让 Chromium 持续产帧 |
| **统一 Rust backend 常驻** | 两个音源同一 provider 组件线程、与 player 组件同进程,切换只换路由(见[技术选型](tech-stack.md)) | 常驻 Rust 进程空闲时几乎不占 CPU,不需要空闲退出 |
| **默认中等码率** | 无损(FLAC)设 opt-in | 手持机无损 = 更多网络+解码 CPU+电;省码率直接省续航 |
| **流式解码(边下边播)** | player 首次 `GET Range: bytes=0-` 判断 CDN 是否支持 byte range;producer 线程按 Range 预取到有界 ring buffer(逻辑容量 2MiB;节流高水位 1536KiB、回落低水位 512KiB 才恢复供数,约 10 秒无损 FLAC 的量;缓冲只随写入按需增长,不预留满额,最近 256KiB 供往回 seek),rodio 解码线程从 buffer 读;player 拉流 client 强制 `http1_only()`:两组件合并后共用同一 reqwest 实例,feature 并集带上 `http2`,不强制时音频流协商 HTTP/2,其默认流窗口会在本节流之上再多囤一层接收缓冲,单条长下载不需要多路复用(强制 h1 只去掉这层额外缓冲并恢复合并前行为;稳态播放的堆增长另有 THP 成因,见低成本项);seek 跳出窗口时重置 producer 并重新发 `Range: bytes=N-` | 控内存上限(整首 FLAC ~30-40MB;手持机内存与 VRAM 共享,省的归游戏)+ 首音更快+抗网络抖动。弱网或突发抖动时预取余量小于大缓冲,更容易欠载等待续传,这是为压常驻内存接受的取舍;不支持 byte range 时保顺序播放;跳出当前缓冲窗口的 seek 会失败并上报 `seek_failed` |

## 低成本项

| 项 | 做法 | 说明 |
|---|---|---|
| **provider 组件复用 HTTP client** | provider 组件持有一个 client(keep-alive 连接池),不每请求新建;player 组件每次拉流新建 client 并设 `pool_max_idle_per_host(0)` | provider 组件免重复 TLS 握手;player 组件优先保证每次拉流使用全新连接。网易云连接空闲 4 秒即丢弃,先于服务端回收;撞上已关闭的复用连接换新连接重试一次 |
| **绝不缓存歌曲 URL** | 播放 URL 每次现取;网易云歌单元数据按会话 / uid / 变更版本做有界缓存 | ⚠️ NCM/QQ 播放 URL 是**限时签名**,缓存会过期 → 403 |
| **子进程退出不轮询** | 子进程死亡由 socket 断开回调发现,按需在下一条命令重开 | 平时睡、真断才醒,不做周期性唤醒 |
| **播放完成与位置锚点不进逐样本链** | 不给解码源套自加的逐样本适配器:起播淡入走 `sink.set_volume` 斜坡(音频线程小步执行),位置锚点由音频线程 `recv_timeout` 到点且 `get_pos` 真的前进时才发;曲终仍靠排队在解码器之后的 `EmptyCallback`(只在曲终被取到时触发一次,不在逐样本链上)写回命令队列。`Player::append` 内部的 `track_position`/`amplify`/`pausable`/`Done` 与格式转换链保留,靠热路径包的 `opt-level=3` 内联 | 活跃 player 阻塞等待命令/事件,不轮询 `sink.empty()`;缓冲停摆时位置不变,不发假锚点,音频线程每节拍至多醒一次 |
| **暂停久了释放音频 sink / backend 退出** | player 组件只在 pause 后等待一个 30s deadline，超时 drop sink；bridge 收到 `unloaded` 时把已载入状态置空并原样转发 `unloaded`（前端按暂停态处理），backend 连接断开时才向 UI 发 `paused`；冷态下拖动进度由 bridge 记为接续点（见[队列语义](queue.md) §3.3） | 暂停期间 PipeWire 节点不常驻；恢复播放按需重拉 backend，重载流并 seek 回中断位置或用户拖到的位置（失败才从头播）；UI 不会停在“正在播放”而把下一次按键误作 pause |
| **读停摆与加载取消** | 空缓冲等待 30s 后记录失败；新 load/stop/drop 取消并回收旧首开/正文任务 | 首开每次最多 10s、最多两次加 1s 退避，正文没有整曲总时限；活动加载上限 2。failure probe 保持可见，旧代次 EOF/error 不发到当前播放，正常失败发 `fetch_failed` 并保留断点待 resume() 续播 |
| **堆空闲页归还(`malloc_trim`)** | provider 组件在命令完成(响应已回)后安排约 2s 的去抖定时器,期间有新命令到达就顺延,到点且无新命令才 `wire::release_free_memory()`(仅 linux+gnu,其它平台 no-op),至多一个在途定时器;player 组件在 stop / 自然结束 / 暂停超时卸载后(命令线程上,曲终回调只入队)同样归还流缓冲释放出的页;另在每曲首次进入节流(缓冲到高水位、producer 停供)时于 producer 任务上归还一次,每曲至多一次(同曲 seek/续传不重复,新曲重建缓冲状态才再触发) | 大块临时分配释放后 glibc 常把页留在 arena 里使 RSS 不降;主动归还把这部分还给游戏。绝不在音频回调或热循环里调用 |
| **禁用 THP 合并** | backend `main` 第一行在任何可观分配之前经 `wire::disable_huge_pages()`(`prctl(PR_SET_THP_DISABLE)`,仅 Linux,失败忽略)对本进程禁用透明大页合并。实测依据:SteamOS `transparent_hugepage/enabled=always`、`khugepaged max_ptes_none=511`,播放 100s 仅约 135 次缺页(~0.5MB)而匿名内存涨约 7MB,smaps 显示 AnonHugePages 占匿名内存绝大部分([heap] 8MB 大页另加一座 2MB arena)——是 khugepaged 把稀疏堆的空洞折叠成大页、抵消 `malloc_trim` 还回的页,不是分配在涨;禁用合并后归还的页不再被折叠回来。强制 HTTP/1 不改变这一点,只去掉 h2 窗口那层额外缓冲并恢复合并前行为 | 与 malloc_trim 配套:trim 负责还页,禁 THP 负责让还回的页留得住 |
| **QQ 红心种子只取 mid** | `liked_ids` 不再走 `get_fav_song` 的整表 `Song`:直接以同一 CGI 参数请求,只解成只读 `songlist[].mid` 的最小类型(cgi 通道内部仍先把响应体解析成 `Value`,通用入口没有流式解析,省掉的是与 `Value` 同时存活的整份 `Song` 克隆)。NCM 的 `likelist` 响应本就只有 id 数组,无需此处理 | 全量种子只为取 id 集合,峰值内存随整表对象消失而下降;归还由上面的去抖 trim 在响应后异步完成 |
| **封面与长列表** | QQ 封面用 300×300 CDN 模板,网易云用接口返回的 `picUrl`;`<img>` 直连 CDN,队列浮层用 `onError` 占位;长列表窗口化,只渲染视口内 | 封面不走 bridge,图裂不崩溃(见 [UI 规则](ui-rules.md)) |

## 性能分析构建

backend 有一个 opt-in 的性能分析构建,只用于在真机上测堆分配与 CPU,**默认关闭,发布构建永不启用**:`profiling` profile 继承 `release` 的优化与 LTO,仅把 `debug` 设为 `line-tables-only` 并设 `strip = false`,保留符号与行号供采样与堆回溯使用,产物为 `target/profiling/backend`。

本机构建:

```bash
cargo build --profile profiling -p backend --features dhat-heap
```

固定镜像构建(镜像与挂载同 `scripts/build-rust.sh`,仅换 cargo 参数):

```bash
docker build -t decky-music-rust-builder -f scripts/rust-build.Dockerfile scripts/
docker run --rm -v "$PWD:/src" -w /src decky-music-rust-builder \
  cargo build --profile profiling --locked -p backend --features dhat-heap
```

启用 `--features dhat-heap` 时 dhat(0.3.x,可选依赖)成为 global allocator,`backend` 在 `main` 起始创建 `Profiler`;输出路径由环境变量 `DECKY_MUSIC_DHAT_OUT` 给出,默认 `/tmp/backend-dhat.json`。正常落盘有三条路径:bridge 关闭 socket(EOF)、收到 SIGTERM、或编排方发 `kill -USR1`——三者都令主循环返回、`main` 正常返回,`Profiler` 随之 drop 并写出 JSON(`kill -9` 不会落盘)。堆数据可喂给 dhat 查看工具分析分配点;CPU 侧则靠保留的行号表与符号对该二进制做采样分析。发布路径走 `--release` 且不带 `--features dhat-heap`,产物不含 dhat 与信号处理代码。
