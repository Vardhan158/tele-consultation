import { MathUtils } from "three";

export const patientEnd = 0.72;
export const screenOn = [0.72, 0.746];
export const screenZoom = [0.72, 0.79];
export const pages = [
  { name: "landing", start: 0.72, click: 0.821 },
  { name: "doctors", start: 0.826, click: 0.862 },
  { name: "schedule", start: 0.867, click: 0.905 },
  { name: "review", start: 0.91, click: 0.952 },
  { name: "confirmed", start: 0.957 },
];

export function patientProgress(progress) {
  return MathUtils.clamp(progress / patientEnd, 0, 1);
}

export function screenFrame(progress) {
  let index = 0;
  while (index + 1 < pages.length && progress >= pages[index + 1].start)
    index++;
  const page = pages[index];
  return {
    index,
    cursor: page.click
      ? MathUtils.smoothstep(
          progress,
          Math.max(page.start, 0.789),
          page.click - 0.005,
        )
      : 0,
    click: page.click
      ? 1 - Math.min(1, Math.abs(progress - page.click) / 0.005)
      : 0,
    power: MathUtils.smoothstep(progress, ...screenOn),
  };
}
