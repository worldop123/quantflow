"use client";

/**
 * 动画卡片组件(QF-P2-2)。
 *
 * 在基础 Card 之上叠加 framer-motion 进入动画 + 悬停阴影增强,
 * 适用于仪表盘卡片区块,提供现代化 SaaS 风格的视觉反馈。
 *
 * 设计:
 *  - 进入时 fade + slide-up + stagger 错开(由 index 控制 delay)
 *  - 悬停时阴影增强 + 轻微上浮(translateY -2px)
 *  - 移动端禁用悬停动画(减少重绘)
 *  - 支持 layoutId 用于共享布局过渡
 */

import * as React from "react";
import { motion, type HTMLMotionProps } from "framer-motion";

import { cn } from "@/lib/utils";

export interface MotionCardProps
  extends Omit<HTMLMotionProps<"div">, "ref"> {
  /** 在 stagger 序列中的索引(0-based),用于错开进入动画 delay。 */
  index?: number;
  /** 是否启用悬停动画(默认 true,移动端建议 false)。 */
  hoverable?: boolean;
  /** 子元素。 */
  children?: React.ReactNode;
  /** layoutId 用于共享元素过渡(可选)。 */
  layoutId?: string;
}

const fadeUp = {
  hidden: { opacity: 0, y: 12 },
  visible: { opacity: 1, y: 0 },
};

/**
 * 动画卡片。drop-in 替换 <Card> 用于关键内容区块。
 *
 * 用法:
 *  <MotionCard index={0}>...</MotionCard>
 *  <MotionCard index={1} hoverable={false}>...</MotionCard>
 */
export const MotionCard = React.forwardRef<HTMLDivElement, MotionCardProps>(
  (
    { className, index = 0, hoverable = true, children, ...props },
    ref,
  ) => {
    const delay = Math.min(index * 0.05, 0.4); // 上限 400ms
    return (
      <motion.div
        ref={ref}
        variants={fadeUp}
        initial="hidden"
        animate="visible"
        transition={{
          duration: 0.35,
          delay,
          ease: [0.22, 1, 0.36, 1],
        }}
        whileHover={
          hoverable
            ? {
                y: -2,
                boxShadow:
                  "0 10px 24px -8px rgb(0 0 0 / 0.45), 0 4px 8px -4px rgb(0 0 0 / 0.3)",
                transition: { duration: 0.2 },
              }
            : undefined
        }
        className={cn(
          "rounded-lg border border-border bg-card text-card-foreground",
          "shadow-sm transition-shadow",
          "will-change-transform",
          className,
        )}
        {...props}
      >
        {children}
      </motion.div>
    );
  },
);
MotionCard.displayName = "MotionCard";

/**
 * Stagger 容器:包裹多个 MotionCard 自动错开。
 *
 * 用法:
 *  <StaggerContainer>
 *    <MotionCard index={0}>...</MotionCard>
 *    <MotionCard index={1}>...</MotionCard>
 *  </StaggerContainer>
 */
export function StaggerContainer({
  children,
  className,
  stagger = 0.06,
}: {
  children: React.ReactNode;
  className?: string;
  stagger?: number;
}) {
  return (
    <motion.div
      className={className}
      initial="hidden"
      animate="visible"
      variants={{
        hidden: {},
        visible: {
          transition: {
            staggerChildren: stagger,
            delayChildren: 0.1,
          },
        },
      }}
    >
      {children}
    </motion.div>
  );
}

/**
 * 淡入元素:用于非卡片元素的简单淡入。
 */
export function FadeIn({
  children,
  className,
  delay = 0,
  duration = 0.3,
  ...props
}: Omit<HTMLMotionProps<"div">, "ref"> & {
  children?: React.ReactNode;
  delay?: number;
  duration?: number;
}) {
  return (
    <motion.div
      className={className}
      initial={{ opacity: 0, y: 8 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration, delay, ease: [0.22, 1, 0.36, 1] }}
      {...props}
    >
      {children}
    </motion.div>
  );
}
