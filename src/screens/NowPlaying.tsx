// 正在播放页(共享)。左 1/3 大封面 + 曲名/歌手 + 控制组(进度/音量滑块 + 切歌);
// 右 2/3 歌词(D-pad 手动滚,4s 后恢复自动跟随)/ 热评(NCM,X 切换,图例同帧)。
//
// 布局要点(修 "封面被拽出屏" bug):外层是可滚容器,不给子级限高,
// 若用 flexGrow + scrollIntoView,滚的是外层容器 → 整页(含封面)被拽走。故:
//   - 根用 height:100% + overflow:hidden 限死高度,歌词列拿到确定高度在自身内部滚;
//   - 歌词跟随用「对歌词容器 ref 直接设 scrollTop」,绝不碰外层容器。

import { DialogButton, Focusable, GamepadButton } from "@decky/ui";
import { RefObject, memo, useEffect, useLayoutEffect, useRef, useState } from "react";

import { useAsync } from "../ui/useAsync";
import { LyricSelection, lyricSelection, sameLyricSelection } from "../ui/lyricActive";
import { PlaybackAnchor, livePosMs, progressPct } from "../ui/playbackProgress";
import {
  FaPause,
  FaPlay,
  FaRandom,
  FaRedo,
  FaRetweet,
  FaStepBackward,
  FaStepForward,
  FaVolumeUp,
} from "react-icons/fa";

import { Lyric, LyricLine, PlayMode, api } from "../api";
import { t } from "../i18n";
import {
  commitScrub,
  cycleMode,
  nextTrack,
  prevTrack,
  scrubBy,
  setVolume,
  togglePlay,
  usePlayer,
} from "../player/usePlayer";
import { usePageAutoFocus } from "../ui/AppShell";
import { usePlayingTick } from "../ui/usePlayingTick";
import { fmtTime, theme } from "../ui/theme";
import { CommentsView } from "./Comments";

const MANUAL_SCROLL_HOLD_MS = 4000; // 手动滚歌词后,恢复自动跟随的静默期
const SEEK_STEP_SEC = 5; // 进度条每按一下左右的步长

const modeIcon = (m: PlayMode) =>
  m === "shuffle" ? <FaRandom /> : m === "single_loop" ? <FaRedo /> : <FaRetweet />;

// 细条滑块(细进度线,不用 SliderField 的设置项大盒子)。
// 按键语义照抄 Valve 自家滑块:onGamepadDirection(Valve 原生 prop,decky Focusable 即
// Valve 组件、可透传)里 LEFT/RIGHT 调值并返回 true —— 返回非 false 即被消费
// (stopPropagation+preventDefault),焦点不会被导航拽走;其他方向返回 false 放行,
// 上下键正常离开滑块。repeat 事件不过滤 → 按住连调;离开时回调 onLeave(进度条借此立即提交拖动)。
function ThinBar({
  pct,
  onAdjust,
  onLeave,
  rootRef,
}: {
  pct: number;
  onAdjust: (dir: -1 | 1) => void;
  onLeave?: () => void;
  rootRef?: RefObject<HTMLDivElement | null>;
}) {
  return (
    <Focusable
      ref={rootRef as never}
      onActivate={() => {}} // 无激活行为的 Focusable 不进焦点树;空 onActivate 使 D-pad 可走到
      {...{
        onGamepadDirection: (evt: { detail?: { button?: number } }) => {
          const b = evt?.detail?.button;
          if (b === GamepadButton.DIR_LEFT) onAdjust(-1);
          else if (b === GamepadButton.DIR_RIGHT) onAdjust(1);
          else {
            onLeave?.();
            return false;
          }
          return true;
        },
      }}
      style={{ padding: "0.4rem 0", borderRadius: 4 }}
    >
      <div style={{ height: 4, background: "rgba(255,255,255,0.12)", borderRadius: 2 }}>
        <div
          style={{
            width: `${Math.max(0, Math.min(100, pct))}%`,
            height: "100%",
            background: theme.accent,
            borderRadius: 2,
          }}
        />
      </div>
    </Focusable>
  );
}

// 紧凑图标按钮(方形,居中图标)
function IconBtn({
  onClick,
  initialFocus,
  children,
}: {
  onClick: () => void;
  initialFocus?: boolean;
  children: React.ReactNode;
}) {
  return (
    <DialogButton
      onClick={onClick}
      {...(initialFocus ? ({ autoFocus: true } as object) : {})}
      style={{
        minWidth: 0,
        width: 44,
        height: 44,
        padding: 0,
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
      }}
    >
      {children}
    </DialogButton>
  );
}

export function NowPlaying({ comments = false }: { comments?: boolean }) {
  const { current, playing, posSec, wallMs, scrubTarget, mode, queueMode, volume } = usePlayer();
  const initialFocus = usePageAutoFocus();
  const [pane, setPane] = useState<"lyric" | "comments">("lyric");
  // 根组件不挂任何定时器:进度走叶子 1s tick、歌词走 LyricView 内部选择状态,
  // 否则整页(封面/控制/每行歌词)每拍重渲染,烧 Steam UI 的 CPU(见 ui-rules.md)。

  // 换曲回到歌词面(热评是"当前曲"语境)
  useEffect(() => setPane("lyric"), [current?.id]);
  // 切页 / 返回离开正在播放时,还没提交的拖动立即生效
  useEffect(() => commitScrub, []);

  // 换曲拉歌词(id 变才重拉);useAsync 丢弃旧请求防覆盖新曲
  const lyric = useAsync<Lyric | null>(
    () => (current ? api.getLyric(current.id) : Promise.resolve(null)),
    [current?.id]
  );

  if (!current) {
    return <div style={{ margin: "auto", color: theme.textDim }}>{t("nothingPlaying")}</div>;
  }

  const dur = current.duration || 0;
  const anchor: PlaybackAnchor = { playing, posSec, wallMs, scrubTarget };

  return (
    // 根是 shell 内容区(display:flex)的子项:必须 flexGrow+minWidth:0 撑满全宽,
    // 否则整体按内容塌缩,右侧留大片空白(与 AppShell 根同类坑)。
    // X = 歌词/热评切换(仅 NCM 传 comments;图例文案随当前面同帧切换)
    <Focusable
      onSecondaryButton={
        comments ? () => setPane(pane === "lyric" ? "comments" : "lyric") : undefined
      }
      onSecondaryActionDescription={
        comments ? (pane === "lyric" ? t("comments") : t("lyrics")) : undefined
      }
      style={{
        display: "flex",
        gap: "2rem",
        height: "100%",
        minHeight: 0,
        flexGrow: 1,
        minWidth: 0,
        overflow: "hidden",
        boxSizing: "border-box",
      }}
    >
      {/* 左:大封面 + 曲名/歌手 + 控制组。封面弹性收缩(flex:1)吃剩余高度,
          标题/进度/按钮固定高——视口矮(实际 CSS 视口 ~534px)时缩封面,控件永不被裁 */}
      <div
        style={{
          flex: "0 0 34%",
          height: "100%",
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          gap: "1rem",
          overflow: "hidden",
        }}
      >
        <div
          style={{
            flex: "1 1 0",
            minHeight: 0,
            width: "100%",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
          }}
        >
          <img
            src={current.cover || undefined}
            style={{
              width: current.cover ? undefined : "min(100%, 220px)",
              maxWidth: "min(100%, 300px)",
              maxHeight: "100%",
              aspectRatio: current.cover ? undefined : "1",
              borderRadius: theme.radius,
              objectFit: "contain",
              background: "#333",
            }}
            alt=""
          />
        </div>
        <div style={{ textAlign: "center", maxWidth: "100%" }}>
          <div style={{ color: theme.text, fontSize: "1.3em", fontWeight: 600 }}>
            {current.name}
          </div>
          <div style={{ color: theme.textDim, marginTop: "0.3rem" }}>{current.singer}</div>
        </div>

        {/* 控制组:纵向焦点流 —— 上下键在 进度条→音量条→按钮排 间移动,
            左右键在滑块上被消费(调值),在按钮排内在按钮间移动 */}
        <Focusable flow-children="column" style={{ width: "100%", maxWidth: 300 }}>
          <ProgressBar anchor={anchor} dur={dur} />
          <div style={{ display: "flex", alignItems: "center", gap: "0.6rem" }}>
            <FaVolumeUp style={{ color: theme.textDim, fontSize: "0.85em", flexShrink: 0 }} />
            <div style={{ flexGrow: 1 }}>
              <ThinBar pct={volume * 100} onAdjust={(d) => setVolume(volume + d * 0.05)} />
            </div>
          </div>
          {/* 电台模式:无上一首、无播放模式(docs/design/queue.md §1.2) */}
          <Focusable
            style={{
              display: "flex",
              gap: "0.5rem",
              justifyContent: "center",
              marginTop: "0.7rem",
            }}
          >
            {queueMode !== "radio" && (
              <IconBtn onClick={prevTrack}>
                <FaStepBackward />
              </IconBtn>
            )}
            <IconBtn onClick={togglePlay} initialFocus={initialFocus}>
              {playing ? <FaPause /> : <FaPlay />}
            </IconBtn>
            <IconBtn onClick={nextTrack}>
              <FaStepForward />
            </IconBtn>
            {queueMode !== "radio" && <IconBtn onClick={cycleMode}>{modeIcon(mode)}</IconBtn>}
          </Focusable>
        </Focusable>
      </div>

      {pane === "comments" && current ? (
        <CommentsView songId={current.id} />
      ) : (
        <LyricView lyric={lyric} anchor={anchor} />
      )}
    </Focusable>
  );
}

// 进度叶子:1s 一拍(时间文本就是 1s 分辨率)。拖动即时靠 props 变化:
// scrubBy 写 store → 根重渲染 → 新 scrubTarget 传进来,不等下一拍。
function ProgressBar({ anchor, dur }: { anchor: PlaybackAnchor; dur: number }) {
  const tickRef = usePlayingTick<HTMLDivElement>(anchor.playing, 1000);
  const posMs = livePosMs(anchor);
  // tickRef 挂在滑块根上而不是外包一层 div:控制组是 flow-children 焦点列,
  // 多套一层会动到上下键进出滑块的路径。
  return (
    <>
      <ThinBar
        pct={progressPct(posMs, dur)}
        onAdjust={(d) => scrubBy(d * SEEK_STEP_SEC)}
        onLeave={commitScrub}
        rootRef={tickRef}
      />
      <div style={{ color: theme.textDim, fontSize: "0.8em", textAlign: "right" }}>
        {fmtTime(posMs / 1000)} / {fmtTime(dur)}
      </div>
    </>
  );
}

type BoxRef = RefObject<HTMLDivElement | null>;

// 歌词选择状态:300ms 定时器只在 active/anchor/已唱字数变化时 setState
// (sameLyricSelection 时返回旧值,React 跳过重渲染);窗口失焦跳过(与 usePlayingTick 同一门控,
// 用歌词容器 ownerDocument 判断)。seek/拖动/暂停/换曲经 props 同步,一帧内跟上。
function useLyricSelection(lyric: Lyric | null, anchor: PlaybackAnchor, boxRef: BoxRef) {
  const select = (l: Lyric | null, a: PlaybackAnchor) =>
    lyricSelection(l?.lines ?? [], livePosMs(a), !!l?.word_by_word);
  const [sel, setSel] = useState<LyricSelection>(() => select(lyric, anchor));
  const params = useRef({ lyric, anchor });
  useEffect(() => {
    params.current = { lyric, anchor };
  });
  useLayoutEffect(() => {
    const next = select(lyric, anchor);
    setSel((prev) => (sameLyricSelection(prev, next) ? prev : next));
    // anchor 对象每次渲染都是新引用,只按字段同步
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lyric, anchor.playing, anchor.posSec, anchor.wallMs, anchor.scrubTarget]);
  useEffect(() => {
    if (!anchor.playing) return;
    const id = setInterval(() => {
      const doc = boxRef.current?.ownerDocument;
      if (doc && !doc.hasFocus()) return;
      const p = params.current;
      const next = select(p.lyric, p.anchor);
      setSel((prev) => (sameLyricSelection(prev, next) ? prev : next));
    }, 300);
    return () => clearInterval(id);
  }, [anchor.playing, boxRef]);
  return sel;
}

// 滚动跟随 anchor(最后已开始的行),高亮跟随 active:长间奏 / 尾奏时 active=-1 不高亮,
// anchor 仍停在上一句,间奏中打开页面也能就位。
function useLyricScroll(lyric: Lyric | null, anchorIdx: number, boxRef: BoxRef) {
  const anchorRef = useRef<HTMLDivElement>(null);
  const manualUntil = useRef(0);
  const positionedLyric = useRef<Lyric | null>(null);

  useLayoutEffect(() => {
    if (!lyric?.lines.length) {
      positionedLyric.current = null;
      return;
    }
    const box = boxRef.current;
    const line = anchorRef.current;
    if (!box || !line || box.clientHeight === 0 || Date.now() < manualUntil.current) return;
    const top = line.offsetTop - box.clientHeight / 2 + line.clientHeight / 2;
    if (positionedLyric.current !== lyric) {
      // 当前歌词首次就绪:在绘制前直接就位。占位态/无当前行不消耗首次定位。
      box.scrollTop = top;
      positionedLyric.current = lyric;
    } else {
      // 只有已显示歌词的正常换句才平滑跟随;不滚动外层 Steam 页面。
      box.scrollTo({ top, behavior: "smooth" });
    }
  }, [lyric, anchorIdx, boxRef]);

  return { anchorRef, manualUntil };
}

function LyricView({ lyric, anchor }: { lyric: Lyric | null; anchor: PlaybackAnchor }) {
  const boxRef = useRef<HTMLDivElement>(null);
  const sel = useLyricSelection(lyric, anchor, boxRef);
  const { anchorRef, manualUntil } = useLyricScroll(lyric, sel.anchor, boxRef);
  const lines = lyric?.lines ?? [];
  const empty = lines.length === 0;
  return (
    <Focusable
      onButtonDown={(evt) => {
        const b = evt?.detail?.button;
        if (b !== GamepadButton.DIR_UP && b !== GamepadButton.DIR_DOWN) return;
        manualUntil.current = Date.now() + MANUAL_SCROLL_HOLD_MS;
        boxRef.current?.scrollBy({ top: b === GamepadButton.DIR_UP ? -110 : 110 });
      }}
      ref={boxRef as never}
      aria-label={t("lyrics")}
      style={{
        flexGrow: 1,
        minWidth: 0,
        height: "100%",
        overflowY: "auto",
        scrollBehavior: "auto",
        position: "relative",
        display: empty ? "flex" : "block",
      }}
    >
      {!lyric ? (
        <div style={{ margin: "auto", color: theme.textDim }}>{t("loading")}</div>
      ) : empty ? (
        <div style={{ margin: "auto", color: theme.textDim }}>{t("noLyric")}</div>
      ) : (
        lines.map((line, i) => (
          <LyricRow
            key={i}
            line={line}
            active={i === sel.active}
            anchor={i === sel.anchor}
            anchorRef={anchorRef}
            wordByWord={lyric.word_by_word}
            sung={i === sel.active ? sel.sung : 0}
          />
        ))
      )}
    </Focusable>
  );
}

// memo:非当前行 props 恒定(tick 不给它们传变化的 prop),只有活动行
// 在换句/已唱字数变化时重渲染。字号变化不加 transition(动画布局烧 CPU)。
const LyricRow = memo(function LyricRow({
  line,
  active,
  anchor,
  anchorRef,
  wordByWord,
  sung,
}: {
  line: LyricLine;
  active: boolean;
  anchor: boolean;
  anchorRef: RefObject<HTMLDivElement>;
  wordByWord: boolean;
  sung: number;
}) {
  return (
    <div
      ref={anchor ? anchorRef : undefined}
      aria-current={active ? "true" : undefined}
      style={{
        textAlign: "center",
        padding: "0.5rem 0",
        fontSize: active ? "1.15em" : "1em",
        fontWeight: active ? 600 : 400,
      }}
    >
      <LineText line={line} active={active} wordByWord={wordByWord} sung={sung} />
      {line.tr && (
        <div style={{ fontSize: "0.8em", color: theme.textDim, marginTop: "0.15rem" }}>
          {line.tr}
        </div>
      )}
    </div>
  );
});

// 当前行:逐字模式下已唱出的字用蓝色(渐进填充),未唱到的用常规色;非当前行灰。
// 只接收已唱字数(sung),同一字内 tick 不重渲染本行。
function LineText({
  line,
  active,
  wordByWord,
  sung,
}: {
  line: LyricLine;
  active: boolean;
  wordByWord: boolean;
  sung: number;
}) {
  if (active && wordByWord && line.words?.length) {
    return (
      <span>
        {line.words.map((w, i) => (
          <span key={i} style={{ color: i < sung ? theme.accent : theme.text }}>
            {w.text}
          </span>
        ))}
      </span>
    );
  }
  return <span style={{ color: active ? theme.accent : theme.textDim }}>{line.text}</span>;
}
