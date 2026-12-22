"use client";

import { useRef, useState } from "react";
import { toast } from "sonner";
import { api, ApiError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";

export interface TextItem { text: string; start: number; end: number; position: "top" | "center" | "bottom"; style: "caption" | "title" | "cta" }
export interface Finish {
  keep_audio: boolean; audio?: AudioPick; size: "720" | "1080"; texts: TextItem[];
  voice: { offset: number; volume: number; duck: boolean } | null;
  hooks?: string[]; hook_len?: number; post?: Post | null;
}
export interface Post { platform: "tiktok" | "facebook" | "shopee" | "youtube"; link: string; caption: string; hashtags: string }
const PLATFORM_LABELS = { tiktok: "TikTok", facebook: "Facebook Reels", shopee: "Shopee Video", youtube: "YouTube Shorts" } as const;
const linkOk = (s: string) => !s.trim() || /^https?:\/\/\S+$/.test(s.trim());
export function copyText(text: string) {
  navigator.clipboard.writeText(text).then(() => toast.success("Đã copy caption"), () => toast.error("Trình duyệt chặn copy"));
}
export interface VoiceFile { file: string; name: string; duration: number }
export interface Stems { status: string; music?: string; vocals?: string; error?: string; level_db?: { mix: number; music: number; vocals: number } }
type AudioPick = "source" | "music" | "vocals";

const STYLE_LABELS = { caption: "Phụ đề", title: "Tiêu đề", cta: "CTA" } as const;
const POS_LABELS = { top: "Trên", center: "Giữa", bottom: "Dưới" } as const;
const sel = "h-8 rounded-md border border-input bg-transparent px-2 text-sm";

/** Final touches applied when assembling: output size, text/CTA overlays, voice-over mixed over the soundtrack. */
export function FinishPanel({ pid, duration, hasAudio, portrait, finish, voice, stems, disabled, run, fileUrl }: {
  pid: string; duration: number; hasAudio: boolean; portrait: boolean;
  finish?: Partial<Finish> | null; voice?: VoiceFile | null; stems?: Stems | null; disabled: boolean; fileUrl: (name: string) => string;
  run: (key: string, fn: () => Promise<unknown>, ok?: string) => void;
}) {
  const [keepAudio, setKeepAudio] = useState(finish?.keep_audio ?? false);
  const [audio, setAudio] = useState<AudioPick>(finish?.audio ?? "source");
  const stemsReady = stems?.status === "done";
  const [size, setSize] = useState<Finish["size"]>(finish?.size ?? "720");
  const [texts, setTexts] = useState<TextItem[]>(finish?.texts ?? []);
  const [useVoice, setUseVoice] = useState(finish ? !!finish.voice : true);
  const [vo, setVo] = useState(finish?.voice ?? { offset: 0, volume: 1, duck: true });
  const [hooks, setHooks] = useState((finish?.hooks ?? []).join("\n"));
  const [hookLen, setHookLen] = useState(finish?.hook_len ?? 2.5);
  const hookList = hooks.split("\n").map((h) => h.trim()).filter(Boolean);
  const [hookNote, setHookNote] = useState("");
  const [suggesting, setSuggesting] = useState(false);
  // Suggestions are appended (not saved) so the user can keep, edit or delete each line before exporting.
  const suggest = async () => {
    setSuggesting(true);
    try {
      const r = await api.post<{ hooks: string[]; note: string }>(`/admin/cover/${pid}/hooks/suggest`,
        { count: Math.max(1, Math.min(5, 10 - hookList.length)), note: hookNote });
      setHooks([...hookList, ...r.hooks.filter((h) => !hookList.includes(h))].slice(0, 10).join("\n"));
      toast.success(`Đã thêm ${r.hooks.length} hook gợi ý` + (r.note ? `. ${r.note}` : ""));
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Lỗi không rõ");
    } finally {
      setSuggesting(false);
    }
  };
  const [post, setPost] = useState<Post>({ platform: "tiktok", link: "", caption: "", hashtags: "", ...finish?.post });
  const editPost = (patch: Partial<Post>) => setPost((x) => ({ ...x, ...patch }));
  const [writing, setWriting] = useState(false);
  const writeCaption = async () => {
    setWriting(true);
    try {
      const r = await api.post<{ caption: string; hashtags: string; note: string }>(`/admin/cover/${pid}/caption/suggest`,
        { platform: post.platform, note: hookNote });
      editPost({ caption: r.caption, hashtags: r.hashtags });
      toast.success("Đã viết caption" + (r.note ? `. ${r.note}` : ""));
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Lỗi không rõ");
    } finally {
      setWriting(false);
    }
  };
  const fileRef = useRef<HTMLInputElement>(null);
  const big = portrait ? "1080×1920" : "1920×1080";
  const small = portrait ? "720×1280" : "1280×720";

  const edit = (k: number, patch: Partial<TextItem>) => setTexts((t) => t.map((x, j) => (j === k ? { ...x, ...patch } : x)));
  const uploadVoice = () => {
    const f = fileRef.current?.files?.[0];
    if (!f) return;
    const form = new FormData();
    form.append("file", f);
    run("voice", async () => {
      const res = await fetch(`${api.base}/admin/cover/${pid}/voice`, { method: "POST", body: form, credentials: "include" });
      const body = await res.json();
      if (!res.ok) throw new Error(body.detail || res.statusText);
      if (fileRef.current) fileRef.current.value = "";
      return body;
    }, "Đã tải file lồng tiếng");
  };

  const blocked = disabled || (keepAudio && audio !== "source" && !stemsReady) || texts.some((x) => x.text.trim() && x.end <= x.start) || !linkOk(post.link);
  const assemble = (hookTexts: string[]) => run("asm", () => api.post(`/admin/cover/${pid}/assemble`, {
    keep_audio: keepAudio, audio: keepAudio ? audio : "source", size, texts: texts.filter((x) => x.text.trim()), voice: voice && useVoice ? vo : null,
    hooks: hookTexts, hook_len: hookLen, post: { ...post, link: post.link.trim() },
  }));

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-4">
        <label className="flex items-center gap-2">Kích thước xuất
          <select className={sel} value={size} onChange={(e) => setSize(e.target.value as Finish["size"])}>
            <option value="720">{small} (như Muse)</option>
            <option value="1080">{big} (phóng to)</option>
          </select>
        </label>
        {size === "1080" && <span className="text-xs text-muted-foreground">Muse chỉ xuất ~720p: bản {big} là phóng to, không thêm chi tiết.</span>}
      </div>
      {hasAudio && (
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={keepAudio} onChange={(e) => setKeepAudio(e.target.checked)} />
          Dùng lại âm thanh của video gốc (khớp nhịp) — chỉ khi bạn có quyền dùng âm thanh này
        </label>
      )}
      {hasAudio && keepAudio && (
        <div className="space-y-2 pl-6">
          <div className="flex flex-wrap items-center gap-2">
            <select className={sel} value={audio} aria-label="Phần âm thanh" onChange={(e) => setAudio(e.target.value as AudioPick)}>
              <option value="source">Toàn bộ âm thanh gốc</option>
              <option value="music" disabled={!stemsReady}>Chỉ nhạc (bỏ giọng gốc)</option>
              <option value="vocals" disabled={!stemsReady}>Chỉ giọng gốc</option>
            </select>
            <Button size="sm" variant="outline" disabled={stems?.status === "running"}
              onClick={() => run("stems", () => api.post(`/admin/cover/${pid}/stems`, {}), "Đang tách nhạc và giọng")}>
              {stems?.status === "running" ? "Đang tách… (vài chục giây)" : stemsReady ? "Tách lại" : "Tách nhạc và giọng"}
            </Button>
            {stems?.status === "error" && <span className="text-xs text-destructive">{stems.error}</span>}
          </div>
          {stemsReady && stems.music && stems.vocals && (
            <div className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
              <span>Nhạc</span><audio src={fileUrl(stems.music)} controls className="h-8" />
              <span>Giọng</span><audio src={fileUrl(stems.vocals)} controls className="h-8" />
              {stems.level_db && stems.level_db.vocals < stems.level_db.mix - 25 && <span>Gần như không có giọng trong video gốc.</span>}
            </div>
          )}
        </div>
      )}

      <div className="space-y-2">
        <div className="font-medium">Chữ và CTA</div>
        {texts.length === 0 && <div className="text-xs text-muted-foreground">Chưa có chữ. Thêm phụ đề, tiêu đề hoặc lời kêu gọi (CTA) hiện theo giây.</div>}
        {texts.map((x, k) => (
          <div key={k} className="flex flex-wrap items-center gap-2">
            <Input value={x.text} maxLength={300} placeholder="Nội dung chữ" className="w-72"
              onChange={(e) => edit(k, { text: e.target.value })} />
            <Input type="number" step={0.1} min={0} max={duration} value={x.start} className="w-20" aria-label="Bắt đầu (giây)"
              onChange={(e) => edit(k, { start: Number(e.target.value) })} />
            <span>→</span>
            <Input type="number" step={0.1} min={0} max={duration} value={x.end} className="w-20" aria-label="Kết thúc (giây)"
              onChange={(e) => edit(k, { end: Number(e.target.value) })} />
            <span className="text-xs text-muted-foreground">giây</span>
            <select className={sel} value={x.style} aria-label="Kiểu chữ" onChange={(e) => edit(k, { style: e.target.value as TextItem["style"] })}>
              {Object.entries(STYLE_LABELS).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </select>
            <select className={sel} value={x.position} aria-label="Vị trí" onChange={(e) => edit(k, { position: e.target.value as TextItem["position"] })}>
              {Object.entries(POS_LABELS).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </select>
            <Button size="sm" variant="outline" onClick={() => setTexts((t) => t.filter((_, j) => j !== k))}>Xoá</Button>
            {x.end <= x.start && <span className="text-xs text-destructive">kết thúc phải sau bắt đầu</span>}
          </div>
        ))}
        <div className="flex gap-2">
          <Button size="sm" variant="outline" onClick={() => setTexts((t) => [...t, { text: "", start: 0, end: Math.min(3, duration), position: "bottom", style: "caption" }])}>Thêm phụ đề</Button>
          <Button size="sm" variant="outline" onClick={() => setTexts((t) => [...t, { text: "", start: Math.max(0, duration - 3), end: duration, position: "bottom", style: "cta" }])}>Thêm CTA cuối video</Button>
        </div>
      </div>

      <div className="space-y-2">
        <div className="font-medium">Lồng tiếng</div>
        {voice ? (
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <label className="flex items-center gap-1"><input type="checkbox" checked={useVoice} onChange={(e) => setUseVoice(e.target.checked)} />Dùng</label>
              <span className="truncate max-w-60" title={voice.name}>{voice.name}</span>
              <span className="text-muted-foreground tabular-nums">{voice.duration.toFixed(1)}s</span>
              <audio src={fileUrl(voice.file)} controls className="h-8" />
              <Button size="sm" variant="outline" onClick={() => run("voicedel", () => api.delete(`/admin/cover/${pid}/voice`), "Đã xoá file lồng tiếng")}>Xoá</Button>
            </div>
            {useVoice && (
              <div className="flex flex-wrap items-center gap-3 text-sm">
                <label className="flex items-center gap-1">Bắt đầu ở giây
                  <Input type="number" step={0.1} min={0} max={duration} value={vo.offset} className="w-20" onChange={(e) => setVo({ ...vo, offset: Number(e.target.value) })} />
                </label>
                <label className="flex items-center gap-1">Âm lượng
                  <input type="range" min={0} max={2} step={0.1} value={vo.volume} onChange={(e) => setVo({ ...vo, volume: Number(e.target.value) })} />
                  <span className="tabular-nums w-10">{Math.round(vo.volume * 100)}%</span>
                </label>
                <label className="flex items-center gap-1"><input type="checkbox" checked={vo.duck} onChange={(e) => setVo({ ...vo, duck: e.target.checked })} />Giảm nhạc nền khi có giọng</label>
                {vo.offset + voice.duration > duration && <span className="text-xs text-amber-600">Giọng dài hơn video, phần thừa bị cắt</span>}
              </div>
            )}
          </div>
        ) : (
          <div className="flex flex-wrap items-center gap-2">
            <Input ref={fileRef} type="file" accept=".mp3,.wav,.m4a,.aac,.ogg,audio/*" className="w-72" />
            <Button size="sm" variant="outline" onClick={uploadVoice}>Tải lên</Button>
            <span className="text-xs text-muted-foreground">MP3/WAV/M4A/AAC/OGG ≤ 30 MB — giọng đọc bạn thu hoặc tạo ở nơi khác</span>
          </div>
        )}
      </div>

      <div className="space-y-2">
        <div className="font-medium">Biến thể hook</div>
        <div className="flex flex-wrap items-center gap-2">
          <Input className="h-8 w-80" maxLength={500} value={hookNote} onChange={(e) => setHookNote(e.target.value)}
            placeholder="Gợi ý cho AI (tuỳ chọn): sản phẩm, khách hàng, giọng văn…" />
          <Button size="sm" variant="outline" disabled={suggesting || hookList.length >= 10} onClick={suggest}>
            {suggesting ? "Đang nghĩ hook…" : "AI gợi ý hook"}
          </Button>
        </div>
        <Textarea rows={4} value={hooks} onChange={(e) => setHooks(e.target.value)}
          placeholder={"Mỗi dòng một hook, tối đa 10. Ví dụ:\nĐừng mua cái này nếu chưa xem\nMẹo 3 giây ai cũng nên biết"} />
        <label className="flex items-center gap-2 text-xs text-muted-foreground">Hiện ở trên trong
          <Input type="number" min={0.5} max={10} step={0.5} className="h-8 w-20" value={hookLen}
            onChange={(e) => setHookLen(Number(e.target.value) || 2.5)} />
          giây đầu. Mỗi hook ghép ra một video riêng với các tuỳ chọn trên, không tốn lượt Muse.
        </label>
        {hookList.length > 10 && <div className="text-xs text-destructive">Tối đa 10 hook (đang có {hookList.length})</div>}
        {hookList.some((h) => h.length > 150) && <div className="text-xs text-destructive">Mỗi hook tối đa 150 ký tự</div>}
      </div>

      <div className="space-y-2">
        <div className="font-medium">Caption đăng bài</div>
        <div className="flex flex-wrap items-center gap-2">
          <select className={sel} value={post.platform} onChange={(e) => editPost({ platform: e.target.value as Post["platform"] })}>
            {Object.entries(PLATFORM_LABELS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
          <Input className="h-8 w-80" maxLength={500} value={post.link} onChange={(e) => editPost({ link: e.target.value })}
            placeholder="Link affiliate (https://…)" />
          <Button size="sm" variant="outline" disabled={writing} onClick={writeCaption}>{writing ? "Đang viết…" : "AI viết caption"}</Button>
        </div>
        {!linkOk(post.link) && <div className="text-xs text-destructive">Link phải bắt đầu bằng http:// hoặc https:// và không có dấu cách</div>}
        {post.platform === "tiktok" && post.link.trim() && (
          <div className="text-xs text-muted-foreground">TikTok không cho bấm link trong caption: caption sẽ ghi “Sản phẩm ở giỏ hàng trong video”, nhớ gắn sản phẩm khi đăng.</div>
        )}
        <Textarea rows={3} maxLength={2000} value={post.caption} onChange={(e) => editPost({ caption: e.target.value })}
          placeholder="Caption (tuỳ chọn). Mỗi video xuất ra kèm file .txt: hook, caption, chỗ mua, dòng công khai tiếp thị liên kết, hashtag." />
        <Input className="h-8" maxLength={300} value={post.hashtags} onChange={(e) => editPost({ hashtags: e.target.value })}
          placeholder="Hashtag, cách nhau bằng dấu cách: #review #son" />
      </div>

      <div className="flex flex-wrap gap-2">
        <Button disabled={blocked} onClick={() => assemble([])}>Ghép bản cover</Button>
        <Button variant="outline" disabled={blocked || !hookList.length || hookList.length > 10 || hookList.some((h) => h.length > 150)}
          onClick={() => assemble(hookList)}>
          Xuất {hookList.length || ""} biến thể hook
        </Button>
      </div>
    </div>
  );
}
