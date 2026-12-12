// 顶栏 EQ 三根条的静态高度(百分比)。播放中没有任何 CSS 动画在跑:
// Steam 的 Chromium 里只要有动画在运行就持续产帧(实测见 docs/design/ui-rules.md),
// 所以播放态只是三根不等高静止条,暂停态三根低条。纯数据便于单测。
const PLAYING_HEIGHTS = ["60%", "100%", "40%"] as const;
const PAUSED_HEIGHTS = ["30%", "30%", "30%"] as const;

export function eqBarHeights(playing: boolean): readonly string[] {
  return playing ? PLAYING_HEIGHTS : PAUSED_HEIGHTS;
}
