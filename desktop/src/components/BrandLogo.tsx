import { useEffect, useId, useRef, useState } from "react";
import { motion, useReducedMotion } from "framer-motion";

export type BrandLogoMood = "idle" | "publishing" | "harvest";

const BEAN_BODY =
  "M 0,-6.6 C 5.6,-6.6 9.6,-3.2 9.4,1.4 C 9.2,5.4 5.8,7.0 2.8,5.0 C 1.0,3.8 -1.0,3.8 -2.8,5.0 C -5.8,7.0 -9.2,5.4 -9.4,1.4 C -9.6,-3.2 -5.6,-6.6 0,-6.6 Z";
const BEAN_HIGHLIGHT = "M -4.8,-3.3 C -2.0,-4.7 1.8,-4.7 4.4,-3.4";

const BEANS = [
  {
    key: "hero",
    transform: "translate(21, 45) rotate(28) scale(1.42)",
    tossX: -0.9,
    tossY: -2.6,
    tossRotate: -9,
    tossBack: 3,
    dir: -1,
    loopDelay: 0,
    burstDelay: 0,
  },
  {
    key: "right",
    transform: "translate(46, 33) rotate(-42) scale(1.24)",
    tossX: 1.1,
    tossY: -2.8,
    tossRotate: 11,
    tossBack: -3,
    dir: 1,
    loopDelay: 0.22,
    burstDelay: 0.07,
  },
  {
    key: "top",
    transform: "translate(25, 16) rotate(-20) scale(1.12)",
    tossX: -0.5,
    tossY: -3.1,
    tossRotate: -12,
    tossBack: 4,
    dir: -1,
    loopDelay: 0.44,
    burstDelay: 0.14,
  },
] as const;

const ARCS = [
  {
    key: "top-right",
    d: "M 42,10 C 46.5,11 50,14 52,18",
    strokeWidth: 1.8,
    greenColor: "#4ADE80",
    goldColor: "#FBBF24",
    greenOpacity: 0.82,
    goldOpacity: 0.9,
    delay: 0.1,
  },
  {
    key: "bottom-right",
    d: "M 41,54 C 45.5,52.5 49,49.5 51.5,46",
    strokeWidth: 1.65,
    greenColor: "#22C55E",
    goldColor: "#F59E0B",
    greenOpacity: 0.68,
    goldOpacity: 0.78,
    delay: 0.28,
  },
] as const;

const DOTS = [
  {
    key: "dot-tr",
    cx: 54,
    cy: 12,
    r: 2.0,
    greenColor: "#4ADE80",
    goldColor: "#FBBF24",
    greenOpacity: 1,
    goldOpacity: 1,
    delay: 0.16,
  },
  {
    key: "dot-ml",
    cx: 8.5,
    cy: 27.5,
    r: 1.65,
    greenColor: "#22C55E",
    goldColor: "#F59E0B",
    greenOpacity: 0.9,
    goldOpacity: 0.95,
    delay: 0.34,
  },
] as const;

type PreviewStage = "toss" | "gold" | null;

export function BrandLogo({
  size = 32,
  animated = false,
  mood = "idle",
  burstKey = 0,
  interactivePreview = false,
  className = "",
}: {
  size?: number;
  animated?: boolean;
  mood?: BrandLogoMood;
  burstKey?: number;
  interactivePreview?: boolean;
  className?: string;
}) {
  const rawId = useId().replace(/:/g, "");
  const greenGradId = `sadou-mung-${rawId}`;
  const goldGradId = `sadou-gold-${rawId}`;
  const shouldReduceMotion = useReducedMotion();

  const [previewStage, setPreviewStage] = useState<PreviewStage>(null);
  const [bursting, setBursting] = useState(false);
  const previewTimersRef = useRef<number[]>([]);
  const burstTimerRef = useRef<number | null>(null);
  const lastBurstKeyRef = useRef(burstKey);

  const clearPreviewTimers = () => {
    for (const id of previewTimersRef.current) {
      window.clearTimeout(id);
    }
    previewTimersRef.current = [];
  };

  // Cancel local preview whenever a real app mood takes over
  useEffect(() => {
    if (mood !== "idle") {
      clearPreviewTimers();
      setPreviewStage(null);
    }
  }, [mood]);

  // One-shot toss burst when submit fires
  useEffect(() => {
    if (burstKey <= 0 || burstKey === lastBurstKeyRef.current) {
      lastBurstKeyRef.current = burstKey;
      return;
    }
    lastBurstKeyRef.current = burstKey;
    if (shouldReduceMotion) return;

    setBursting(true);
    if (burstTimerRef.current !== null) {
      window.clearTimeout(burstTimerRef.current);
    }
    burstTimerRef.current = window.setTimeout(() => {
      burstTimerRef.current = null;
      setBursting(false);
    }, 820);
  }, [burstKey, shouldReduceMotion]);

  useEffect(() => {
    return () => {
      clearPreviewTimers();
      if (burstTimerRef.current !== null) {
        window.clearTimeout(burstTimerRef.current);
        burstTimerRef.current = null;
      }
    };
  }, []);

  const effectiveMood: BrandLogoMood =
    mood !== "idle"
      ? mood
      : previewStage === "toss"
        ? "publishing"
        : previewStage === "gold"
          ? "harvest"
          : "idle";

  const isGold = effectiveMood === "harvest";
  const isPublishing = effectiveMood === "publishing";
  const isBurst = !isPublishing && !isGold && bursting;

  const handlePreviewClick = () => {
    if (!interactivePreview || mood !== "idle") return;
    clearPreviewTimers();
    if (shouldReduceMotion) {
      setPreviewStage("gold");
      previewTimersRef.current.push(
        window.setTimeout(() => {
          setPreviewStage(null);
        }, 1800),
      );
      return;
    }
    setPreviewStage("toss");
    previewTimersRef.current.push(
      window.setTimeout(() => {
        setPreviewStage("gold");
      }, 850),
      window.setTimeout(() => {
        setPreviewStage(null);
        previewTimersRef.current = [];
      }, 2800),
    );
  };

  return (
    <motion.svg
      width={size}
      height={size}
      viewBox="0 0 64 64"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      role="img"
      aria-label={
        isPublishing
          ? "撒豆自动投稿（正在撒豆投稿）"
          : isGold
            ? "撒豆自动投稿（投稿完成收获金豆）"
            : "撒豆自动投稿 Logo"
      }
      onClick={interactivePreview ? handlePreviewClick : undefined}
      whileHover={animated && !isPublishing ? { scale: 1.07, rotate: -2 } : undefined}
      whileTap={interactivePreview ? { scale: 0.96 } : undefined}
      transition={{ type: "spring", stiffness: 420, damping: 24 }}
      className={`shrink-0 select-none overflow-visible ${interactivePreview && mood === "idle" ? "cursor-pointer" : ""} ${className}`.trim()}
    >
      <defs>
        <radialGradient id={greenGradId} cx="34%" cy="24%" r="74%" fx="30%" fy="20%">
          <stop offset="0%" stopColor="#DCFCE7" />
          <stop offset="24%" stopColor="#4ADE80" />
          <stop offset="58%" stopColor="#16A34A" />
          <stop offset="85%" stopColor="#15803D" />
          <stop offset="100%" stopColor="#14532D" />
        </radialGradient>
        <radialGradient id={goldGradId} cx="34%" cy="24%" r="74%" fx="30%" fy="20%">
          <stop offset="0%" stopColor="#FEF3C7" />
          <stop offset="24%" stopColor="#FCD34D" />
          <stop offset="60%" stopColor="#F59E0B" />
          <stop offset="86%" stopColor="#D97706" />
          <stop offset="100%" stopColor="#B45309" />
        </radialGradient>
      </defs>

      {/* Restrained detached scattering motion arcs */}
      {ARCS.map((arc) => (
        <motion.path
          key={arc.key}
          d={arc.d}
          fill="none"
          strokeWidth={arc.strokeWidth}
          strokeLinecap="round"
          initial={false}
          animate={
            isPublishing && !shouldReduceMotion
              ? {
                  stroke: arc.greenColor,
                  strokeOpacity: [0.35, 1, 0.35],
                }
              : isGold
                ? {
                    stroke: arc.goldColor,
                    strokeOpacity: shouldReduceMotion ? arc.goldOpacity : [0.65, 1, arc.goldOpacity],
                  }
                : {
                    stroke: arc.greenColor,
                    strokeOpacity: isBurst && !shouldReduceMotion ? [0.5, 1, arc.greenOpacity] : arc.greenOpacity,
                  }
          }
          transition={
            isPublishing && !shouldReduceMotion
              ? {
                  stroke: { duration: 0.45 },
                  strokeOpacity: {
                    duration: 1.45,
                    repeat: Infinity,
                    ease: "easeInOut",
                    delay: arc.delay,
                  },
                }
              : isBurst && !shouldReduceMotion
                ? { duration: 0.72, ease: "easeOut" }
                : { duration: 0.55, ease: "easeInOut", delay: isGold ? arc.delay : 0 }
          }
        />
      ))}

      {/* Subtle sparkle dots */}
      {DOTS.map((dot) => (
        <motion.circle
          key={dot.key}
          cx={dot.cx}
          cy={dot.cy}
          r={dot.r}
          style={{ transformOrigin: `${dot.cx}px ${dot.cy}px` }}
          initial={false}
          animate={
            isPublishing && !shouldReduceMotion
              ? {
                  fill: dot.greenColor,
                  opacity: [0.35, 1, 0.35],
                  scale: [0.85, 1.22, 0.85],
                }
              : isGold
                ? {
                    fill: dot.goldColor,
                    opacity: shouldReduceMotion ? dot.goldOpacity : [0.65, 1, dot.goldOpacity],
                    scale: shouldReduceMotion ? 1 : [0.95, 1.22, 1],
                  }
                : {
                    fill: dot.greenColor,
                    opacity: isBurst && !shouldReduceMotion ? [0.5, 1, dot.greenOpacity] : dot.greenOpacity,
                    scale: isBurst && !shouldReduceMotion ? [0.9, 1.2, 1] : 1,
                  }
          }
          transition={
            isPublishing && !shouldReduceMotion
              ? {
                  fill: { duration: 0.45 },
                  opacity: {
                    duration: 1.45,
                    repeat: Infinity,
                    ease: "easeInOut",
                    delay: dot.delay,
                  },
                  scale: {
                    duration: 1.45,
                    repeat: Infinity,
                    ease: "easeInOut",
                    delay: dot.delay,
                  },
                }
              : isBurst && !shouldReduceMotion
                ? { duration: 0.72, ease: "easeOut" }
                : { duration: 0.55, ease: "easeInOut", delay: isGold ? dot.delay : 0 }
          }
        />
      ))}

      {/* Three tumbling mung beans with smooth green -> gold wave morph */}
      {BEANS.map((bean, idx) => (
        <g key={bean.key} transform={bean.transform}>
          <motion.g
            style={{ transformOrigin: "0px 0px" }}
            initial={false}
            animate={
              isPublishing && !shouldReduceMotion
                ? {
                    x: [0, bean.tossX, 0],
                    y: [0, bean.tossY, 0],
                    rotate: [0, bean.tossRotate, bean.tossBack, 0],
                    scale: [1, 1.06, 0.98, 1],
                  }
                : isGold && !shouldReduceMotion
                  ? {
                      x: 0,
                      y: [0, -3.6, 0.4, 0],
                      rotate: [0, bean.dir * 12, -bean.dir * 3, 0],
                      scale: [1, 1.12, 0.98, 1],
                    }
                  : isBurst && !shouldReduceMotion
                    ? {
                        x: 0,
                        y: [0, -4.0, 0.5, 0],
                        rotate: [0, bean.dir * 14, -bean.dir * 4, 0],
                        scale: [1, 1.1, 0.97, 1],
                      }
                    : { x: 0, y: 0, rotate: 0, scale: 1 }
            }
            transition={
              isPublishing && !shouldReduceMotion
                ? {
                    duration: 1.45,
                    repeat: Infinity,
                    ease: "easeInOut",
                    delay: bean.loopDelay,
                  }
                : isGold && !shouldReduceMotion
                  ? {
                      duration: 0.75,
                      ease: "easeOut",
                      delay: idx * 0.12,
                    }
                  : isBurst && !shouldReduceMotion
                    ? {
                        duration: 0.72,
                        ease: "easeOut",
                        delay: bean.burstDelay,
                      }
                    : { duration: 0.35, ease: "easeOut" }
            }
          >
            {/* Base fresh emerald mung bean */}
            <path d={BEAN_BODY} fill={`url(#${greenGradId})`} />
            {/* Harvest golden bean overlay for smooth green <-> gold wave */}
            <motion.path
              d={BEAN_BODY}
              fill={`url(#${goldGradId})`}
              initial={false}
              animate={{ opacity: isGold ? 1 : 0 }}
              transition={{
                duration: 0.55,
                delay: isGold ? idx * 0.12 : 0,
                ease: "easeInOut",
              }}
            />
            {/* Glossy back specular arc */}
            <path
              d={BEAN_HIGHLIGHT}
              fill="none"
              stroke="#F0FDF4"
              strokeOpacity="0.82"
              strokeWidth="1.75"
              strokeLinecap="round"
            />
            {/* Signature mung bean hilum seat (crossfades forest green <-> amber brown) */}
            <ellipse cx="0" cy="4.0" rx="2.7" ry="1.05" fill="#14532D" fillOpacity="0.52" />
            <motion.ellipse
              cx="0"
              cy="4.0"
              rx="2.7"
              ry="1.05"
              fill="#92400E"
              initial={false}
              animate={{ opacity: isGold ? 0.45 : 0 }}
              transition={{
                duration: 0.55,
                delay: isGold ? idx * 0.12 : 0,
                ease: "easeInOut",
              }}
            />
            {/* Crisp milky-white seed eye */}
            <ellipse cx="0" cy="4.1" rx="1.75" ry="0.58" fill="#F7FEE7" fillOpacity="0.96" />
          </motion.g>
        </g>
      ))}
    </motion.svg>
  );
}
