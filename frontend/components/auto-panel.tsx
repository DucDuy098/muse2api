"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

export interface AutoState {
  status: "running" | "waiting" | "done" | "error" | "stopped";
  mode: "assist" | "auto"; step?: string | null; message?: string; stop?: boolean;
  log?: { at: number; text: string }[];
}
export interface PipelineOpts {
  mode: "assist" | "auto"; target: number; rounds: number; judge: boolean; track: boolean; clean: boolean; assemble: boolean;
}
export interface VariantRow {
  id: string; name: string; lang: string; cast: string[];
  auto: AutoState | null; assembly: { status: string; error?: string } | null;
}
interface LibItem { id: string; name: string }

const sel = "h-8 rounded-md border border-input bg-transparent px-2 text-sm";
const STATUS: Record<string, string> = {
  running: "đang chạy", waiting: "chờ duyệt", done: "xong", error: "lỗi", stopped: "đã dừng",
};

function OptsForm({ o, set, disabled, hasCast }: { o: PipelineOpts; set: (o: PipelineOpts) => void; disabled: boolean; hasCast: boolean }) {
  return (
    <div className="flex flex-wrap items-center gap-3 text-sm">
      <select className={sel} value={o.mode} disabled={disabled} aria-label="Chế độ" onChange={(e) => set({ ...o, mode: e.target.value as PipelineOpts["mode"] })}>
        <option value="assist">Hỗ trợ — dừng sau khi viết prompt để duyệt</option>
        <option value="auto">Tự động — chạy hết tới bản ghép</option>
      </select>
      <label className="flex items-center gap-1">Mục tiêu
        <Input type="number" min={1} max={100} value={o.target} disabled={disabled} className="w-16" onChange={(e) => set({ ...o, target: Number(e.target.value) })} />điểm
      </label>
      <label className="flex items-center gap-1">Tối đa
        <Input type="number" min={1} max={10} value={o.rounds} disabled={disabled} className="w-14" onChange={(e) => set({ ...o, rounds: Number(e.target.value) })} />vòng/đoạn
      </label>
      <label className="flex items-center gap-1"><input type="checkbox" checked={o.judge} disabled={disabled} onChange={(e) => set({ ...o, judge: e.target.checked })} />Muse chấm</label>
      <label className="flex items-center gap-1"><input type="checkbox" checked={o.track} disabled={disabled} onChange={(e) => set({ ...o, track: e.target.checked })} />Phân tích chuyển động</label>
      <label className="flex items-center gap-1" title={hasCast ? "" : "Chỉ khi thay nhân vật"}>
        <input type="checkbox" checked={o.clean} disabled={disabled} onChange={(e) => set({ ...o, clean: e.target.checked })} />Khung sạch có nhân vật mới
      </label>
      <label className="flex items-center gap-1"><input type="checkbox" checked={o.assemble} disabled={disabled} onChange={(e) => set({ ...o, assemble: e.target.checked })} />Ghép khi xong</label>
    </div>
  );
}

export const DEFAULT_OPTS: PipelineOpts = { mode: "assist", target: 75, rounds: 2, judge: true, track: true, clean: true, assemble: true };

/** Assisted / automatic run of the whole project: prompts → (review) → self-correction per segment → assembly. */
export function AutoPanel({ auto, busy, hasCast, onStart, onContinue, onStop }: {
  auto?: AutoState | null; busy: boolean; hasCast: boolean;
  onStart: (o: PipelineOpts) => void; onContinue: () => void; onStop: () => void;
}) {
  const [o, setO] = useState<PipelineOpts>(DEFAULT_OPTS);
  const running = auto?.status === "running";
  return (
    <div className="space-y-2 text-sm">
      <p className="text-xs text-muted-foreground">
        Không chọn gì thì làm tay như các nút bên dưới. Hỗ trợ: Muse viết prompt (và khung sạch khi thay nhân vật) rồi dừng cho bạn duyệt.
        Tự động: chạy luôn vòng tự sửa từng đoạn theo thứ tự rồi ghép, theo giới hạn lần tạo và ngân sách của dự án.
      </p>
      <OptsForm o={o} set={setO} disabled={running} hasCast={hasCast} />
      <div className="flex flex-wrap items-center gap-2">
        {running ? (
          <Button size="sm" variant="outline" disabled={auto?.stop} onClick={onStop}>{auto?.stop ? "Đang dừng…" : "Dừng"}</Button>
        ) : (
          <Button size="sm" disabled={busy} onClick={() => onStart(o)}>{o.mode === "assist" ? "Chạy chế độ hỗ trợ" : "Chạy tự động"}</Button>
        )}
        {auto?.status === "waiting" && (
          <>
            <Button size="sm" disabled={busy} onClick={onContinue}>Tiếp tục: tạo video và ghép</Button>
            <Button size="sm" variant="outline" disabled={busy} onClick={onStop}>Huỷ</Button>
          </>
        )}
        {auto && <span className={auto.status === "error" ? "text-destructive" : "text-muted-foreground"}>
          {auto.status === "running" ? auto.step : auto.message}
        </span>}
      </div>
      {auto?.log && auto.log.length > 0 && (
        <details className="text-xs text-muted-foreground">
          <summary className="cursor-pointer">Nhật ký ({auto.log.length})</summary>
          <ol className="mt-1 space-y-0.5 pl-4 list-decimal">{auto.log.map((x, k) => <li key={k}>{x.text}</li>)}</ol>
        </details>
      )}
    </div>
  );
}

interface Draft { name: string; characters: string[]; product: string; lang: "vi" | "en" }

/** Copies of this project with other characters / products / languages, and a batch run over all of them. */
export function VariantsPanel({ rows, chars, products, busy, onCreate, onRun, onOpen }: {
  rows: VariantRow[]; chars: LibItem[]; products: LibItem[]; busy: boolean;
  onCreate: (v: { name: string; characters: string[]; product: string | null; lang: string }[]) => void;
  onRun: (o: PipelineOpts) => void; onOpen: (id: string) => void;
}) {
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const [o, setO] = useState<PipelineOpts>({ ...DEFAULT_OPTS, mode: "auto" });
  const edit = (k: number, patch: Partial<Draft>) => setDrafts((d) => d.map((x, j) => (j === k ? { ...x, ...patch } : x)));
  const anyRunning = rows.some((r) => r.auto?.status === "running");
  return (
    <div className="space-y-3 text-sm">
      {rows.length > 0 && (
        <table className="w-full text-left text-sm">
          <thead className="text-xs text-muted-foreground"><tr><th className="py-1">Biến thể</th><th>Nhân vật/sản phẩm</th><th>Ngôn ngữ</th><th>Chạy</th><th>Bản ghép</th><th /></tr></thead>
          <tbody>{rows.map((r) => (
            <tr key={r.id} className="border-t border-border">
              <td className="py-1">{r.name}</td>
              <td>{r.cast.join(", ") || "giữ như gốc"}</td>
              <td>{r.lang === "en" ? "English" : "Tiếng Việt"}</td>
              <td title={r.auto?.message}>{r.auto ? `${STATUS[r.auto.status] ?? r.auto.status}${r.auto.status === "running" && r.auto.step ? ` — ${r.auto.step}` : ""}` : "—"}</td>
              <td className={r.assembly?.status === "error" ? "text-destructive" : ""}>{r.assembly ? (r.assembly.status === "done" ? "có" : STATUS[r.assembly.status] ?? r.assembly.status) : "—"}</td>
              <td><Button size="sm" variant="outline" onClick={() => onOpen(r.id)}>Mở</Button></td>
            </tr>
          ))}</tbody>
        </table>
      )}
      {drafts.map((d, k) => (
        <div key={k} className="flex flex-wrap items-center gap-2 rounded border border-border p-2">
          <Input value={d.name} placeholder="Tên biến thể" maxLength={100} className="w-44" onChange={(e) => edit(k, { name: e.target.value })} />
          <span className="text-xs text-muted-foreground">Nhân vật:</span>
          {chars.length === 0 && <span className="text-xs text-muted-foreground">thư viện trống</span>}
          {chars.map((c) => (
            <label key={c.id} className="flex items-center gap-1">
              <input type="checkbox" checked={d.characters.includes(c.id)}
                disabled={!d.characters.includes(c.id) && d.characters.length >= 3}
                onChange={(e) => edit(k, { characters: e.target.checked ? [...d.characters, c.id] : d.characters.filter((x) => x !== c.id) })} />{c.name}
            </label>
          ))}
          <select className={sel} value={d.product} aria-label="Sản phẩm" onChange={(e) => edit(k, { product: e.target.value })}>
            <option value="">Không thay sản phẩm</option>
            {products.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
          </select>
          <select className={sel} value={d.lang} aria-label="Ngôn ngữ prompt" onChange={(e) => edit(k, { lang: e.target.value as Draft["lang"] })}>
            <option value="vi">Tiếng Việt</option><option value="en">English</option>
          </select>
          <Button size="sm" variant="outline" onClick={() => setDrafts((x) => x.filter((_, j) => j !== k))}>Bỏ</Button>
        </div>
      ))}
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" disabled={drafts.length >= 10}
          onClick={() => setDrafts((x) => [...x, { name: `Biến thể ${rows.length + x.length + 1}`, characters: [], product: "", lang: "vi" }])}>Thêm biến thể</Button>
        {drafts.length > 0 && (
          <Button size="sm" disabled={busy || drafts.some((d) => !d.name.trim())}
            onClick={() => { onCreate(drafts.map((d) => ({ name: d.name.trim(), characters: d.characters, product: d.product || null, lang: d.lang }))); setDrafts([]); }}>
            Tạo {drafts.length} biến thể
          </Button>
        )}
      </div>
      {rows.length > 0 && (
        <div className="space-y-2 rounded border border-border p-3">
          <div className="font-medium">Chạy hàng loạt tất cả biến thể</div>
          <p className="text-xs text-muted-foreground">Lần lượt từng biến thể (Muse chạy một việc một lúc). Mỗi biến thể theo giới hạn lần tạo và ngân sách riêng của nó; chữ, lồng tiếng và kích thước xuất lấy từ dự án gốc lúc tạo biến thể.</p>
          <OptsForm o={o} set={setO} disabled={anyRunning} hasCast />
          <Button size="sm" disabled={busy || anyRunning} onClick={() => onRun(o)}>{anyRunning ? "Đang chạy hàng loạt…" : `Chạy ${rows.length} biến thể`}</Button>
        </div>
      )}
    </div>
  );
}
