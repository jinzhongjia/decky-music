"""Decky bridge facade composing IPC, supervision and RPC responsibilities."""

import asyncio
import music_settings
from ipc import Conn
from log import DEV, clear_logs, log, log_dir_size
from playback import Playback
from supervision import Supervision
from provider_rpc import ProviderRPC
from playback_rpc import PlaybackRPC

VOLUME_PERSIST_DELAY = 0.15


class Bridge(Supervision, ProviderRPC, PlaybackRPC):
    def __init__(self):
        # 红心记忆:启动/登录后由 _kick_seed_liked 从服务器种全量,like 动作增量维护;
        # 切 provider 清空(两家 id 体系不通用)。
        self.liked_ids: set[str] = set()
        self._tasks: set[asyncio.Task] = set()
        self._volume_persist_task: asyncio.Task | None = None
        self._provider_change_gen = 0
        # 当前音源令牌(Selection):backend 内切换音源只换令牌、不换进程
        self.selection = None
        self.backend_proc: asyncio.subprocess.Process | None = None
        self.player_failed = False
        self.provider_error = None

    async def start(self):
        self.settings = music_settings.load_settings()
        # 一个物理连接 + 两个通道视图(player/provider)。
        self.backend = Conn()
        self.player = self.backend.player
        self.provider = self.backend.provider
        self.backend_proc = None
        self.provider.route = lambda: self.selection.provider if self.selection else None
        self.provider_lock = asyncio.Lock()  # 串行化选源+凭证引导
        self.backend_lock = asyncio.Lock()  # 串行化拉起 backend,保证幂等不重复 spawn
        self.provider_error = (
            None  # provider 启动失败 code,get_provider 回灌(emit 易在前端未连时丢,#38)
        )
        self.playback = Playback(  # 播放 + 队列编排
            self.player,
            self.provider,
            self.settings.get("play_mode", "list_loop"),
            persist=self._persist_queue,
            radio_fetcher=self._radio_fetch,
            auth_retry=self._refresh_credential,
            quality=lambda: self.settings.get("quality", music_settings.DEFAULT_QUALITY),
        )
        # 恢复上次的普通队列(只存了 id 类字段;不自动开播,见 docs/design/queue.md §1.1)
        self.playback.restore(self.settings.get("queue"))
        self.player.on_event = self._on_player_event
        self.provider.on_event = self._on_provider_event
        # 任一通道判死都杀同一 backend;两通道 on_missing 都汇到 _ensure_backend
        # (provider 通道再做选源+凭证引导);连接丢失是连接级事件,挂一份处理
        # (记断点 + 作废 Selection)。
        self.player.on_dead = self._backend_unresponsive
        self.provider.on_dead = self._backend_unresponsive
        self.player.on_missing = self._player_missing  # 崩了之后下一条命令把它拉回来
        self.provider.on_missing = self._provider_missing  # 同上:含播放链路的 song_url
        self.backend.on_lost = self._backend_connection_lost
        log("bridge", "own", "info", f"started (dev={DEV})")
        # backend 常驻:启动时即 spawn+等连入+同步音量(注入 XDG_RUNTIME_DIR);失败态
        # player_failed/provider_error 由 spawn 路径置位并 emit,回灌兜底(#38)。
        self.player_failed = False
        await self._ensure_backend()
        # 预设了音源就在加载时后台选中并引导(不阻塞启动),省去 UI 首次
        # get_provider 的选源+连接延迟,避免面板闪一下"选源"再跳账号态。
        if self.settings.get("provider"):
            self._track_task(self._ensure_provider(self.settings["provider"]))
        self._track_task(self._credential_refresh_loop())

    def _track_task(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _schedule_volume_persist(self):
        task = self._volume_persist_task
        if task and not task.done():
            task.cancel()
        self._volume_persist_task = self._track_task(self._persist_volume_later())

    async def _persist_volume_later(self):
        try:
            await asyncio.sleep(VOLUME_PERSIST_DELAY)
            music_settings.save_settings(self.settings)
        finally:
            if self._volume_persist_task is asyncio.current_task():
                self._volume_persist_task = None

    async def _flush_volume_persist(self):
        task = self._volume_persist_task
        if task is None:
            return
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            music_settings.save_settings(self.settings)
        self._volume_persist_task = None

    def _persist_queue(self, items: list, index: int):
        # 队列落盘:id 类字段 + 展示字段(恢复后浮层/徽章直接是真名字真封面),
        # 白名单键,绝不存解析出的播放 URL(限时 vkey)
        self.settings["queue"] = music_settings.normalize_queue({"items": items, "index": index})
        self.settings["queue_mode"] = "normal"
        music_settings.save_settings(self.settings)

    async def clear_cache(self) -> int:
        # 本机无独立缓存,"缓存"即日志目录;返回清理后剩余字节供 UI 回填
        return clear_logs()

    async def get_cache_size(self) -> int:
        return log_dir_size()

    async def clear_data(self) -> None:
        """恢复出厂:登出当前源 → 停播清队列 → settings 归默认并落盘。
        不碰 bin/(那是程序不是数据,删了不可恢复)。凭证/URL 不进日志(红线)。"""
        sel = self._selected()
        if sel is not None:
            try:  # best-effort:登出当前源,并清掉 provider 进程内两个音源的凭证
                await self.provider.request("logout")
                for which in ("qq", "ncm"):
                    if self._is_selected(sel):
                        await self.provider.request(
                            "set_credential", {"cred": None}, provider=which
                        )
            except Exception:
                log("bridge", "own", "warn", "clear_data logout skipped")
        self._select(None)
        try:  # 停 player + 清队列(会落盘,随后被覆盖);player 未连时 stop 会抛,不能挡住数据清除
            await self.playback.queue_clear()
        except Exception:
            log("bridge", "own", "warn", "clear_data queue_clear skipped")
        self.liked_ids.clear()
        self.settings = {
            "version": 1,
            "provider": None,
            "volume": 0.8,
            "play_mode": "list_loop",
            "quality": music_settings.DEFAULT_QUALITY,
        }
        self.playback.set_play_mode("list_loop")
        try:
            await self.player.request("volume", {"val": 0.8})  # 同步 player 音量到默认
        except Exception:
            pass
        music_settings.save_settings(self.settings)
        log("bridge", "own", "info", "user data cleared")

    async def unload(self):
        log("bridge", "own", "info", "unload: closing subprocess and socket")
        # 主动下线不是崩溃:摘掉自愈钩子,免得 close() 引发的断连被当成 backend 猝死,
        # 白记一次中断处、甚至在拆进程的路上又把它拉起来。
        self.backend.on_lost = None
        self.player.on_missing = None
        self.provider.on_missing = None
        self.backend.end_session()
        await self._flush_volume_persist()
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        await self._stop_process(self.backend_proc)
        self.backend_proc = None
        await self.backend.close()
