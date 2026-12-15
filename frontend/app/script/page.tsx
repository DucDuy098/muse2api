"use client";

import { useEffect, useState, useSyncExternalStore } from "react";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { ArrowDown, ArrowUp, Plus, X } from "lucide-react";
import { api, ApiError } from "@/lib/api";
import type { Account, ScriptCharacter, ScriptPlan, ScriptScene } from "@/lib/types";
import { filesToDataUrls } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";

const DRAFT_KEY = "script-draft-v1";
const MAX_REFS = 8;
const SIZES: Record<string, string> = { "1280x720": "Ngang 16:9", "720x1280": "Dọc 9:16" };

interface Draft { script: string; sceneCount: string; plan: ScriptPlan | null }

function readDraft(): Draft {
  try {
    const d = JSON.parse(localStorage.getItem(DRAFT_KEY) || "null");
    if (d && typeof d.script === "string") return d;
  } catch {
    // storage blocked or corrupt draft: start empty
  }
  return { script: "", sceneCount: "", plan: null };
}

// "Tên: câu nói" per line <-> structured dialogue
const linesToText = (s: ScriptScene) => s.dialogue.map((d) => (d.speaker ? `${d.speaker}: ${d.line}` : d.line)).join("\n");
function textToLines(text: string) {
  return text.split("\n").map((raw) => raw.trim()).filter(Boolean).map((raw) => {
    const i = raw.indexOf(":");
    return i > 0 && i < 40 ? { speaker: raw.slice(0, i).trim(), line: raw.slice(i + 1).trim() } : { speaker: "", line: raw };
  }).filter((d) => d.line);
}

const emptyScene = (): ScriptScene => ({ visual: "", characters: [], dialogue: [], camera: "" });

// Draft lives in localStorage, which does not exist during the static prerender: mount the editor client-side only.
const noopSubscribe = () => () => {};
export default function ScriptPage() {
  const mounted = useSyncExternalStore(noopSubscribe, () => true, () => false);
  return mounted ? <ScriptEditor /> : null;
}

function ScriptEditor() {
  const router = useRouter();
  const [draft, setDraft] = useState<Draft>(readDraft);
  const [splitting, setSplitting] = useState(false);
  const [creating, setCreating] = useState(false);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [accountId, setAccountId] = useState("auto");
  const [size, setSize] = useState("1280x720");
  const [refs, setRefs] = useState<string[]>([]);
  // Textareas keep the raw "Tên: câu" text so typing a colon is not reformatted mid-edit.
  const [dialogueText, setDialogueText] = useState<string[]>(() => draft.plan?.scenes.map(linesToText) ?? []);

  useEffect(() => {
    try { localStorage.setItem(DRAFT_KEY, JSON.stringify(draft)); } catch { /* storage full or blocked */ }
  }, [draft]);
  useEffect(() => {
    api.get<{ accounts: Account[] }>("/admin/accounts").then((d) => setAccounts(d.accounts)).catch(() => {});
  }, []);

  const plan = draft.plan;
  const setPlan = (p: ScriptPlan | null) => setDraft((d) => ({ ...d, plan: p }));
  const setScene = (i: number, patch: Partial<ScriptScene>) =>
    plan && setPlan({ ...plan, scenes: plan.scenes.map((s, k) => (k === i ? { ...s, ...patch } : s)) });
  const setChar = (i: number, patch: Partial<ScriptCharacter>) =>
    plan && setPlan({ ...plan, characters: plan.characters.map((c, k) => (k === i ? { ...c, ...patch } : c)) });
  function moveScene(i: number, d: number) {
    if (!plan) return;
    const j = i + d;
    if (j < 0 || j >= plan.scenes.length) return;
    const scenes = [...plan.scenes];
    const texts = [...dialogueText];
    [scenes[i], scenes[j]] = [scenes[j], scenes[i]];
    [texts[i], texts[j]] = [texts[j], texts[i]];
    setPlan({ ...plan, scenes });
    setDialogueText(texts);
  }
  function removeScene(i: number) {
    if (!plan) return;
    setPlan({ ...plan, scenes: plan.scenes.filter((_, k) => k !== i) });
    setDialogueText((t) => t.filter((_, k) => k !== i));
  }
  function addScene(at: number) {
    if (!plan) return;
    const scenes = [...plan.scenes];
    scenes.splice(at, 0, emptyScene());
    const texts = [...dialogueText];
    texts.splice(at, 0, "");
    setPlan({ ...plan, scenes });
    setDialogueText(texts);
  }

  async function split() {
    if (plan && !confirm("Chia lại sẽ thay bảng cảnh hiện tại. Tiếp tục?")) return;
    setSplitting(true);
    try {
      const count = parseInt(draft.sceneCount, 10);
      const p = await api.post<ScriptPlan>("/admin/script/split", { script: draft.script, scene_count: count > 0 ? count : null });
      setPlan(p);
      setDialogueText(p.scenes.map(linesToText));
      toast.success(`Đã chia ${p.scenes.length} cảnh, ${p.characters.length} nhân vật`);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Không chia được cảnh");
    } finally {
      setSplitting(false);
    }
  }

  async function createBatch() {
    if (!plan) return;
    const scenes = plan.scenes.map((s) => ({ ...s, characters: s.characters.filter(Boolean) }));
    if (scenes.some((s) => !s.visual.trim())) {
      toast.error("Còn cảnh chưa có mô tả hình");
      return;
    }
    setCreating(true);
    try {
      await api.post<{ id: string }>("/admin/script/batch", {
        characters: plan.characters.filter((c) => c.name.trim()),
        scenes,
        size,
        account_id: accountId === "auto" ? null : accountId,
        reference_images: refs,
      });
      toast.success(`Đã tạo lô ${scenes.length} cảnh video, chạy lần lượt theo chuỗi`);
      router.push("/batch");
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Không tạo được lô");
    } finally {
      setCreating(false);
    }
  }

  return (
    <div className="space-y-4 max-w-5xl">
      <h1 className="text-xl font-semibold">Kịch bản</h1>
      <Card>
        <CardContent className="space-y-3 pt-4">
          <Label htmlFor="script">Truyện hoặc kịch bản (có hoặc chưa có lời thoại)</Label>
          <Textarea id="script" rows={8} maxLength={30000} value={draft.script}
            onChange={(e) => setDraft((d) => ({ ...d, script: e.target.value }))}
            placeholder="Dán câu chuyện vào đây. AI sẽ chia cảnh ~10 giây, giữ lời thoại có sẵn và viết thêm khi cần." />
          <div className="flex flex-wrap items-end gap-3">
            <div className="space-y-1">
              <Label htmlFor="count">Số cảnh</Label>
              <Input id="count" type="number" min={1} max={100} className="w-28" placeholder="AI tự quyết"
                value={draft.sceneCount} onChange={(e) => setDraft((d) => ({ ...d, sceneCount: e.target.value }))} />
            </div>
            <Button onClick={split} disabled={splitting || !draft.script.trim()}>
              {splitting ? "Đang chia cảnh… (Muse có thể mất 1–2 phút)" : "Chia cảnh"}
            </Button>
            <span className="text-xs text-muted-foreground">{draft.script.length}/30000 ký tự</span>
          </div>
        </CardContent>
      </Card>

      {plan && (
        <>
          <Card>
            <CardHeader><CardTitle className="text-base">Nhân vật ({plan.characters.length})</CardTitle></CardHeader>
            <CardContent className="space-y-2">
              {plan.characters.map((c, i) => (
                <div key={i} className="flex gap-2">
                  <Input className="w-40" value={c.name} placeholder="Tên" onChange={(e) => setChar(i, { name: e.target.value })} />
                  <Input className="flex-1" value={c.look} placeholder="Ngoại hình cố định: tuổi, tóc, râu, trang phục, màu"
                    onChange={(e) => setChar(i, { look: e.target.value })} />
                  <Button size="icon" variant="ghost" aria-label="Xóa nhân vật"
                    onClick={() => setPlan({ ...plan, characters: plan.characters.filter((_, k) => k !== i) })}><X /></Button>
                </div>
              ))}
              <Button size="sm" variant="outline" disabled={plan.characters.length >= 20}
                onClick={() => setPlan({ ...plan, characters: [...plan.characters, { name: "", look: "" }] })}>
                <Plus /> Thêm nhân vật
              </Button>
            </CardContent>
          </Card>

          <Card>
            <CardHeader><CardTitle className="text-base">Cảnh ({plan.scenes.length})</CardTitle></CardHeader>
            <CardContent className="space-y-3">
              {plan.scenes.map((s, i) => (
                <div key={i} className="rounded border border-border p-3 space-y-2">
                  <div className="flex items-center gap-1">
                    <span className="font-medium text-sm mr-auto">Cảnh {i + 1}</span>
                    <Button size="icon-xs" variant="ghost" aria-label="Lên" disabled={i === 0} onClick={() => moveScene(i, -1)}><ArrowUp /></Button>
                    <Button size="icon-xs" variant="ghost" aria-label="Xuống" disabled={i === plan.scenes.length - 1} onClick={() => moveScene(i, 1)}><ArrowDown /></Button>
                    <Button size="icon-xs" variant="ghost" aria-label="Chèn cảnh phía sau" onClick={() => addScene(i + 1)}><Plus /></Button>
                    <Button size="icon-xs" variant="ghost" aria-label="Xóa cảnh" disabled={plan.scenes.length === 1} onClick={() => removeScene(i)}><X /></Button>
                  </div>
                  <Textarea rows={2} value={s.visual} placeholder="Mô tả hình ảnh và hành động"
                    onChange={(e) => setScene(i, { visual: e.target.value })} />
                  <div className="grid gap-2 sm:grid-cols-2">
                    <Input value={s.characters.join(", ")} placeholder="Nhân vật có mặt (cách nhau dấu phẩy)"
                      onChange={(e) => setScene(i, { characters: e.target.value.split(",").map((x) => x.trim()) })} />
                    <Input value={s.camera} placeholder="Góc máy" onChange={(e) => setScene(i, { camera: e.target.value })} />
                  </div>
                  <Textarea rows={2} value={dialogueText[i] ?? ""} placeholder="Lời thoại, mỗi dòng: Tên: câu nói (để trống nếu không có)"
                    onChange={(e) => {
                      const text = e.target.value;
                      setDialogueText((t) => t.map((x, k) => (k === i ? text : x)));
                      setScene(i, { dialogue: textToLines(text) });
                    }} />
                </div>
              ))}
            </CardContent>
          </Card>

          <Card>
            <CardHeader><CardTitle className="text-base">Tạo lô video</CardTitle></CardHeader>
            <CardContent className="space-y-3">
              <div className="flex flex-wrap gap-3">
                <div className="space-y-1">
                  <Label>Tài khoản</Label>
                  <Select value={accountId} onValueChange={(v) => v && setAccountId(v)}>
                    <SelectTrigger className="w-48"><SelectValue>{accountId === "auto" ? "Tự động" : accounts.find((a) => a.id === accountId)?.label ?? accountId}</SelectValue></SelectTrigger>
                    <SelectContent>
                      <SelectItem value="auto">Tự động</SelectItem>
                      {accounts.filter((a) => a.enabled).map((a) => <SelectItem key={a.id} value={a.id}>{a.label}</SelectItem>)}
                    </SelectContent>
                  </Select>
                </div>
                <div className="space-y-1">
                  <Label>Khung hình</Label>
                  <Select value={size} onValueChange={(v) => v && setSize(v)}>
                    <SelectTrigger className="w-36"><SelectValue>{SIZES[size]}</SelectValue></SelectTrigger>
                    <SelectContent>
                      {Object.entries(SIZES).map(([v, l]) => <SelectItem key={v} value={v}>{l}</SelectItem>)}
                    </SelectContent>
                  </Select>
                </div>
              </div>
              <div className="space-y-1">
                <Label htmlFor="refs">Ảnh mẫu nhân vật (tùy chọn, tối đa {MAX_REFS}, gửi một lần ở đầu chuỗi)</Label>
                <Input id="refs" type="file" accept="image/png,image/jpeg,image/webp" multiple disabled={refs.length >= MAX_REFS}
                  onChange={async (e) => {
                    const files = e.target.files;
                    if (!files?.length) return;
                    const urls = await filesToDataUrls(files);
                    setRefs((r) => [...r, ...urls].slice(0, MAX_REFS));
                    e.target.value = "";
                  }} />
                {refs.length > 0 && (
                  <div className="flex flex-wrap gap-2">
                    {refs.map((src, i) => (
                      <div key={i} className="relative">
                        {/* eslint-disable-next-line @next/next/no-img-element */}
                        <img src={src} alt="" className="h-16 w-16 rounded border border-border object-cover" />
                        <button type="button" aria-label="Bỏ ảnh" onClick={() => setRefs((r) => r.filter((_, k) => k !== i))}
                          className="absolute -right-1.5 -top-1.5 h-4 w-4 rounded-full bg-destructive text-xs leading-none text-destructive-foreground">×</button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
              <p className="text-xs text-muted-foreground">
                Lô chạy chế độ chuỗi đồng bộ, lần lượt từng cảnh 10 giây. Lời thoại từng cảnh được lưu để Ghép phim tự điền phụ đề.
              </p>
              <Button onClick={createBatch} disabled={creating || plan.scenes.length === 0}>
                {creating ? "Đang tạo lô…" : `Tạo lô ${plan.scenes.length} cảnh video`}
              </Button>
            </CardContent>
          </Card>
        </>
      )}
    </div>
  );
}
