import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const root = dirname(dirname(fileURLToPath(import.meta.url)));
const output = mkdtempSync(join(tmpdir(), "decky-music-playing-perf-"));
let eqBars;
let progress;
let lyric;
const src = (rel) => readFileSync(join(root, rel), "utf8");

before(() => {
  execFileSync(
    join(root, "node_modules", ".bin", "tsc"),
    [
      "src/ui/eqBars.ts",
      "src/ui/playbackProgress.ts",
      "src/ui/lyricActive.ts",
      "--outDir",
      output,
      "--target",
      "ES2020",
      "--module",
      "commonjs",
      "--ignoreConfig",
      "--strict",
      "--skipLibCheck",
    ],
    { cwd: root, stdio: "inherit" }
  );
  const req = createRequire(import.meta.url);
  eqBars = req(join(output, "eqBars.js"));
  progress = req(join(output, "playbackProgress.js"));
  lyric = req(join(output, "lyricActive.js"));
});

after(() => rmSync(output, { recursive: true, force: true }));

test("EqBars heights are static: uneven bars playing, low bars paused", () => {
  assert.deepEqual(eqBars.eqBarHeights(true), ["60%", "100%", "40%"]);
  assert.deepEqual(eqBars.eqBarHeights(false), ["30%", "30%", "30%"]);
});

test("the header renders no CSS animation at all (any running animation burns CPU)", () => {
  const shell = src("src/ui/AppShell.tsx") + src("src/ui/eqBars.ts");
  assert.doesNotMatch(shell, /animation\s*:/);
  assert.doesNotMatch(shell, /@keyframes/);
  assert.doesNotMatch(shell, /<style/);
});

test("live progress advances with the wall clock and freezes when paused", () => {
  const playing = { playing: true, posSec: 10, wallMs: 1000, scrubTarget: null };
  assert.equal(progress.livePosMs(playing, 1000), 10_000);
  assert.equal(progress.livePosMs(playing, 4000), 13_000);
  assert.equal(progress.livePosMs({ ...playing, playing: false }, 4000), 10_000);
});

test("scrubbing shows the local target immediately, before any tick", () => {
  const anchor = { playing: true, posSec: 10, wallMs: 1000, scrubTarget: 42 };
  assert.equal(progress.livePosMs(anchor, 1000), 42_000);
  assert.equal(progress.progressPct(42_000, 100), 42);
  assert.equal(progress.progressPct(42_000, 0), 0);
  assert.equal(progress.progressPct(999_000, 100), 100);
});

const lines = [
  {
    t_ms: 1000,
    end_ms: 9000,
    words: [
      { t_ms: 1000, text: "a" },
      { t_ms: 2000, text: "b" },
      { t_ms: 3000, text: "c" },
    ],
  },
  { t_ms: 15000, end_ms: 17000 },
];

test("lyric selection is stable within a line (ticks bail out, rows do not re-render)", () => {
  const a = lyric.lyricSelection(lines, 1100, true);
  const b = lyric.lyricSelection(lines, 1900, true);
  assert.equal(lyric.sameLyricSelection(a, b), true);
  // Line-by-line mode never changes sung, so the whole line is one stable selection.
  assert.equal(lyric.sameLyricSelection(a, lyric.lyricSelection(lines, 8000, false)), false);
  assert.deepEqual(lyric.lyricSelection(lines, 8000, false), { active: 0, anchor: 0, sung: 0 });
});

test("word-by-word selection changes only when a word is newly sung", () => {
  const before = lyric.lyricSelection(lines, 1900, true);
  const after = lyric.lyricSelection(lines, 2100, true);
  assert.equal(before.sung, 1);
  assert.equal(after.sung, 2);
  assert.equal(lyric.sameLyricSelection(before, after), false);
  assert.equal(lyric.sungWordCount(lines[0], 2999), 2);
  assert.equal(lyric.sungWordCount(undefined, 2999), 0);
});

test("interlude selection keeps the anchor and carries no sung words", () => {
  assert.deepEqual(lyric.lyricSelection(lines, 9500, true), { active: -1, anchor: 0, sung: 0 });
});

test("Now Playing has no root tick, no font-size transition, and memoised rows", () => {
  const page = src("src/screens/NowPlaying.tsx");
  assert.doesNotMatch(page, /usePlayingTick\(playing,\s*300\)/);
  assert.doesNotMatch(page, /transition:\s*"font-size/);
  assert.doesNotMatch(page, /posMs=\{posMs\}/);
  assert.match(page, /memo\(function LyricRow/);
  assert.match(page, /usePlayingTick<HTMLDivElement>\(anchor\.playing,\s*1000\)/);
});

test("Immersive progress is a 1s leaf, not a 500ms root tick", () => {
  const page = src("src/screens/Immersive.tsx");
  assert.doesNotMatch(page, /,\s*500\)/);
  assert.match(page, /usePlayingTick<HTMLDivElement>\(anchor\.playing,\s*1000\)/);
});
