/**
 * 后台服务状态机页面(设计系统 v2 "Mission Control" 重写)
 *
 * 路径:/admin/service-state
 *
 * 结构(全部逻辑在 client 面板中):
 * 1. IM 双向机器人专区(置顶):飞书/Telegram 连接状态 + 凭证 + 启停开关
 * 2. KpiStrip 汇总(运行中/已停止/异常·降级/总计)
 * 3. 全服务状态表:按 7 个分类分组,DataTable 展示 + 可控服务启停
 *
 * 每 10 秒轮询,首次加载骨架,之后静默刷新。
 */

import type { Metadata } from "next";
import { ServiceStatePanel } from "@/components/admin/service-state-panel";

export const metadata: Metadata = {
  title: "服务状态机 | QuantFlow Admin",
  description: "飞书/Telegram 双向 IM + 20 个后台服务的实时状态与启停控制",
};

export default function ServiceStatePage() {
  return <ServiceStatePanel />;
}
