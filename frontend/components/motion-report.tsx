"use client";

import { useState } from "react";

export interface MotionTrack {
  status: "running" | "done" | "error";
  error?: string;
  issues?: string[];
  ok?: boolean;
  summary?: {
    motion_corr: number | null; motion: { source: number; take: number };
    pose_mean: number | null; place_mean: number | null; pose_worst_t: number | null;
    camera: { source: number; take: number }; faces: { source: number; take: number };
  };
  series?: { t: number[]; source_flow: number[]; take_flow: number[]; pose: (number | null)[] };
}

// validated pair (dataviz validator, light + dark): source = orange, take = blue
const SRC = "text-[#eb6834] dark:text-[#d95926]";
const TAKE = "text-[#2a78d6] dark:text-[#3987e5]";
const W = 600, H = 110, PAD = 4;
const POSE_LIMIT = 0.35; // motion_track.POSE_MEAN_MAX

function path(t: number[], v: (number | null)[], max: number) {
  const x = (k: number) => PAD + (t[k] / (t[t.length - 1] || 1)) * (W - 2 * PAD);
  const y = (n: number) => H - PAD - (Math.min(n, max) / max) * (H - 2 * PAD);
  let d = "", pen = false;
  v.forEach((n, k) => {
    if (n === null) { pen = false; return; }  // gap where no pose was found
    d += `${pen ? "L" : "M"}${x(k).toFixed(1)},${y(n).toFixed(1)}`;
    pen = true;
  });
  return d;
}

/** One-axis line chart with a hover crosshair; values in text tokens, series identity in the stroke. */
function Chart({ title, t, lines, max, limit, unit }: {
  title: string; t: number[]; max: number; limit?: number; unit: string;
  lines: { label: string; cls: string; v: (number | null)[] }[];
}) {
  const [hover, setHover] = useState<number | null>(null);
  const k = hover;
  return (
    <figure className="space-y-1">
      <figcaption className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
        <span className="font-medium text-foreground">{title}</span>
        {lines.length > 1 && lines.map((l) => (
          <span key={l.label} className="flex items-center gap-1"><span className={`inline-block h-0.5 w-4 bg-current ${l.cls}`} />{l.label}</span>
        ))}
        <span className="ml-auto tabular-nums">
          {k !== null ? `${t[k].toFixed(2)}s · ${lines.map((l) => `${l.label} ${l.v[k] === null ? "—" : l.v[k]!.toFixed(3)}`).join(" · ")}` : `0–${t[t.length - 1]?.toFixed(1)}s`}
        </span>
      </figcaption>
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-28 rounded bg-muted/40" role="img" aria-label={title}
        onMouseLeave={() => setHover(null)}
        onMouseMove={(e) => {
          const r = e.currentTarget.getBoundingClientRect();
          const f = Math.min(Math.max((e.clientX - r.left) / r.width, 0), 1);
          setHover(Math.round(f * (t.length - 1)));
        }}>
        <line x1={PAD} x2={W - PAD} y1={H - PAD} y2={H - PAD} className="stroke-border" strokeWidth={1} />
        {limit !== undefined && (
          <line x1={PAD} x2={W - PAD} y1={H - PAD - (limit / max) * (H - 2 * PAD)} y2={H - PAD - (limit / max) * (H - 2 * PAD)}
            className="stroke-muted-foreground" strokeWidth={1} strokeDasharray="4 4" />
        )}
        {lines.map((l) => (
          <path key={l.label} d={path(t, l.v, max)} fill="none" stroke="currentColor" strokeWidth={2}
            strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke" className={l.cls} />
        ))}
        {k !== null && (
          <line x1={PAD + (t[k] / (t[t.length - 1] || 1)) * (W - 2 * PAD)} x2={PAD + (t[k] / (t[t.length - 1] || 1)) * (W - 2 * PAD)}
            y1={0} y2={H} className="stroke-foreground/40" strokeWidth={1} />
        )}
      </svg>
      <div className="text-[11px] text-muted-foreground">{unit}</div>
    </figure>
  );
}

export function MotionReport({ track }: { track: MotionTrack }) {
  if (track.status === "running") return <div className="text-sm text-muted-foreground">Đang phân tích tư thế, mặt, tay và chuyển động… (khoảng 10–30 giây)</div>;
  if (track.status === "error") return <div className="text-sm text-destructive">Phân tích lỗi: {track.error}</div>;
  const s = track.summary!, d = track.series!;
  const flowMax = Math.max(0.01, ...d.source_flow, ...d.take_flow) * 1.1;
  const poseMax = Math.max(POSE_LIMIT * 2, ...d.pose.filter((x): x is number => x !== null)) * 1.1;
  const pct = (x: number) => `${Math.round(x * 100)}%`;
  return (
    <div className="space-y-3 rounded border border-border p-3 text-sm">
      <div className={track.ok ? "text-muted-foreground" : "text-amber-600"}>
        {track.ok ? "Chuyển động, tư thế, mặt và tay khớp gốc." : (
          <ul className="list-disc pl-5 space-y-0.5">{track.issues!.map((x) => <li key={x}>{x}</li>)}</ul>
        )}
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground tabular-nums">
        <span>Khớp nhịp chuyển động: {s.motion_corr === null ? "— (một bên gần như đứng yên)" : s.motion_corr.toFixed(2)}</span>
        <span>Lệch tư thế: {s.pose_mean === null ? "— (gốc hoặc bản tạo không thấy người)" : `${s.pose_mean.toFixed(2)} vai`}</span>
        <span>Lệch vị trí: {s.place_mean === null ? "—" : pct(s.place_mean)}</span>
        <span>Thấy mặt: gốc {pct(s.faces.source)} · bản tạo {pct(s.faces.take)} khung</span>
        <span>Máy lia: gốc {s.camera.source.toFixed(3)} · bản tạo {s.camera.take.toFixed(3)} khung/giây</span>
      </div>
      <Chart title="Cường độ chuyển động" t={d.t} max={flowMax} unit="Optical flow, độ rộng khung mỗi giây"
        lines={[{ label: "Gốc", cls: SRC, v: d.source_flow }, { label: "Bản tạo", cls: TAKE, v: d.take_flow }]} />
      {d.pose.some((x) => x !== null) && <Chart title="Lệch tư thế so với gốc" t={d.t} max={poseMax} limit={POSE_LIMIT}
        unit={`Độ rộng vai, sau khi căn vị trí và cỡ người; vạch đứt = ngưỡng ${POSE_LIMIT}; khoảng trống = không thấy người`}
        lines={[{ label: "Lệch", cls: TAKE, v: d.pose }]} />}
    </div>
  );
}
