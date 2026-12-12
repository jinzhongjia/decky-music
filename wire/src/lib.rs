//! bridge ↔ backend 协议的 Rust 侧实现,player 与 provider 组件共用。
//! wire 格式见 issue #31:request{id,target,cmd,args} / response{id,ok,data|error} /
//! event{ev,type,data} / log{ev:"log",src?,level,where,msg}。
//!
//! 各二进制自己的命令 args struct 留在各自的 `protocol` 模块里(它把本 crate 整个再导出),
//! 业务代码照旧写 `protocol::ok(...)` / `protocol::ErrorCode::X`,不碰裸 JSON。

use std::cell::Cell;
use std::error::Error;
use std::{fmt, io};

use serde::de::DeserializeOwned;
use serde::{Deserialize, Serialize};
use serde_json::json;
use tokio::io::{AsyncBufRead, AsyncBufReadExt};

#[derive(Debug)]
pub struct ProtocolError(pub String);

/// UDS + NDJSON frame payload ceiling. The newline delimiter is not counted.
pub const MAX_FRAME_BYTES: usize = 1 << 20;

#[derive(Debug)]
pub enum FrameReadError {
    Io(io::Error),
    TooLarge,
    InvalidUtf8,
}

impl fmt::Display for FrameReadError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Io(error) => write!(f, "frame I/O error: {error}"),
            Self::TooLarge => write!(f, "frame exceeds {MAX_FRAME_BYTES} byte limit"),
            Self::InvalidUtf8 => write!(f, "frame is not UTF-8"),
        }
    }
}

impl Error for FrameReadError {
    fn source(&self) -> Option<&(dyn Error + 'static)> {
        match self {
            Self::Io(error) => Some(error),
            Self::TooLarge | Self::InvalidUtf8 => None,
        }
    }
}

impl From<io::Error> for FrameReadError {
    fn from(error: io::Error) -> Self {
        Self::Io(error)
    }
}

/// Read one bounded NDJSON frame. An EOF after a nonempty final frame is accepted for parity with
/// `asyncio.StreamReader.readline`; callers close the connection on malformed/oversized frames.
pub async fn read_frame<R: AsyncBufRead + Unpin>(
    reader: &mut R,
    frame: &mut Vec<u8>,
) -> Result<Option<String>, FrameReadError> {
    frame.clear();
    let mut received = false;
    loop {
        let chunk = reader.fill_buf().await?;
        if chunk.is_empty() {
            break;
        }
        let take = chunk
            .iter()
            .position(|byte| *byte == b'\n')
            .map_or(chunk.len(), |index| index + 1);
        let ended = chunk[take - 1] == b'\n';
        if frame.len() + take > MAX_FRAME_BYTES + usize::from(ended) {
            return Err(FrameReadError::TooLarge);
        }
        received = true;
        frame.extend_from_slice(&chunk[..take]);
        reader.consume(take);
        if ended {
            frame.pop();
            break;
        }
    }
    if !received {
        return Ok(None);
    }
    String::from_utf8(frame.clone())
        .map(Some)
        .map_err(|_| FrameReadError::InvalidUtf8)
}

/// 把调用线程降到 `niceness`(正数 = 更低优先级),让游戏在 CPU 争用时先跑。
/// backend 里每个组件跑在自己的 OS 线程上:须在该线程起点、建运行时之前调用,
/// 只影响调用线程本身(其后该线程创建的子线程继承)。失败静默忽略,不影响功能。
pub fn lower_priority(niceness: i32) {
    // SAFETY: setpriority 只读参数、不涉及内存。
    // Linux:who = gettid() 只作用于调用线程;其它平台 who = 0 表示调用者自身。
    #[cfg(target_os = "linux")]
    unsafe {
        libc::setpriority(libc::PRIO_PROCESS, libc::gettid() as libc::id_t, niceness);
    }
    #[cfg(not(target_os = "linux"))]
    unsafe {
        libc::setpriority(libc::PRIO_PROCESS, 0, niceness);
    }
}

/// 对当前进程禁用透明大页(THP)合并,须在进程做任何可观分配之前调用一次。
/// SteamOS 上 THP=always 时 khugepaged 会把稀疏堆里 malloc_trim 还回的空洞折叠成大页,
/// 使已归还的内存重新占用 RSS;禁用后归还的页不再被折叠回来。仅 Linux 生效,失败忽略。
pub fn disable_huge_pages() {
    // SAFETY: prctl 只接收标量参数、不涉及指针;失败(老内核无此选项等)静默忽略。
    #[cfg(target_os = "linux")]
    unsafe {
        libc::prctl(libc::PR_SET_THP_DISABLE, 1, 0, 0, 0);
    }
}

/// 把堆顶的空闲页还给操作系统(glibc `malloc_trim(0)`):大块临时分配(如一整批歌曲
/// 元数据)释放后 glibc 常把页留在 arena 里,RSS 不降;这里在重活告一段落后主动归还。
/// 只在 linux+gnu 生效,其它平台为 no-op。调用方须避开热路径与音频回调。
pub fn release_free_memory() {
    // SAFETY: malloc_trim 只接收一个 pad 参数、不涉及指针,线程安全。
    #[cfg(all(target_os = "linux", target_env = "gnu"))]
    unsafe {
        libc::malloc_trim(0);
    }
}

thread_local! {
    /// 调用线程的日志来源标签("player" / "provider");未设置时 log_json 省略 src。
    static LOG_SOURCE: Cell<Option<&'static str>> = const { Cell::new(None) };
}

/// 设置调用线程的日志来源,在组件线程起点调用一次。
pub fn set_log_source(source: &'static str) {
    LOG_SOURCE.with(|s| s.set(Some(source)));
}

fn log_source() -> Option<&'static str> {
    LOG_SOURCE.with(|s| s.get())
}

/// 稳定错误码(两端并集)。序列化即 wire 上的 error.code,前端据此 i18n。
#[derive(Debug, Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum ErrorCode {
    // 通用
    UnknownCmd,
    InvalidRequest,
    MissingField,
    // player
    FetchFailed,
    FetchTimeout,
    DecodeFailed,
    SeekFailed,
    AudioDeviceFailed,
    AudioThreadGone,
    Superseded,
    // provider
    /// provider 单次上游请求超时。常是瞬时抖动(打游戏抢带宽等),不等于整条链路不可用,
    /// 故与 bridge 自己产出的通道级 `timeout`(子进程整体不响应,30s 上限)分开:
    /// 后者立即熔断,本码按连续 2 次才熔断。通道级 timeout 只由 bridge 产出,Rust 侧不发。
    UpstreamTimeout,
    NoPlayable,
    ProviderError,
    NotLoggedIn,
}

/// 协议 v1 允许的日志级别。序列化即 wire 上的 level。
#[derive(Debug, Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum LogLevel {
    Debug,
    Info,
    Warn,
    Error,
}

/// bridge → backend 请求。args 先收成 Value,再由各命令 parse_args 解成对应 struct。
/// `target`:backend 按它分发到 player / provider 组件;缺失或未知一律 invalid_request。
/// `provider`:仅 target=provider 时带,由 provider 组件按它路由到 qq / ncm 后端。
#[derive(Debug, Deserialize)]
pub struct Request {
    pub id: u64,
    #[serde(default)]
    pub target: Option<String>,
    pub cmd: String,
    #[serde(default)]
    pub args: serde_json::Value,
    #[serde(default)]
    pub provider: Option<String>,
}

pub fn parse_request(line: &str) -> Result<Request, ProtocolError> {
    let req: Request = serde_json::from_str(line).map_err(|e| ProtocolError(e.to_string()))?;
    if req.cmd.is_empty() {
        return Err(ProtocolError("empty cmd".into()));
    }
    Ok(req)
}

/// 把 request.args 解成命令自己的 struct;缺字段/类型错 → 错误(调用方映射成 missing_field)。
pub fn parse_args<T: DeserializeOwned>(req: &Request) -> Result<T, ProtocolError> {
    serde_json::from_value(req.args.clone()).map_err(|e| ProtocolError(e.to_string()))
}

// ---- 响应 / 事件构造(统一 JSON 编码,不手写字符串) ----

#[derive(Serialize)]
struct OkResp<T: Serialize> {
    id: u64,
    ok: bool,
    data: T,
}

#[derive(Serialize)]
struct ErrResp<'a> {
    id: u64,
    ok: bool,
    error: ErrorBody<'a>,
}

#[derive(Serialize)]
struct ErrorBody<'a> {
    code: ErrorCode,
    message: &'a str,
}

#[derive(Serialize)]
struct Event<'a, T: Serialize> {
    ev: &'a str,
    #[serde(rename = "type")]
    typ: &'a str,
    #[serde(skip_serializing_if = "Option::is_none")]
    provider: Option<&'a str>,
    data: T,
}

pub fn ok<T: Serialize>(id: u64, data: T) -> String {
    serde_json::to_string(&OkResp { id, ok: true, data }).unwrap_or_else(|_| err_static(id))
}

pub fn ok_empty(id: u64) -> String {
    ok(id, json!({}))
}

pub fn err(id: u64, code: ErrorCode, message: &str) -> String {
    serde_json::to_string(&ErrResp {
        id,
        ok: false,
        error: ErrorBody { code, message },
    })
    .unwrap_or_else(|_| err_static(id))
}

/// 事件(child 主动上报,无 id)。ev = 域(player/login/provider),typ = 域内类型。
pub fn event<T: Serialize>(ev: &str, typ: &str, data: T) -> String {
    serde_json::to_string(&Event {
        ev,
        typ,
        provider: None,
        data,
    })
    .unwrap_or_default()
}

/// 带音源标签的事件:统一 provider 进程同时承载 qq / ncm,bridge 据此丢弃非当前音源的事件。
pub fn provider_event<T: Serialize>(provider: &str, ev: &str, typ: &str, data: T) -> String {
    let provider = Some(provider);
    serde_json::to_string(&Event {
        ev,
        typ,
        provider,
        data,
    })
    .unwrap_or_default()
}

/// 一条日志事件的 NDJSON(独立顶层格式)。见 AGENTS.md「Logging rules」。
/// place 是短标签(如 "load")。日志一律英文、不含密钥/URL/cookie。
/// 调用线程设过日志来源(set_log_source)时带 src,未设置时省略。
pub fn log_json(level: LogLevel, place: &str, msg: &str) -> String {
    match log_source() {
        Some(src) => json!({ "ev": "log", "src": src, "level": level, "where": place, "msg": msg })
            .to_string(),
        None => json!({ "ev": "log", "level": level, "where": place, "msg": msg }).to_string(),
    }
}

// 序列化兜底:极端情况下也回一条合法 internal_error(几乎不会触发)
fn err_static(id: u64) -> String {
    format!(
        r#"{{"id":{id},"ok":false,"error":{{"code":"internal_error","message":"encode failed"}}}}"#
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::Value;
    use tokio::io::{AsyncWriteExt, BufReader};

    #[derive(Debug, Deserialize)]
    struct LoadArgs {
        url: String,
    }

    #[test]
    fn release_free_memory_is_safe_noop_or_trim() {
        release_free_memory();
    }

    #[test]
    fn disable_huge_pages_is_safe_to_call() {
        disable_huge_pages();
    }

    #[test]
    fn parse_request_ok() {
        let r = parse_request(r#"{"id":1,"cmd":"load","args":{"url":"u"}}"#).unwrap();
        assert_eq!(r.id, 1);
        assert_eq!(r.cmd, "load");
        let a: LoadArgs = parse_args(&r).unwrap();
        assert_eq!(a.url, "u");
    }

    #[test]
    fn parse_request_rejects_missing_cmd() {
        assert!(parse_request(r#"{"id":1,"args":{}}"#).is_err());
        assert!(parse_request(r#"{"id":1,"cmd":"","args":{}}"#).is_err());
    }

    #[test]
    fn parse_args_missing_field_errors() {
        let r = parse_request(r#"{"id":1,"cmd":"load","args":{}}"#).unwrap();
        assert!(parse_args::<LoadArgs>(&r).is_err());
    }

    #[test]
    fn parse_args_ignores_extra_fields() {
        let r =
            parse_request(r#"{"id":6,"cmd":"load","args":{"url":"u","media_mid":"x"}}"#).unwrap();
        let a: LoadArgs = parse_args(&r).unwrap();
        assert_eq!(a.url, "u");
    }

    #[test]
    fn parse_request_reads_optional_provider() {
        let r = parse_request(r#"{"id":1,"cmd":"lyric","provider":"qq","args":{}}"#).unwrap();
        assert_eq!(r.provider.as_deref(), Some("qq"));
        let r = parse_request(r#"{"id":1,"cmd":"load","args":{}}"#).unwrap();
        assert!(r.provider.is_none());
    }

    #[test]
    fn parse_request_reads_optional_target() {
        let r = parse_request(r#"{"id":1,"target":"player","cmd":"load","args":{}}"#).unwrap();
        assert_eq!(r.target.as_deref(), Some("player"));
        let r = parse_request(
            r#"{"id":2,"target":"provider","provider":"ncm","cmd":"lyric","args":{}}"#,
        )
        .unwrap();
        assert_eq!(r.target.as_deref(), Some("provider"));
        assert_eq!(r.provider.as_deref(), Some("ncm"));
        let r = parse_request(r#"{"id":3,"cmd":"load","args":{}}"#).unwrap();
        assert!(r.target.is_none());
    }

    #[test]
    fn provider_event_carries_tag_and_plain_event_does_not() {
        let v: Value =
            serde_json::from_str(&provider_event("ncm", "login", "qr", json!({}))).unwrap();
        assert_eq!(
            v,
            json!({"ev":"login","type":"qr","provider":"ncm","data":{}})
        );
        let v: Value = serde_json::from_str(&event("player", "paused", json!({}))).unwrap();
        assert!(v.get("provider").is_none());
    }

    #[test]
    fn ok_empty_shape() {
        let v: Value = serde_json::from_str(&ok_empty(3)).unwrap();
        assert_eq!(v, json!({"id":3,"ok":true,"data":{}}));
    }

    #[test]
    fn ok_shape() {
        let v: Value = serde_json::from_str(&ok(1, json!({"songs":[]}))).unwrap();
        assert_eq!(v, json!({"id":1,"ok":true,"data":{"songs":[]}}));
    }

    /// 错误码的 wire 串是前端 i18n 的键,serde 的 snake_case 派生必须与协议一致。
    #[test]
    fn err_shape_and_code_strings() {
        let v: Value = serde_json::from_str(&err(4, ErrorCode::FetchFailed, "boom")).unwrap();
        assert_eq!(
            v,
            json!({"id":4,"ok":false,"error":{"code":"fetch_failed","message":"boom"}})
        );
        for (code, want) in [
            (ErrorCode::UnknownCmd, "unknown_cmd"),
            (ErrorCode::AudioDeviceFailed, "audio_device_failed"),
            (ErrorCode::NoPlayable, "no_playable"),
            (ErrorCode::UpstreamTimeout, "upstream_timeout"),
            (ErrorCode::NotLoggedIn, "not_logged_in"),
        ] {
            let v: Value = serde_json::from_str(&err(1, code, "m")).unwrap();
            assert_eq!(v["error"]["code"], want);
        }
    }

    #[test]
    fn event_shape() {
        let v: Value = serde_json::from_str(&event("player", "ended", json!({}))).unwrap();
        assert_eq!(v, json!({"ev":"player","type":"ended","data":{}}));
    }

    #[test]
    fn log_json_escapes_and_labels() {
        let v: Value = serde_json::from_str(&log_json(LogLevel::Warn, "a\"b", "m\nsg")).unwrap();
        assert_eq!(
            v,
            json!({"ev":"log","level":"warn","where":"a\"b","msg":"m\nsg"})
        );
    }

    #[test]
    fn log_json_includes_src_only_after_set_log_source() {
        // 本测试在独立线程运行:设来源前该线程的标签为空。
        let v: Value = serde_json::from_str(&log_json(LogLevel::Info, "load", "opened")).unwrap();
        assert!(v.get("src").is_none());
        set_log_source("player");
        let v: Value = serde_json::from_str(&log_json(LogLevel::Info, "load", "opened")).unwrap();
        assert_eq!(
            v,
            json!({"ev":"log","src":"player","level":"info","where":"load","msg":"opened"})
        );
    }

    #[tokio::test]
    async fn read_frame_accepts_a_max_sized_payload() {
        let (mut writer, reader) = tokio::io::duplex(MAX_FRAME_BYTES + 1);
        writer
            .write_all(&vec![b'x'; MAX_FRAME_BYTES])
            .await
            .unwrap();
        drop(writer);
        let mut reader = BufReader::new(reader);
        let mut frame = Vec::new();

        assert_eq!(
            read_frame(&mut reader, &mut frame).await.unwrap(),
            Some("x".repeat(MAX_FRAME_BYTES))
        );
    }

    #[tokio::test]
    async fn read_frame_reuses_the_buffer_for_sequential_messages() {
        let (mut writer, reader) = tokio::io::duplex(64);
        writer.write_all(b"{\"id\":1}\n{\"id\":2}\n").await.unwrap();
        drop(writer);
        let mut reader = BufReader::new(reader);
        let mut frame = Vec::new();

        assert_eq!(
            read_frame(&mut reader, &mut frame).await.unwrap(),
            Some("{\"id\":1}".into())
        );
        assert_eq!(
            read_frame(&mut reader, &mut frame).await.unwrap(),
            Some("{\"id\":2}".into())
        );
    }

    #[tokio::test]
    async fn read_frame_rejects_an_oversized_payload() {
        let (mut writer, reader) = tokio::io::duplex(MAX_FRAME_BYTES + 2);
        writer
            .write_all(&vec![b'x'; MAX_FRAME_BYTES + 1])
            .await
            .unwrap();
        drop(writer);
        let mut reader = BufReader::new(reader);
        let mut frame = Vec::new();

        assert!(matches!(
            read_frame(&mut reader, &mut frame).await,
            Err(FrameReadError::TooLarge)
        ));
    }
}
