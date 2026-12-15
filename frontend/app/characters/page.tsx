"use client";

import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { api, ApiError } from "@/lib/api";
import type { LibraryCharacter } from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { CharacterForm } from "@/components/character-form";

export default function CharactersPage() {
  const [items, setItems] = useState<LibraryCharacter[]>([]);
  const [loading, setLoading] = useState(true);
  // null = closed, {} = new character, otherwise the character being edited
  const [editing, setEditing] = useState<Partial<LibraryCharacter> | null>(null);

  const load = useCallback(() => {
    api.get<LibraryCharacter[]>("/admin/characters")
      .then(setItems)
      .catch((err) => toast.error(err instanceof ApiError ? err.message : "Không tải được thư viện nhân vật"))
      .finally(() => setLoading(false));
  }, []);
  useEffect(() => { load(); }, [load]);

  async function remove(c: LibraryCharacter) {
    if (!confirm(`Xóa ${c.name} khỏi thư viện? Ảnh mẫu của nhân vật cũng bị xóa.`)) return;
    try {
      await api.delete(`/admin/characters/${c.id}`);
      load();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Không xóa được");
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-2">
        <div className="mr-auto">
          <h1 className="text-xl font-semibold">Nhân vật</h1>
          <p className="text-sm text-muted-foreground">
            Hồ sơ dùng lại cho mọi kịch bản. Nhân vật trùng tên trong Kịch bản sẽ tự lấy ngoại hình và ảnh mẫu ở đây.
          </p>
        </div>
        <Button onClick={() => setEditing({})}>Thêm nhân vật</Button>
      </div>
      {loading ? (
        <p className="text-sm text-muted-foreground">Đang tải...</p>
      ) : items.length === 0 ? (
        <p className="text-sm text-muted-foreground">Chưa có nhân vật nào.</p>
      ) : (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {items.map((c) => (
            <Card key={c.id}>
              <CardContent className="space-y-2 pt-4">
                <div className="flex gap-2">
                  {c.image_urls.length ? c.image_urls.map((u) => (
                    // eslint-disable-next-line @next/next/no-img-element
                    <img key={u} src={api.base + u} alt={c.name} className="h-24 w-24 rounded border border-border object-cover" />
                  )) : <div className="flex h-24 w-24 items-center justify-center rounded border border-dashed border-border text-xs text-muted-foreground">Chưa có ảnh</div>}
                </div>
                <div className="font-medium">{c.name}</div>
                <p className="text-sm text-muted-foreground line-clamp-3" title={c.look}>{c.look || "Chưa mô tả ngoại hình"}</p>
                <div className="flex gap-2">
                  <Button size="sm" variant="outline" onClick={() => setEditing(c)}>Sửa</Button>
                  <Button size="sm" variant="ghost" onClick={() => remove(c)}>Xóa</Button>
                </div>
              </CardContent>
            </Card>
          ))}
        </div>
      )}
      <Dialog open={!!editing} onOpenChange={(o) => !o && setEditing(null)}>
        <DialogContent className="sm:max-w-lg">
          <DialogTitle>{editing?.id ? `Sửa ${editing.name}` : "Thêm nhân vật"}</DialogTitle>
          {editing && (
            <CharacterForm key={editing.id ?? "new"} initial={editing} onCancel={() => setEditing(null)}
              onSaved={() => { setEditing(null); load(); }} />
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}
