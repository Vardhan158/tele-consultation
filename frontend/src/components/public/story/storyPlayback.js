// Reduced motion reads the same timeline as a sequence of still shots.
const stills = [
  0, 0.106, 0.171, 0.216, 0.259, 0.347, 0.48, 0.609, 0.638, 0.726, 0.79, 0.839,
  0.898, 0.951, 0.993, 1,
];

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
