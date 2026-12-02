import { MathUtils } from "three";

export const consultationEnd = 0.79;
export const printerPosition = [2.97, 0.949, -0.98];

export function earlierProgress(progress) {
  return MathUtils.clamp(progress / consultationEnd, 0, 1);
}

export function prescriptionFrame(progress) {
  const feed = MathUtils.smoothstep(progress, 0.913, 0.949);
  const pickup = MathUtils.smoothstep(progress, 0.97, 0.983);
  const retract = MathUtils.smoothstep(progress, 0.978, 0.998);
  return {
    phase:
      progress < consultationEnd
        ? null
        : progress < 0.812
          ? "ended"
          : progress < 0.875
            ? "prescription"
            : progress < 0.909
              ? "downloaded"
              : progress < 0.949
                ? "printing"
                : "printed",
    cursor: MathUtils.smoothstep(progress, 0.825, 0.869),
    printCursor: MathUtils.smoothstep(progress, 0.878, 0.903),
    feed,
    reach: MathUtils.smoothstep(progress, 0.943, 0.968),
    pickup,
    paperX:
      printerPosition[0] + MathUtils.lerp(0.042, 0.265, feed) + 0.3 * retract,
    paperY:
      printerPosition[1] +
      MathUtils.lerp(0.085, 0.066, feed) +
      0.13 * pickup +
      0.07 * retract,
    paperZ: printerPosition[2] - 0.13 * retract,
  };
}
