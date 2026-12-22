"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api, ApiError, hasRole } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import type { MediaItem } from "@/lib/types";
import { Button, buttonVariants } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { FilmDialog } from "@/components/film-dialog";

const PAGE = 40;

/** Each <video> holds an HTTP/2 stream while it buffers; hundreds at once starve every other request
 * of the tab (the whole site froze). So a card only gets its video once it scrolls near the screen. */
function LazyVideo({ src }: { src: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const [near, setNear] = useState(false);
  useEffect(() => {
    const el = ref.current;
    if (!el || near) return;
    const io = new IntersectionObserver(([e]) => e.isIntersecting && setNear(true), { rootMargin: "300px" });
    io.observe(el);
    return () => io.disconnect();
  }, [near]);
  return (
    <div ref={ref} className="aspect-video w-full bg-muted">
      {near && <video src={src} className="aspect-video object-cover w-full" muted preload="metadata" />}
    </div>
  );
}

function fmtBytes(n: number): string {
  if (n < 1024 * 1024) return (n / 1024).toFixed(0) + " KB";
  return (n / 1024 / 1024).toFixed(1) + " MB";
}

export default function LibraryPage() {
  const [items, setItems] = useState<MediaItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [preview, setPreview] = useState<MediaItem | null>(null);
  const { me } = useAuth();
  const canDelete = hasRole(me, "member");
  // Selection order is the film's scene order.
  const [selecting, setSelecting] = useState<"film" | "delete" | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [selected, setSelected] = useState<MediaItem[]>([]);
  const [filmOpen, setFilmOpen] = useState(false);
  const [shown, setShown] = useState(PAGE);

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
    setSelecting(null);
    setSelected([]);
  }
  async function remove(targets: MediaItem[]) {
    const size = fmtBytes(targets.reduce((n, x) => n + x.bytes, 0));
    if (!confirm(`Xoá vĩnh viễn ${targets.length} file (${size})? Không khôi phục được. Dự án Cover hoặc cảnh nối tiếp đang dùng file này cũng sẽ mất nó.`)) return;
    setDeleting(true);
    let failed = 0;
    for (const x of targets) {
      try { await api.delete(`/admin/media/${encodeURIComponent(x.name)}`); }
      catch (err) { if (!(err instanceof ApiError && err.status === 404)) failed++; } // 404: already gone
    }
    setDeleting(false);
    if (failed) toast.error(`${failed}/${targets.length} file xoá thất bại`);
    else toast.success(`Đã xoá ${targets.length} file (${size})`);
    setPreview(null);
    stopSelecting();
    await load();
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="text-xl font-semibold mr-auto">Thư viện</h1>
        {selecting ? (
          <>
            <span className="text-sm text-muted-foreground">
              {selecting === "film" ? "Chọn video theo thứ tự cảnh" : `Chọn file cần xoá · ${fmtBytes(selected.reduce((n, x) => n + x.bytes, 0))}`}
            </span>
            <Button variant="outline" disabled={deleting} onClick={stopSelecting}>Hủy</Button>
            {selecting === "film" ? (
              <Button disabled={selected.length === 0} onClick={() => setFilmOpen(true)}>Ghép {selected.length} cảnh</Button>
            ) : (
              <Button variant="destructive" disabled={selected.length === 0 || deleting} onClick={() => remove(selected)}>
                {deleting ? "Đang xoá..." : `Xoá ${selected.length} file`}
              </Button>
            )}
          </>
        ) : (
          <>
            {canDelete && <Button variant="outline" onClick={() => setSelecting("delete")} disabled={items.length === 0}>Chọn để xoá</Button>}
            <Button variant="outline" onClick={() => setSelecting("film")} disabled={!items.some((x) => x.kind === "video")}>Ghép phim</Button>
          </>
        )}
      </div>
      {loading ? (
        <p className="text-muted-foreground text-sm">Đang tải...</p>
      ) : items.length === 0 ? (
        <p className="text-muted-foreground text-sm">Chưa có ảnh/video nào.</p>
      ) : (
        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 2xl:grid-cols-5 gap-4">
          {items.slice(0, shown).map((item) => {
            const order = selected.findIndex((x) => x.name === item.name) + 1;
            const pickable = !!selecting && !deleting && (selecting === "delete" || item.kind === "video");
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
                  <img src={api.base + item.url} alt={item.prompt ?? item.name} loading="lazy" className="aspect-video object-cover w-full" />
                ) : (
                  <LazyVideo src={api.base + item.url} />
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
      {items.length > shown && (
        <div className="flex justify-center">
          <Button variant="outline" onClick={() => setShown((n) => n + PAGE)}>Xem thêm ({items.length - shown})</Button>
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
          {preview && (
            <div className="flex gap-2">
              <a href={api.base + preview.url} download={preview.name} className={buttonVariants({ variant: "outline", size: "sm" })}>Tải xuống</a>
              {canDelete && <Button size="sm" variant="destructive" disabled={deleting} onClick={() => remove([preview])}>{deleting ? "Đang xoá..." : "Xoá"}</Button>}
            </div>
          )}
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
