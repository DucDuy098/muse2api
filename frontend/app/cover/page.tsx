"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { Trash2 } from "lucide-react";
import { api, ApiError } from "@/lib/api";
import type { Account, LibraryCharacter } from "@/lib/types";
import { Badge } from "@/components/ui/badge";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ComparePlayer } from "@/components/compare-player";
import { MotionReport, type MotionTrack } from "@/components/motion-report";
import { AutofixPanel, ScoreView, type Autofix, type TakeScore } from "@/components/autofix-panel";
import { copyText, FinishPanel, type Finish, type Stems, type VoiceFile } from "@/components/finish-panel";
import { AutoPanel, VariantsPanel, type AutoState, type VariantRow } from "@/components/auto-panel";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";

interface Task { task_id: string; status: string; progress?: number | null; error?: string | null; url?: string | null; filename?: string | null }
interface ClipCheck { ok: boolean; issues: string[]; duration: number; start_match: number | null }
interface Attempt extends Task { prompt: string; at: number; frame?: "source" | "clean" | "chain"; check?: ClipCheck; track?: MotionTrack; score?: TakeScore }
interface Segment {
  start: number; end: number; continues: boolean; tier: "micro" | "strong"; tier_guess: string; motion: number;
  frame_t: number; notes: string; prompt: string; image_prompt: string; warnings: string; vague: string[];
  attempts: Attempt[]; clean: (Task & { cast?: string[] }) | null; use_clean: boolean; chosen?: string | null;
  chain?: boolean; waiting_chain?: boolean; chain_error?: string | null; autofix?: Autofix | null;
  text?: { text: string; band: "top" | "middle" | "bottom" }[] | null;
}
interface Project {
  id: string; name: string; source: string; motion: number; cuts: number[];
  info: { width: number; height: number; fps: number | null; duration: number; has_audio: boolean; video_codec: string };
  audio: { silent: boolean; bpm: number | null; beat: number | null; peaks: { t: number; db: number }[] } | null;
  frames: { name: string; t: number }[];
  segments: Segment[];
  assembly: { status: string; filename?: string; url?: string; error?: string; keep_audio?: boolean; size?: string;
    caption?: string; hooks?: { text: string; filename: string; url: string; caption?: string }[]; total?: number } | null;
  finish?: Finish | null; voice?: VoiceFile | null; stems?: Stems | null;
  cast: { characters: string[]; product: string | null };
  cast_lines: { kind: "character" | "product"; id: string; name: string; images: number[]; dropped: number }[];
  limits: { max_attempts: number; budget: number }; used: number;
  auto?: AutoState | null; parent?: string; variant_rows: VariantRow[]; lang?: "vi" | "en"; brain?: "muse" | "chatgpt"; gpt_video?: boolean;
}
interface GptStatus { running: boolean; logged_in: boolean; challenge: boolean }
interface ProjectRow { id: string; name: string; created: number; duration: number; segments: number }

const LAST_KEY = "cover-last-project";
const TIERS = { micro: "Vi sinh lý (cận, selfie)", strong: "Động từ mạnh (toàn thân, nhảy, nhiều cú máy)" };
const live = (s?: string) => s === "queued" || s === "processing";

export default function CoverPage() {
  const [rows, setRows] = useState<ProjectRow[]>([]);
  const [p, setP] = useState<Project | null>(null);
  const [uploading, setUploading] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [lang, setLang] = useState<"vi" | "en">("vi");
  const [gpt, setGpt] = useState<GptStatus | null>(null);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [accountId, setAccountId] = useState("auto");
  const [issues, setIssues] = useState<Record<number, string>>({});
  const [chars, setChars] = useState<LibraryCharacter[]>([]);
  const [products, setProducts] = useState<LibraryCharacter[]>([]);
  const fileRef = useRef<HTMLInputElement>(null);
  const nameRef = useRef<HTMLInputElement>(null);

  const file = (name: string) => `${api.base}/admin/cover/${p?.id}/files/${name}`;
  const preview = `${api.base}/admin/cover/${p?.id}/preview.mp4`;
  const [compare, setCompare] = useState<number | null>(null); // segment index; -1 = the assembled cover
  const loadRows = useCallback(() => api.get<ProjectRow[]>("/admin/cover").then(setRows).catch(() => {}), []);
  const open = useCallback((id: string) => api.get<Project>(`/admin/cover/${id}`).then((x) => {
    setP(x);
    if (x.lang) setLang(x.lang); // a variant writes prompts in its own language
    try { localStorage.setItem(LAST_KEY, id); } catch { /* storage blocked */ }
  }).catch(() => setP(null)), []);

  useEffect(() => {
    loadRows();
    api.get<{ accounts: Account[] }>("/admin/accounts").then((d) => setAccounts(d.accounts)).catch(() => {});
    api.get<LibraryCharacter[]>("/admin/characters").then(setChars).catch(() => {});
    api.get<LibraryCharacter[]>("/admin/products").then(setProducts).catch(() => {});
    let last: string | null = null;
    try { last = localStorage.getItem(LAST_KEY); } catch { /* storage blocked */ }
    if (last) open(last);
  }, [loadRows, open]);

  // Poll while Muse tasks or the assembly are still running.
  const running = !!p && (p.assembly?.status === "running" || p.auto?.status === "running" || p.stems?.status === "running" ||
    p.variant_rows.some((v) => v.auto?.status === "running") ||
    p.segments.some((s) => s.waiting_chain || s.attempts.some((a) => live(a.status) || a.track?.status === "running" || a.score?.status === "running")
      || s.autofix?.status === "running" || live(s.clean?.status)));
  useEffect(() => {
    if (!running || !p) return;
    const t = setInterval(() => open(p.id), 4000);
    return () => clearInterval(t);
  }, [running, p, open]);

  async function act(key: string, fn: () => Promise<Project>, ok?: string) {
    setBusy(key);
    try {
      setP(await fn());
      if (ok) toast.success(ok);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Lỗi không rõ");
    } finally {
      setBusy(null);
    }
  }

  async function upload() {
    const f = fileRef.current?.files?.[0];
    if (!f) return toast.error("Chọn video tham chiếu trước");
    const form = new FormData();
    form.append("file", f);
    form.append("name", nameRef.current?.value || "");
    setUploading(true);
    try {
      const res = await fetch(`${api.base}/admin/cover`, { method: "POST", body: form, credentials: "include" });
      const body = await res.json();
      if (!res.ok) throw new Error(body.detail || res.statusText);
      setP(body);
      try { localStorage.setItem(LAST_KEY, body.id); } catch { /* storage blocked */ }
      loadRows();
      toast.success(`Đã đo xong: ${body.segments.length} đoạn`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Không phân tích được video");
    } finally {
      setUploading(false);
    }
  }

  const patch = (i: number, body: Partial<Segment>) =>
    act(`patch${i}`, () => api.patch<Project>(`/admin/cover/${p!.id}/segments/${i}`, body));
  const setLocal = (i: number, body: Partial<Segment>) =>
    setP((x) => x && { ...x, segments: x.segments.map((s, k) => (k === i ? { ...s, ...body } : s)) });

  async function remove(id: string) {
    if (!confirm("Xoá dự án cover này (video gốc, khung hình, prompt)? Video đã tạo vẫn còn trong Thư viện.")) return;
    await api.delete(`/admin/cover/${id}`).catch(() => {});
    if (p?.id === id) setP(null);
    loadRows();
  }

  const writeAll = async () => {
    if (!p) return;
    for (let i = 0; i < p.segments.length; i++) {
      await act(`write${i}`, () => api.post<Project>(`/admin/cover/${p.id}/segments/${i}/write`, { lang }));
    }
  };
  const allDone = !!p && p.segments.every((s) => s.attempts.some((a) => a.status === "completed"));
  const setCast = (cast: Project["cast"]) =>
    act("cast", () => api.patch<Project>(`/admin/cover/${p!.id}/cast`, cast));
  const setLimits = (lim: Project["limits"]) =>
    act("limits", () => api.patch<Project>(`/admin/cover/${p!.id}/limits`, lim), "Đã lưu giới hạn");
  const brain = p?.brain ?? "muse";
  const brainName = brain === "chatgpt" ? "ChatGPT" : "Muse"; // who reads frames, writes prompts and judges
  const checkGpt = () => api.get<GptStatus>("/admin/cover-chatgpt/status").then(setGpt).catch(() => setGpt(null));
  useEffect(() => { if (brain === "chatgpt") checkGpt(); }, [brain]); // eslint-disable-line react-hooks/exhaustive-deps
  const setBrain = (b: string) => act("brain", () => api.patch<Project>(`/admin/cover/${p!.id}/brain`, { brain: b }));
  const openGpt = () => act("gptopen", async () => {
    setGpt(await api.post<GptStatus>("/admin/cover-chatgpt/open", {}));
    return p!;
  }, "Đã mở Chrome ChatGPT. Đăng nhập, chọn model rồi bấm Kiểm tra");
  const imgRange = (n: number[]) => (n.length > 1 ? `Ảnh ${n[0]}–${n[n.length - 1]}` : n.length ? `Ảnh ${n[0]}` : "không có ảnh");

  return (
    <div className="space-y-4 max-w-6xl">
      <div>
        <h1 className="text-xl font-semibold">Cover Viral</h1>
        <p className="text-sm text-muted-foreground">
          Đo video mẫu bằng máy → Muse đọc khung hình + lưới 10% để viết prompt theo đoạn ≤10 giây → tạo từng đoạn từ khung đầu → ghép lại đúng nhịp gốc.
          Chỉ dùng video bạn có quyền tham khảo; nhân vật, sản phẩm nên là của bạn.
        </p>
      </div>

      <Card>
        <CardContent className="pt-4 flex flex-wrap items-end gap-3">
          <div className="space-y-1">
            <Label htmlFor="src">Video mẫu (MP4/MOV/WEBM, ≤ 90 giây, ≤ 300 MB)</Label>
            <Input id="src" ref={fileRef} type="file" accept="video/mp4,video/quicktime,video/webm,.m4v" className="w-80" />
          </div>
          <div className="space-y-1">
            <Label htmlFor="pname">Tên dự án</Label>
            <Input id="pname" ref={nameRef} className="w-56" placeholder="Tuỳ chọn" />
          </div>
          <Button onClick={upload} disabled={uploading}>{uploading ? "Đang đo video…" : "Phân tích"}</Button>
          {rows.length > 0 && (
            <Select value={p?.id ?? ""} onValueChange={(id) => id && open(id)}>
              <SelectTrigger className="w-64"><SelectValue placeholder="Mở dự án cũ">{p ? p.name : undefined}</SelectValue></SelectTrigger>
              <SelectContent>
                {rows.map((r) => (
                  <SelectItem key={r.id} value={r.id}>{r.name} · {r.duration.toFixed(1)}s · {r.segments} đoạn</SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
          {p && <Button variant="ghost" size="icon" title="Xoá dự án" onClick={() => remove(p.id)}><Trash2 className="size-4" /></Button>}
        </CardContent>
      </Card>

      {p && (
        <>
          <Card>
            <CardHeader><CardTitle className="text-base">Số đo bằng máy — {p.name}</CardTitle></CardHeader>
            <CardContent className="grid md:grid-cols-[240px_1fr] gap-4">
              <video src={file(p.source)} controls className="w-full max-h-96 bg-black rounded" />
              <div className="text-sm space-y-1">
                <div>Khung hình: <b>{p.info.width}×{p.info.height}</b>, {p.info.fps ?? "?"} fps, dài <b>{p.info.duration.toFixed(2)}s</b> ({p.info.video_codec})</div>
                <div>Điểm cắt cảnh: {p.cuts.length ? p.cuts.map((c) => c.toFixed(2) + "s").join(", ") : "không có (một cú máy liền)"}</div>
                <div>Mức chuyển động: {p.motion} <span className="text-muted-foreground">(ước lượng từ chênh lệch khung)</span></div>
                <div>Âm thanh: {!p.audio ? "không có tiếng" : p.audio.silent ? "gần như im lặng" :
                  `${p.audio.bpm ? `~${p.audio.bpm} BPM (mỗi nhịp ${p.audio.beat}s)` : "không có nhịp đều"}; đỉnh mạnh: ${
                    p.audio.peaks.map((x) => `${x.t}s (+${x.db}dB)`).join(", ") || "không"}`}</div>
                <div className="text-muted-foreground">Muse chỉ xuất tối đa ~720p/24fps và ~10 giây mỗi lần, nên video được chia {p.segments.length} đoạn, ưu tiên cắt đúng điểm cắt cảnh gốc.</div>
                <div className="flex flex-wrap items-end gap-3 pt-2">
                  <div className="space-y-1">
                    <Label>Ngôn ngữ prompt</Label>
                    <Select value={lang} onValueChange={(v) => v && setLang(v as "vi" | "en")}>
                      <SelectTrigger className="w-40"><SelectValue>{lang === "vi" ? "Tiếng Việt" : "English (TikTok US)"}</SelectValue></SelectTrigger>
                      <SelectContent><SelectItem value="vi">Tiếng Việt</SelectItem><SelectItem value="en">English (TikTok US)</SelectItem></SelectContent>
                    </Select>
                  </div>
                  <div className="space-y-1">
                    <Label>Não AI (đọc frame, viết prompt, chấm)</Label>
                    <Select value={brain} onValueChange={(v) => v && setBrain(v)}>
                      <SelectTrigger className="w-36"><SelectValue>{brain === "chatgpt" ? "ChatGPT web" : "Muse"}</SelectValue></SelectTrigger>
                      <SelectContent><SelectItem value="muse">Muse</SelectItem><SelectItem value="chatgpt">ChatGPT web</SelectItem></SelectContent>
                    </Select>
                  </div>
                  {brain === "chatgpt" && (
                    <div className="space-y-1">
                      <Label>ChatGPT</Label>
                      <div className="flex items-center gap-2">
                        <Badge variant={gpt?.logged_in && !gpt.challenge ? "default" : "destructive"}>
                          {!gpt?.running ? "Chưa mở" : gpt.challenge ? "Cần xác minh" : gpt.logged_in ? "Đã đăng nhập" : "Chưa đăng nhập"}
                        </Badge>
                        <Button size="sm" variant="outline" onClick={openGpt} disabled={!!busy}>Mở ChatGPT để đăng nhập</Button>
                        <Button size="sm" variant="ghost" onClick={checkGpt}>Kiểm tra</Button>
                      </div>
                      <label className="flex items-center gap-2 text-sm">
                        <input type="checkbox" checked={!!p.gpt_video} disabled={!!busy}
                          onChange={(e) => act("brain", () => api.patch<Project>(`/admin/cover/${p.id}/brain`, { video: e.target.checked }))} />
                        Gửi kèm video đoạn để ChatGPT tự trích khung (chậm hơn, cần bản có Python)
                      </label>
                      <p className="text-xs text-muted-foreground max-w-xs">Server trên VPS: chạy 05_MO_CHATGPT.bat trên PC (mở Chrome ChatGPT và nối lên VPS), giữ cửa sổ đó mở. OpenAI không cho tự động hóa ChatGPT web, tài khoản có thể bị khóa: nên dùng tài khoản phụ. ChatGPT lỗi thì tự dùng Muse.</p>
                    </div>
                  )}
                  <div className="space-y-1">
                    <Label>Tài khoản tạo video</Label>
                    <Select value={accountId} onValueChange={(v) => v && setAccountId(v)}>
                      <SelectTrigger className="w-48"><SelectValue>{accountId === "auto" ? "Tự chọn" : accounts.find((a) => a.id === accountId)?.label ?? accountId}</SelectValue></SelectTrigger>
                      <SelectContent>
                        <SelectItem value="auto">Tự chọn</SelectItem>
                        {accounts.filter((a) => a.enabled).map((a) => <SelectItem key={a.id} value={a.id}>{a.label || a.id}</SelectItem>)}
                      </SelectContent>
                    </Select>
                  </div>
                  <div className="space-y-1" key={`lim-${p.id}-${p.limits.max_attempts}-${p.limits.budget}`}>
                    <Label>Giới hạn (mỗi đoạn / cả dự án)</Label>
                    <div className="flex items-center gap-1 text-sm">
                      <Input type="number" min={1} max={50} defaultValue={p.limits.max_attempts} className="w-16" aria-label="Số lần tạo tối đa mỗi đoạn"
                        onBlur={(e) => setLimits({ ...p.limits, max_attempts: Number(e.target.value) })} />
                      <span>lần /</span>
                      <Input type="number" min={1} max={1000} defaultValue={p.limits.budget} className="w-20" aria-label="Tổng lượt tạo của dự án"
                        onBlur={(e) => setLimits({ ...p.limits, budget: Number(e.target.value) })} />
                      <span className={p.used >= p.limits.budget ? "text-destructive" : "text-muted-foreground"}>lượt · đã dùng {p.used}</span>
                    </div>
                  </div>
                  <Button variant="outline" onClick={writeAll} disabled={!!busy}>Viết prompt cho tất cả đoạn</Button>
                  <Button disabled={!!busy || p.segments.some((s) => !s.prompt.trim())}
                    onClick={() => act("gen", () => api.post<Project>(`/admin/cover/${p.id}/generate`,
                      { lang, account_id: accountId === "auto" ? null : accountId }), "Đã gửi tất cả đoạn sang Muse, chạy lần lượt")}>
                    Tạo tất cả đoạn
                  </Button>
                </div>
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader><CardTitle className="text-base">Nhân vật và sản phẩm thay thế</CardTitle></CardHeader>
            <CardContent className="space-y-3 text-sm">
              <p className="text-muted-foreground">
                Chọn từ thư viện để thay người và sản phẩm trong video mẫu. Ảnh mẫu được gửi kèm cho {brainName} khi viết prompt, cho Muse khi tạo khung sạch và khi tạo video
                (tối đa 7 ảnh, sau khung hình đầu).
              </p>
              <div className="space-y-1">
                <Label>Nhân vật (tối đa 3)</Label>
                {chars.length === 0 ? <div className="text-muted-foreground">Thư viện chưa có nhân vật — thêm ở trang Nhân vật.</div> : (
                  <div className="flex flex-wrap gap-2">
                    {chars.map((c) => {
                      const on = p.cast.characters.includes(c.id);
                      return (
                        <label key={c.id} className={`flex items-center gap-2 rounded border px-2 py-1 ${on ? "border-primary" : "border-border"}`}>
                          <input type="checkbox" checked={on} disabled={!!busy || (!on && p.cast.characters.length >= 3)}
                            onChange={() => setCast({ ...p.cast, characters: on ? p.cast.characters.filter((x) => x !== c.id) : [...p.cast.characters, c.id] })} />
                          {c.image_urls[0] && <img src={api.base + c.image_urls[0]} alt="" className="h-8 w-8 rounded object-cover" />}
                          {c.name}
                        </label>
                      );
                    })}
                  </div>
                )}
              </div>
              <div className="space-y-1">
                <Label>Sản phẩm</Label>
                <Select value={p.cast.product ?? "none"} onValueChange={(v) => v && setCast({ ...p.cast, product: v === "none" ? null : v })}>
                  <SelectTrigger className="w-72">
                    <SelectValue>{products.find((x) => x.id === p.cast.product)?.name ?? "Không thay sản phẩm"}</SelectValue>
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="none">Không thay sản phẩm</SelectItem>
                    {products.map((x) => <SelectItem key={x.id} value={x.id}>{x.name}</SelectItem>)}
                  </SelectContent>
                </Select>
                {products.length === 0 && <div className="text-muted-foreground">Thư viện chưa có sản phẩm — thêm ở trang Sản phẩm.</div>}
              </div>
              {p.cast_lines.length > 0 && (
                <div className="rounded bg-muted p-2 space-y-1">
                  <div>Khi tạo video: Ảnh 1 là khung hình đầu; {p.cast_lines.map((c) =>
                    `${imgRange(c.images)} là ${c.kind === "product" ? "sản phẩm" : "nhân vật"} ${c.name}${c.dropped ? ` (bỏ ${c.dropped} ảnh vì quá giới hạn)` : ""}`).join("; ")}.</div>
                  {p.cast.characters.length > 0 && (
                    <div className="text-muted-foreground">
                      Khung đầu gốc vẫn là người trong video mẫu. Sau khi Viết prompt, mở “Khung đầu sạch” ở đoạn mở đầu mỗi cảnh, tạo khung sạch rồi chọn “Dùng khung sạch”;
                      các đoạn nối tiếp sẽ nối từ khung đã có nhân vật mới. Viết lại prompt sau khi đổi lựa chọn ở đây.
                    </div>
                  )}
                </div>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader><CardTitle className="text-base">Chế độ chạy: hỗ trợ hoặc tự động</CardTitle></CardHeader>
            <CardContent>
              {p.parent && (
                <p className="mb-2 text-xs text-muted-foreground">Biến thể của dự án gốc ·{" "}
                  <button className="underline" onClick={() => open(p.parent!)}>mở dự án gốc</button></p>
              )}
              <AutoPanel auto={p.auto} busy={!!busy} hasCast={p.cast.characters.length > 0}
                onStart={(o) => act("auto", () => api.post<Project>(`/admin/cover/${p.id}/auto`, { ...o, lang, account_id: accountId === "auto" ? null : accountId }),
                  o.mode === "assist" ? "Đang viết prompt cho mọi đoạn" : "Đã bắt đầu chạy tự động")}
                onContinue={() => act("autoc", () => api.post<Project>(`/admin/cover/${p.id}/auto/continue`), "Đang tạo video và ghép")}
                onStop={() => act("autos", () => api.post<Project>(`/admin/cover/${p.id}/auto/stop`))} />
            </CardContent>
          </Card>

          {!p.parent && (
            <Card>
              <CardHeader><CardTitle className="text-base">Biến thể hàng loạt</CardTitle></CardHeader>
              <CardContent>
                <p className="mb-2 text-xs text-muted-foreground">
                  Một video mẫu, nhiều bản cover: mỗi biến thể là một dự án riêng dùng chung số đo và đoạn của video này,
                  với nhân vật, sản phẩm, ngôn ngữ khác. Không tốn lượt tạo cho tới khi chạy.
                </p>
                <VariantsPanel rows={p.variant_rows} chars={chars} products={products} busy={!!busy}
                  onCreate={(v) => act("var", () => api.post<{ project: Project }>(`/admin/cover/${p.id}/variants`, { variants: v }).then((r) => r.project),
                    `Đã tạo ${v.length} biến thể`)}
                  onRun={(o) => act("varrun", () => api.post<Project>(`/admin/cover/${p.id}/variants/run`, { ...o, account_id: accountId === "auto" ? null : accountId }),
                    "Đã bắt đầu chạy hàng loạt")}
                  onOpen={(id) => { open(id); loadRows(); window.scrollTo({ top: 0 }); }} />
              </CardContent>
            </Card>
          )}

          {p.segments.map((s, i) => {
            const len = s.end - s.start;
            const frames = p.frames.filter((f) => f.t >= s.start && f.t < s.end);
            const done = s.attempts.filter((a) => a.status === "completed" && a.url);
            const shown = done.find((a) => a.task_id === s.chosen) ?? done[done.length - 1];
            const last = s.attempts[s.attempts.length - 1];
            return (
              <Card key={i}>
                <CardHeader>
                  <CardTitle className="text-base flex flex-wrap items-center gap-2">
                    Đoạn {i + 1}: {s.start.toFixed(2)}–{s.end.toFixed(2)}s ({len.toFixed(2)}s)
                    {s.continues && <Badge variant="secondary">nối tiếp cú máy trước</Badge>}
                    <Badge variant="outline">chuyển động {s.motion}</Badge>
                  </CardTitle>
                </CardHeader>
                <CardContent className="space-y-3">
                  <div className="grid lg:grid-cols-[1fr_260px] gap-3">
                    <div className="space-y-2">
                      <img src={file(`sheet_${i}.jpg`)} alt={`Bảng khung đoạn ${i + 1}`} className="w-full rounded border" />
                      <div className="text-xs text-muted-foreground">Bấm một khung để làm khung đầu (tránh khung nhắm mắt, nhòe, đen):</div>
                      <div className="flex gap-1 overflow-x-auto pb-1">
                        {frames.map((f) => (
                          <button key={f.name} title={`${f.t}s`} onClick={() =>
                            act(`frame${i}`, () => api.post<Project>(`/admin/cover/${p.id}/segments/${i}/frame`, { t: Math.max(f.t, s.start) + 0.04 }))}
                            className={`shrink-0 rounded border-2 ${Math.abs(f.t + 0.04 - s.frame_t) < 0.26 ? "border-primary" : "border-transparent"}`}>
                            <img src={file(f.name)} alt="" className="h-20" />
                            <div className="text-[10px]">{f.t.toFixed(1)}s</div>
                          </button>
                        ))}
                      </div>
                    </div>
                    <div className="space-y-1">
                      <div className="text-xs text-muted-foreground">Khung đầu {s.frame_t.toFixed(2)}s + lưới 10% (gửi {brainName} để đọc toạ độ)</div>
                      <img src={`${file(`grid_${i}.jpg`)}?t=${s.frame_t}`} alt="Khung đầu có lưới" className="w-full rounded border" />
                    </div>
                  </div>

                  <div className="flex flex-wrap items-end gap-3">
                    <div className="space-y-1">
                      <Label>Mẫu prompt (máy đoán: {s.tier_guess === "strong" ? "động từ mạnh" : "vi sinh lý"})</Label>
                      <Select value={s.tier} onValueChange={(v) => v && patch(i, { tier: v as Segment["tier"] })}>
                        <SelectTrigger className="w-80"><SelectValue>{TIERS[s.tier]}</SelectValue></SelectTrigger>
                        <SelectContent>{Object.entries(TIERS).map(([k, v]) => <SelectItem key={k} value={k}>{v}</SelectItem>)}</SelectContent>
                      </Select>
                    </div>
                    <div className="space-y-1 flex-1 min-w-64">
                      <Label>Thay đổi so với video gốc (nhân vật, trang phục, sản phẩm, bối cảnh…)</Label>
                      <Input value={s.notes} onChange={(e) => setLocal(i, { notes: e.target.value })}
                        onBlur={(e) => patch(i, { notes: e.target.value })}
                        placeholder="Trống = giữ như khung đầu. VD: thay bằng cô gái tóc ngắn, cầm chai serum xanh" />
                    </div>
                    <Button onClick={() => act(`write${i}`, () => api.post<Project>(`/admin/cover/${p.id}/segments/${i}/write`, { lang }), `${brainName} đã viết prompt`)}
                      disabled={!!busy}>
                      {busy === `write${i}` ? `${brainName} đang xem ảnh… (1–3 phút)` : s.prompt ? "Viết lại prompt" : "Viết prompt"}
                    </Button>
                  </div>

                  {!!s.text?.length && (
                    <div className="text-sm text-amber-600">
                      Máy đọc thấy chữ trên khung đầu: {s.text.map((x) => `"${x.text}" (${{ top: "trên", middle: "giữa", bottom: "dưới" }[x.band]})`).join(", ")}. Muse sẽ chép chữ này nếu dùng khung gốc: nên tạo khung đầu sạch.
                    </div>
                  )}
                  {s.warnings && <div className="text-sm rounded bg-muted p-2 whitespace-pre-wrap">{s.warnings}</div>}
                  <Textarea rows={10} value={s.prompt} placeholder={`Prompt video (${brainName} viết hoặc tự dán)`}
                    onChange={(e) => setLocal(i, { prompt: e.target.value })} onBlur={(e) => patch(i, { prompt: e.target.value })} />
                  {s.vague.length > 0 && (
                    <div className="text-sm text-amber-600">Có từ chung chung Muse khó thực thi: {s.vague.join(", ")}. Nên thay bằng thông số máy quay/ánh sáng cụ thể.</div>
                  )}

                  <details className="text-sm">
                    <summary className="cursor-pointer">Khung đầu sạch (khi khung gốc có watermark, sticker, chữ, hoặc muốn đổi người)</summary>
                    <div className="space-y-2 pt-2">
                      <Textarea rows={3} value={s.image_prompt} placeholder="Prompt ảnh tiếng Anh 80–120 từ"
                        onChange={(e) => setLocal(i, { image_prompt: e.target.value })} onBlur={(e) => patch(i, { image_prompt: e.target.value })} />
                      <div className="flex flex-wrap items-center gap-3">
                        <Button variant="outline" size="sm" disabled={!!busy || !s.image_prompt.trim() || live(s.clean?.status)}
                          onClick={() => act(`clean${i}`, () => api.post<Project>(`/admin/cover/${p.id}/segments/${i}/clean`), "Đã gửi tạo khung sạch")}>
                          Tạo khung sạch bằng Muse Image
                        </Button>
                        {s.clean && <span>{s.clean.status === "completed" ? "Xong" : s.clean.status === "failed" ? `Lỗi: ${s.clean.error}` : `Đang tạo… ${s.clean.progress ?? 0}%`}</span>}
                        {s.clean?.url && <img src={api.base + s.clean.url} alt="Khung sạch" className="h-24 rounded border" />}
                        {s.clean && (() => {
                          // a clean frame made for another cast (or before cast was recorded) still shows the old people
                          const now = p.cast_lines.map((c) => c.name).join(", ");
                          const made = s.clean.cast?.join(", ");
                          if (made === undefined) return now && <span className="text-amber-600">Chưa rõ khung này đã gửi nhân vật nào — nên tạo lại</span>;
                          if (made !== now) return <span className="text-amber-600">Tạo với: {made || "không thay ai"} — khác lựa chọn hiện tại, nên tạo lại</span>;
                          return made && <span className="text-muted-foreground">Tạo với: {made}</span>;
                        })()}
                        {s.clean?.status === "completed" && (
                          <label className="flex items-center gap-1">
                            <input type="checkbox" checked={s.use_clean} onChange={(e) => patch(i, { use_clean: e.target.checked })} />
                            Dùng khung sạch thay khung gốc
                          </label>
                        )}
                      </div>
                    </div>
                  </details>

                  {s.continues && i > 0 && (
                    <div className="text-sm space-y-1">
                      <label className="flex items-center gap-2">
                        <input type="checkbox" checked={s.chain !== false} disabled={s.use_clean}
                          onChange={(e) => patch(i, { chain: e.target.checked })} />
                        Nối từ khung cuối của đoạn {i} đã tạo (giữ liền mạch cùng cú máy)
                        {s.use_clean && <span className="text-muted-foreground">— đang dùng khung sạch thay thế</span>}
                      </label>
                      {s.chain !== false && !s.use_clean && (
                        <div className="text-muted-foreground">Đoạn này chờ đoạn {i} tạo xong, lấy khung tại giây cắt ghép rồi mới gửi Muse.</div>
                      )}
                      {s.waiting_chain && <div>Đang chờ đoạn {i} xong để lấy khung nối…</div>}
                      {s.chain_error && <div className="text-destructive">Chưa nối được: {s.chain_error}</div>}
                    </div>
                  )}

                  <div className="flex flex-wrap items-center gap-3">
                    <Button variant="outline" disabled={!!busy || !s.prompt.trim() || live(last?.status) || !!s.waiting_chain}
                      onClick={() => act(`gen${i}`, () => api.post<Project>(`/admin/cover/${p.id}/generate`,
                        { indexes: [i], lang, account_id: accountId === "auto" ? null : accountId }), `Đã gửi đoạn ${i + 1}`)}>
                      {s.attempts.length ? "Tạo lại đoạn này" : "Tạo đoạn này"}
                    </Button>
                    {last?.frame === "chain" && (
                      <img src={`${file(`chain_${i}.jpg`)}?t=${last.at}`} alt="Khung nối" title="Khung đầu lấy từ đoạn trước" className="h-14 rounded border" />
                    )}
                    {last && <span className="text-sm">Lần {s.attempts.length}/{p.limits.max_attempts} ({last.frame === "chain" ? "nối khung đoạn trước" : last.frame === "clean" ? "khung sạch" : "khung gốc"}): {last.status === "completed" ? "xong" :
                      last.status === "failed" ? `lỗi — ${last.error}` : last.status === "missing" ? "không còn trong Tác vụ" : `đang tạo ${last.progress ?? 0}%`}</span>}
                    {done.length > 1 && (
                      <Select value={shown?.task_id ?? ""} onValueChange={(v) => v && patch(i, { chosen: v })}>
                        <SelectTrigger className="w-44"><SelectValue placeholder="Chọn bản dùng">{shown ? `Bản lần ${s.attempts.indexOf(shown) + 1}${shown.score?.score !== undefined ? ` · ${shown.score.score}đ` : ""}` : undefined}</SelectValue></SelectTrigger>
                        <SelectContent>{done.map((a) => <SelectItem key={a.task_id} value={a.task_id}>Bản lần {s.attempts.indexOf(a) + 1}{a.score?.score !== undefined ? ` · ${a.score.score}đ` : ""}</SelectItem>)}</SelectContent>
                      </Select>
                    )}
                  </div>
                  {shown?.url && (
                    <div className="grid md:grid-cols-[240px_1fr] gap-3 items-start">
                      <video src={api.base + shown.url} controls className="w-full max-h-96 bg-black rounded" />
                      <div className="space-y-2">
                        <div className="flex flex-wrap gap-2">
                          <Button size="sm" variant={compare === i ? "default" : "outline"} onClick={() => setCompare(compare === i ? null : i)}>
                            {compare === i ? "Ẩn so sánh" : "So sánh với gốc"}
                          </Button>
                          <Button size="sm" variant="outline" disabled={!!busy || shown.track?.status === "running"}
                            onClick={() => act(`track${i}`, () => api.post<Project>(`/admin/cover/${p.id}/segments/${i}/track`, { task_id: shown.task_id }),
                              "Đang phân tích chuyển động")}>
                            {shown.track?.status === "running" ? "Đang phân tích…" : shown.track ? "Phân tích lại chuyển động" : "Phân tích chuyển động"}
                          </Button>
                          <Button size="sm" variant="outline" disabled={!!busy || shown.score?.status === "running" || s.autofix?.status === "running"}
                            onClick={() => act(`score${i}`, () => api.post<Project>(`/admin/cover/${p.id}/segments/${i}/score`, { task_id: shown.task_id }),
                              "Đang chấm điểm bản này")}>
                            {shown.score?.status === "done" ? "Chấm lại" : "Chấm điểm"}
                          </Button>
                        </div>
                        {shown.check ? (
                          <div className={`text-sm ${shown.check.ok ? "text-muted-foreground" : "text-amber-600"}`}>
                            Kiểm tra kỹ thuật: {shown.check.ok ? "đạt" : shown.check.issues.join("; ")}
                            {shown.check.start_match !== null && ` · giống khung đầu ${shown.check.start_match.toFixed(2)}`}
                          </div>
                        ) : <div className="text-sm text-muted-foreground">Đang kiểm tra kỹ thuật…</div>}
                        {shown.score && <ScoreView s={shown.score} />}
                        <Label>Chưa giống gốc? Mô tả lỗi để {brainName} so khung gốc với khung đã tạo và chỉ sửa phần lệch</Label>
                        <Textarea rows={3} value={issues[i] ?? ""} onChange={(e) => setIssues((x) => ({ ...x, [i]: e.target.value }))}
                          placeholder="VD: giây 4 máy tự zoom vào / tay phải thừa ngón / mặt đổi khi quay người / da như nhựa" />
                        <Button variant="outline" disabled={!!busy}
                          onClick={() => act(`rev${i}`, () => api.post<Project>(`/admin/cover/${p.id}/segments/${i}/revise`, { issue: issues[i] ?? "", lang }), "Đã sửa prompt; bấm Tạo lại đoạn này")}>
                          {busy === `rev${i}` ? `${brainName} đang so sánh…` : "Sửa prompt theo lỗi"}
                        </Button>
                      </div>
                    </div>
                  )}
                  {s.prompt.trim() && (
                    <AutofixPanel key={`af-${p.id}-${i}`} af={s.autofix} busy={!!busy} maxAttempts={p.limits.max_attempts}
                      onStart={(o) => act(`af${i}`, () => api.post<Project>(`/admin/cover/${p.id}/segments/${i}/autofix`,
                        { ...o, lang, account_id: accountId === "auto" ? null : accountId }), "Đã bắt đầu vòng tự sửa")}
                      onStop={() => act(`afstop${i}`, () => api.post<Project>(`/admin/cover/${p.id}/segments/${i}/autofix/stop`))} />
                  )}
                  {shown?.track && <MotionReport track={shown.track} />}
                  {shown?.url && compare === i && (
                    <ComparePlayer key={shown.task_id} source={preview} take={api.base + shown.url} start={s.start} length={s.end - s.start} />
                  )}
                </CardContent>
              </Card>
            );
          })}

          <Card>
            <CardHeader><CardTitle className="text-base">Ghép bản cover</CardTitle></CardHeader>
            <CardContent className="space-y-3 text-sm">
              <p className="text-muted-foreground">Mỗi đoạn được cắt về đúng độ dài đoạn gốc rồi nối lại (24fps), thêm chữ và giọng lồng nếu có. Bản ghép nằm trong Thư viện.</p>
              <FinishPanel key={p.id} pid={p.id} duration={p.info.duration} hasAudio={p.info.has_audio} portrait={p.info.height > p.info.width}
                finish={p.finish} voice={p.voice} stems={p.stems} disabled={!allDone || !!busy || p.assembly?.status === "running"} fileUrl={file}
                run={(k, fn, ok) => act(k, fn as () => Promise<Project>, ok)} />
              <div className="flex flex-wrap items-center gap-3">
                {p.assembly?.status === "running" && <span className="text-muted-foreground">Đang ghép…{p.assembly.total ? ` ${p.assembly.hooks?.length ?? 0}/${p.assembly.total} hook` : ""}</span>}
                {!allDone && <span className="text-muted-foreground">Cần mọi đoạn có ít nhất một video tạo xong</span>}
                {p.assembly?.status === "error" && <span className="text-destructive">{p.assembly.error}</span>}
                {p.assembly?.status === "done" && p.assembly.url && !p.assembly.hooks && (
                  <a href={api.base + p.assembly.url} download={p.assembly.filename} className={buttonVariants({ variant: "outline", size: "sm" })}>Tải xuống bản ghép</a>
                )}
                {p.assembly?.status === "done" && p.assembly.caption && !p.assembly.hooks && (
                  <Button size="sm" variant="outline" onClick={() => copyText(p.assembly!.caption!)}>Copy caption</Button>
                )}
              </div>
              {!!p.assembly?.hooks?.length && (
                <ol className="space-y-1">
                  {p.assembly.hooks.map((h, k) => (
                    <li key={h.filename} className="flex flex-wrap items-center gap-2">
                      <span className="text-muted-foreground">Hook {k + 1}:</span><span className="font-medium">{h.text}</span>
                      <a href={api.base + h.url} download={h.filename} className={buttonVariants({ variant: "outline", size: "sm" })}>Tải về</a>
                      {h.caption && <Button size="sm" variant="outline" onClick={() => copyText(h.caption!)}>Copy caption</Button>}
                    </li>
                  ))}
                </ol>
              )}
              {p.assembly?.status === "done" && p.assembly.url && (
                <ComparePlayer key={p.assembly.filename} source={preview} take={api.base + p.assembly.url} start={0} length={p.info.duration} />
              )}
            </CardContent>
          </Card>
        </>
      )}
    </div>
  );
}
