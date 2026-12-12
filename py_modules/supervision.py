"""backend startup, reconnection and credential bootstrap lifetimes."""

import asyncio
from dataclasses import dataclass
import decky
import child_process
import music_settings
from ipc import ConnectionOrigin
from log import log

PLAYER_CONNECT_TIMEOUT = 5
BACKEND_CONNECT_TIMEOUT = 10


@dataclass(frozen=True, eq=False)
class Selection:
    """当前音源的一次生命期:按身份比较。切换音源或 backend 重连都会换新令牌。"""

    provider: str
    connection: ConnectionOrigin  # 选中时所在的 backend 连接


class Supervision:
    def _backend_connection_lost(self):
        """backend 连接断了 = 进程崩了/被杀(正常路径下它与 bridge 同生共死)。

        连接级回调只有这一份:先作废 Selection(跨旧连接的在途流程自然失效),再告诉
        playback 记下中断处并把 _loaded 置 False,否则之后每次 resume 都只是朝一个
        不存在的进程发命令。真正的重启不在这里做:下一条命令会经通道 on_missing →
        _ensure_backend 拉起。主动 unload 会先摘钩子,不会走到这里。
        """
        self.selection = None
        try:
            event = self.playback.player_gone()
            if event is not None:
                self._track_task(decky.emit("player", event))
        except Exception:  # A disconnect callback must not escape to the event loop.
            log("bridge", "own", "error", "player_gone handler failed")

    async def _player_missing(self):
        """player 通道发现 backend 不在:先拉起同一进程(锁/重开逻辑只此一份)。"""
        await self._ensure_backend()

    async def _ensure_backend(self):
        """幂等:确保 backend 进程在跑且已连上;刚拉起的进程同步一次音量。

        串行化只罩"检查+拉起";音量同步放在锁**外**:它要走 player 通道 request,
        而 request 在 writer 为空时会回调 on_missing(最终回到本方法)—— 锁内同步
        撞上它还没连上就是自己等自己(asyncio.Lock 不可重入)。并发的 player+provider
        两路 on_missing 在这里只会拉起一个进程:后到者在锁内看到已连上直接返回。
        已在跑时不重发音量同步:那是新进程才需要的(默认满音量),常态重连不重复下发。
        """
        spawned = False
        async with self.backend_lock:
            alive = self.backend_proc is not None and self.backend_proc.returncode is None
            if alive and self.backend.connected.is_set():
                return True
            had_proc = self.backend_proc is not None
            child_process.stop_child(
                self.backend_proc, hard=True
            )  # 可能是卡死而非退出,别指望体面退出
            self.backend_proc = None
            self.backend.connected.clear()
            if had_proc:
                log("bridge", "own", "warn", "backend gone, respawning")
            spawned = await self._spawn_backend()
        if spawned:
            await self._sync_player_volume()
        return spawned

    async def _sync_player_volume(self):
        """把 bridge 持久化的音量同步给刚起来的 backend(player 通道)。

        backend 自己的默认是满音量(audio.rs 的 `let mut volume: f32 = 1.0`),而 bridge
        只在用户拖动音量和 clear_data 时才下发 volume 命令 —— 启动路径上从来不发。于是
        重启后 get_playback 把持久化值(如 0.4)回灌给 UI,滑块显示 40%,实际却在
        100% 出声,MPRIS 的 Volume 属性也跟着偏;用户得手动动一下滑块才对上。

        等连接就绪有上限:连不进来是 backend 自己的问题,不该把启动流程挂在这儿。
        """
        if self.player_failed:
            return
        try:
            await asyncio.wait_for(self.player.connected.wait(), PLAYER_CONNECT_TIMEOUT)
        except asyncio.TimeoutError:
            log("bridge", "own", "warn", "backend not connected in time; volume left at its default")
            return
        vol = self.settings.get("volume", 0.8)
        await self.player.request("volume", {"val": vol})

    async def _spawn_backend(self) -> bool:
        """拉起 backend 并等它连入;失败时两个域各报稳定错误码并返回 False。

        UI 契约不变:player 域报 player_start_failed 并置 player_failed 回灌兜底,
        provider 域报 provider_start_failed / provider_start_timeout 并记
        provider_error 供 get_provider 回灌(#38)—— 两域同进程起落,故同时报。
        deploy 时缺二进制(remote_binary 下载失败)不裸炸启动流程。
        """
        child_process.stop_child(self.backend_proc)
        self.backend_proc = None
        await self.backend.listen()
        session = self.backend.session
        try:
            proc = await child_process.spawn(
                "backend", child_process.BIN("backend"), "--socket", self.backend.path
            )
        except OSError:
            await self._backend_start_error(session, "provider_start_failed")
            return False
        if self.backend.session is not session:
            child_process.stop_child(proc)
            return False
        self.backend_proc = proc
        try:
            await asyncio.wait_for(self.backend.connected.wait(), timeout=BACKEND_CONNECT_TIMEOUT)
        except asyncio.TimeoutError:
            await self._backend_start_error(session, "provider_start_timeout")
            return False
        if self.backend.session is not session:
            return False
        self.player_failed = False
        self.provider_error = None
        return True

    async def _backend_start_error(self, session: ConnectionOrigin, provider_code: str):
        if self.backend.session is not session:
            return
        self.player_failed = True
        self.provider_error = provider_code
        log("bridge", "own", "error", f"backend player_start_failed / {provider_code}")
        await decky.emit(
            "player",
            {
                "ev": "player",
                "type": "error",
                "data": {"code": "player_start_failed", "message": "player_start_failed"},
            },
        )
        await decky.emit(
            "provider",
            {
                "ev": "provider",
                "type": "error",
                "data": {"code": provider_code, "message": provider_code},
            },
        )

    def _backend_unresponsive(self):
        """任一通道判死:backend 整体不响应,直接杀掉,下一条命令经 _ensure_backend 重开。

        通道级 timeout 意味着整个进程没反应,而这种状态观测到两次都不会自愈 ——
        issue #44 那次是 100% CPU 自旋,不杀的话之后每个操作都得先赔 30s。
        end_session 先拆连接:在途请求立刻失败,连接级 on_lost 记断点并作废
        Selection(正在播放的音乐会中断,由下一条命令/用户恢复)。SIGKILL 而非
        SIGTERM:卡死的进程未必还能体面退出。杀完不立刻重开,省一次无谓 spawn。
        """
        if self.backend_proc is None or self.backend_proc.returncode is not None:
            return  # 已经在换了 / 已经没了:并发超时时这里会被连着调用好几次
        self.backend.end_session()
        log("bridge", "own", "warn", "backend unresponsive, killing it for respawn")
        child_process.stop_child(self.backend_proc, hard=True)
        self.backend_proc = None

    async def _provider_missing(self):
        """provider 请求发现 backend 不在时先拉起(含播放链路的 song_url / 自动切歌)。

        已在拉起 / 引导中(provider_lock 被占)时不重入:引导自身也会发请求,锁内再等
        锁就是自死锁;这种情况下本次请求按通道不可用返回,由调用方错误分类处理。
        """
        if self.provider_lock.locked():
            return
        await self._ensure_provider(self.settings.get("provider"))

    def _selected(self) -> "Selection | None":
        """当前音源令牌;backend 未连上或令牌所在连接已失效时为 None。"""
        sel = self.selection
        if sel is None or not self.provider.is_current(sel.connection):
            return None
        return sel

    def _is_selected(self, sel: "Selection | None") -> bool:
        return sel is not None and sel is self.selection and self.provider.is_current(sel.connection)

    async def _ensure_provider(self, which: str | None):
        """确保 backend 在跑、已连上,且当前音源已选中并完成凭证引导。

        切换音源只换令牌(不再换进程);进程崩溃 / 被判死后的重连也会换令牌并重新引导,
        让跨越旧连接的在途流程(登出、凭证刷新、红心种子)自然作废。进程本身的拉起
        汇到 _ensure_backend(单独一把锁),本方法只管"选源+引导"那一段串行区。
        """
        music_settings.require_provider(which)
        async with self.provider_lock:
            if which != self.settings.get("provider"):
                return
            if which is None:
                self._select(None)
                return
            alive = self.backend_proc is not None and self.backend_proc.returncode is None
            if not (alive and self.backend.connected.is_set()) and not await self._ensure_backend():
                return
            sel = self.selection
            if sel is not None and sel.provider == which and self.provider.is_current(sel.connection):
                return
            self._select(which)
            await self._bootstrap_provider(self.selection)

    def _select(self, which: str | None):
        """换音源令牌;切走的旧音源若有在跑的扫码登录,让它在 backend 内收尾。"""
        old = self.selection
        origin = self.provider.origin
        self.selection = Selection(which, origin) if which and origin else None
        if old is not None and old.provider != which:
            self.provider.cancel_active_event()
            if self.provider.is_current(origin):
                self._track_task(self._cancel_login(old.provider))

    async def _cancel_login(self, which: str):
        try:
            await self.provider.request("cancel_login", provider=which)
        except Exception:  # Best-effort cleanup must not escape the task.
            log("bridge", "own", "debug", "cancel_login skipped")

    async def _bootstrap_provider(self, sel: "Selection | None"):
        if not self._is_selected(sel):
            return
        self.provider_error = None
        cred = (self.settings.get("accounts") or {}).get(sel.provider)
        if cred:
            r = await self.provider.request("set_credential", {"cred": cred})
            if not self._is_selected(sel):
                return
            new_cred = r.data.get("refreshed") if r.ok else None
            if new_cred:
                self.settings.setdefault("accounts", {})[sel.provider] = new_cred
                music_settings.save_settings(self.settings)
                log("bridge", "own", "info", f"{sel.provider} credential auto-refreshed, persisted")
            self._kick_seed_liked()

    async def _stop_process(self, proc):
        child_process.stop_child(proc)
        if proc is None or proc.returncode is not None or not hasattr(proc, "wait"):
            return
        try:
            await asyncio.wait_for(proc.wait(), timeout=2)
        except asyncio.TimeoutError:
            log("bridge", "own", "warn", "child did not stop gracefully, killing")
            child_process.stop_child(proc, hard=True)
            await proc.wait()
