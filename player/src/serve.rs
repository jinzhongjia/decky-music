use std::sync::{mpsc, Arc};

use tokio::sync::mpsc as tmpsc;

use crate::audio::{audio_thread, AudioCmd, AudioEv};
use crate::loading::Loads;
use crate::mpris;
use crate::protocol::{self, ErrorCode};
use crate::protocol::{log_json, LogLevel};

/// player 组件主循环:从 backend 收命令,响应/事件经 out 发回 backend 的单一写出。
/// 通道关闭(backend 退出)时失效当前加载并停音频线程后返回。
pub async fn serve(
    mut rx: tmpsc::UnboundedReceiver<protocol::Request>,
    out_tx: tmpsc::UnboundedSender<String>,
) {
    // 音频线程 + 两条 channel:cmd(tokio→audio,std mpsc)、event(audio→tokio,tokio mpsc)。
    // audio 侧保留 sender，rodio source 完成/消耗进度通过同一命令队列唤醒它。
    let (cmd_tx, cmd_rx) = mpsc::channel::<AudioCmd>();
    let (ev_tx, ev_rx) = tmpsc::unbounded_channel::<(u64, AudioEv)>();
    let mut loads = Loads::new();
    let load_state = Arc::clone(&loads.state);
    let audio_cmd_tx = cmd_tx.clone();
    std::thread::spawn(move || audio_thread(cmd_rx, audio_cmd_tx, ev_tx, load_state));

    // MPRIS2:连 session bus 暴露 now-playing + 控制。失败降级 None(记 warn),绝不阻塞出声。
    let mpris = mpris::start(out_tx.clone()).await;
    spawn_event_pump(
        ev_rx,
        mpris.clone(),
        Arc::clone(&loads.state),
        out_tx.clone(),
    );

    let debug = std::env::var("DECKY_MUSIC_DEBUG").is_ok(); // release 下不发 debug 日志
    while let Some(req) = rx.recv().await {
        if debug {
            let _ = out_tx.send(log_json(LogLevel::Debug, "cmd", debug_command(&req.cmd)));
        }
        run_command(&mut loads, &cmd_tx, &mpris, &out_tx, req).await;
    }
    loads.invalidate(&out_tx).await;
    let _ = cmd_tx.send(AudioCmd::Stop);
}

fn debug_command(cmd: &str) -> &str {
    match cmd {
        "load" | "meta" | "pause" | "resume" | "stop" | "volume" | "seek" => cmd,
        _ => "unknown",
    }
}

/// 一条命令的分发:load 后台化、meta 只碰 MPRIS、stop 先失效加载,其余直达音频线程。
async fn run_command(
    loads: &mut Loads,
    cmd_tx: &mpsc::Sender<AudioCmd>,
    mpris: &Option<Arc<mpris::MprisServer>>,
    out_tx: &tmpsc::UnboundedSender<String>,
    req: protocol::Request,
) {
    // load 后台化:慢 CDN 打开(可 20s+)不阻塞命令循环,pause/next/新 load 即时处理
    if req.cmd == "load" {
        loads.start(cmd_tx, out_tx, req).await;
        return;
    }
    if req.cmd == "meta" {
        let resp = match protocol::parse_args::<protocol::MetaArgs>(&req) {
            Ok(a) => {
                if let Some(m) = mpris {
                    mpris::apply_meta(m, a).await;
                }
                protocol::ok_empty(req.id)
            }
            Err(_) => protocol::err(req.id, ErrorCode::MissingField, "bad meta args"),
        };
        let _ = out_tx.send(resp);
        return;
    }
    if req.cmd == "stop" {
        loads.invalidate(out_tx).await;
    }
    let resp = handle_request(cmd_tx, req).await;
    let _ = out_tx.send(resp);
}

fn spawn_event_pump(
    mut ev_rx: tmpsc::UnboundedReceiver<(u64, AudioEv)>,
    ev_mpris: Option<Arc<mpris::MprisServer>>,
    event_loads: Arc<parking_lot::Mutex<crate::loading::LoadState>>,
    ev_out: tmpsc::UnboundedSender<String>,
) {
    tokio::spawn(async move {
        while let Some((generation, e)) = ev_rx.recv().await {
            if event_loads.lock().generation != generation {
                continue;
            }
            if let Some(m) = &ev_mpris {
                match &e {
                    AudioEv::Playing { pos } => mpris::apply_playing(m, *pos).await,
                    AudioEv::Paused { pos } => mpris::apply_paused(m, *pos).await,
                    AudioEv::Ended | AudioEv::Unloaded { .. } | AudioEv::Error { .. } => {
                        mpris::apply_stopped(m).await
                    }
                    AudioEv::Seeked { pos } => mpris::apply_seeked(m, *pos).await,
                    AudioEv::Volume { val } => mpris::apply_volume(m, *val as f64).await,
                    AudioEv::Log { .. } => {}
                }
            }
            // Seeked / Volume 仅供 MPRIS:seek 落点随后经 playing / paused 回报 bridge,音量以 bridge 为准
            if matches!(e, AudioEv::Seeked { .. } | AudioEv::Volume { .. }) {
                continue;
            }
            forward_audio_event(&event_loads, generation, e, &ev_out);
        }
    });
}

async fn handle_request(cmd_tx: &mpsc::Sender<AudioCmd>, req: protocol::Request) -> String {
    match req.cmd.as_str() {
        // "load" 不在此处:在 run_command 里后台处理,不阻塞命令循环
        "pause" => send(cmd_tx, AudioCmd::Pause, req.id),
        "resume" => send(cmd_tx, AudioCmd::Resume, req.id),
        "stop" => send(cmd_tx, AudioCmd::Stop, req.id),
        "volume" => match protocol::parse_args::<protocol::VolumeArgs>(&req) {
            Ok(a) => send(cmd_tx, AudioCmd::Volume(a.val as f32), req.id),
            Err(_) => protocol::err(req.id, ErrorCode::InvalidRequest, "bad volume args"),
        },
        "seek" => match protocol::parse_args::<protocol::SeekArgs>(&req) {
            Ok(a) => send(cmd_tx, AudioCmd::Seek(a.sec), req.id),
            Err(_) => protocol::err(req.id, ErrorCode::InvalidRequest, "bad seek args"),
        },
        _ => protocol::err(req.id, ErrorCode::UnknownCmd, "unknown cmd"),
    }
}

pub(crate) fn send(tx: &mpsc::Sender<AudioCmd>, c: AudioCmd, id: u64) -> String {
    match tx.send(c) {
        Ok(_) => protocol::ok_empty(id),
        Err(_) => protocol::err(id, ErrorCode::AudioThreadGone, "audio thread gone"),
    }
}

fn forward_audio_event(
    loads: &parking_lot::Mutex<crate::loading::LoadState>,
    generation: u64,
    event: AudioEv,
    out: &tmpsc::UnboundedSender<String>,
) {
    let current = loads.lock();
    if current.generation == generation {
        let _ = out.send(event.to_ndjson());
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{json, Value};
    use std::sync::mpsc::{self, TryRecvError};

    async fn dispatch(cmd: &str, id: u64, args: Value) -> (Value, mpsc::Receiver<AudioCmd>) {
        let (cmd_tx, cmd_rx) = mpsc::channel();
        let resp = handle_request(
            &cmd_tx,
            protocol::Request {
                id,
                target: None,
                cmd: cmd.to_string(),
                args,
                provider: None,
            },
        )
        .await;

        (serde_json::from_str(&resp).unwrap(), cmd_rx)
    }

    fn assert_no_audio_cmd(rx: &mpsc::Receiver<AudioCmd>) {
        assert!(matches!(
            rx.try_recv(),
            Err(TryRecvError::Empty | TryRecvError::Disconnected)
        ));
    }

    #[tokio::test]
    async fn volume_dispatches_audio_cmd_and_ok_response() {
        let (resp, cmd_rx) = dispatch("volume", 7, json!({"val": 0.25})).await;

        assert_eq!(resp, json!({"id": 7, "ok": true, "data": {}}));
        match cmd_rx.try_recv().unwrap() {
            AudioCmd::Volume(val) => assert_eq!(val, 0.25),
            _ => panic!("expected volume command"),
        }
        assert_no_audio_cmd(&cmd_rx);
    }

    #[tokio::test]
    async fn seek_dispatches_audio_cmd() {
        let (resp, cmd_rx) = dispatch("seek", 8, json!({"sec": 12.5})).await;

        assert_eq!(resp, json!({"id": 8, "ok": true, "data": {}}));
        match cmd_rx.try_recv().unwrap() {
            AudioCmd::Seek(sec) => assert_eq!(sec, 12.5),
            _ => panic!("expected seek command"),
        }
        assert_no_audio_cmd(&cmd_rx);
    }

    #[tokio::test]
    async fn bad_args_return_invalid_request_without_audio_cmd() {
        for (cmd, args) in [
            ("volume", json!({"val": "loud"})),
            ("seek", json!({"sec": "later"})),
        ] {
            let (resp, cmd_rx) = dispatch(cmd, 9, args).await;

            assert_eq!(
                resp,
                json!({"id": 9, "ok": false, "error": {"code": "invalid_request", "message": format!("bad {cmd} args")}})
            );
            assert_no_audio_cmd(&cmd_rx);
        }
    }

    #[tokio::test]
    async fn unknown_command_returns_unknown_cmd_without_audio_cmd() {
        let (resp, cmd_rx) = dispatch("shuffle", 10, json!({})).await;

        assert_eq!(
            resp,
            json!({"id": 10, "ok": false, "error": {"code": "unknown_cmd", "message": "unknown cmd"}})
        );
        assert_no_audio_cmd(&cmd_rx);
    }

    #[tokio::test]
    async fn superseded_completion_cannot_end_or_fail_new_selection() {
        let mut loads = Loads::new();
        let (out, mut received) = tmpsc::unbounded_channel();
        let old = loads.state.lock().generation;
        loads.invalidate(&out).await;
        forward_audio_event(&loads.state, old, AudioEv::Ended, &out);
        forward_audio_event(
            &loads.state,
            old,
            AudioEv::Error {
                code: ErrorCode::FetchFailed,
                message: "stream stalled".into(),
            },
            &out,
        );
        assert!(received.try_recv().is_err());
        let current = loads.state.lock().generation;
        forward_audio_event(&loads.state, current, AudioEv::Ended, &out);
        let event: Value = serde_json::from_str(&received.try_recv().unwrap()).unwrap();
        assert_eq!(event["type"], "ended");
    }
}
