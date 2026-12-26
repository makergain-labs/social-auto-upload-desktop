export type BrandLogoMood = "idle" | "publishing" | "harvest";

// The play triangle is cut out so the mark works over either surface.
export const BEAN_OUTLINE =
  "M58 614 C58 446 273 274 464 274 C556 274 587 306 607 362 C626 417 670 437 721 399 " +
  "C810 334 904 405 904 527 C904 734 648 930 398 930 C201 930 58 789 58 614 Z ";

export const BEAN_BODY = BEAN_OUTLINE +
  "M338 494 C338 458 374 438 406 456 L613 575 C644 593 644 632 613 650 " +
  "L406 769 C374 787 338 767 338 731 Z";

export const SEEDS = [
  { transform: "translate(712 164) rotate(36)", rx: 82, ry: 134, dx: 32, dy: -49 },
  { transform: "translate(875 290) rotate(-24)", rx: 86, ry: 53, dx: 48, dy: -22 },
];
