/**
 * Unified Apple-grade motion language for Sadou desktop.
 *
 * All springs, curves, durations, and popover trajectories live here so every
 * state transition feels coherent, restrained, interruptible, and GPU-composited.
 */

export const APPLE_EASE = [0.22, 1, 0.36, 1] as const;
export const APPLE_EXIT_EASE = [0.4, 0, 1, 1] as const;

export const MOTION_SPRINGS = {
  /** Sliding tab pills, sidebar active indicator, phase underlines. */
  indicator: { type: "spring" as const, stiffness: 520, damping: 38, mass: 0.8 },
  /** iOS-style switch thumb glide. */
  switchThumb: { type: "spring" as const, stiffness: 560, damping: 34, mass: 0.7 },
  /** Modal / dialog enter. */
  modal: { type: "spring" as const, stiffness: 440, damping: 34, mass: 0.85 },
  /** Right-side sheets and drawers. */
  drawer: { type: "spring" as const, stiffness: 380, damping: 36, mass: 0.9 },
  /** Crisp icon state swaps (Sun/Moon, Refresh -> Check, Checkmark). */
  iconSwap: { type: "spring" as const, stiffness: 460, damping: 28, mass: 0.75 },
  /** Subtle tactile responses (drag zone lift, interactive feedback). */
  tactile: { type: "spring" as const, stiffness: 500, damping: 32, mass: 0.75 },
} as const;

export const MOTION_TRANSITIONS = {
  /** Instant, interruptible page and tab enters. */
  page: { duration: 0.18, ease: APPLE_EASE },
  /** Select, DateTimePicker, InfoTooltip, CategoryCombobox, floating notices. */
  popover: { duration: 0.14, ease: APPLE_EASE },
  /** Backdrop scrim fade for dialogs and drawers. */
  backdrop: { duration: 0.16, ease: APPLE_EASE },
  /** Collapsible panels, inline notices, banner/bar mount & unmount. */
  disclosure: { duration: 0.2, ease: APPLE_EASE },
  /** Tag capsules and dynamic status pills. */
  chip: { duration: 0.14, ease: APPLE_EASE },
  /** KPI and numeric count transitions. */
  number: { duration: 0.22, ease: APPLE_EASE },
  /** SVG trend line draw. */
  chartLine: { duration: 0.42, ease: APPLE_EASE },
  /** Fast exit curve for dismissed overlays. */
  exit: { duration: 0.12, ease: APPLE_EXIT_EASE },
} as const;

/**
 * Standardized enter/exit motion props for anchored portal popovers
 * so every floating panel emerges from its trigger direction identically.
 */
export function popoverMotionProps(placement: "top" | "bottom" = "bottom") {
  const offsetY = placement === "bottom" ? -4 : 4;
  return {
    initial: { opacity: 0, y: offsetY, scale: 0.97 },
    animate: { opacity: 1, y: 0, scale: 1 },
    exit: {
      opacity: 0,
      y: offsetY / 2,
      scale: 0.98,
      transition: MOTION_TRANSITIONS.exit,
    },
    transition: MOTION_TRANSITIONS.popover,
    transformOrigin: placement === "bottom" ? "top center" : "bottom center",
  };
}
