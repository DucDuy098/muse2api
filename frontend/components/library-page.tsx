"use client";

import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { api, ApiError } from "@/lib/api";
import type { LibraryCharacter } from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { CharacterForm, LIBRARY_KINDS, type LibraryKind } from "@/components/character-form";

export function LibraryPage({ kind, title, add, intro }: { kind: LibraryKind; title: string; add: string; intro: string }) {
  const k = LIBRARY_KINDS[kind];
  const [items, setItems] = useState<LibraryCharacter[]>([]);
  const [loading, setLoading] = useState(true);
  // null = closed, {} = new character, otherwise the character being edited
  const [editing, setEditing] = useState<Partial<LibraryCharacter> | null>(null);

  const load = useCallback(() => {
    api.get<LibraryCharacter[]>(k.api)
      .then(setItems)
      .catch((err) => toast.error(err instanceof ApiError ? err.message : `Không tải được thư viện ${k.noun}`))
      .finally(() => setLoading(false));
  }, [k]);
  useEffect(() => { load(); }, [load]);

  async function remove(c: LibraryCharacter) {
    if (!confirm(`Xóa ${c.name} khỏi thư viện? Ảnh mẫu của ${k.noun} cũng bị xóa.`)) return;
    try {
      await api.delete(`${k.api}/${c.id}`);
      load();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Không xóa được");
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-2">
        <div className="mr-auto">
          <h1 className="text-xl font-semibold">{title}</h1>
          <p className="text-sm text-muted-foreground">{intro}</p>
        </div>
        <Button onClick={() => setEditing({})}>{add}</Button>
      </div>
      {loading ? (
        <p className="text-sm text-muted-foreground">Đang tải...</p>
      ) : items.length === 0 ? (
        <p className="text-sm text-muted-foreground">Chưa có {k.noun} nào.</p>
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
                <p className="text-sm text-muted-foreground line-clamp-3" title={c.look}>{c.look || "Chưa có mô tả"}</p>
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
          <DialogTitle>{editing?.id ? `Sửa ${editing.name}` : add}</DialogTitle>
          {editing && (
            <CharacterForm kind={kind} key={editing.id ?? "new"} initial={editing} onCancel={() => setEditing(null)}
              onSaved={() => { setEditing(null); load(); }} />
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}
