"use client";

import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";

const FRAME = 1 / 24;
const DRIFT = 0.12; // seconds the source may wander from the take before it is re-seeked

/** Source segment and generated take played in lockstep: the take is the clock, the source follows it. */
export function ComparePlayer({ source, take, start, length }: { source: string; take: string; start: number; length: number }) {
  const a = useRef<HTMLVideoElement>(null); // source
  const b = useRef<HTMLVideoElement>(null); // take
  const [t, setT] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [rate, setRate] = useState(1);
  const [mode, setMode] = useState<"side" | "overlay">("side");
  const [opacity, setOpacity] = useState(0.5);
  const [sound, setSound] = useState<"take" | "source" | "off">("take");

  const seek = (x: number) => {
    const v = Math.min(Math.max(x, 0), length);
    if (a.current) a.current.currentTime = start + v;
    if (b.current) b.current.currentTime = v;
    setT(v);
  };
  const pause = () => { a.current?.pause(); b.current?.pause(); setPlaying(false); };
  const play = async () => {
    if (t >= length - FRAME) seek(0);
    else seek(t);
    try { await Promise.all([a.current?.play(), b.current?.play()]); setPlaying(true); } catch { pause(); }
  };

  /** Keep the source on the take's clock and stop at the segment end. Returns false once stopped. */
  const sync = () => {
    const x = b.current?.currentTime ?? 0;
    if (x >= length) { pause(); seek(length); return false; }
    if (a.current && Math.abs(a.current.currentTime - (start + x)) > DRIFT) a.current.currentTime = start + x;
    setT(x);
    return true;
  };

  // rAF for smooth tracking; the take's timeupdate (below) still syncs in a background tab, where rAF pauses
  useEffect(() => {
    if (!playing) return;
    let id = 0;
    const tick = () => { if (sync()) id = requestAnimationFrame(tick); };
    id = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [playing, start, length]);

  useEffect(() => { for (const v of [a.current, b.current]) if (v) v.playbackRate = rate; }, [rate]);

  const vid = "w-full max-h-[420px] bg-black rounded object-contain";
  return (
    <div className="space-y-2 rounded border border-border p-3">
      {mode === "side" ? (
        <div className="grid grid-cols-2 gap-2">
          <figure className="space-y-1"><figcaption className="text-xs text-muted-foreground">Gốc</figcaption>
            <video ref={a} src={source} muted={sound !== "source"} playsInline preload="auto" className={vid}
              onLoadedMetadata={() => seek(t)} /></figure>
          <figure className="space-y-1"><figcaption className="text-xs text-muted-foreground">Bản tạo</figcaption>
            <video ref={b} src={take} muted={sound !== "take"} playsInline preload="auto" className={vid}
              onLoadedMetadata={() => seek(t)} onTimeUpdate={() => playing && sync()} /></figure>
        </div>
      ) : (
        <div className="relative mx-auto w-fit">
          <video ref={a} src={source} muted={sound !== "source"} playsInline preload="auto" className={vid}
            onLoadedMetadata={() => seek(t)} />
          <video ref={b} src={take} muted={sound !== "take"} playsInline preload="auto" style={{ opacity }}
            className={`${vid} absolute inset-0 h-full bg-transparent`} onLoadedMetadata={() => seek(t)}
            onTimeUpdate={() => playing && sync()} />
        </div>
      )}
      <input type="range" min={0} max={length} step={0.01} value={t} aria-label="Vị trí so sánh"
        onChange={(e) => { pause(); seek(Number(e.target.value)); }} className="w-full" />
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <Button size="sm" onClick={() => (playing ? pause() : play())}>{playing ? "Dừng" : "Phát cả hai"}</Button>
        <Button size="sm" variant="outline" aria-label="Lùi 1 khung" onClick={() => { pause(); seek(t - FRAME); }}>−1 khung</Button>
        <Button size="sm" variant="outline" aria-label="Tiến 1 khung" onClick={() => { pause(); seek(t + FRAME); }}>+1 khung</Button>
        <span className="tabular-nums">{t.toFixed(2)} / {length.toFixed(2)}s · gốc {(start + t).toFixed(2)}s</span>
        <span className="ml-auto flex items-center gap-1">Tốc độ
          {[0.25, 0.5, 1].map((r) => (
            <Button key={r} size="sm" variant={rate === r ? "default" : "outline"} onClick={() => setRate(r)}>{r}×</Button>
          ))}
        </span>
      </div>
      <div className="flex flex-wrap items-center gap-3 text-sm">
        <span className="flex items-center gap-1">Xem
          <Button size="sm" variant={mode === "side" ? "default" : "outline"} onClick={() => { pause(); setMode("side"); }}>Cạnh nhau</Button>
          <Button size="sm" variant={mode === "overlay" ? "default" : "outline"} onClick={() => { pause(); setMode("overlay"); }}>Chồng mờ</Button>
        </span>
        {mode === "overlay" && (
          <label className="flex items-center gap-1">Độ mờ bản tạo
            <input type="range" min={0} max={1} step={0.05} value={opacity} onChange={(e) => setOpacity(Number(e.target.value))} />
          </label>
        )}
        <span className="flex items-center gap-1">Tiếng
          {([["take", "Bản tạo"], ["source", "Gốc"], ["off", "Tắt"]] as const).map(([k, l]) => (
            <Button key={k} size="sm" variant={sound === k ? "default" : "outline"} onClick={() => setSound(k)}>{l}</Button>
          ))}
        </span>
      </div>
    </div>
  );
}
