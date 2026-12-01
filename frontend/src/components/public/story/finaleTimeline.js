import { CatmullRomCurve3, MathUtils, Vector3 } from "three";

export {
  finaleStart,
  endCardStart,
  previousStory,
  finaleProgress,
} from "./finaleProgress.js";

const ease = (p, start, end) => MathUtils.smoothstep(p, start, end);
const route = (points) =>
  new CatmullRomCurve3(points.map((point) => new Vector3(...point)));
const tableStance = new Vector3(2.55, 0.19, -0.25);
const toSofa = route([
  [2.55, 0.19, -0.25],
  [3.85, 0.19, 0.03],
  [4.86, 0.19, -0.43],
  [4.9, 0.19, -1.57],
  [4.7, 0.19, -2.61],
  [4.44, 0.19, -2.56],
]);
const toGarden = route([
  [4.44, 0.19, -2.56],
  [4.83, 0.19, -2.45],
  [4.91, 0.19, -0.89],
  [4.69, 0.19, 0.38],
  [3.15, 0.19, 1.93],
  [1.43, 0.19, 2.86],
  [1.4, 0.18, 4.37],
  [1.4, 0.18, 5.34],
  [1.53, 0.14, 7.16],
  [2.01, 0.11, 8.2],
]);
export const bagOnTable = [2.97, 0.949, -0.96];
export const cupOnTable = [2.79, 0.949, -0.84];
export const planOnTable = [2.39, 0.952, -1.19];

export function finaleFrame(t) {
  return {
    place: ease(t, 0.118, 0.22),
    read: ease(t, 0.214, 0.246) * (1 - ease(t, 0.296, 0.333)),
    sip: ease(t, 0.302, 0.357) * (1 - ease(t, 0.391, 0.435)),
    drinkTilt: ease(t, 0.356, 0.374) * (1 - ease(t, 0.382, 0.392)),
    holdCup: ease(t, 0.278, 0.302) * (1 - ease(t, 0.435, 0.447)),
    rest: ease(t, 0.568, 0.62) * (1 - ease(t, 0.789, 0.843)),
    dusk: ease(t, 0.601, 0.699) * (1 - ease(t, 0.719, 0.798)),
    sunrise: ease(t, 0.714, 0.846),
    sunlight: ease(t, 0.755, 0.967),
    pullback: ease(t, 0.93, 1),
  };
}

export function sampleFinalePatient(t, state, position, tangent) {
  let track, walk, cycles;
  if (t < 0.438) {
    position.copy(tableStance);
    return {
      heading: Math.PI * ease(t, 0.105, 0.202),
      gait: 0,
      track: null,
      cycles: 0,
    };
  } else if (t < 0.83) {
    track = toSofa;
    walk = ease(t, 0.442, 0.56);
    cycles = 6;
  } else {
    track = toGarden;
    walk = ease(t, 0.845, 0.963);
    cycles = 13;
  }
  track.getPointAt(walk, position);
  track.getTangentAt(walk, tangent);
  let heading = Math.atan2(tangent.x, tangent.z);
  if (track === toSofa) {
    const faceForward = ease(t, 0.531, 0.565);
    heading += Math.atan2(Math.sin(-heading), Math.cos(heading)) * faceForward;
  } else if (track === toGarden) {
    heading *= ease(t, 0.827, 0.855);
  }
  return { heading, gait: walk * cycles, track, cycles };
}
