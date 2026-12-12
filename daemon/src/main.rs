//! backend:单一常驻二进制,同时承载播放(player 组件)与音源(provider 组件)。
//!
//! 入口:`backend --socket <path>`,连入 bridge 的 UDS 并常驻。
//! 主线程(current_thread runtime)只做读帧、按 `target` 分发、单一写出;
//! player / provider 各跑在自己的 OS 线程 + current_thread runtime 上,
//! 互不阻塞。任一组件线程结束(含 panic 冒到线程顶层)→ 整个进程非零退出,
//! 由 bridge 重新拉起。

use std::future::Future;
use std::pin::Pin;
use std::process::ExitCode;
use std::thread::JoinHandle;

use tokio::io::{AsyncWriteExt, BufReader};
use tokio::net::UnixStream;
use tokio::sync::{mpsc, oneshot};
use wire::{log_json, ErrorCode, LogLevel};

/// 主线程(读帧·分发·单写出)的 nice 值:与 player 同级,低于前台游戏。
const MAIN_NICENESS: i32 = 5;
/// player 的 nice 值:比 provider 高(要按时喂音频),但仍低于前台游戏。
const PLAYER_NICENESS: i32 = 5;
/// provider 的 nice 值:只做网络查询,游戏或播放争 CPU 时它最该让路。
const PROVIDER_NICENESS: i32 = 10;

/// 性能分析构建(opt-in,默认关闭,release 永不启用):
/// `cargo build --profile profiling -p backend --features dhat-heap`。
/// 启用 `dhat-heap` 后,dhat 作 global allocator,在 `main` 起始创建
/// `Profiler`;`main` 正常返回时它 drop 并写出 JSON,路径由环境变量
/// `DECKY_MUSIC_DHAT_OUT` 给出(默认 `/tmp/backend-dhat.json`)。
/// bridge 关闭 socket(EOF)、收到 SIGTERM 或 SIGUSR1 都会让主循环返回、
/// `main` 随即返回从而落盘;组件线程可能仍在跑,不影响写出。
/// 构建的 Docker 形式与完整说明见 `docs/design/performance.md` 的
/// 「性能分析构建」一节。
#[cfg(feature = "dhat-heap")]
#[global_allocator]
static ALLOC: dhat::Alloc = dhat::Alloc;

fn main() -> ExitCode {
    // 必须在任何可观分配(运行时、线程、dhat Profiler)之前:先关 THP 合并,
    // 否则 khugepaged 会把后来 malloc_trim 还回的堆空洞再折叠回 RSS(见性能设计)。
    wire::disable_huge_pages();
    // 须在 `main` 起始创建并活到函数返回:drop 时才写出 dhat JSON。
    #[cfg(feature = "dhat-heap")]
    let _profiler = dhat::Profiler::builder()
        .file_name(
            std::env::var("DECKY_MUSIC_DHAT_OUT")
                .unwrap_or_else(|_| "/tmp/backend-dhat.json".to_owned()),
        )
        .build();
    wire::lower_priority(MAIN_NICENESS);
    let Some(socket) = arg("--socket") else {
        eprintln!("backend --socket <path> required");
        return ExitCode::FAILURE;
    };
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build();
    let Ok(runtime) = runtime else {
        eprintln!("backend runtime failed");
        return ExitCode::FAILURE;
    };
    match runtime.block_on(run(socket)) {
        Ok(()) => ExitCode::SUCCESS,
        Err(_) => {
            eprintln!("backend transport failed");
            ExitCode::FAILURE
        }
    }
}

/// 收到 SIGTERM 或 SIGUSR1 时完成,令主循环正常返回(仅 dhat 构建注册信号处理,
/// 使编排方可发信号触发 profiler 落盘);普通构建返回永不完成的 future,主循环行为不变。
#[cfg(feature = "dhat-heap")]
fn shutdown_future() -> Pin<Box<dyn Future<Output = ()> + Send>> {
    use tokio::signal::unix::{signal, SignalKind};
    let mut term = signal(SignalKind::terminate()).ok();
    let mut usr1 = signal(SignalKind::user_defined1()).ok();
    Box::pin(async move {
        match (&mut term, &mut usr1) {
            (Some(term), Some(usr1)) => {
                tokio::select! {
                    _ = term.recv() => {}
                    _ = usr1.recv() => {}
                }
            }
            (Some(term), None) => {
                term.recv().await;
            }
            (None, Some(usr1)) => {
                usr1.recv().await;
            }
            (None, None) => std::future::pending::<()>().await,
        }
    })
}

#[cfg(not(feature = "dhat-heap"))]
fn shutdown_future() -> Pin<Box<dyn Future<Output = ()> + Send>> {
    Box::pin(std::future::pending())
}

async fn run(socket: String) -> Result<(), Box<dyn std::error::Error>> {
    let stream = UnixStream::connect(&socket).await?;
    let (rd, wr) = stream.into_split();
    let mut reader = BufReader::new(rd);
    let mut frame = Vec::new();

    // 单一写出:两组件的响应/事件/日志都汇到这里串行写 socket,避免并发写乱帧。
    let (out_tx, out_rx) = mpsc::unbounded_channel::<String>();
    spawn_writer(wr, out_rx);

    let (player_tx, player_rx) = mpsc::unbounded_channel::<wire::Request>();
    let (provider_tx, provider_rx) = mpsc::unbounded_channel::<wire::Request>();
    let (mut player_done, _player_thread) = spawn_component(
        "player",
        PLAYER_NICENESS,
        player::serve(player_rx, out_tx.clone()),
    )?;
    let (mut provider_done, _provider_thread) = spawn_component(
        "provider",
        PROVIDER_NICENESS,
        provider::serve(provider_rx, out_tx.clone()),
    )?;

    // 仅 dhat 构建会因 SIGTERM / SIGUSR1 完成:break 出循环、`main` 正常返回,
    // profiler 随之 drop 落盘;普通构建永不完成,与原有 EOF 返回路径一致。
    let mut shutdown = shutdown_future();

    loop {
        tokio::select! {
            biased;
            _ = &mut player_done => return Err("player component exited".into()),
            _ = &mut provider_done => return Err("provider component exited".into()),
            _ = &mut shutdown => break,
            next = wire::read_frame(&mut reader, &mut frame) => {
                let Some(line) = next? else { break };
                if !handle_frame(&line, &player_tx, &provider_tx, &out_tx) {
                    return Err("component channel closed".into());
                }
            }
        }
    }
    Ok(())
}

/// 解析一帧并分发。解析失败拿不到 id → 记 warn 并丢弃(协议规则),返回 true 继续读;
/// 组件通道已关返回 false,调用方以非零退出。
fn handle_frame(
    line: &str,
    player: &mpsc::UnboundedSender<wire::Request>,
    provider: &mpsc::UnboundedSender<wire::Request>,
    out: &mpsc::UnboundedSender<String>,
) -> bool {
    match wire::parse_request(line) {
        Ok(req) => dispatch(req, player, provider, out),
        Err(_) => {
            let _ = out.send(log_json(
                LogLevel::Warn,
                "protocol",
                "invalid request frame",
            ));
            true
        }
    }
}

/// 按顶层 `target` 分发;缺失 / 未知一律 invalid_request(带 id),不回显输入。
/// 返回 false 表示目标组件通道已关(组件已退出)。
fn dispatch(
    req: wire::Request,
    player: &mpsc::UnboundedSender<wire::Request>,
    provider: &mpsc::UnboundedSender<wire::Request>,
    out: &mpsc::UnboundedSender<String>,
) -> bool {
    match req.target.as_deref() {
        Some("player") => player.send(req).is_ok(),
        Some("provider") => provider.send(req).is_ok(),
        _ => {
            let _ = out.send(wire::err(
                req.id,
                ErrorCode::InvalidRequest,
                "invalid_request",
            ));
            true
        }
    }
}

/// 在独立 OS 线程上跑组件:设日志来源、降优先级、建自己的 current_thread runtime。
/// 组件返回后经 oneshot 通知主线程;线程 panic 时 oneshot 直接关闭,同样被主线程察觉。
/// 线程命名为组件名,"player"/"provider" 在 /proc/<pid>/task 可直接识别。
fn spawn_component<F>(
    source: &'static str,
    niceness: i32,
    future: F,
) -> std::io::Result<(oneshot::Receiver<()>, JoinHandle<()>)>
where
    F: Future<Output = ()> + Send + 'static,
{
    let (done_tx, done_rx) = oneshot::channel();
    let handle = std::thread::Builder::new()
        .name(source.to_owned())
        .spawn(move || {
            wire::set_log_source(source);
            wire::lower_priority(niceness);
            let runtime = tokio::runtime::Builder::new_current_thread()
                .enable_all()
                .build()
                .expect("component runtime failed");
            runtime.block_on(future);
            let _ = done_tx.send(());
        })?;
    Ok((done_rx, handle))
}

/// 单一写出任务:按行写 socket;帧超限或写失败即停(连接不可用,主循环随之退出)。
fn spawn_writer(
    mut wr: tokio::net::unix::OwnedWriteHalf,
    mut messages: mpsc::UnboundedReceiver<String>,
) {
    tokio::spawn(async move {
        while let Some(line) = messages.recv().await {
            if line.len() > wire::MAX_FRAME_BYTES
                || wr.write_all(line.as_bytes()).await.is_err()
                || wr.write_all(b"\n").await.is_err()
                || wr.flush().await.is_err()
            {
                break;
            }
        }
    });
}

fn arg(flag: &str) -> Option<String> {
    std::env::args().skip_while(|a| a != flag).nth(1)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::Value;

    type Channels = (
        mpsc::UnboundedSender<wire::Request>,
        mpsc::UnboundedReceiver<wire::Request>,
        mpsc::UnboundedSender<wire::Request>,
        mpsc::UnboundedReceiver<wire::Request>,
        mpsc::UnboundedSender<String>,
        mpsc::UnboundedReceiver<String>,
    );

    fn setup() -> Channels {
        let (player_tx, player_rx) = mpsc::unbounded_channel();
        let (provider_tx, provider_rx) = mpsc::unbounded_channel();
        let (out_tx, out_rx) = mpsc::unbounded_channel();
        (
            player_tx,
            player_rx,
            provider_tx,
            provider_rx,
            out_tx,
            out_rx,
        )
    }

    fn request(line: &str) -> wire::Request {
        wire::parse_request(line).unwrap()
    }

    #[test]
    fn player_target_routes_only_to_player() {
        let (player_tx, mut player_rx, provider_tx, mut provider_rx, out_tx, mut out_rx) = setup();
        let ok = dispatch(
            request(r#"{"id":1,"target":"player","cmd":"pause","args":{}}"#),
            &player_tx,
            &provider_tx,
            &out_tx,
        );

        assert!(ok);
        assert_eq!(player_rx.try_recv().unwrap().id, 1);
        assert!(provider_rx.try_recv().is_err());
        assert!(out_rx.try_recv().is_err());
    }

    #[test]
    fn provider_target_routes_only_to_provider() {
        let (player_tx, mut player_rx, provider_tx, mut provider_rx, out_tx, mut out_rx) = setup();
        let ok = dispatch(
            request(r#"{"id":2,"target":"provider","provider":"qq","cmd":"lyric","args":{}}"#),
            &player_tx,
            &provider_tx,
            &out_tx,
        );

        assert!(ok);
        assert_eq!(provider_rx.try_recv().unwrap().id, 2);
        assert!(player_rx.try_recv().is_err());
        assert!(out_rx.try_recv().is_err());
    }

    #[test]
    fn missing_target_replies_invalid_request() {
        let (player_tx, mut player_rx, provider_tx, mut provider_rx, out_tx, mut out_rx) = setup();
        let ok = dispatch(
            request(r#"{"id":9,"cmd":"pause","args":{}}"#),
            &player_tx,
            &provider_tx,
            &out_tx,
        );

        assert!(ok);
        assert_invalid(&mut out_rx, 9);
        assert!(player_rx.try_recv().is_err());
        assert!(provider_rx.try_recv().is_err());
    }

    #[test]
    fn unknown_target_replies_invalid_request() {
        let (player_tx, mut player_rx, provider_tx, mut provider_rx, out_tx, mut out_rx) = setup();
        let ok = dispatch(
            request(r#"{"id":10,"target":"bogus","cmd":"pause","args":{}}"#),
            &player_tx,
            &provider_tx,
            &out_tx,
        );

        assert!(ok);
        assert_invalid(&mut out_rx, 10);
        assert!(player_rx.try_recv().is_err());
        assert!(provider_rx.try_recv().is_err());
    }

    fn assert_invalid(out_rx: &mut mpsc::UnboundedReceiver<String>, id: u64) {
        let v: Value = serde_json::from_str(&out_rx.try_recv().unwrap()).unwrap();
        assert_eq!(
            v,
            serde_json::json!({
                "id": id,
                "ok": false,
                "error": {"code": "invalid_request", "message": "invalid_request"}
            })
        );
    }
}
