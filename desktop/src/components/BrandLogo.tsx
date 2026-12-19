import { motion } from "framer-motion";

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
    <motion.svg
      width={size}
      height={size}
      viewBox="0 0 64 64"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      className={className}
      whileHover={animated ? { scale: 1.06, rotate: -2 } : undefined}
      transition={{ type: "spring", stiffness: 420, damping: 24 }}
      aria-label="SAU Desktop Logo"
    >
      <defs>
        <linearGradient id="sau-bg" x1="6" y1="4" x2="58" y2="60" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#1B1E2E" />
          <stop offset="100%" stopColor="#0E1017" />
        </linearGradient>
        <linearGradient id="sau-stream-left" x1="16" y1="46" x2="26" y2="18" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#6366F1" />
          <stop offset="100%" stopColor="#38BDF8" />
        </linearGradient>
        <linearGradient id="sau-stream-center" x1="32" y1="50" x2="32" y2="12" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#818CF8" />
          <stop offset="55%" stopColor="#C084FC" />
          <stop offset="100%" stopColor="#F59E0B" />
        </linearGradient>
        <linearGradient id="sau-stream-right" x1="48" y1="46" x2="38" y2="18" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#EA580C" />
          <stop offset="100%" stopColor="#FBBF24" />
        </linearGradient>
      </defs>

      {/* Squircle studio plate */}
      <rect x="2" y="2" width="60" height="60" rx="16" fill="url(#sau-bg)" />
      <rect
        x="2.75"
        y="2.75"
        width="58.5"
        height="58.5"
        rx="15.25"
        stroke="rgba(255,255,255,0.12)"
        strokeWidth="1.5"
      />

      {/* Base relay node */}
      <circle cx="32" cy="48" r="3.6" fill="#F8FAFC" />

      {/* Three radiating upload streams */}
      <path
        d="M29.2 45.2L18.5 31.2C17.1 29.4 17.5 26.8 19.3 25.4L24.5 21.4"
        stroke="url(#sau-stream-left)"
        strokeWidth="4.2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <path
        d="M32 43.2V17"
        stroke="url(#sau-stream-center)"
        strokeWidth="4.6"
        strokeLinecap="round"
      />
      <path
        d="M34.8 45.2L45.5 31.2C46.9 29.4 46.5 26.8 44.7 25.4L39.5 21.4"
        stroke="url(#sau-stream-right)"
        strokeWidth="4.2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />

      {/* Crisp upward broadcast apex */}
      <path
        d="M25.5 21.5L32 14L38.5 21.5"
        stroke="#F8FAFC"
        strokeWidth="4"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </motion.svg>
  );
}
