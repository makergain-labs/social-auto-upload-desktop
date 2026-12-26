import { useEffect, useRef, useState } from "react";
import { motion, useReducedMotion } from "framer-motion";
import { BEAN_BODY, BEAN_OUTLINE, SEEDS, type BrandLogoMood } from "@/assets/brandMark";

export type { BrandLogoMood } from "@/assets/brandMark";

// Keep the counter transparent on both light and dark sidebar surfaces.
const marks = {
  idle: BEAN_BODY,
  publishing: BEAN_OUTLINE +
    "M249 616 Q249 596 264 581 L432 413 Q467 378 502 413 L670 581 " +
    "A50 50 0 0 1 600 651 L517 568 V766 A50 50 0 0 1 417 766 V568 L334 651 A50 50 0 0 1 249 616 Z",
  harvest: BEAN_OUTLINE +
    "M228 640 A50 50 0 0 1 298 568 L403 670 L641 460 A50 50 0 0 1 707 534 " +
    "L434 776 Q400 806 366 775 Z",
};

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
  const toss = !shouldReduceMotion && (isPublishing || bursting || isGold);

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
      viewBox="0 0 1000 1000"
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
      whileHover={animated && !shouldReduceMotion && !isPublishing ? { scale: 1.07, rotate: -2 } : undefined}
      whileTap={interactivePreview && !shouldReduceMotion ? { scale: 0.96 } : undefined}
      transition={{ type: "spring", stiffness: 420, damping: 24 }}
      className={`shrink-0 select-none overflow-visible ${interactivePreview && mood === "idle" ? "cursor-pointer" : ""} ${className}`.trim()}
    >
      <motion.path
        d={marks[effectiveMood]}
        fillRule="evenodd"
        className={isGold ? "fill-amber-500 dark:fill-amber-300"
          : isPublishing ? "fill-sky-600 dark:fill-cyan-300" : "fill-[#008B57] dark:fill-[#67F89B]"}
        initial={{ y: 0 }}
        animate={{ y: toss ? (isGold ? [0, -70, 12, 0] : [0, 44, -28, 0]) : 0 }}
        transition={{
          duration: isPublishing ? 1.25 : 0.6,
          repeat: isPublishing && toss ? Infinity : 0,
          ease: "easeInOut",
        }}
      />
      <g className={isGold ? "fill-amber-400 dark:fill-yellow-200"
        : isPublishing ? "fill-cyan-500 dark:fill-cyan-100" : "fill-[#008B57] dark:fill-[#D1FC56]"}>
        {SEEDS.map(({ transform, rx, ry, dx, dy }, index) => (
          <motion.g
            key={transform}
            initial={{ x: 0, y: 0, opacity: 1 }}
            animate={isPublishing && toss ? {
              x: [0, -dx, dx * 2.5, dx * 3, -dx, 0],
              y: [0, -dy, dy * 2.5, dy * 3, -dy, 0],
              opacity: [1, 1, 1, 0, 0, 1],
            } : {
              x: toss ? [0, dx * 1.6, 0] : 0,
              y: toss ? [0, dy * 1.6, 0] : 0,
              opacity: 1,
            }}
            transition={{
              duration: isPublishing ? 1.25 : 0.6,
              repeat: isPublishing && toss ? Infinity : 0,
              ease: "easeInOut",
              delay: toss ? index * (isPublishing ? 0.48 : 0.1) : 0,
            }}
          >
            <ellipse transform={transform} rx={rx} ry={ry} />
          </motion.g>
        ))}
      </g>
    </motion.svg>
  );
}
