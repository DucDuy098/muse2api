"use client";

import { useEffect, useState, useCallback } from "react";
import Link from "next/link";
import { toast } from "sonner";
import { TriangleAlertIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Progress } from "@/components/ui/progress";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { api, ApiError, hasRole } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtTime, type Account, type Task } from "@/lib/types";

const PAGE_SIZE = 50;

const STATUS_LABEL: Record<string, string> = {
  queued: "Đang chờ",
  processing: "Đang tạo",
  completed: "Hoàn thành",
  failed: "Lỗi",
};

export default function TasksPage() {
  const { me } = useAuth();
  const [tasks, setTasks] = useState<Task[]>([]);
  const [loading, setLoading] = useState(true);
  const [page, setPage] = useState(0);
  const [total, setTotal] = useState(0);
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [bulkAccount, setBulkAccount] = useState(""); // "" = keep each task's account, "auto" = pool picks
  const [bulkKind, setBulkKind] = useState(""); // "" = keep each task's kind
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const data = await api.get<{ tasks: Task[]; total: number }>(`/admin/tasks?limit=${PAGE_SIZE}&offset=${page * PAGE_SIZE}`);
      setTasks(data.tasks);
      setTotal(data.total);
      // the last page emptied (deletes elsewhere): step back to one that still has rows
      if (data.tasks.length === 0 && page > 0) setPage(Math.max(0, Math.ceil(data.total / PAGE_SIZE) - 1));
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Không tải được danh sách tác vụ");
    } finally {
      setLoading(false);
    }
  }, [page]);

  useEffect(() => {
    load();
    const interval = setInterval(() => { if (!document.hidden) load(); }, 10000); // no polling in background tabs
    return () => clearInterval(interval);
  }, [load]);

  const canDelete = hasRole(me, "member");

  useEffect(() => {
    if (canDelete) api.get<{ accounts: Account[] }>("/admin/accounts").then((d) => setAccounts(d.accounts)).catch(() => {});
  }, [canDelete]);

  const allChecked = tasks.length > 0 && tasks.every((t) => selected.has(t.id));
  const toggle = (id: string) => setSelected((prev) => {
    const next = new Set(prev);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });

  const regenerate = async () => {
    setBusy(true);
    try {
      const res = await api.post<{ created: string[]; errors: { id: string; error: string }[] }>("/admin/tasks/regenerate", {
        ids: [...selected], account_id: bulkAccount || null, kind: bulkKind || null,
      });
      if (res.created.length) toast.success(`Đã tạo lại ${res.created.length} tác vụ`);
      res.errors.forEach((e) => toast.error(`${e.id}: ${e.error}`));
      setSelected(new Set());
      setPage(0);
      load();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Tạo lại thất bại");
    } finally {
      setBusy(false);
    }
  };

  const bulkDelete = async () => {
    if (!confirm(`Xoá ${selected.size} tác vụ đã chọn?`)) return;
    setBusy(true);
    let failed = 0;
    for (const id of selected) {
      try { await api.delete(`/admin/tasks/${id}`); } catch { failed++; }
    }
    if (failed) toast.error(`${failed} tác vụ xoá thất bại`);
    else toast.success(`Đã xoá ${selected.size} tác vụ`);
    setSelected(new Set());
    setBusy(false);
    load();
  };

  const selectCls = "h-8 rounded border border-border bg-background px-2 text-sm";

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h1 className="text-xl font-semibold">Tác vụ</h1>
        <Button variant="outline" onClick={() => load()}>Làm mới</Button>
      </div>
      {canDelete && selected.size > 0 && (
        <div className="flex flex-wrap items-center gap-2 rounded border border-border bg-muted/40 p-2 text-sm">
          <span className="font-medium">Đã chọn {selected.size}</span>
          <select className={selectCls} value={bulkAccount} onChange={(e) => setBulkAccount(e.target.value)} aria-label="Tài khoản tạo lại">
            <option value="">Giữ tài khoản cũ</option>
            <option value="auto">Tự chọn tài khoản</option>
            {accounts.filter((a) => a.enabled).map((a) => <option key={a.id} value={a.id}>{a.label || a.id}</option>)}
          </select>
          <select className={selectCls} value={bulkKind} onChange={(e) => setBulkKind(e.target.value)} aria-label="Loại tạo lại">
            <option value="">Giữ loại cũ</option>
            <option value="video">Video</option>
            <option value="image">Ảnh</option>
          </select>
          <Button size="sm" disabled={busy} onClick={regenerate}>Tạo lại</Button>
          <Button size="sm" variant="outline" disabled={busy} onClick={bulkDelete}>Xoá</Button>
          <Button size="sm" variant="ghost" disabled={busy} onClick={() => setSelected(new Set())}>Bỏ chọn</Button>
        </div>
      )}
      <div className="rounded border border-border overflow-x-auto">
        <Table>
          <TableHeader>
            <TableRow>
              {canDelete && (
                <TableHead className="w-8">
                  <input type="checkbox" aria-label="Chọn tất cả" checked={allChecked}
                    onChange={() => setSelected(allChecked ? new Set() : new Set(tasks.map((t) => t.id)))} />
                </TableHead>
              )}
              <TableHead>Mã</TableHead>
              <TableHead>Loại</TableHead>
              <TableHead>Mô tả</TableHead>
              <TableHead>Trạng thái</TableHead>
              <TableHead>Tài khoản</TableHead>
              <TableHead>Tạo lúc</TableHead>
              <TableHead className="text-right">Thao tác</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {loading ? (
              <TableRow><TableCell colSpan={canDelete ? 8 : 7} className="text-center text-muted-foreground">Đang tải...</TableCell></TableRow>
            ) : tasks.length === 0 ? (
              <TableRow><TableCell colSpan={canDelete ? 8 : 7} className="text-center text-muted-foreground">Chưa có tác vụ nào.</TableCell></TableRow>
            ) : (
              tasks.map((t) => (
                <TableRow key={t.id} data-state={selected.has(t.id) ? "selected" : undefined}>
                  {canDelete && (
                    <TableCell>
                      <input type="checkbox" aria-label={`Chọn ${t.id}`} checked={selected.has(t.id)} onChange={() => toggle(t.id)} />
                    </TableCell>
                  )}
                  <TableCell className="font-mono text-xs">{t.id}</TableCell>
                  <TableCell><Badge variant="outline">{t.kind}</Badge></TableCell>
                  <TableCell className="max-w-80 truncate text-sm" title={t.prompt}>{t.prompt}</TableCell>
                  <TableCell>
                    <Badge variant={t.status === "failed" ? "destructive" : t.status === "completed" ? "default" : "secondary"}>
                      {STATUS_LABEL[t.status] ?? t.status}
                      {t.status === "processing" && t.progress != null ? ` ${t.progress}%` : ""}
                    </Badge>
                  </TableCell>
                  <TableCell className="text-sm">
                    {t.account_label ?? t.account ?? "—"}
                    {t.requested_account && t.requested_account !== t.account && (
                      <div className="text-xs text-muted-foreground" title="Tài khoản đã chọn hết lượt hoặc bị chặn nên hệ thống tự đổi">
                        chọn {t.requested_account_label ?? t.requested_account}
                      </div>
                    )}
                  </TableCell>
                  <TableCell className="text-sm">{fmtTime(t.created_at)}</TableCell>
                  <TableCell className="text-right space-x-1">
                    <Dialog>
                      <DialogTrigger render={<Button size="sm" variant="outline" />}>
                        Chi tiết
                      </DialogTrigger>
                      <DialogContent className="sm:max-w-lg">
                        <DialogHeader>
                          <DialogTitle className="font-mono text-sm">{t.id}</DialogTitle>
                        </DialogHeader>
                        <div className="space-y-3 text-sm">
                          <div className="flex items-center gap-2">
                            <Badge variant="outline">{t.kind}</Badge>
                            <Badge variant={t.status === "failed" ? "destructive" : t.status === "completed" ? "default" : "secondary"}>
                              {STATUS_LABEL[t.status] ?? t.status}
                            </Badge>
                          </div>
                          {t.status === "processing" && t.progress != null && (
                            <div className="space-y-1">
                              <div className="flex justify-between text-xs text-muted-foreground">
                                <span>Tiến độ</span>
                                <span>{t.progress}%</span>
                              </div>
                              <Progress value={t.progress} />
                            </div>
                          )}
                          <div>
                            <div className="text-xs text-muted-foreground mb-1">Mô tả</div>
                            <p className="whitespace-pre-wrap">{t.prompt}</p>
                          </div>
                          <div className="grid grid-cols-2 gap-2 text-xs text-muted-foreground">
                            <div>
                              Tài khoản: {t.account_label ?? t.account ?? "—"}
                              {t.requested_account && t.requested_account !== t.account && ` (chọn ${t.requested_account_label ?? t.requested_account})`}
                            </div>
                            <div>Tạo lúc: {fmtTime(t.created_at)}</div>
                          </div>
                          {t.timing && (
                            <div className="text-xs text-muted-foreground">
                              Thời gian ({t.elapsed}s): chờ tài khoản {t.timing.account_wait}s · lần thử lỗi {t.timing.failed_tries}s
                              {t.timing.attempts > 1 && ` (${t.timing.attempts} lần)`} · gia hạn phiên {t.timing.renew}s · chuẩn bị/đính ảnh {t.timing.prep}s
                              · <b>Muse tạo {t.timing.muse}s</b> · tải file {t.timing.fetch}s
                            </div>
                          )}
                          {t.status === "failed" && t.error && (
                            <div className="rounded border border-destructive/40 bg-destructive/10 p-3 space-y-2">
                              <div className="flex items-center gap-1.5 text-xs font-medium text-destructive">
                                <TriangleAlertIcon className="size-3.5" />
                                Lỗi
                              </div>
                              <p className="text-destructive whitespace-pre-wrap">{t.error}</p>
                              {/session|cookie|401/i.test(t.error) && (
                                <Link href="/accounts" className="inline-block text-xs underline underline-offset-2 text-destructive">
                                  Mở trang Tài khoản để nhập lại cookie →
                                </Link>
                              )}
                            </div>
                          )}
                          {t.status === "completed" && (() => {
                            const mediaUrl = t.url ?? t.result?.url;
                            if (!mediaUrl) return null;
                            return t.kind === "video" ? (
                              <video src={api.base + mediaUrl} controls className="rounded border border-border max-w-full" />
                            ) : (
                              // eslint-disable-next-line @next/next/no-img-element
                              <img src={api.base + mediaUrl} alt="" className="rounded border border-border max-w-full" />
                            );
                          })()}
                        </div>
                      </DialogContent>
                    </Dialog>
                    {canDelete && (
                      <Button size="sm" variant="outline"
                        onClick={async () => {
                          try {
                            await api.delete(`/admin/tasks/${t.id}`);
                            load();
                          } catch (err) {
                            toast.error(err instanceof ApiError ? err.message : "Xoá thất bại");
                          }
                        }}>
                        Xoá
                      </Button>
                    )}
                  </TableCell>
                </TableRow>
              ))
            )}
          </TableBody>
        </Table>
      </div>
      {total > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-muted-foreground">
          <span>
            {page * PAGE_SIZE + 1}–{Math.min(total, (page + 1) * PAGE_SIZE)} / {total} tác vụ
          </span>
          <div className="flex items-center gap-1">
            <Button size="sm" variant="outline" disabled={page === 0} onClick={() => setPage(0)} aria-label="Trang đầu">«</Button>
            <Button size="sm" variant="outline" disabled={page === 0} onClick={() => setPage((p) => p - 1)}>Trước</Button>
            <span className="px-2">Trang {page + 1}/{pages}</span>
            <Button size="sm" variant="outline" disabled={page >= pages - 1} onClick={() => setPage((p) => p + 1)}>Sau</Button>
            <Button size="sm" variant="outline" disabled={page >= pages - 1} onClick={() => setPage(pages - 1)} aria-label="Trang cuối">»</Button>
          </div>
        </div>
      )}
    </div>
  );
}
