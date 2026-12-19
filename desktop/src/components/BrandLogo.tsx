import { motion } from "framer-motion";
import brandLogoUrl from "@/assets/brand-logo.png";

export function BrandLogo({
  size = 32,
  animated = false,
  className = "",
}: {
  size?: number;
  animated?: boolean;
  className?: string;
}) {
  return (
    <motion.img
      src={brandLogoUrl}
      width={size}
      height={size}
      alt="撒豆自动投稿 Logo"
      draggable={false}
      whileHover={animated ? { scale: 1.07, rotate: -2 } : undefined}
      transition={{ type: "spring", stiffness: 420, damping: 24 }}
      className={`shrink-0 select-none drop-shadow-xs ${className}`.trim()}
    />
  );
}
