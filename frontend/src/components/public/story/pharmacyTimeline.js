import { CatmullRomCurve3, MathUtils, Vector3 } from "three";

export const pharmacyStart = 0.76;
export const previousJourney = (progress) =>
  MathUtils.clamp(progress / pharmacyStart, 0, 1);
export const pharmacyProgress = (progress) =>
  MathUtils.clamp((progress - pharmacyStart) / (1 - pharmacyStart), 0, 1);
const ease = (t, start, end) => MathUtils.smoothstep(t, start, end);
const turnToward = (from, to, weight) => {
  const delta = to - from;
  return from + Math.atan2(Math.sin(delta), Math.cos(delta)) * weight;
};
const curve = (points) =>
  new CatmullRomCurve3(points.map((p) => new Vector3(...p)));
const intoShop = curve([
  [31.52, 0.04, 10.35],
  [31.9, 0.065, 9.2],
  [32, 0.065, 8.44],
  [32, 0.065, 7.65],
  [32, 0.065, 5.28],
  [31.83, 0.065, 4.78],
]);
const toCar = curve([
  [31.83, 0.065, 4.78],
  [32, 0.065, 6.04],
  [32, 0.065, 7.86],
  [32, 0.065, 8.62],
  [31.6, 0.065, 9.7],
  [31.52, 0.04, 10.35],
]);
const home = curve([
  [-4.45, 0.02, 13.87],
  [-3.02, 0.03, 13.76],
  [-2.63, 0.03, 12],
  [-2.05, 0.035, 10.4],
  [0.78, 0.07, 9.6],
  [1.4, 0.14, 7.56],
  [1.4, 0.18, 5.05],
  [1.4, 0.19, 3.58],
  [1.4, 0.19, 2.3],
  [2.35, 0.19, 1.05],
]);
// Arc-length position where the returning walker can reach the exterior pull.
const porch = new Vector3();
let porchStop = 0;
for (let i = 0; i <= 500; i++) {
  home.getPointAt(i / 500, porch);
  if (porch.z >= 4.86) porchStop = i / 500;
}
export function homeEntry(t) {
  return {
    walk:
      porchStop * ease(t, 0.905, 0.965) +
      (1 - porchStop) * ease(t, 0.975, 0.998),
    grip: ease(t, 0.96, 0.967) * (1 - ease(t, 0.974, 0.983)),
    open: ease(t, 0.967, 0.979) * (1 - ease(t, 0.991, 1)),
  };
}
const entranceZ = 8.17;
const sensorPosition = new Vector3();

function entranceOpening(t) {
  const entering = t >= 0.055 && t <= 0.221;
  const leaving = t >= 0.466 && t <= 0.596;
  if (!entering && !leaving) return 0;
  const track = entering ? intoShop : toCar;
  const progress = entering ? ease(t, 0.055, 0.221) : ease(t, 0.466, 0.596);
  track.getPointAt(progress, sensorPosition);
  const distance = Math.abs(sensorPosition.z - entranceZ);
  const sensor = 1 - ease(distance, 0.85, 1.95);
  // The follow camera reaches the threshold after the visitor.
  const clearance = entering
    ? ease(t, 0.079, 0.11) * (1 - ease(t, 0.19, 0.221))
    : ease(t, 0.47, 0.49) * (1 - ease(t, 0.567, 0.596));
  return Math.max(sensor, clearance);
}

export const counterPaper = [31.85, 1.143, 4.27];
export const bagCounter = [31.99, 1.144, 4.08];

// Both hands meet the sealed top on opposite sides of the same 19 cm bag.
export function sampleBagOffer(state, position) {
  return position.set(
    bagCounter[0] - 0.08 * state.handoff,
    bagCounter[1] + 0.105 * state.bagLift + 0.028 * Math.sin(Math.PI * state.handoff),
    bagCounter[2] - 0.46 + 0.53 * state.handoff,
  );
}

export function pharmacyFrame(t) {
  const drive = ease(t, 0.694, 0.858);
  const turn = ease(t, 0.657, 0.694);
  const homeExit = ease(t, 0.876, 0.891);
  const forwardDrive = 37 * drive;
  return {
    carX: 32 + 1.45 * Math.sin(Math.PI * turn) - forwardDrive,
    carZ:
      12.02 +
      1.45 * (1 - Math.cos(Math.PI * turn)) -
      1.4 * ease(t, 0.811, 0.858),
    heading: -Math.PI * turn,
    wheelOffset: -(forwardDrive + 1.45 * Math.PI * turn) / 0.34,
    carDoor:
      1.04 *
      (ease(t, 0.006, 0.025) -
        ease(t, 0.051, 0.065) +
        ease(t, 0.591, 0.614) -
        ease(t, 0.641, 0.655) +
        ease(t, 0.859, 0.876) -
        ease(t, 0.891, 0.907)),
    shopDoor: entranceOpening(t),
    exit: ease(t, 0.024, 0.051),
    board: ease(t, 0.613, 0.641),
    homeExit,
    offer: ease(t, 0.234, 0.268),
    paperGrip: ease(t, 0.265, 0.279),
    paperRelease: ease(t, 0.279, 0.3),
    paperSetDown: ease(t, 0.345, 0.375),
    bagLift: ease(t, 0.379, 0.398),
    bagReach: ease(t, 0.386, 0.41),
    bagGrip: ease(t, 0.412, 0.423),
    bagRelease: ease(t, 0.425, 0.439),
    bagWithdraw: ease(t, 0.439, 0.471),
    verify: ease(t, 0.286, 0.318) * (1 - ease(t, 0.377, 0.405)),
    handoff: ease(t, 0.391, 0.41),
    carryBag: t >= 0.423,
  };
}

export function samplePharmacyPatient(t, state, position, tangent) {
  let gait = 0;
  let track, cycles;
  let heading = Math.PI;
  if (t < 0.055) {
    position.set(
      MathUtils.lerp(31.49, 31.52, state.exit),
      MathUtils.lerp(-0.36, 0.04, state.exit),
      MathUtils.lerp(12.02, 10.35, state.exit),
    );
  } else if (t < 0.455) {
    const move = ease(t, 0.055, 0.221);
    track = intoShop;
    track.getPointAt(move, position);
    intoShop.getTangentAt(move, tangent);
    heading = turnToward(
      Math.PI,
      Math.atan2(tangent.x, tangent.z),
      ease(t, 0.055, 0.079),
    );
    cycles = 5.9;
    gait = move * cycles;
  } else if (t < 0.611) {
    const move = ease(t, 0.466, 0.596);
    track = toCar;
    track.getPointAt(move, position);
    const turn = ease(t, 0.455, 0.473);
    intoShop.getTangentAt(1, tangent);
    const incoming = Math.atan2(tangent.x, tangent.z);
    toCar.getTangentAt(move, tangent);
    const walkingHeading = turnToward(
      incoming,
      Math.atan2(tangent.x, tangent.z),
      turn,
    );
    heading = turnToward(walkingHeading, 0, ease(t, 0.586, 0.611));
    cycles = 5.9;
    gait = move * cycles;
  } else if (t < 0.855) {
    position.set(
      31.52,
      MathUtils.lerp(0.04, -0.36, state.board),
      MathUtils.lerp(10.35, 12.02, state.board),
    );
    heading = 0;
  } else if (t < 0.898) {
    position.set(
      -4.45,
      MathUtils.lerp(-0.36, 0.02, state.homeExit),
      MathUtils.lerp(13.52, 14.76, state.homeExit),
    );
    heading = 0;
  } else {
    const move = homeEntry(t).walk;
    track = home;
    track.getPointAt(move, position);
    position.z += 0.89 * (1 - ease(move, 0, 0.12));
    home.getTangentAt(move, tangent);
    heading = Math.atan2(tangent.x, tangent.z) * ease(t, 0.898, 0.925);
    cycles = 14;
    gait = move * cycles;
  }
  position.z -= 0.085 * ease(t, 0.372, 0.41) * (1 - ease(t, 0.439, 0.455));
  return { gait, heading, track, cycles, visible: t < 0.639 || t >= 0.866 };
}
