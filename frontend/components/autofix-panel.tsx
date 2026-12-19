"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

export interface TakeScore {
  status: "running" | "done" | "error";
  error?: string;
  score?: number; auto?: number; judge?: number | null; motion?: boolean;
  parts?: { label: string; delta: number }[];
  review?: { scores: Record<string, number>; issues: string[]; by?: "muse" | "chatgpt"; note?: string } | null;
}

export interface Autofix {
  status: "running" | "done" | "error";
  round: number; rounds: number; target: number;
  step?: string | null; message?: string; best?: number | null; stop?: boolean;
  log: { round: number; task_id: string; score: number | null; error?: string }[];
}

const JUDGE_LABELS: Record<string, string> = {
  nhan_dang: "nhận dạng", chuyen_dong: "chuyển động", bo_cuc: "bố cục", loi_hinh: "lỗi hình", tong: "tổng",
};

export function ScoreView({ s }: { s: TakeScore }) {
  if (s.status === "running") return <div className="text-sm text-muted-foreground">Đang chấm điểm…</div>;
  if (s.status === "error") return <div className="text-sm text-destructive">Chấm điểm lỗi: {s.error}</div>;
  return (
    <details className="text-sm">
      <summary className="cursor-pointer">
        <span className="font-medium tabular-nums">Điểm {s.score}/100</span>
        <span className="text-muted-foreground tabular-nums"> · máy {s.auto}{s.judge !== null && s.judge !== undefined ? ` · ${s.review?.by === "chatgpt" ? "ChatGPT" : "Muse"} ${s.judge}/10` : ""}</span>
        {s.review?.note && <span className="text-amber-600 dark:text-amber-400"> · ChatGPT lỗi, đã chấm bằng Muse</span>}
      </summary>
      <div className="mt-1 space-y-1 pl-4 text-xs">
        {s.parts && s.parts.length > 0 ? (
          <ul className="space-y-0.5">{s.parts.map((p) => (
            <li key={p.label} className="tabular-nums"><span className="text-amber-600">{p.delta}</span> {p.label}</li>
          ))}</ul>
        ) : <div className="text-muted-foreground">{s.motion === false ? "Máy không thấy lỗi kỹ thuật." : "Máy không thấy lỗi."}</div>}
        {s.motion === false && (
          <div className="text-amber-600">
            Chưa có phân tích chuyển động nên máy không so được độ giống gốc
            {s.judge !== null && s.judge !== undefined ? "; điểm không vượt quá điểm Muse." : "."}
          </div>
        )}
        {s.review && (
          <>
            {s.review.note && <div className="text-amber-600 dark:text-amber-400">{s.review.note}</div>}
            <div className="text-muted-foreground tabular-nums">
              {s.review.by === "chatgpt" ? "ChatGPT" : "Muse"}: {Object.entries(s.review.scores).map(([k, v]) => `${JUDGE_LABELS[k] ?? k} ${v}`).join(" · ")}
            </div>
            {s.review.issues.length > 0 && <ul className="list-disc pl-4">{s.review.issues.map((x) => <li key={x}>{x}</li>)}</ul>}
          </>
        )}
      </div>
    </details>
  );
}

/** Generate → score → rewrite prompt → generate again, until the target score or the round limit. */
export function AutofixPanel({ af, busy, maxAttempts, onStart, onStop }: {
  af?: Autofix | null; busy: boolean; maxAttempts: number;
  onStart: (o: { target: number; rounds: number; judge: boolean; track: boolean }) => void;
  onStop: () => void;
}) {
  const [target, setTarget] = useState(af?.target ?? 75);
  const [rounds, setRounds] = useState(af?.rounds ?? 3);
  const [judge, setJudge] = useState(true);
  const [track, setTrack] = useState(true);
  const running = af?.status === "running";
  return (
    <div className="space-y-2 rounded border border-border p-3 text-sm">
      <div className="font-medium">Vòng tự sửa</div>
      <p className="text-xs text-muted-foreground">
        Tạo → chấm điểm → Muse sửa prompt theo lỗi → tạo lại, dừng khi đạt điểm mục tiêu hoặc hết vòng.
        Mỗi vòng tốn 1 lượt tạo video; vẫn theo giới hạn {maxAttempts} lần/đoạn và ngân sách dự án. Giữ bản điểm cao nhất để ghép.
      </p>
      <div className="flex flex-wrap items-center gap-3">
        <label className="flex items-center gap-1">Mục tiêu
          <Input type="number" min={1} max={100} value={target} disabled={running} className="w-16" onChange={(e) => setTarget(Number(e.target.value))} />điểm
        </label>
        <label className="flex items-center gap-1">Tối đa
          <Input type="number" min={1} max={10} value={rounds} disabled={running} className="w-14" onChange={(e) => setRounds(Number(e.target.value))} />vòng
        </label>
        <label className="flex items-center gap-1"><input type="checkbox" checked={judge} disabled={running} onChange={(e) => setJudge(e.target.checked)} />Muse chấm</label>
        <label className="flex items-center gap-1"><input type="checkbox" checked={track} disabled={running} onChange={(e) => setTrack(e.target.checked)} />Phân tích chuyển động</label>
        {running ? (
          <Button size="sm" variant="outline" disabled={af?.stop} onClick={onStop}>{af?.stop ? "Đang dừng…" : "Dừng"}</Button>
        ) : (
          <Button size="sm" disabled={busy} onClick={() => onStart({ target, rounds, judge, track })}>Chạy vòng tự sửa</Button>
        )}
      </div>
      {af && (
        <div className="space-y-1 text-xs">
          {running && <div className="text-muted-foreground">Vòng {af.round}/{af.rounds}: {af.step}</div>}
          {af.log.length > 0 && (
            <ol className="flex flex-wrap gap-x-3 tabular-nums">
              {af.log.map((x) => (
                <li key={x.task_id}>{x.round === 0 ? "Bản có sẵn" : `Vòng ${x.round}`}: {x.score === null ? `lỗi (${x.error})` : <span className={x.score >= af.target ? "font-medium" : ""}>{x.score}đ</span>}</li>
              ))}
            </ol>
          )}
          {!running && af.message && (
            <div className={af.status === "error" ? "text-destructive" : "text-muted-foreground"}>
              {af.message}{af.best !== null && af.best !== undefined ? ` · đang dùng bản ${af.best}đ để ghép` : ""}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
