"use client";

import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { ArrowDown, ArrowUp, X } from "lucide-react";
import { api, ApiError } from "@/lib/api";
import type { FilmJob, MediaItem } from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Progress } from "@/components/ui/progress";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";

type SubtitleMode = "burn" | "soft" | "none";
interface SceneDraft { item: MediaItem; text: string; trimStart: number; trimEnd: number }

const MODES: Record<SubtitleMode, string> = { burn: "In vào hình", soft: "Track phụ đề (bật/tắt được)", none: "Không phụ đề" };

// Mounted only while open, so scene drafts start fresh from the current selection each time.
export function FilmDialog({ items, onClose, onDone }: {
  items: MediaItem[];
  onClose: () => void;
  onDone: (job: FilmJob) => void;
}) {
  const [scenes, setScenes] = useState<SceneDraft[]>(() =>
    // A continuing scene opens on the previous scene's last frame; trimming 0.1s avoids showing it twice.
    items.map((item) => ({ item, text: item.dialogue ?? "", trimStart: item.continues ? 0.1 : 0, trimEnd: 0 })));
  const [crossfade, setCrossfade] = useState(true);
  const [mode, setMode] = useState<SubtitleMode>("burn");
  const [srt, setSrt] = useState<{ name: string; text: string } | null>(null);
  const [job, setJob] = useState<FilmJob | null>(null);
  const timer = useRef<ReturnType<typeof setInterval> | null>(null);

  useEffect(() => () => { if (timer.current) clearInterval(timer.current); }, []);

  const running = job?.status === "running";
  const update = (i: number, patch: Partial<SceneDraft>) =>
    setScenes((s) => s.map((x, k) => (k === i ? { ...x, ...patch } : x)));
  const move = (i: number, d: number) =>
    setScenes((s) => {
      const j = i + d;
      if (j < 0 || j >= s.length) return s;
      const next = [...s];
      [next[i], next[j]] = [next[j], next[i]];
      return next;
    });

  async function loadSrt(file: File | undefined) {
    if (!file) return;
    setSrt({ name: file.name, text: await file.text() });
  }

  async function submit() {
    try {
      const { id } = await api.post<{ id: string }>("/admin/films", {
        scenes: scenes.map((s) => ({ name: s.item.name, text: s.text, trim_start: s.trimStart, trim_end: s.trimEnd })),
        crossfade,
        subtitle_mode: mode,
        srt: srt?.text ?? null,
      });
      setJob({ id, status: "running", progress: 0 });
      timer.current = setInterval(async () => {
        try {
          const j = await api.get<FilmJob>(`/admin/films/${id}`);
          setJob(j);
          if (j.status === "running") return;
          if (timer.current) clearInterval(timer.current);
          if (j.status === "done") {
            toast.success(`Đã xuất ${j.filename}`);
            setJob(null);
            onDone(j);
          } else toast.error(j.error || "Ghép phim lỗi");
        } catch (err) {
          if (timer.current) clearInterval(timer.current);
          setJob(null);
          toast.error(err instanceof ApiError ? err.message : "Mất kết nối khi theo dõi tiến độ");
        }
      }, 1000);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Không gửi được yêu cầu ghép phim");
    }
  }

  return (
    <Dialog open onOpenChange={(o) => !o && !running && onClose()}>
      <DialogContent className="sm:max-w-3xl max-h-[90vh] overflow-y-auto" showCloseButton={!running}>
        <DialogTitle>Ghép {scenes.length} cảnh thành phim</DialogTitle>
        <ol className="space-y-3">
          {scenes.map((s, i) => (
            <li key={s.item.name} className="flex gap-3 rounded border border-border p-2">
              <div className="w-36 shrink-0 space-y-1">
                <video src={api.base + s.item.url} className="aspect-video w-full rounded object-cover" muted preload="metadata" />
                <div className="flex items-center gap-1 text-xs text-muted-foreground">
                  <span className="mr-auto font-medium">Cảnh {i + 1}</span>
                  <Button size="icon-xs" variant="ghost" aria-label="Lên" disabled={running || i === 0} onClick={() => move(i, -1)}><ArrowUp /></Button>
                  <Button size="icon-xs" variant="ghost" aria-label="Xuống" disabled={running || i === scenes.length - 1} onClick={() => move(i, 1)}><ArrowDown /></Button>
                  <Button size="icon-xs" variant="ghost" aria-label="Bỏ cảnh" disabled={running || scenes.length === 1}
                    onClick={() => setScenes((x) => x.filter((_, k) => k !== i))}><X /></Button>
                </div>
              </div>
              <div className="flex-1 space-y-2">
                {srt ? (
                  <p className="text-xs text-muted-foreground truncate" title={s.item.prompt}>{s.item.prompt || s.item.name}</p>
                ) : (
                  <Textarea rows={2} placeholder="Lời thoại (mỗi dòng một câu)" value={s.text} disabled={running}
                    onChange={(e) => update(i, { text: e.target.value })} />
                )}
                <div className="flex gap-3 text-xs">
                  {(["trimStart", "trimEnd"] as const).map((k) => (
                    <label key={k} className="flex items-center gap-1">
                      {k === "trimStart" ? "Cắt đầu" : "Cắt cuối"}
                      <Input type="number" min={0} max={5} step={0.1} className="h-7 w-16" value={s[k]} disabled={running}
                        onChange={(e) => update(i, { [k]: Math.min(5, Math.max(0, Number(e.target.value) || 0)) })} />
                      giây
                    </label>
                  ))}
                </div>
              </div>
            </li>
          ))}
        </ol>

        <div className="flex flex-wrap items-end gap-4 border-t border-border pt-3">
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={crossfade} disabled={running} onChange={(e) => setCrossfade(e.target.checked)} />
            Chuyển cảnh mờ
          </label>
          <div className="space-y-1">
            <Label>Phụ đề</Label>
            <Select value={mode} onValueChange={(v) => v && setMode(v as SubtitleMode)} disabled={running}>
              <SelectTrigger className="w-56"><SelectValue>{MODES[mode]}</SelectValue></SelectTrigger>
              <SelectContent>
                {(Object.keys(MODES) as SubtitleMode[]).map((m) => <SelectItem key={m} value={m}>{MODES[m]}</SelectItem>)}
              </SelectContent>
            </Select>
          </div>
          <div className="space-y-1">
            <Label htmlFor="film-srt">File .srt (thay cho lời thoại từng cảnh)</Label>
            {srt ? (
              <div className="flex items-center gap-2 text-sm">
                Dùng file {srt.name}
                <Button size="xs" variant="ghost" disabled={running} onClick={() => setSrt(null)}>Bỏ</Button>
              </div>
            ) : (
              <Input id="film-srt" type="file" accept=".srt" className="w-56" disabled={running}
                onChange={(e) => loadSrt(e.target.files?.[0])} />
            )}
          </div>
        </div>

        {running && (
          <div className="space-y-1 text-sm">
            <Progress value={(job?.progress ?? 0) * 100} />
            <p className="text-muted-foreground">Đang ghép… {Math.round((job?.progress ?? 0) * 100)}%</p>
          </div>
        )}
        <div className="flex justify-end">
          <Button onClick={submit} disabled={running || scenes.length === 0}>Xuất phim</Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
