import { motion } from "framer-motion";
import { MOTION_SPRINGS } from "@/lib/motion";
import { cn } from "@/lib/utils";

export function Switch({
  checked,
  onCheckedChange,
  disabled,
  className,
  id,
  title,
  "aria-label": ariaLabel,
  "aria-labelledby": ariaLabelledBy,
}: {
  checked: boolean;
  onCheckedChange: (checked: boolean) => void;
  disabled?: boolean;
  className?: string;
  id?: string;
  title?: string;
  "aria-label"?: string;
  "aria-labelledby"?: string;
}) {
  return (
    <button
      id={id}
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={ariaLabel}
      aria-labelledby={ariaLabelledBy}
      title={title}
      disabled={disabled}
      onClick={() => onCheckedChange(!checked)}
      className={cn(
        "relative inline-flex h-[22px] w-[40px] shrink-0 items-center rounded-full border border-transparent transition-[background-color,transform] duration-200 ease-[var(--ease-apple)] active:scale-[0.96] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#34C759]/40 disabled:cursor-not-allowed disabled:opacity-50",
        checked ? "bg-[#34C759] dark:bg-[#30D158]" : "bg-zinc-300/90 dark:bg-zinc-700",
        className,
      )}
    >
      <motion.span
        initial={false}
        animate={{ x: checked ? 19 : 1 }}
        transition={MOTION_SPRINGS.switchThumb}
        className="pointer-events-none block h-[18px] w-[18px] rounded-full bg-white shadow-sm"
      />
    </button>
  );
}
