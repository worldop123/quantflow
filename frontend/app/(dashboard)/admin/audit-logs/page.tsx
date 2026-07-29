import { redirect } from "next/navigation";

/**
 * /admin/audit-logs → /admin/audit
 *
 * 历史路由兼容:审计日志页地址已规范为 /admin/audit(去掉 -logs 后缀,
 * 与 traders / strategies / plugins 等单数命名一致)。
 * 用户书签或旧链接访问 /admin/audit-logs 时,服务端直接 302 到新地址。
 */
export default function AdminAuditLogsRedirectPage(): never {
  redirect("/admin/audit");
}
