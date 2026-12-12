"""Origin-bound UDS sessions, ordered events and concurrent requests.

One physical backend connection carries both logical channels.  The
``player`` / ``provider`` :class:`Channel` views share the socket, the
request-id space and the connection origin, but each owns its ordered
event queue and pump, so a blocked provider handler cannot stall player
events (auto-advance waiting on song_url must not block login events).
"""

import asyncio
import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from itertools import count
import decky
import protocol
from log import log, log_child_event
from diagnostics import safe_command, safe_error

RUNTIME = decky.DECKY_PLUGIN_RUNTIME_DIR
REQUEST_TIMEOUT = 30
SLOW_REQUEST_S = 2.0


@dataclass(frozen=True)
class ConnectionOrigin:
    epoch: int
    provider: str | None


_connection_epochs = count(1)


class Channel:
    """挂在物理连接上的逻辑通道视图:打 target、消费本域事件、通道级回调。

    接口:request / is_current / origin / connected / writer(物理连接投影)/
    on_event / on_missing / on_dead / cancel_active_event / route。
    连接丢失是物理层的事件,回调挂在 Conn.on_lost 上,不在此复制。
    """

    def __init__(self, conn: "Conn", target: str):
        self._conn = conn
        self.target = target  # "player" | "provider"
        self.on_event = None  # ChildEvent(本域)时回调
        self.on_dead = None  # 通道级 timeout(= backend 整体不响应)时回调
        self.on_missing = None  # 发请求时进程不在:先拉起再发(bridge 装)
        self.route: Callable[[], str | None] | None = None  # provider 视图按它选音源
        self._events: asyncio.Queue = asyncio.Queue()  # 本域事件顺序队列(单消费者)
        self._ev_task: asyncio.Task | None = None
        self._active_event: asyncio.Task | None = None

    # -- 物理连接属性投影(监督/选择/浏览重试代码按通道形状读这些) --
    @staticmethod
    def _proxy(attr):
        return property(
            lambda self: getattr(self._conn, attr),
            lambda self, v: setattr(self._conn, attr, v),
        )

    connected = _proxy("connected")
    origin = _proxy("origin")
    writer = _proxy("writer")

    def is_current(self, origin: ConnectionOrigin | None) -> bool:
        return self._conn.is_current(origin)

    def cancel_active_event(self):
        """作废本通道正在处理的事件回调(如切走音源时还在发布的旧事件);消费者继续。"""
        if self._active_event:
            self._active_event.cancel()

    async def request(
        self,
        cmd: str,
        args: dict | None = None,
        *,
        is_current: Callable[[], bool] | None = None,
        provider: str | None = None,
    ) -> protocol.ChildResponse:
        return await self._conn._request(
            self, cmd, args, is_current=is_current, provider=provider
        )

    async def _pump_events(self):
        # 事件单消费者:绝不让 on_event 内联阻塞读循环 —— ended → 自动切歌会向同一
        # 连接发 song_url/load 并等响应,而响应只能由读循环收,内联即自死锁。
        # 独立任务消费还保证本域事件按到达顺序处理(playing/paused 不乱序);
        # 两通道各一个泵,provider 的慢回调堵不住 player 事件。
        while True:
            origin, msg = await self._events.get()
            try:
                if self.on_event and self.is_current(origin):
                    self._active_event = asyncio.create_task(self.on_event(msg, origin))
                    await self._active_event
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
            except Exception:  # Single callback failure must not stop event consumption.
                log("bridge", "own", "error", f"{self.target} event handler failed")
            finally:
                self._active_event = None
                self._events.task_done()

    def _enqueue(self, origin, msg):
        self._events.put_nowait((origin, msg))


class Conn:
    """backend 子进程的 UDS 连接:bridge 作 server,子进程连入。

    物理层统一管:监听会话(每次拉起用独立 backend-EPOCH.sock)、writer/origin
    代次、共享 id 空间与在途请求、按 ev 给通道分发事件、连接级 on_lost 回调。
    """

    def __init__(self):
        self.path = os.path.join(RUNTIME, "backend.sock")
        self.writer: asyncio.StreamWriter | None = None
        self.server: asyncio.AbstractServer | None = None
        self.on_lost = None  # 物理连接真的断了(进程崩溃/被杀)时回调,只触发一次(bridge 装)
        self._channels = {
            "player": Channel(self, "player"),
            "provider": Channel(self, "provider"),
        }
        self.pending: dict[int, asyncio.Future] = {}  # 在途请求:id → Future(响应按 id demux)
        self.connected: asyncio.Event = asyncio.Event()  # 子进程连入后置位
        self._next_id = 0
        self._wlock = asyncio.Lock()  # 只保护写帧原子性;请求周期不再互相排队(修按键排队无响应)
        self.session: ConnectionOrigin | None = None
        self.origin: ConnectionOrigin | None = None

    @property
    def player(self) -> Channel:
        return self._channels["player"]

    @property
    def provider(self) -> Channel:
        return self._channels["provider"]

    def is_current(self, origin: ConnectionOrigin | None) -> bool:
        return origin is not None and self.origin is origin and self.writer is not None

    def end_session(self):
        """Invalidate before teardown can yield; old listener callbacks cannot rebind."""
        self.session = None
        if self.server:
            self.server.close()
        self.disconnect()

    async def listen(self):
        """开一个监听会话:每次用独立 `backend-EPOCH.sock`,让迟迟未退出的旧进程
        无法连入新会话。"""
        self.end_session()
        session = ConnectionOrigin(next(_connection_epochs), None)
        self.session = session
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass
        self.path = os.path.join(RUNTIME, f"backend-{session.epoch}.sock")
        self.server = await asyncio.start_unix_server(
            lambda reader, writer: self._accept(reader, writer, session),
            self.path,
            limit=protocol.MAX_FRAME_BYTES,
        )
        if self.session is not session:
            self.server.close()
        for ch in self._channels.values():
            if ch._ev_task is None:
                ch._ev_task = asyncio.create_task(ch._pump_events())

    async def _accept(self, reader, writer, session: ConnectionOrigin):
        if self.session is not session:
            writer.close()
            return
        if self.writer is not None:
            self.disconnect()
        origin = ConnectionOrigin(next(_connection_epochs), session.provider)
        self.origin = origin
        self.writer = writer
        self.connected.set()
        try:
            await self._read_loop(reader, origin)
        except (ConnectionResetError, OSError):
            # 子进程被 kill / 崩溃时读循环会直接抛。不接住的话异常冒到 asyncio 顶层;
            # 真机上复现过连接状态还停在"已连上"。
            if self.is_current(origin):
                log("bridge", "own", "warn", "backend connection lost")
        finally:
            self.disconnect(writer)

    async def _read_loop(self, reader: asyncio.StreamReader, origin: ConnectionOrigin):
        # 单读循环分流:log 直接落盘;domain 事件按 ev 入各自通道的顺序队列;
        # response 按 id 完成 pending Future。事件处理不占读循环。
        try:
            while line := await reader.readline():  # \n 分帧,同 Decky localsocket.py
                if not self.is_current(origin):
                    return
                if len(line) > protocol.MAX_FRAME_BYTES + 1:
                    log("bridge", "own", "warn", "backend frame exceeded size limit")
                    return
                try:
                    msg = protocol.decode_child_message(json.loads(line))
                except (json.JSONDecodeError, protocol.ProtocolError):
                    log("bridge", "own", "warn", "bad backend message")
                    continue
                if isinstance(msg, protocol.LogEvent):
                    log_child_event("backend", msg)
                elif isinstance(msg, protocol.ChildEvent):
                    self._route_event(origin, msg)
                else:  # ChildResponse:按 id 匹配在途请求;无主(已超时放弃)的迟到响应丢弃
                    fut = self.pending.pop(msg.id, None)
                    if fut and not fut.done():
                        if not msg.ok:
                            msg = protocol.ChildResponse(msg.id, False, {}, safe_error(msg.error))
                        fut.set_result(msg)
                    else:
                        log("bridge", "own", "warn", "backend drop stale response")
        except ValueError:
            if self.is_current(origin):
                log("bridge", "own", "warn", "backend frame exceeded size limit")

    def _route_event(self, origin, msg):
        target = "player" if msg.ev == "player" else "provider" if msg.ev in ("login", "provider") else None
        if target is None:
            log("bridge", "own", "warn", "backend drop unknown event")
            return
        self._channels[target]._enqueue(origin, msg)

    def disconnect(self, writer: asyncio.StreamWriter | None = None):
        """连接断开:清干净状态,好让下一次 spawn 能重新连进来。在途请求立刻失败。

        `writer` = 发起断开的那条连接;省略表示无条件拆(close 走这条)。同一监听器内
        重连,或旧监听器回调延迟结束时,旧连接的 EOF 仍可能晚于新连接接入。此时
        self.writer 已指向新连接,无条件拆会把健康连接判死并失败它的在途请求 ——
        writer 身份检查保证迟到的旧 EOF 不拆新连接。连接丢失是物理层事件:
        on_lost 只在连接级触发一次(bridge 挂在上面记播放断点并作废 Selection)。
        """
        if writer is not None and self.writer is not writer:
            return
        old_writer = self.writer
        self.origin = None
        for ch in self._channels.values():
            if ch._active_event:
                ch._active_event.cancel()
        if old_writer:
            old_writer.close()
        self.connected.clear()
        self.writer = None
        for fut in list(self.pending.values()):
            if not fut.done():
                fut.set_exception(ConnectionResetError("backend gone"))
        self.pending.clear()
        if self.on_lost:
            self.on_lost()

    async def _request(self, channel, cmd, args=None, *, is_current=None, provider=None):
        # 协议 v2 的并发 demux:id 空间两通道共享,多请求可同时在途(见
        # docs/design/protocol.md)。写锁只保护一帧,慢请求不占住整个请求周期;
        # 事件顺序消费见 Channel._pump_events。
        self._next_id += 1
        rid = self._next_id
        if self.writer is None and channel.on_missing:
            # 子进程不在了:先给它一次拉起的机会再发。两通道的 on_missing 都汇到
            # _ensure_backend(provider 通道再做选源+凭证引导),见 supervision。
            await channel.on_missing()
        if is_current is not None and not is_current():
            raise asyncio.CancelledError
        if self.writer is None:  # 子进程已经没了(见 disconnect),别等满 30s 再说
            return protocol.ChildResponse(rid, False, {}, protocol.ErrorBody("timeout", "timeout"))
        # 显式 provider 只用于发给非当前音源的收尾命令(如切走时取消其扫码登录);
        # player 通道不带 provider 路由字段。
        route = None
        if channel.target == "provider":
            route = provider if provider is not None else (channel.route() if channel.route else None)
        payload = json.dumps(protocol.request(rid, cmd, args, route, target=channel.target)).encode()
        if len(payload) > protocol.MAX_FRAME_BYTES:
            return protocol.ChildResponse(
                rid, False, {}, protocol.ErrorBody("invalid_request", "frame too large")
            )
        return await self._send_request(channel, rid, cmd, payload, is_current)

    async def _send_request(self, channel, rid, cmd, payload, is_current):
        """Own one transport lifetime from guarded write through timeout/cleanup."""
        writer, origin = self.writer, self.origin
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self.pending[rid] = fut
        t0 = time.monotonic()
        try:
            async with self._wlock:  # 写帧原子,防并发写乱行
                if is_current is not None and not is_current():
                    raise asyncio.CancelledError
                if self.writer is not writer or self.origin is not origin:
                    raise ConnectionResetError
                writer.write(payload + b"\n")
                await writer.drain()
            resp = await asyncio.wait_for(fut, REQUEST_TIMEOUT)
            if self.writer is not writer or self.origin is not origin:
                raise ConnectionResetError
            self._log_timing(channel.target, cmd, time.monotonic() - t0)
            return resp
        except asyncio.TimeoutError:
            if is_current is not None and not is_current():
                raise asyncio.CancelledError
            if self.writer is not writer or self.origin is not origin:
                return protocol.ChildResponse(
                    rid, False, {}, protocol.ErrorBody("timeout", "timeout")
                )
            # 通道级 timeout 的含义就是「backend 整体不响应」(任一通道超时都算)。
            # 这种状态不会自己好转(issue #44 的 100% CPU 自旋),所以判死:杀进程,
            # 让下一条命令重开一个,而不是把后面每个操作都拖 30s。
            log("bridge", "own", "error", f"{channel.target} request timeout: {safe_command(cmd)}")
            if channel.on_dead:
                channel.on_dead()
            return protocol.ChildResponse(rid, False, {}, protocol.ErrorBody("timeout", "timeout"))
        except (ConnectionResetError, OSError):
            # 等待期间子进程没了(disconnect 会把在途 future 全部置失败)
            log("bridge", "own", "warn", f"{channel.target} died mid-request: {safe_command(cmd)}")
            return protocol.ChildResponse(rid, False, {}, protocol.ErrorBody("timeout", "timeout"))
        finally:
            self.pending.pop(rid, None)
            if fut.done() and not fut.cancelled():
                fut.exception()  # A disconnect can fail the future while its write lock is still held.

    def _log_timing(self, target: str, cmd: str, secs: float):
        """请求耗时。debug 记全部(仅 dev 可见);超过阈值升 warn —— release 只有 INFO 以上,
        没这条的话用户报「插件变慢」时日志里一点线索都没有(见 issue #44 的排查)。
        阈值 2s:正常命令 p95 在 0.4s 量级,2s 已经是肉眼可感的卡顿。"""
        ms = secs * 1000
        if secs >= SLOW_REQUEST_S:
            log(
                "bridge",
                "own",
                "warn",
                f"slow {target} request: {safe_command(cmd)} took {ms:.0f}ms",
            )
        else:
            log("bridge", "own", "debug", f"{target} {safe_command(cmd)} {ms:.0f}ms")

    async def close(self):
        writer, server = self.writer, self.server
        self.end_session()
        tasks = [ch._ev_task for ch in self._channels.values() if ch._ev_task]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for ch in self._channels.values():
            ch._ev_task = None
        if writer:
            try:
                await writer.wait_closed()
            except (ConnectionResetError, OSError):
                pass
        if server:
            await server.wait_closed()
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass
