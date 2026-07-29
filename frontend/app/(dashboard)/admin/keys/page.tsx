import { redirect } from "next/navigation";

/**
 * /admin/keys → /admin/config?tab=keys
 *
 * 历史路由兼容:API Key 管理已统一收编到 /admin/config 的 "API Key" Tab。
 * 用户书签或旧链接访问 /admin/keys 时,服务端直接 302 到新地址,避免 404。
 */
export default function AdminKeysRedirectPage(): never {
  redirect("/admin/config?tab=keys");
}
