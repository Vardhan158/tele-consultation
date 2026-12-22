import { MathUtils } from "three";

export const bookingEnd = 0.8;
export const joinStart = 0.81;
export const joinClick = 0.846;
export const connectingStart = 0.852;
export const callStart = 0.872;

// The rendered clip has two speaking gestures separated by listening poses.
const turns = [
  [0, 10, "Dr. Rao", "How have you been feeling?"],
  [11, 17, "Patient", "I’ve been feeling tired lately."],
  [18, 28, "Dr. Rao", "I’ll send your prescription now."],
  [29, 35, "Patient", "I’ll take it to the pharmacy."],
];

export function callTurn(dialogue, seconds) {
  const index = Math.min(3, Math.floor(dialogue * 4));
  const [first, last, speaker, line] = turns[index];
  const span = last - first;
  const phase = (dialogue * 4 - index) * span + seconds * (index % 2 ? 5 : 10);
  const frame = last - Math.round(Math.abs((phase % (2 * span)) - span));
  return { frame, speaker, line };
}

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
    dialogue,
    nod: Math.sin(Math.PI * MathUtils.clamp((dialogue - 0.1) / 0.13, 0, 1)) +
      Math.sin(Math.PI * MathUtils.clamp((dialogue - 0.62) / 0.12, 0, 1)),
    gesture: Math.sin(
      Math.PI * MathUtils.clamp((dialogue - 0.25) / 0.25, 0, 1),
    ),
  };
}
