import { MathUtils } from "three";

export const bookingEnd = 0.8;
export const joinStart = 0.81;
export const joinClick = 0.846;
export const connectingStart = 0.852;
export const callStart = 0.872;

export function bookingProgress(progress) {
  return MathUtils.clamp(progress / bookingEnd, 0, 1);
}

export function sampleCall(progress) {
  const dialogue = MathUtils.clamp(
    (progress - callStart) / (1 - callStart),
    0,
    1,
  );
  return {
    phase:
      progress >= callStart
        ? "active"
        : progress >= connectingStart
          ? "connecting"
          : "booking",
    join: MathUtils.smoothstep(progress, joinStart, joinClick),
    frame: Math.min(35, Math.floor(dialogue * 36)),
    nod:
      Math.sin(dialogue * Math.PI * 8) *
      MathUtils.smoothstep(dialogue, 0, 0.15) *
      (1 - MathUtils.smoothstep(dialogue, 0.84, 1)),
    gesture: Math.sin(
      Math.PI * MathUtils.clamp((dialogue - 0.44) / 0.38, 0, 1),
    ),
  };
}
