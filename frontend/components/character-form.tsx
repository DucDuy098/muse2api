"use client";

import { useState } from "react";
import { toast } from "sonner";
import { api, ApiError } from "@/lib/api";
import type { LibraryCharacter } from "@/lib/types";
import { filesToDataUrls } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";

// Characters and products share one library form; only labels, limits and the API route differ.
export const LIBRARY_KINDS = {
  character: {
    api: "/admin/characters", noun: "nhân vật", maxImages: 2, lookLabel: "Ngoại hình cố định",
    lookPlaceholder: "Tuổi, dáng người, khuôn mặt, tóc, râu, trang phục, màu chủ đạo, vũ khí/đạo cụ",
    imagesLabel: "Ảnh mẫu (tối đa 2: ví dụ chính diện và toàn thân)",
  },
  product: {
    api: "/admin/products", noun: "sản phẩm", maxImages: 4, lookLabel: "Mô tả cố định",
    lookPlaceholder: "Loại, kích thước, màu, chất liệu, bao bì, chữ trên nhãn đúng từng chữ, công dụng được phép nói",
    imagesLabel: "Ảnh sản phẩm (tối đa 4: mặt trước, mặt sau, bên cạnh, cận nhãn)",
  },
} as const;
export type LibraryKind = keyof typeof LIBRARY_KINDS;

// An image slot is either a stored file of this character or a freshly picked data URL.
interface Slot { value: string; src: string }

export function CharacterForm({ initial, onSaved, onCancel, kind = "character" }: {
  kind?: LibraryKind;
  initial?: Partial<LibraryCharacter>;
  onSaved: (c: LibraryCharacter) => void;
  onCancel?: () => void;
}) {
  const [name, setName] = useState(initial?.name ?? "");
  const [look, setLook] = useState(initial?.look ?? "");
  const [slots, setSlots] = useState<Slot[]>(
    (initial?.images ?? []).map((value, i) => ({ value, src: api.base + (initial?.image_urls?.[i] ?? "") })));
  const [saving, setSaving] = useState(false);
  const k = LIBRARY_KINDS[kind];
  const max = k.maxImages;

  async function save() {
    setSaving(true);
    try {
      const body = { name, look, images: slots.map((s) => s.value) };
      const c = initial?.id
        ? await api.put<LibraryCharacter>(`${k.api}/${initial.id}`, body)
        : await api.post<LibraryCharacter>(k.api, body);
      toast.success(`Đã lưu ${c.name} vào thư viện`);
      onSaved(c);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : `Không lưu được ${k.noun}`);
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="space-y-3">
      <div className="space-y-1">
        <Label htmlFor="char-name">Tên</Label>
        <Input id="char-name" value={name} maxLength={200} onChange={(e) => setName(e.target.value)} />
      </div>
      <div className="space-y-1">
        <Label htmlFor="char-look">{k.lookLabel}</Label>
        <Textarea id="char-look" rows={3} maxLength={2000} value={look} onChange={(e) => setLook(e.target.value)}
          placeholder={k.lookPlaceholder} />
      </div>
      <div className="space-y-1">
        <Label htmlFor="char-images">{k.imagesLabel}</Label>
        <Input id="char-images" type="file" accept="image/png,image/jpeg,image/webp" multiple
          disabled={slots.length >= max}
          onChange={async (e) => {
            const files = e.target.files;
            if (!files?.length) return;
            const urls = await filesToDataUrls(files);
            setSlots((s) => [...s, ...urls.map((u) => ({ value: u, src: u }))].slice(0, max));
            e.target.value = "";
          }} />
        {slots.length > 0 && (
          <div className="flex gap-2">
            {slots.map((s, i) => (
              <div key={s.value.slice(-40) + i} className="relative">
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img src={s.src} alt={`Ảnh mẫu ${i + 1}`} className="h-24 w-24 rounded border border-border object-cover" />
                <button type="button" aria-label="Bỏ ảnh" onClick={() => setSlots((x) => x.filter((_, k) => k !== i))}
                  className="absolute -right-1.5 -top-1.5 h-4 w-4 rounded-full bg-destructive text-xs leading-none text-destructive-foreground">×</button>
              </div>
            ))}
          </div>
        )}
      </div>
      <div className="flex justify-end gap-2">
        {onCancel && <Button variant="outline" onClick={onCancel} disabled={saving}>Hủy</Button>}
        <Button onClick={save} disabled={saving || !name.trim()}>{saving ? "Đang lưu…" : "Lưu"}</Button>
      </div>
    </div>
  );
}
