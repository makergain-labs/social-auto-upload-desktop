import { useEffect, useRef, useState } from "react";
import { motion, useReducedMotion } from "framer-motion";
import { BEAN_BODY, SEEDS } from "@/assets/brandMark";

export type BrandLogoMood = "idle" | "publishing" | "harvest";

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
        d={BEAN_BODY}
        fillRule="evenodd"
        className={isGold ? "fill-amber-500 dark:fill-amber-300" : "fill-[#008B57] dark:fill-[#67F89B]"}
        initial={false}
        animate={{ y: toss ? [0, isGold ? -48 : 24, 0] : 0 }}
        transition={{
          duration: isPublishing ? 1.45 : 0.6,
          repeat: isPublishing && toss ? Infinity : 0,
          ease: "easeInOut",
        }}
      />
      <g className={isGold ? "fill-amber-400 dark:fill-yellow-200" : "fill-[#008B57] dark:fill-[#D1FC56]"}>
        {SEEDS.map(({ transform, rx, ry, dx, dy }, index) => (
          <motion.g
            key={transform}
            initial={false}
            animate={toss ? { x: [0, dx, 0], y: [0, dy, 0] } : { x: 0, y: 0 }}
            transition={{
              duration: isPublishing ? 1.45 : 0.6,
              repeat: isPublishing && toss ? Infinity : 0,
              ease: "easeInOut",
              delay: toss ? index * 0.12 : 0,
            }}
          >
            <ellipse transform={transform} rx={rx} ry={ry} />
          </motion.g>
        ))}
      </g>
    </motion.svg>
  );
}
