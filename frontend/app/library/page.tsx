"use client";

import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { api, ApiError } from "@/lib/api";
import type { MediaItem } from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { FilmDialog } from "@/components/film-dialog";

function fmtBytes(n: number): string {
  if (n < 1024 * 1024) return (n / 1024).toFixed(0) + " KB";
  return (n / 1024 / 1024).toFixed(1) + " MB";
}

export default function LibraryPage() {
  const [items, setItems] = useState<MediaItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [preview, setPreview] = useState<MediaItem | null>(null);
  // Selection order is the film's scene order.
  const [selecting, setSelecting] = useState(false);
  const [selected, setSelected] = useState<MediaItem[]>([]);
  const [filmOpen, setFilmOpen] = useState(false);

  const load = useCallback(() => {
    return api.get<{ media: MediaItem[] }>("/admin/media")
      .then((d) => { setItems(d.media); return d.media; })
      .catch((err) => { toast.error(err instanceof ApiError ? err.message : "Không tải được thư viện"); return [] as MediaItem[]; })
      .finally(() => setLoading(false));
  }, []);
  useEffect(() => { load(); }, [load]);

  function toggle(item: MediaItem) {
    setSelected((s) => (s.some((x) => x.name === item.name) ? s.filter((x) => x.name !== item.name) : [...s, item]));
  }
  function stopSelecting() {
    setSelecting(false);
    setSelected([]);
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="text-xl font-semibold mr-auto">Thư viện</h1>
        {selecting ? (
          <>
            <span className="text-sm text-muted-foreground">Chọn video theo thứ tự cảnh</span>
            <Button variant="outline" onClick={stopSelecting}>Hủy</Button>
            <Button disabled={selected.length === 0} onClick={() => setFilmOpen(true)}>Ghép {selected.length} cảnh</Button>
          </>
        ) : (
          <Button variant="outline" onClick={() => setSelecting(true)} disabled={!items.some((x) => x.kind === "video")}>Ghép phim</Button>
        )}
      </div>
      {loading ? (
        <p className="text-muted-foreground text-sm">Đang tải...</p>
      ) : items.length === 0 ? (
        <p className="text-muted-foreground text-sm">Chưa có ảnh/video nào.</p>
      ) : (
        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 2xl:grid-cols-5 gap-4">
          {items.map((item) => {
            const order = selected.findIndex((x) => x.name === item.name) + 1;
            const pickable = selecting && item.kind === "video";
            return (
              <div
                key={item.name}
                className={"relative rounded border overflow-hidden cursor-pointer " +
                  (order ? "border-primary ring-2 ring-primary" : "border-border") +
                  (selecting && !pickable ? " opacity-40 cursor-not-allowed" : "")}
                onClick={() => (selecting ? pickable && toggle(item) : setPreview(item))}
              >
                {pickable && (
                  <span className={"absolute left-2 top-2 z-10 flex size-6 items-center justify-center rounded-full text-xs font-semibold " +
                    (order ? "bg-primary text-primary-foreground" : "bg-background/80 border border-border")}>
                    {order || ""}
                  </span>
                )}
                {item.kind === "image" ? (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img src={api.base + item.url} alt={item.prompt ?? item.name} className="aspect-video object-cover w-full" />
                ) : (
                  <video src={api.base + item.url} className="aspect-video object-cover w-full" muted />
                )}
                <div className="p-2 text-xs space-y-1">
                  <div className="truncate text-muted-foreground" title={item.prompt}>{item.prompt || item.name}</div>
                  <div className="flex justify-between text-muted-foreground">
                    <span>{item.account_label}</span>
                    <span>{fmtBytes(item.bytes)}</span>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}
      <Dialog open={!!preview} onOpenChange={(open) => !open && setPreview(null)}>
        <DialogContent className="sm:max-w-3xl" showCloseButton>
          <DialogTitle className="sr-only">{preview?.prompt || preview?.name}</DialogTitle>
          {preview?.kind === "image" ? (
            // eslint-disable-next-line @next/next/no-img-element
            <img src={api.base + preview.url} alt={preview.prompt ?? preview.name} className="w-full max-h-[75vh] object-contain" />
          ) : preview ? (
            <video src={api.base + preview.url} className="w-full max-h-[75vh]" controls autoPlay />
          ) : null}
        </DialogContent>
      </Dialog>
      {filmOpen && (
        <FilmDialog
          items={selected}
          onClose={() => setFilmOpen(false)}
          onDone={async (job) => {
            setFilmOpen(false);
            stopSelecting();
            const media = await load();
            const film = media.find((x) => x.name === job.filename);
            if (film) setPreview(film);
          }}
        />
      )}
    </div>
  );
}
