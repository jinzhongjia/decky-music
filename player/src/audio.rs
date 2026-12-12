use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc};
use std::time::Duration;

use serde_json::json;
use tokio::sync::mpsc as tmpsc;

use crate::protocol::{self, ErrorCode};
use crate::protocol::{log_json, LogLevel};
use crate::stream::HttpRangeReader;
use crate::util::epoch_ms;

pub(crate) struct AudioEvents {
    tx: tmpsc::UnboundedSender<(u64, AudioEv)>,
    generation: std::cell::Cell<u64>,
    loads: Arc<parking_lot::Mutex<crate::loading::LoadState>>,
}

impl AudioEvents {
    fn new(
        tx: tmpsc::UnboundedSender<(u64, AudioEv)>,
        loads: Arc<parking_lot::Mutex<crate::loading::LoadState>>,
    ) -> Self {
        Self {
            tx,
            generation: std::cell::Cell::new(0),
            loads,
        }
    }

    fn send(&self, event: AudioEv) -> Result<(), tmpsc::error::SendError<(u64, AudioEv)>> {
        self.tx.send((self.generation.get(), event))
    }
}

pub(crate) enum AudioCmd {
    Load {
        stream: Box<HttpRangeReader>,
        generation: u64,
    },
    Pause,
    Resume,
    Volume(f32),
    Seek(f64),
    Stop,
    Finished {
        generation: u64,
        failure: Option<&'static str>,
    },
}

pub(crate) enum AudioEv {
    Playing {
        pos: f64,
    },
    Paused {
        pos: f64,
    },
    /// Paused long enough that the player released the sink and must reload on resume.
    Unloaded {
        pos: f64,
    },
    Ended,
    Error {
        code: ErrorCode,
        message: String,
    },
    Log {
        level: LogLevel,
        place: &'static str,
        msg: String,
    },
    // Seeked/Volume 仅供 MPRIS,不回传 bridge。
    Seeked {
        pos: f64,
    },
    Volume {
        val: f32,
    },
}

impl AudioEv {
    pub(crate) fn to_ndjson(&self) -> String {
        match self {
            AudioEv::Playing { pos } => protocol::event(
                "player",
                "playing",
                json!({"pos": pos, "wall_ms": epoch_ms()}),
            ),
            AudioEv::Paused { pos } => protocol::event("player", "paused", json!({"pos": pos})),
            AudioEv::Unloaded { pos } => protocol::event("player", "unloaded", json!({"pos": pos})),
            AudioEv::Ended => protocol::event("player", "ended", json!({})),
            AudioEv::Error { code, message } => {
                protocol::event("player", "error", json!({"code": code, "message": message}))
            }
            AudioEv::Log { level, place, msg } => log_json(*level, place, msg),
            // MPRIS-only:事件泵消费后不转发。
            AudioEv::Seeked { .. } | AudioEv::Volume { .. } => String::new(),
        }
    }
}

const POS_ANCHOR_INTERVAL: Duration = Duration::from_secs(3);
const IDLE_PAUSE_TIMEOUT: Duration = Duration::from_secs(30);

/// 淡入淡出走 sink 音量斜坡(音频线程里小步执行),不给解码源套逐样本 FadeIn。
const FADE_IN: Duration = Duration::from_millis(300);
const FADE_OUT: Duration = Duration::from_millis(200);
const FADE_STEPS: u32 = 20;

struct AudioState {
    device_sink: Option<rodio::MixerDeviceSink>,
    sink: Option<rodio::Player>,
    generation: u64,
    last_anchor: std::time::Instant,
    last_anchor_pos: f64,
    paused_since: Option<std::time::Instant>,
    volume: f32,
}

impl AudioState {
    fn new() -> Self {
        Self {
            device_sink: None,
            sink: None,
            generation: 0,
            last_anchor: std::time::Instant::now(),
            last_anchor_pos: 0.0,
            paused_since: None,
            volume: 1.0,
        }
    }
}

/// 音量斜坡:音频线程内小步阻塞,后续命令最多晚总时长这么点。
fn fade(sink: &rodio::Player, from: f32, to: f32, dur: Duration) {
    for i in 1..=FADE_STEPS {
        let t = i as f32 / FADE_STEPS as f32;
        sink.set_volume(from + (to - from) * t);
        std::thread::sleep(dur / FADE_STEPS);
    }
}

fn fade_out_playing(sink: &Option<rodio::Player>, volume: f32) {
    let Some(s) = sink.as_ref().filter(|s| !s.empty() && !s.is_paused()) else {
        return;
    };
    fade(s, volume, 0.0, FADE_OUT);
}

/// 设备缓冲:48kHz 约 170ms(rodio 默认约 50ms),回调唤醒降到约 1/3。
const DEVICE_BUFFER_FRAMES: u32 = 8192;

fn open_device() -> Result<rodio::MixerDeviceSink, rodio::DeviceSinkError> {
    rodio::DeviceSinkBuilder::from_default_device()
        .map(|b| {
            b.with_buffer_size(rodio::cpal::BufferSize::Fixed(DEVICE_BUFFER_FRAMES))
                .with_error_callback(stream_error)
        })
        .and_then(|b| b.open_stream())
        .or_else(|_| rodio::DeviceSinkBuilder::open_default_sink())
}

/// 音频流错误回调:快进跨窗口的欠载是预期短暂停顿,不写 stderr;其余照 rodio 默认记录。
fn stream_error(err: rodio::cpal::StreamError) {
    if !matches!(err, rodio::cpal::StreamError::BufferUnderrun) {
        eprintln!("audio stream error: {err}");
    }
}

fn ensure_device(state: &mut AudioState, ev: &AudioEvents) -> bool {
    if state.device_sink.is_some() {
        return true;
    }
    let Ok(mut device_sink) = open_device() else {
        let _ = ev.send(AudioEv::Error {
            code: ErrorCode::AudioDeviceFailed,
            message: "open audio device failed".into(),
        });
        return false;
    };
    device_sink.log_on_drop(false);
    state.device_sink = Some(device_sink);
    let _ = ev.send(AudioEv::Log {
        level: LogLevel::Info,
        place: "audio",
        msg: "default audio device opened".into(),
    });
    true
}

fn notify_finished(
    done_once: &AtomicBool,
    tx: &mpsc::Sender<AudioCmd>,
    generation: u64,
    failure: Option<&'static str>,
) {
    if !done_once.swap(true, Ordering::Relaxed) {
        let _ = tx.send(AudioCmd::Finished {
            generation,
            failure,
        });
    }
}

/// 知道总长时声明可随机访问,否则往回 seek 会报 RandomAccessNotSupported。
pub(crate) fn build_decoder(
    stream: HttpRangeReader,
) -> Result<rodio::Decoder<HttpRangeReader>, rodio::decoder::DecoderError> {
    let len = stream.seekable_len();
    let builder = rodio::Decoder::builder().with_data(stream);
    match len {
        Some(len) => builder.with_byte_len(len).with_seekable(true).build(),
        None => builder.build(),
    }
}

fn load_stream(
    state: &mut AudioState,
    stream: HttpRangeReader,
    generation: u64,
    cmd_tx: &mpsc::Sender<AudioCmd>,
    ev: &AudioEvents,
) {
    if !ensure_device(state, ev) {
        return;
    }
    let probe = stream.probe();
    if probe.cancelled() {
        return;
    }
    match build_decoder(stream) {
        Ok(decoder) => attach_decoder(state, decoder, probe, generation, cmd_tx, ev),
        Err(_) if probe.cancelled() => {}
        Err(_) => {
            let _ = ev.send(AudioEv::Error {
                code: ErrorCode::DecodeFailed,
                message: "decode/play failed".into(),
            });
        }
    }
}

fn attach_decoder(
    state: &mut AudioState,
    decoder: rodio::Decoder<HttpRangeReader>,
    probe: crate::stream::StreamProbe,
    generation: u64,
    cmd_tx: &mpsc::Sender<AudioCmd>,
    ev: &AudioEvents,
) {
    if probe.cancelled() {
        return;
    }
    fade_out_playing(&state.sink, state.volume);
    let current = ev.loads.lock();
    if current.generation != generation || probe.cancelled() {
        return;
    }
    let sink = rodio::Player::connect_new(
        state
            .device_sink
            .as_ref()
            .expect("device sink initialized")
            .mixer(),
    );
    let done_tx = cmd_tx.clone();
    let done_once = AtomicBool::new(false);
    // 解码器裸 append:不套 FadeIn/PeriodicAccess(整曲逐样本都在链上),淡入走音量斜坡、锚点走超时。
    sink.set_volume(0.0);
    sink.append(decoder);
    sink.append(rodio::source::EmptyCallback::new(Box::new(move || {
        notify_finished(&done_once, &done_tx, generation, probe.failure());
    })));
    state.sink = Some(sink);
    state.generation = generation;
    state.last_anchor = std::time::Instant::now();
    state.last_anchor_pos = 0.0;
    state.paused_since = None;
    let _ = ev.send(AudioEv::Playing { pos: 0.0 });
    // 起播淡入(≤FADE_IN,与 resume 同做法);seek 不重播,与原 FadeIn 的 factor=1 一致。
    if let Some(sink) = &state.sink {
        fade(sink, 0.0, state.volume, FADE_IN);
    }
}

fn pause(state: &mut AudioState, ev: &AudioEvents) {
    if let Some(sink) = &state.sink {
        if !sink.empty() && !sink.is_paused() {
            fade(sink, state.volume, 0.0, FADE_OUT);
        }
        sink.pause();
        sink.set_volume(state.volume);
        state.paused_since = Some(std::time::Instant::now());
        let pos = sink.get_pos().as_secs_f64();
        state.last_anchor_pos = pos;
        let _ = ev.send(AudioEv::Paused { pos });
    }
}

fn resume(state: &mut AudioState, ev: &AudioEvents) {
    if let Some(sink) = &state.sink {
        sink.set_volume(0.0);
        sink.play();
        fade(sink, 0.0, state.volume, FADE_OUT);
        state.last_anchor = std::time::Instant::now();
        state.paused_since = None;
        let pos = sink.get_pos().as_secs_f64();
        state.last_anchor_pos = pos;
        let _ = ev.send(AudioEv::Playing { pos });
    }
}

fn set_volume(state: &mut AudioState, value: f32, ev: &AudioEvents) {
    state.volume = value.clamp(0.0, 1.0);
    if let Some(sink) = &state.sink {
        sink.set_volume(state.volume);
    }
    let _ = ev.send(AudioEv::Volume { val: state.volume });
}

/// seek 后无论成败都按当前播放态回报落点(暂停中也要,否则进度停在旧位置)。
fn seek(state: &mut AudioState, sec: f64, ev: &AudioEvents) {
    let Some(sink) = &state.sink else {
        return;
    };
    // 失败时 rodio 也把 get_pos 设成目标值(下一次周期回调才校正),只能用 seek 前的位置
    let before = sink.get_pos().as_secs_f64();
    let pos = match sink.try_seek(Duration::from_secs_f64(sec.max(0.0))) {
        Ok(()) => {
            let pos = sink.get_pos().as_secs_f64();
            let _ = ev.send(AudioEv::Seeked { pos });
            pos
        }
        Err(_) => {
            let _ = ev.send(AudioEv::Error {
                code: ErrorCode::SeekFailed,
                message: "seek failed".into(),
            });
            before
        }
    };
    state.last_anchor = std::time::Instant::now();
    state.last_anchor_pos = pos;
    if sink.is_paused() {
        let _ = ev.send(AudioEv::Paused { pos });
    } else {
        let _ = ev.send(AudioEv::Playing { pos });
    }
}

fn stop(state: &mut AudioState) {
    fade_out_playing(&state.sink, state.volume);
    state.sink = None;
    state.device_sink = None;
    state.paused_since = None;
    crate::protocol::release_free_memory(); // sink 已 drop:命令线程归还空闲页,不进音频回调
}

fn unload_idle_sink(state: &mut AudioState, ev: &AudioEvents) {
    let pos = state
        .sink
        .as_ref()
        .map_or(0.0, |s| s.get_pos().as_secs_f64());
    stop(state);
    let _ = ev.send(AudioEv::Unloaded { pos });
}

fn finish_stream(
    state: &mut AudioState,
    generation: u64,
    failure: Option<&'static str>,
    ev: &AudioEvents,
) {
    if state.generation != generation || state.sink.is_none() {
        return; // stop/newer load invalidated this source before its completion callback ran
    }
    state.sink = None;
    state.paused_since = None;
    crate::protocol::release_free_memory(); // 本曲已卸下:命令线程归还空闲页
    match failure {
        Some(reason) => {
            let _ = ev.send(AudioEv::Error {
                code: ErrorCode::FetchFailed,
                message: format!("stream died mid-play: {reason}"),
            });
        }
        None => {
            let _ = ev.send(AudioEv::Ended);
        }
    }
}

/// 音频线程的唤醒超时:暂停释放 deadline 与下一次位置锚点谁先到用谁;都没有则阻塞等命令。
fn wake_timeout(state: &AudioState) -> Option<Duration> {
    let anchor = state
        .sink
        .as_ref()
        .filter(|s| !s.is_paused())
        .map(|_| POS_ANCHOR_INTERVAL.saturating_sub(state.last_anchor.elapsed()));
    match (idle_timeout(state), anchor) {
        (Some(a), Some(b)) => Some(a.min(b)),
        (a, b) => a.or(b),
    }
}

/// 位置锚点:位置比上次回报真的前进才发 playing(停摆/暂停不产假进度,与原 PeriodicAccess 同一语义);
/// 无论是否发出都刷新节拍,停摆时音频线程每 interval 至多醒一次。只对当前 sink 发。
fn emit_anchor(state: &mut AudioState, ev: &AudioEvents) {
    state.last_anchor = std::time::Instant::now();
    let Some(sink) = &state.sink else { return };
    let pos = sink.get_pos().as_secs_f64();
    if sink.is_paused() || pos == state.last_anchor_pos {
        return;
    }
    state.last_anchor_pos = pos;
    let _ = ev.send(AudioEv::Playing { pos });
}

fn idle_timeout(state: &AudioState) -> Option<Duration> {
    state
        .paused_since
        .map(|p| IDLE_PAUSE_TIMEOUT.saturating_sub(p.elapsed()))
}

fn handle_command(
    state: &mut AudioState,
    cmd: AudioCmd,
    cmd_tx: &mpsc::Sender<AudioCmd>,
    ev: &AudioEvents,
) {
    match cmd {
        AudioCmd::Load { stream, generation } => {
            ev.generation.set(generation);
            load_stream(state, *stream, generation, cmd_tx, ev)
        }
        AudioCmd::Pause => pause(state, ev),
        AudioCmd::Resume => resume(state, ev),
        AudioCmd::Volume(value) => set_volume(state, value, ev),
        AudioCmd::Seek(sec) => seek(state, sec, ev),
        AudioCmd::Stop => {
            ev.generation.set(ev.loads.lock().generation);
            stop(state);
        }
        AudioCmd::Finished {
            generation,
            failure,
        } => finish_stream(state, generation, failure, ev),
    }
}

/// Dedicated audio owner: blocks on commands; EmptyCallback reports completion, anchors on wake timeouts.
pub(crate) fn audio_thread(
    rx: mpsc::Receiver<AudioCmd>,
    cmd_tx: mpsc::Sender<AudioCmd>,
    tx: tmpsc::UnboundedSender<(u64, AudioEv)>,
    loads: Arc<parking_lot::Mutex<crate::loading::LoadState>>,
) {
    let ev = AudioEvents::new(tx, Arc::clone(&loads));
    let mut state = AudioState::new();
    loop {
        match wake_timeout(&state) {
            Some(timeout) => match rx.recv_timeout(timeout) {
                Ok(cmd) => handle_current_command(&mut state, cmd, &cmd_tx, &ev, &loads),
                Err(mpsc::RecvTimeoutError::Timeout) => {
                    if idle_timeout(&state) == Some(Duration::ZERO) {
                        unload_idle_sink(&mut state, &ev);
                    } else {
                        emit_anchor(&mut state, &ev);
                    }
                }
                Err(mpsc::RecvTimeoutError::Disconnected) => break,
            },
            None => match rx.recv() {
                Ok(cmd) => handle_current_command(&mut state, cmd, &cmd_tx, &ev, &loads),
                Err(_) => break,
            },
        }
    }
}

fn handle_current_command(
    state: &mut AudioState,
    cmd: AudioCmd,
    cmd_tx: &mpsc::Sender<AudioCmd>,
    ev: &AudioEvents,
    loads: &parking_lot::Mutex<crate::loading::LoadState>,
) {
    if let AudioCmd::Load { generation, .. } = &cmd {
        if *generation != loads.lock().generation {
            return;
        }
    }
    handle_command(state, cmd, cmd_tx, ev);
}

#[cfg(test)]
mod tests;
