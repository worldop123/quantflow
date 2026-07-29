import { redirect } from "next/navigation";

/**
 * /admin/model-keys → /admin/config?tab=models
 *
 * 历史路由兼容:模型 Key(DeepSeek / 免费模型路由)管理已统一收编到
 * /admin/config 的 "模型配置" Tab。用户书签或旧链接访问 /admin/model-keys 时,
 * 服务端直接 302 到新地址,避免 404。
 */
export default function AdminModelKeysRedirectPage(): never {
  redirect("/admin/config?tab=models");
}
