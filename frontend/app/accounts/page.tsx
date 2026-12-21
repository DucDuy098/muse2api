"use client";

import { useEffect, useMemo, useState, useCallback } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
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
import { fmtTime, type Account, type AccountDetail, type AccountStats } from "@/lib/types";

const KIND: Record<string, string> = { video: "video", image: "ảnh", chat: "chat" };
const STATUS: Record<string, string> = { completed: "Xong", failed: "Lỗi", processing: "Đang tạo", queued: "Chờ", interrupted: "Bị ngắt" };
const QUOTA_WARN = 80; // weekly % used from which the quota is shown as nearly spent

type Filter = "all" | "ready" | "error" | "limited" | "disabled" | "cookie" | "expiring";
type Sort = "label" | "quota" | "last_used" | "expires";

const now = () => Math.floor(Date.now() / 1000);
const isExpiring = (a: Account) => !!a.expires_at && a.expires_at - now() < 3 * 86400;
const limitText = (limits: Record<string, number> | undefined) =>
  Object.entries(limits ?? {}).map(([k, until]) => `Hết hạn mức ${KIND[k] ?? k} đến ${fmtTime(until)}`);

function matches(a: Account, f: Filter) {
  switch (f) {
    case "ready": return a.enabled && a.ok === true && !Object.keys(a.limits ?? {}).length;
    case "error": return a.ok === false;
    case "limited": return Object.keys(a.limits ?? {}).length > 0;
    case "disabled": return !a.enabled;
    case "cookie": return !a.essential_ok;
    case "expiring": return isExpiring(a);
    default: return true;
  }
}

export default function AccountsPage() {
  const { me } = useAuth();
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [stats, setStats] = useState<AccountStats | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [editing, setEditing] = useState<Account | null>(null);
  const [editLabel, setEditLabel] = useState("");
  const [editCookie, setEditCookie] = useState("");
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [sort, setSort] = useState<Sort>("label");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [detail, setDetail] = useState<AccountDetail | null>(null);

  const load = useCallback(async () => {
    try {
      const data = await api.get<{ accounts: Account[]; stats: AccountStats }>("/admin/accounts");
      setAccounts(data.accounts);
      setStats(data.stats);
      setSelected((s) => new Set([...s].filter((id) => data.accounts.some((a) => a.id === id))));
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Không tải được danh sách tài khoản");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const openDetail = useCallback(async (id: string) => {
    try {
      setDetail(await api.get<AccountDetail>(`/admin/accounts/${id}/detail`));
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Không tải được chi tiết tài khoản");
    }
  }, []);

  async function run(aid: string, action: () => Promise<unknown>, label: string) {
    setBusy(aid);
    try {
      await action();
      toast.success(label + " thành công");
      await load();
      if (detail?.account.id === aid) await openDetail(aid);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : label + " thất bại");
    } finally {
      setBusy(null);
    }
  }

  // one request per account, in order: test/quota open Muse in the shared browser, so parallel calls only queue
  async function bulk(label: string, action: (a: Account) => Promise<unknown>) {
    const items = accounts.filter((a) => selected.has(a.id));
    setBusy("bulk");
    let failed = 0;
    for (const a of items) {
      try { await action(a); } catch { failed++; }
    }
    if (failed) toast.error(`${label}: ${failed}/${items.length} tài khoản thất bại`);
    else toast.success(`${label}: xong ${items.length} tài khoản`);
    setBusy(null);
    await load();
  }

  function openEdit(a: Account) {
    setEditing(a);
    setEditLabel(a.label);
    setEditCookie("");
  }

  async function saveEdit() {
    if (!editing) return;
    const a = editing;
    await run(a.id, async () => {
      if (editLabel.trim() && editLabel.trim() !== a.label)
        await api.patch(`/admin/accounts/${a.id}`, { label: editLabel.trim() });
      if (editCookie.trim())
        await api.post(`/admin/accounts/${a.id}/cookies`, { cookie_header: editCookie.trim() });
    }, "Lưu");
    setEditing(null);
  }

  const shown = useMemo(() => {
    const needle = q.trim().toLowerCase();
    const list = accounts.filter((a) => matches(a, filter) &&
      (!needle || [a.label, a.id, a.note].some((x) => (x || "").toLowerCase().includes(needle))));
    const key: Record<Sort, (a: Account) => number | string> = {
      label: (a) => a.label.toLowerCase(),
      quota: (a) => a.quota?.weekly_used_pct ?? 101, // unread quota last
      last_used: (a) => -(a.last_used ?? 0),
      expires: (a) => a.expires_at ?? Infinity,
    };
    return [...list].sort((x, y) => (key[sort](x) < key[sort](y) ? -1 : key[sort](x) > key[sort](y) ? 1 : 0));
  }, [accounts, q, filter, sort]);

  const canWrite = hasRole(me, "member");
  const canDelete = canWrite;
  const allChecked = shown.length > 0 && shown.every((a) => selected.has(a.id));
  const selectCls = "h-8 rounded border border-border bg-background px-2 text-sm";
  const toggle = (id: string) => setSelected((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h1 className="text-xl font-semibold">Tài khoản</h1>
        <Button variant="outline" onClick={() => load()}>Làm mới</Button>
      </div>

      {stats && (
        <div className="grid grid-cols-2 sm:grid-cols-7 gap-3">
          {([
            ["Tổng", stats.total, "all"],
            ["Bật", stats.enabled, "all"],
            ["Tắt", stats.disabled, "disabled"],
            ["Sống", stats.healthy, "ready"],
            ["Lỗi", stats.error, "error"],
            ["Hết hạn mức", stats.limited ?? 0, "limited"],
            ["Sắp hết hạn", stats.expiring, "expiring"],
          ] as [string, number, Filter][]).map(([label, value, f]) => (
            <button key={label} onClick={() => setFilter(f)}
              className={`rounded border p-3 text-left ${filter === f && f !== "all" ? "border-primary" : "border-border"}`}>
              <div className="text-2xl font-semibold">{value}</div>
              <div className="text-xs text-muted-foreground">{label}</div>
            </button>
          ))}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <Input className="h-8 w-56" placeholder="Tìm theo tên, ID, ghi chú" value={q} onChange={(e) => setQ(e.target.value)} />
        <select className={selectCls} value={filter} onChange={(e) => setFilter(e.target.value as Filter)} aria-label="Lọc">
          <option value="all">Tất cả</option>
          <option value="ready">Sẵn sàng</option>
          <option value="error">Gặp lỗi</option>
          <option value="limited">Hết hạn mức</option>
          <option value="disabled">Đã tắt</option>
          <option value="cookie">Thiếu cookie</option>
          <option value="expiring">Sắp hết hạn</option>
        </select>
        <select className={selectCls} value={sort} onChange={(e) => setSort(e.target.value as Sort)} aria-label="Sắp xếp">
          <option value="label">Sắp theo tên</option>
          <option value="quota">Quota tuần còn nhiều nhất</option>
          <option value="last_used">Dùng gần nhất</option>
          <option value="expires">Sắp hết hạn trước</option>
        </select>
        <span className="text-sm text-muted-foreground">{shown.length}/{accounts.length} tài khoản</span>
      </div>

      {canWrite && selected.size > 0 && (
        <div className="flex flex-wrap items-center gap-2 rounded border border-border bg-muted/40 p-2 text-sm">
          <span className="font-medium">Đã chọn {selected.size}</span>
          <Button size="sm" variant="outline" disabled={!!busy}
            onClick={() => bulk("Bật", (a) => api.patch(`/admin/accounts/${a.id}`, { enabled: true }))}>Bật</Button>
          <Button size="sm" variant="outline" disabled={!!busy}
            onClick={() => bulk("Tắt", (a) => api.patch(`/admin/accounts/${a.id}`, { enabled: false }))}>Tắt</Button>
          <Button size="sm" variant="outline" disabled={!!busy}
            onClick={() => bulk("Kiểm tra", (a) => api.post(`/admin/accounts/${a.id}/test`))}>Kiểm tra</Button>
          <Button size="sm" variant="outline" disabled={!!busy}
            onClick={() => bulk("Quota", (a) => api.post(`/admin/accounts/${a.id}/quota`))}>Quota</Button>
          <Button size="sm" variant="outline" disabled={!!busy}
            onClick={() => bulk("Bỏ khoá hạn mức", (a) => api.delete(`/admin/accounts/${a.id}/limits`))}>Bỏ khoá hạn mức</Button>
          {canDelete && (
            <Button size="sm" variant="destructive" disabled={!!busy}
              onClick={() => { if (confirm(`Xoá ${selected.size} tài khoản đã chọn? Không hoàn tác được.`)) bulk("Xoá", (a) => api.delete(`/admin/accounts/${a.id}`)); }}>
              Xoá
            </Button>
          )}
          <Button size="sm" variant="ghost" disabled={!!busy} onClick={() => setSelected(new Set())}>Bỏ chọn</Button>
          {busy === "bulk" && <span className="text-muted-foreground">Đang chạy…</span>}
        </div>
      )}

      <div className="rounded border border-border overflow-x-auto">
        <Table>
          <TableHeader>
            <TableRow>
              {canWrite && (
                <TableHead className="w-8">
                  <input type="checkbox" aria-label="Chọn tất cả" checked={allChecked}
                    onChange={() => setSelected(allChecked ? new Set() : new Set(shown.map((a) => a.id)))} />
                </TableHead>
              )}
              <TableHead>Tên</TableHead>
              <TableHead>Trạng thái</TableHead>
              <TableHead>Hết hạn</TableHead>
              <TableHead>Quota</TableHead>
              <TableHead>Dùng gần nhất</TableHead>
              <TableHead>Ghi chú</TableHead>
              {canWrite && <TableHead className="text-right">Thao tác</TableHead>}
            </TableRow>
          </TableHeader>
          <TableBody>
            {loading ? (
              <TableRow><TableCell colSpan={8} className="text-center text-muted-foreground">Đang tải...</TableCell></TableRow>
            ) : shown.length === 0 ? (
              <TableRow><TableCell colSpan={8} className="text-center text-muted-foreground">
                {accounts.length ? "Không có tài khoản nào khớp bộ lọc." : "Chưa có tài khoản nào."}
              </TableCell></TableRow>
            ) : (
              shown.map((a) => {
                const limits = limitText(a.limits);
                const pct = a.quota?.weekly_used_pct;
                return (
                  <TableRow key={a.id}>
                    {canWrite && (
                      <TableCell>
                        <input type="checkbox" aria-label={`Chọn ${a.label}`} checked={selected.has(a.id)} onChange={() => toggle(a.id)} />
                      </TableCell>
                    )}
                    <TableCell className="font-medium">
                      <button className="text-left underline-offset-2 hover:underline" onClick={() => openDetail(a.id)}>{a.label}</button>
                      <div className="text-xs font-normal text-muted-foreground">{a.cookie_count} cookie · {a.use_count ?? 0} lần dùng</div>
                    </TableCell>
                    <TableCell className="space-x-1 space-y-1">
                      <Badge variant={a.ok === false ? "destructive" : a.ok ? "default" : "secondary"}>
                        {a.ok === false ? "Gặp lỗi" : a.ok ? "Sẵn sàng" : "Chưa kiểm tra"}
                      </Badge>
                      {!a.essential_ok && <Badge variant="outline">Thiếu Cookie</Badge>}
                      {!a.enabled && <Badge variant="outline">Đã tắt</Badge>}
                      {limits.map((t) => <Badge key={t} variant="destructive" title={t}>{t.split(" đến ")[0]}</Badge>)}
                    </TableCell>
                    <TableCell className="text-sm whitespace-nowrap">
                      {fmtTime(a.expires_at)}
                      {a.expires_estimated && <div className="text-xs text-muted-foreground">ước tính</div>}
                    </TableCell>
                    <TableCell className="text-sm whitespace-nowrap">
                      {a.quota ? (
                        <div className="space-y-0.5">
                          <div className={pct !== undefined && pct >= QUOTA_WARN ? "text-destructive font-medium" : ""}>
                            {a.quota.plan || "—"} · {pct ?? 0}% tuần
                          </div>
                          {a.quota.weekly_reset && <div className="text-xs text-muted-foreground">reset {a.quota.weekly_reset}</div>}
                          {a.quota.extra_left && <div className="text-xs text-muted-foreground">{a.quota.extra_left}</div>}
                        </div>
                      ) : (
                        <span className="text-muted-foreground">Chưa kiểm tra</span>
                      )}
                    </TableCell>
                    <TableCell className="text-sm">{fmtTime(a.last_used)}</TableCell>
                    <TableCell className="text-sm text-muted-foreground max-w-50 truncate" title={[...limits, a.note].filter(Boolean).join("\n")}>
                      {a.note || "—"}
                    </TableCell>
                    {canWrite && (
                      <TableCell className="text-right space-x-1 whitespace-nowrap">
                        <Button size="sm" variant="outline" disabled={!!busy} onClick={() => openDetail(a.id)}>Chi tiết</Button>
                        <Button size="sm" variant="outline" disabled={!!busy} onClick={() => openEdit(a)}>Sửa</Button>
                        <Button size="sm" variant="outline" disabled={!!busy}
                          onClick={() => run(a.id, () => api.post(`/admin/accounts/${a.id}/test`), "Kiểm tra")}>
                          Kiểm tra
                        </Button>
                        <Button size="sm" variant="outline" disabled={!!busy}
                          onClick={() => run(a.id, () => api.patch(`/admin/accounts/${a.id}`, { enabled: !a.enabled }), a.enabled ? "Tắt" : "Bật")}>
                          {a.enabled ? "Tắt" : "Bật"}
                        </Button>
                        {canDelete && (
                          <Button size="sm" variant="destructive" disabled={!!busy}
                            onClick={() => {
                              if (confirm(`Xoá tài khoản "${a.label}"?`)) run(a.id, () => api.delete(`/admin/accounts/${a.id}`), "Xoá");
                            }}>
                            Xoá
                          </Button>
                        )}
                      </TableCell>
                    )}
                  </TableRow>
                );
              })
            )}
          </TableBody>
        </Table>
      </div>

      <Dialog open={!!detail} onOpenChange={(open) => !open && setDetail(null)}>
        <DialogContent className="sm:max-w-3xl max-h-[85vh] overflow-y-auto">
          {detail && (() => {
            const a = detail.account;
            const limits = limitText(a.limits);
            return (
              <>
                <DialogHeader>
                  <DialogTitle>{a.label}</DialogTitle>
                </DialogHeader>
                <div className="space-y-4 text-sm">
                  <div className="grid grid-cols-2 sm:grid-cols-3 gap-x-4 gap-y-1 text-xs">
                    <div><span className="text-muted-foreground">ID:</span> <span className="font-mono">{a.id}</span></div>
                    <div><span className="text-muted-foreground">Thêm lúc:</span> {fmtTime(a.created_at)}</div>
                    <div><span className="text-muted-foreground">Số lần dùng:</span> {a.use_count ?? 0}</div>
                    <div><span className="text-muted-foreground">Dùng gần nhất:</span> {fmtTime(a.last_used)}</div>
                    <div><span className="text-muted-foreground">Kiểm tra / giữ phiên:</span> {fmtTime(a.last_keepalive)}</div>
                    <div><span className="text-muted-foreground">Đồng bộ cookie:</span> {fmtTime(a.synced_at)}</div>
                    <div><span className="text-muted-foreground">Cookie hết hạn:</span> {fmtTime(a.expires_at)}{a.expires_estimated ? " (ước tính)" : ""}</div>
                    <div><span className="text-muted-foreground">Cookie:</span> {a.cookie_count}{a.essential_ok ? "" : " — thiếu cookie cốt lõi"}</div>
                    <div><span className="text-muted-foreground">Trạng thái:</span> {a.enabled ? "Bật" : "Tắt"} · {a.ok === false ? "Gặp lỗi" : a.ok ? "Sẵn sàng" : "Chưa kiểm tra"}</div>
                  </div>

                  <div className="rounded border border-border p-3 space-y-1">
                    <div className="flex items-center justify-between">
                      <div className="font-medium">Hạn mức</div>
                      {canWrite && (
                        <div className="space-x-1">
                          <Button size="sm" variant="outline" disabled={!!busy}
                            onClick={() => run(a.id, () => api.post(`/admin/accounts/${a.id}/quota`), "Kiểm tra quota")}>Đọc quota</Button>
                          {limits.length > 0 && (
                            <Button size="sm" variant="outline" disabled={!!busy}
                              onClick={() => run(a.id, () => api.delete(`/admin/accounts/${a.id}/limits`), "Bỏ khoá hạn mức")}>Bỏ khoá</Button>
                          )}
                        </div>
                      )}
                    </div>
                    {a.quota ? (
                      <div className="text-xs space-y-0.5">
                        <div>{a.quota.plan || "—"} · đã dùng {a.quota.weekly_used_pct ?? 0}% tuần{a.quota.weekly_reset ? ` · reset ${a.quota.weekly_reset}` : ""}</div>
                        {(a.quota.extra_left || a.quota.extra_used_pct !== undefined) && (
                          <div>Token thêm: {a.quota.extra_left || "—"}{a.quota.extra_used_pct !== undefined ? ` · đã dùng ${a.quota.extra_used_pct}%` : ""}{a.quota.extra_expires ? ` · hết hạn ${a.quota.extra_expires}` : ""}</div>
                        )}
                        <div className="text-muted-foreground">Đọc lúc {fmtTime(a.quota.checked_at)}</div>
                      </div>
                    ) : <div className="text-xs text-muted-foreground">Chưa đọc quota.</div>}
                    {limits.length > 0 ? limits.map((t) => <div key={t} className="text-xs text-destructive">{t}. Hệ thống bỏ qua tài khoản này cho loại đó tới lúc trên.</div>)
                      : <div className="text-xs text-muted-foreground">Không bị khoá hạn mức.</div>}
                  </div>

                  <div className="space-y-1">
                    <div className="font-medium">Thống kê tạo</div>
                    {Object.keys(detail.kinds).length === 0 ? <div className="text-xs text-muted-foreground">Chưa có tác vụ nào.</div> : (
                      <table className="w-full text-xs">
                        <thead className="text-muted-foreground"><tr className="text-left">
                          <th className="py-1">Loại</th><th>Tổng</th><th>Thành công</th><th>Lỗi</th><th>TB thời gian</th><th>TB Muse tạo</th>
                        </tr></thead>
                        <tbody>
                          {Object.entries(detail.kinds).map(([k, s]) => (
                            <tr key={k} className="border-t border-border">
                              <td className="py-1">{KIND[k] ?? k}</td><td>{s.total}</td><td>{s.completed}</td><td>{s.failed}</td>
                              <td>{s.avg_elapsed != null ? `${s.avg_elapsed}s` : "—"}</td><td>{s.avg_muse != null ? `${s.avg_muse}s` : "—"}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    )}
                  </div>

                  <div className="space-y-1">
                    <div className="font-medium">Tác vụ gần đây</div>
                    {detail.recent.length === 0 ? <div className="text-xs text-muted-foreground">Chưa có.</div> : (
                      <div className="divide-y divide-border rounded border border-border">
                        {detail.recent.map((t) => (
                          <div key={t.id} className="p-2 text-xs space-y-0.5">
                            <div className="flex flex-wrap items-center gap-2">
                              <Badge variant={t.status === "failed" ? "destructive" : t.status === "completed" ? "default" : "secondary"}>{STATUS[t.status ?? ""] ?? t.status}</Badge>
                              <span>{KIND[t.kind ?? ""] ?? t.kind}</span>
                              <span className="text-muted-foreground">{fmtTime(t.created_at)}</span>
                              {t.elapsed != null && <span className="text-muted-foreground">{t.elapsed}s</span>}
                              {t.url && <a className="underline" href={t.url} target="_blank" rel="noreferrer">Mở kết quả</a>}
                            </div>
                            {t.prompt && <div className="truncate text-muted-foreground" title={t.prompt}>{t.prompt}</div>}
                            {t.error && <div className="text-destructive">{t.error}</div>}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              </>
            );
          })()}
        </DialogContent>
      </Dialog>

      <Dialog open={!!editing} onOpenChange={(open) => !open && setEditing(null)}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>Sửa tài khoản</DialogTitle>
          </DialogHeader>
          <div className="space-y-3">
            <div className="space-y-1">
              <div className="text-sm">Tên</div>
              <Input value={editLabel} onChange={(e) => setEditLabel(e.target.value)} />
            </div>
            <div className="space-y-1">
              <div className="text-sm">Cookie mới (để trống nếu không đổi)</div>
              <Textarea rows={5} value={editCookie} onChange={(e) => setEditCookie(e.target.value)}
                placeholder="name=value; name2=value2 hoặc JSON xuất từ extension" />
            </div>
            <div className="flex justify-end gap-2">
              <Button variant="outline" onClick={() => setEditing(null)}>Huỷ</Button>
              <Button disabled={busy === editing?.id} onClick={saveEdit}>Lưu</Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
