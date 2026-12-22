// Reduced motion reads the same timeline as a sequence of still shots.
const stills = [
  0, 0.106, 0.171, 0.216, 0.248, 0.26, 0.273, 0.286, 0.302, 0.318,
  0.34, 0.352, 0.364, 0.377, 0.409, 0.48, 0.609, 0.638, 0.719, 0.723, 0.731,
  0.79, 0.808, 0.839, 0.898, 0.951, 0.993, 1,
];

// Each reading interval gets extra viewport heights without retiming later shots.
const intervals = [
  [0.242, 0.31, 2.5],
  [0.334, 0.383, 2.2],
  [0.394, 0.424, 0.55],
  [0.458, 0.497, 0.85],
  [0.552, 0.576, 0.9],
  [0.579, 0.638, 1.35],
  [0.639, 0.684, 1.65],
  [0.711, 0.733, 1.25],
];
export const extraScreens = intervals.reduce((sum, interval) => sum + interval[2], 0);
export function storyScrollProgress(raw, screens) {
  const original = screens - extraScreens;
  if (original <= 0) return raw;
  let distance = raw * screens;
  for (const [start, end, extra] of intervals) {
    const before = start * original;
    const after = end * original + extra;
    if (distance <= before) break;
    if (distance < after)
      return start + (end - start) * ((distance - before) / (after - before));
    distance -= extra;
  }
  return Math.min(1, distance / original);
}

export function playbackProgress(progress, reducedMotion) {
  if (!reducedMotion) return progress;
  return stills[
    Math.min(stills.length - 1, Math.floor(progress * stills.length))
  ];
}

// High-responsiveness smooth interpolation for butter-smooth 3D scrolling.
export function easeStoryProgress(current, target, elapsedMs) {
  const difference = target - current;
  if (Math.abs(difference) <= 0.00005) return target;
  return (
    current + difference * (1 - 0.35 ** (Math.min(elapsedMs, 64) / (1000 / 60)))
  );
}
