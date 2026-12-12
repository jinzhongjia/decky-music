//! provider 组件:统一的音源服务,同时承载 QQ 音乐(QQMusicApi-rs)与网易云(ncm-api-rs)。
//!
//! 由 backend 在独立 OS 线程上以 `serve` 运行:请求顶层带 `provider: "qq" | "ncm"`,
//! 这里按它路由到对应后端;切换音源只是换路由,不再换进程。
//! 两个后端各自持有凭证与登录任务,事件带音源标签上报,bridge 只收当前音源的事件。

use tokio::sync::mpsc;
use wire::{log_json, ErrorCode, LogLevel};

mod lyric;
mod ncm;
mod qq;

/// 单写出通道:响应、事件、日志都汇到这里,由 backend 的单一写出任务按行写 socket。
pub type Out = mpsc::UnboundedSender<String>;

/// provider 组件主循环:从 backend 收请求,按音源分发到 qq / ncm 后端。
/// 通道关闭(backend 退出)时返回。
pub async fn serve(mut rx: mpsc::UnboundedReceiver<wire::Request>, out: Out) {
    let state_dir = std::env::var("DECKY_MUSIC_STATE_DIR").ok();
    let debug = std::env::var("DECKY_MUSIC_DEBUG").is_ok(); // release 下不发 debug 日志
    let mut ncm = ncm::Ncm::new(state_dir.as_deref());
    let mut qq = qq::Qq::new(state_dir.as_deref(), debug);
    while let Some(req) = rx.recv().await {
        if debug {
            let _ = out.send(log_json(LogLevel::Debug, "cmd", "request received"));
        }
        route(&mut ncm, &mut qq, &out, req);
    }
}

/// 按请求的音源标签分发;缺失或未知音源一律 invalid_request,不回显输入。
fn route(ncm: &mut ncm::Ncm, qq: &mut qq::Qq, out: &Out, req: wire::Request) {
    match req.provider.as_deref() {
        Some("ncm") => ncm.receive(out, req),
        Some("qq") => qq.receive(out, req),
        _ => {
            let _ = out.send(wire::err(
                req.id,
                ErrorCode::InvalidRequest,
                "invalid_request",
            ));
        }
    }
}
