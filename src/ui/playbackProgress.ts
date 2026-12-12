// 播放位置插值的纯函数:锚点(posSec/wallMs)由 store 给出,拖动中用本地目标。
// 进度显示只住在叶子组件里(1s 一拍),根组件不因进度重渲染;见 docs/design/ui-rules.md。
export type PlaybackAnchor = {
  playing: boolean;
  posSec: number;
  wallMs: number;
  scrubTarget: number | null;
};

/** 当前播放位置(毫秒):拖动中显示本地目标,否则按 wall 插值,暂停定格。 */
export function livePosMs(anchor: PlaybackAnchor, nowMs: number = Date.now()): number {
  const sec =
    anchor.scrubTarget ??
    (anchor.playing ? anchor.posSec + (nowMs - anchor.wallMs) / 1000 : anchor.posSec);
  return sec * 1000;
}

/** 进度百分比(0-100,已夹取);时长未知时为 0。 */
export function progressPct(posMs: number, durSec: number): number {
  if (!(durSec > 0)) return 0;
  return Math.max(0, Math.min(100, (posMs / 1000 / durSec) * 100));
}
