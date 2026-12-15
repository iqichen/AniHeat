import { useCallback, useEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import { request } from "../api/client";

// 顶栏的背景音乐。/api/music 列出 music/ 里的 mp3，/music/<文件> 播放（支持 Range）。
// 打开时随机一首。接口带了 pin 就先放那一首。播完再随机下一首，不重复当前这首；只有一首就单曲循环。没有曲目就不显示这一行。
// 细柱从分界线往上长，高度是这一小段频率的响度。柱身只在尺寸变化时画一次。
// 升降按歌曲 bpm 相对 BAR_BPM 缩放。点播放之前 audio 只拉元数据。
type Track = { title: string; url: string; bpm?: number };
type Rgb = [number, number, number];

const STOPS: Rgb[] = [[76, 201, 255], [176, 108, 255], [255, 95, 158]];
// 低于这个分贝当成没声音。
const BARS_FLOOR = -63;
// 顶格响度，单位分贝。更负更容易顶满，更接近 0 更矮。
const BARS_CEIL = -38;
// 基准拍速。只调这个数：改大则所有歌升降变慢，改小则变快。
const BAR_BPM = 120;
// 120 BPM 时的上升、下落，比例 1:3。一拍 500ms，上升约一拍的 1/10，下落约 3/10，下一拍前柱子已落下。
const BAR_RISE_MS = 50;
const BAR_FALL_MS = 150;

function mixRgb(a: Rgb, b: Rgb, t: number): Rgb {
  return [
    Math.round(a[0] + (b[0] - a[0]) * t),
    Math.round(a[1] + (b[1] - a[1]) * t),
    Math.round(a[2] + (b[2] - a[2]) * t),
  ];
}
function barColor(t: number): Rgb {
  return t < 0.5 ? mixRgb(STOPS[0], STOPS[1], t * 2) : mixRgb(STOPS[1], STOPS[2], (t - 0.5) * 2);
}
function rgb(c: Rgb): string {
  return `rgb(${c[0]},${c[1]},${c[2]})`;
}

function otherIndex(count: number, current: number): number {
  const pick = Math.floor(Math.random() * (count - 1));
  return pick >= current ? pick + 1 : pick;
}

type Bars = {
  w: number;
  h: number;
  n: number;
  pad: number;
  xs: Float32Array;
  froms: Uint16Array;
  tos: Uint16Array;
  sprites: HTMLCanvasElement[];
};

function makeSprite(color: Rgb, barW: number, h: number): { canvas: HTMLCanvasElement; pad: number } {
  const pad = Math.max(1, Math.round(barW * 0.6));
  const canvas = document.createElement("canvas");
  canvas.width = barW + pad * 2;
  canvas.height = Math.max(1, h);
  const g = canvas.getContext("2d");
  if (!g) return { canvas, pad };
  const base = rgb(color);
  g.fillStyle = base;
  g.globalAlpha = 0.4;
  g.fillRect(0, 0, canvas.width, canvas.height);
  const fill = g.createLinearGradient(0, 0, 0, canvas.height);
  fill.addColorStop(0, rgb(mixRgb(color, [255, 255, 255], 0.45)));
  fill.addColorStop(1, base);
  g.globalAlpha = 1;
  g.fillStyle = fill;
  g.fillRect(pad, 0, barW, canvas.height);
  return { canvas, pad };
}

function layoutBars(view: HTMLCanvasElement, bins: number): Bars | null {
  const rect = view.getBoundingClientRect();
  if (rect.width < 8 || rect.height < 8 || rect.width > 800 || rect.height > 120) return null;
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  const w = Math.round(rect.width * dpr);
  const h = Math.round(rect.height * dpr);
  if (view.width !== w) view.width = w;
  if (view.height !== h) view.height = h;
  const barW = Math.max(1, Math.round(2 * dpr));
  const gap = Math.max(1, Math.round(2 * dpr));
  const n = Math.max(24, Math.floor((w + gap) / (barW + gap)));
  const xs = new Float32Array(n);
  const froms = new Uint16Array(n);
  const tos = new Uint16Array(n);
  const sprites: HTMLCanvasElement[] = [];
  const total = n * barW + (n - 1) * gap;
  let x = Math.max(0, (w - total) / 2);
  const minBin = 2;
  const maxBin = Math.max(minBin + n, Math.floor(bins * 0.45));
  const logA = Math.log(minBin);
  const logB = Math.log(maxBin);
  // 对数音域从 bin 2 到频谱约 45% 处，只用靠右 60%，低音不占柱子。
  const logLo = logA + (logB - logA) * 0.4;
  let pad = 1;
  for (let i = 0; i < n; i++) {
    xs[i] = x;
    x += barW + gap;
    const sprite = makeSprite(barColor(n === 1 ? 0 : i / (n - 1)), barW, h);
    pad = sprite.pad;
    sprites.push(sprite.canvas);
    const from = Math.min(bins - 1, Math.floor(Math.exp(logLo + (logB - logLo) * i / n)));
    const to = Math.min(bins, Math.max(from + 1, Math.floor(Math.exp(logLo + (logB - logLo) * (i + 1) / n))));
    froms[i] = from;
    tos[i] = to;
  }
  return { w, h, n, pad, xs, froms, tos, sprites };
}

export type Bgm = {
  waveRef: RefObject<HTMLCanvasElement | null>;
  track: Track | undefined;
  playing: boolean;
  toggle: () => void;
  skip: () => void;
  audio: ReactNode;
};

export function useBgm(): Bgm {
  const [tracks, setTracks] = useState<Track[]>([]);
  const [idx, setIdx] = useState(0);
  const [started, setStarted] = useState(false);
  const [playing, setPlaying] = useState(false);
  const audioRef = useRef<HTMLAudioElement>(null);
  const waveRef = useRef<HTMLCanvasElement>(null);
  const ctx = useRef<AudioContext | null>(null);
  const analyserRef = useRef<AnalyserNode | null>(null);

  const track = tracks[idx];
  const bpmRef = useRef(BAR_BPM);
  bpmRef.current = track?.bpm && track.bpm > 0 ? track.bpm : BAR_BPM;

  useEffect(() => {
    request<{ tracks: Track[]; pin?: string }>("/music").then(data => {
      if ( !Array.isArray(data.tracks) || !data.tracks.length) return;
      const list = data.tracks as Track[];
      const pin = typeof data.pin === "string" ? data.pin : "";
      const pinned = pin ? list.findIndex((t) => t.title === pin) : -1;
      setTracks(list);
      setIdx(pinned >= 0 ? pinned : Math.floor(Math.random() * list.length));
    }).catch(() => {});
  }, []);

  // 分析器接在喇叭前面，柱子和耳朵听到的是同一路声音。
  const play = useCallback(() => {
    const el = audioRef.current;
    if (!el) return;
    if (!ctx.current) {
      try {
        const c = new AudioContext();
        const analyser = c.createAnalyser();
        analyser.fftSize = 1024;
        analyser.smoothingTimeConstant = 0.35;
        c.createMediaElementSource(el).connect(analyser);
        analyser.connect(c.destination);
        analyserRef.current = analyser;
        ctx.current = c;
      } catch {
        /* 不支持就直接出声 */
      }
    }
    void ctx.current?.resume();
    el.preload = "auto";
    void el.play().catch(() => setPlaying(false));
  }, []);

  useEffect(() => {
    if (!started || !track) return;
    play();
  }, [idx, started, track, play]);

  useEffect(() => {
    const canvas = waveRef.current;
    const g = canvas?.getContext("2d") ?? null;
    const clear = () => {
      if (canvas && g) g.clearRect(0, 0, canvas.width, canvas.height);
    };
    const analyser = analyserRef.current;
    if (!playing || !canvas || !g || !analyser || window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      clear();
      return;
    }
    const bins = new Float32Array(analyser.frequencyBinCount);
    let bars = layoutBars(canvas, bins.length);
    let levels = new Float32Array(bars?.n ?? 0);
    let last = performance.now();
    const onResize = () => {
      const rect = canvas.getBoundingClientRect();
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      const w = Math.round(rect.width * dpr);
      const h = Math.round(rect.height * dpr);
      if (bars && bars.w === w && bars.h === h) return;
      const prev = levels;
      bars = layoutBars(canvas, bins.length);
      levels = new Float32Array(bars?.n ?? 0);
      if (!bars) return;
      levels.set(prev.subarray(0, Math.min(prev.length, bars.n)));
    };
    const ro = new ResizeObserver(onResize);
    ro.observe(canvas);
    let raf = 0;
    const tick = (now: number) => {
      raf = requestAnimationFrame(tick);
      const node = analyserRef.current;
      if (!node || !bars) return;
      const dt = Math.min(48, now - last);
      last = now;
      const beat = BAR_BPM / bpmRef.current;
      const rise = 1 - Math.exp(-dt / (BAR_RISE_MS * beat));
      const fall = 1 - Math.exp(-dt / (BAR_FALL_MS * beat));
      const { n, h, w, pad, xs, froms, tos, sprites } = bars;
      node.getFloatFrequencyData(bins);
      for (let i = 0; i < n; i++) {
        let peak = -Infinity;
        for (let j = froms[i]; j < tos[i]; j++) if (bins[j] > peak) peak = bins[j];
        const raw = Number.isFinite(peak) ? Math.min(1, Math.max(0, (peak - BARS_FLOOR) / (BARS_CEIL - BARS_FLOOR))) : 0;
        const gap = raw - levels[i];
        levels[i] += gap * (gap > 0 ? rise : fall);
      }
      g.clearRect(0, 0, w, h);
      for (let i = 0; i < n; i++) {
        const bh = levels[i] * h;
        if (bh < 1) continue;
        const sprite = sprites[i];
        g.drawImage(sprite, xs[i] - pad, h - bh, sprite.width, bh);
      }
    };
    raf = requestAnimationFrame(tick);
    return () => {
      cancelAnimationFrame(raf);
      ro.disconnect();
      clear();
    };
  }, [playing]);

  const skip = () => {
    const el = audioRef.current;
    if (tracks.length > 1) {
      setIdx((i) => otherIndex(tracks.length, i));
    } else if (el && started) {
      el.currentTime = 0;
      play();
    }
  };

  const toggle = () => {
    const el = audioRef.current;
    if (!el) return;
    if (!started) {
      setStarted(true);
      play();
      return;
    }
    if (el.paused) {
      play();
    } else {
      el.pause();
    }
  };

  const audio = track ? (
    <audio
      ref={audioRef}
      src={track.url}
      preload="metadata"
      loop={tracks.length === 1}
      onEnded={() => {
        if (tracks.length > 1) {
          setIdx((i) => otherIndex(tracks.length, i));
        } else {
          const el = audioRef.current;
          if (el) el.currentTime = 0;
          play();
        }
      }}
      onPlay={() => { setPlaying(true); }}
      onPause={() => setPlaying(false)}
    />
  ) : null;

  return { waveRef, track, playing, toggle, skip, audio };
}

