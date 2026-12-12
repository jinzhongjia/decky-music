//! player 组件:拿 URL → HTTP 拉流 → 解码 → 推音频设备;上报进度/结束。
//!
//! 由 backend 在独立 OS 线程上以 `serve` 运行:命令经 channel 传入,
//! 响应/事件/日志经共用写出 channel 发回 backend。控制面命令:
//! load / pause / resume / volume / seek / stop / meta。
//!
//! rodio 的输出是 !Send,不能跨 tokio await,所以音频跑在专用 OS 线程上,
//! 与 tokio 侧用 channel 通信。

mod audio;
mod loading;
mod mpris;
mod protocol;
mod serve;
mod stream;
mod util;

pub use serve::serve;
