import { CatmullRomCurve3, MathUtils, Vector3 } from "three";
import { sampleCamera, sampleFov, sampleLookAt } from "./cameraPath.js";
import { entranceProgress, beat } from "./patientTimeline.js";
import { patientProgress, screenZoom } from "./laptopTimeline.js";
import { bookingProgress, callStart } from "./consultationTimeline.js";
import { earlierProgress } from "./prescriptionTimeline.js";
import {
  carLaneZ,
  preTravelProgress,
  sampleTravel,
  travelProgress,
  walkPose,
} from "./travelTimeline.js";
import {
  pharmacyFrame,
  pharmacyProgress,
  previousJourney,
} from "./pharmacyTimeline.js";
import { samplePharmacyCamera } from "./pharmacyCamera.js";
import { finaleProgress, previousStory } from "./finaleTimeline.js";
import { sampleFinaleCamera } from "./finaleCamera.js";

const screenCenter = new Vector3(3.192, 1.083, -1.34);
const screenEye = new Vector3(3.69, 1.215, -1.34);
const screenApproach = new Vector3(3.72, 1.39, -0.42);
const conversationEye = new Vector3(3.9, 1.52, 0.33);
const conversationFocus = new Vector3(3.61, 1.33, -1.34);
const printerEye = new Vector3(2.13, 1.73, 0.49);
const printerFocus = new Vector3(3.48, 1.22, -0.94);
const walkCamera = new CatmullRomCurve3(
  [
    [2.25, 2.05, 1.55],
    [3.1, 2.12, 2.55],
    [3.62, 2.02, 2.96],
    [1.43, 1.93, 3.69],
    [1.4, 1.91, 4.83],
    [1.34, 2.03, 6.2],
    [2.6, 2.78, 8.7],
    [1.55, 3.25, 9.8],
    [-1.61, 2.7, 8.08],
  ].map((p) => new Vector3(...p)),
);

// Short physical dolly/orbit moves keep the subject framed during dialogue and prop work.
const drift = (points) =>
  new CatmullRomCurve3(points.map((point) => new Vector3(...point)));
const tableEye = drift([
  [0, 0, 0],
  [-0.09, 0.035, 0.04],
  [-0.16, 0.025, -0.02],
]);
const tableFocus = drift([
  [0, 0, 0],
  [-0.045, 0.035, -0.09],
  [-0.12, 0.02, -0.16],
]);
const laptopEye = drift([
  [0, 0, 0],
  [0.035, 0.012, 0.035],
  [-0.024, -0.014, -0.027],
]);
const laptopFocus = drift([
  [0, 0, 0],
  [0, 0.018, 0.011],
  [0, -0.008, -0.014],
]);
const printEye = drift([
  [0, 0, 0],
  [0.065, 0.025, 0.12],
  [-0.055, -0.019, 0.04],
]);
const printFocus = drift([
  [0, 0, 0],
  [0.04, -0.038, 0.032],
  [-0.06, -0.06, 0.055],
]);
const carEye = drift([
  [0, 0, 0],
  [0.24, 0.09, 0.14],
  [0.32, 0.18, -0.16],
]);
const carFocus = drift([
  [0, 0, 0],
  [-0.12, -0.04, 0.17],
  [-0.03, 0.08, 0.29],
]);

function driftShot(path, point, from, to, release, destination, offset) {
  if (point <= from || point >= release) return;
  const t = MathUtils.clamp((point - from) / (to - from), 0, 1);
  const weight =
    MathUtils.smoothstep(point, from, from + (to - from) * 0.22) *
    (1 - MathUtils.smoothstep(point, to, release));
  path.getPoint(t, offset);
  destination.addScaledVector(offset, weight);
}

function moveDuringAction(progress, eye, target, scratch) {
  driftShot(tableEye, progress, 0.155, 0.218, 0.232, eye, scratch.offset);
  driftShot(laptopEye, progress, 0.325, 0.376, 0.396, eye, scratch.offset);
  driftShot(printEye, progress, 0.392, 0.487, 0.501, eye, scratch.offset);
  driftShot(carEye, progress, 0.535, 0.573, 0.597, eye, scratch.offset);
  driftShot(tableFocus, progress, 0.155, 0.218, 0.232, target, scratch.offset);
  driftShot(laptopFocus, progress, 0.325, 0.376, 0.396, target, scratch.offset);
  driftShot(printFocus, progress, 0.392, 0.487, 0.501, target, scratch.offset);
  driftShot(carFocus, progress, 0.535, 0.573, 0.597, target, scratch.offset);
}

export function createCameraScratch() {
  return {
    eye: new Vector3(),
    target: new Vector3(),
    tangent: new Vector3(),
    trackingEye: new Vector3(),
    trackingTarget: new Vector3(),
    offset: new Vector3(),
  };
}

export function sampleJourneyCamera(
  storyProgress,
  aspect,
  eye,
  lookAt,
  tripView,
) {
  const finale = finaleProgress(storyProgress);
  if (finale > 0) return sampleFinaleCamera(finale, aspect, eye, lookAt);
  const chapters = previousStory(storyProgress);
  const journey = previousJourney(chapters);
  const global = preTravelProgress(journey);
  const story = earlierProgress(global);
  const booking = bookingProgress(story);
  const progress = patientProgress(booking);
  const entrance = entranceProgress(progress);
  const portrait = MathUtils.smoothstep(1 - aspect, 0, 0.45);
  const focus = MathUtils.smoothstep(progress, 0.66, 0.765);
  const settle = beat(progress, "sit");
  const zoom = MathUtils.smoothstep(booking, ...screenZoom);
  const conversation =
    MathUtils.smoothstep(story, 0.918, 1) *
    (1 - MathUtils.smoothstep(global, 0.79, 0.829));
  const printer = MathUtils.smoothstep(global, 0.899, 0.943);
  const endFov = MathUtils.radToDeg(
    2 * Math.atan(Math.max(0.122, 0.17 / aspect) / 0.515),
  );
  const existingFov = MathUtils.lerp(
    MathUtils.lerp(
      MathUtils.lerp(
        sampleFov(entrance, aspect) + focus * (6 + 5 * portrait),
        endFov,
        zoom,
      ),
      43 + 22 * portrait,
      conversation,
    ),
    43 + 25 * portrait,
    printer,
  );
  const t = travelProgress(journey);
  const pharmacy = pharmacyProgress(chapters);
  const mix = MathUtils.smoothstep(t, 0, 0.09);
  const arrival = MathUtils.smoothstep(t, 0.82, 1);
  const portraitDoorway =
    5 *
    portrait *
    MathUtils.smoothstep(pharmacy, 0.066, 0.098) *
    (1 - MathUtils.smoothstep(pharmacy, 0.14, 0.183));
  const fov = MathUtils.lerp(
    MathUtils.lerp(existingFov, 46 + portrait * (16 - 7 * arrival), mix),
    53 + 16 * portrait + portraitDoorway,
    MathUtils.smoothstep(pharmacy, 0, 0.065),
  );
  sampleCamera(entrance, aspect, eye);
  // Keep the camera on the centerline until it has cleared the entrance frame.
  eye.x +=
    focus *
    (1.05 - 0.4 * settle) *
    MathUtils.smoothstep(entrance, 0.84, 1);
  sampleLookAt(entrance, lookAt);
  const portraitLead =
    MathUtils.smoothstep(1 - aspect, 0, 0.4) * 0.42 * (1 - settle);
  lookAt.set(
    lookAt.x + focus * (1.28 + portraitLead - 0.5 * settle),
    lookAt.y + 0.17 * focus,
    lookAt.z,
  );
  if (zoom > 0) {
    // Transition from the over-shoulder dolly to a readable view of the display.
    eye
      .lerp(screenApproach, MathUtils.smoothstep(zoom, 0, 0.64))
      .lerp(screenEye, MathUtils.smootherstep(zoom, 0.36, 1));
    lookAt.lerp(screenCenter, zoom);
  }
  if (story >= callStart) {
    eye.lerp(conversationEye, conversation);
    lookAt.lerp(conversationFocus, conversation);
  }
  eye.lerp(printerEye, printer);
  lookAt.lerp(printerFocus, printer);
  const portraitPrinter = MathUtils.smoothstep(1 - aspect, 0, 0.45) * printer;
  eye.set(
    eye.x + 0.12 * portraitPrinter,
    eye.y + 0.15 * portraitPrinter,
    eye.z + 0.45 * portraitPrinter,
  );
  lookAt.set(lookAt.x + 0.15 * portraitPrinter, lookAt.y, lookAt.z);
  if (t > 0) {
    const frame = sampleTravel(t);
    walkCamera.getPointAt(frame.walk, tripView.eye);
    walkPose(frame.walk, tripView.target, tripView.tangent);
    tripView.target.setY(tripView.target.y + 1.23);
    const board = MathUtils.smoothstep(t, 0.36, 0.455);
    // Stay on the open side, looking past the trailing edge of the door.
    tripView.eye.lerp(
      tripView.trackingEye.set(
        frame.carX - 2.65 - 0.85 * portrait,
        1.64 + 0.18 * portrait,
        carLaneZ - 4.38 - 1.45 * portrait,
      ),
      board,
    );
    tripView.target.lerp(
      tripView.trackingTarget.set(frame.carX - 0.12, 1.02 - 0.12 * frame.enter, carLaneZ - 0.91),
      board,
    );
    const follow = MathUtils.smoothstep(t, 0.586, 0.71);
    tripView.eye.lerp(
      tripView.trackingEye.set(
        frame.carX - 4.9 + 6.7 * arrival,
        2.14 +
          2.94 * arrival +
          1.1 * Math.sin(Math.PI * follow) +
          2.5 * portrait * arrival,
        carLaneZ + 5.65 + 8.15 * arrival + portrait * (2.8 + 2.2 * arrival),
      ),
      follow,
    );
    // Arc behind the SUV instead of interpolating across its cabin.
    tripView.eye.x -= 1.65 * Math.sin(Math.PI * follow);
    tripView.target.lerp(
      tripView.trackingTarget.set(
        frame.carX + 1.05 * (1 - arrival),
        0.79 + 1.1 * arrival,
        carLaneZ - 2.45 * arrival,
      ),
      follow,
    );
    eye.lerp(tripView.eye, mix);
    lookAt.lerp(tripView.target, mix);
  }
  if (pharmacy > 0) {
    samplePharmacyCamera(
      pharmacy,
      pharmacyFrame(pharmacy),
      tripView.eye,
      tripView.target,
    );
    const establish = 1 - MathUtils.smoothstep(pharmacy, 0.005, 0.078);
    eye.copy(tripView.eye);
    eye.y += 2.5 * portrait * establish;
    eye.z += 5 * portrait * establish;
    lookAt.copy(tripView.target);
    // Stay behind the returning patient near the final living-room handoff.
    const roomApproach = MathUtils.smoothstep(pharmacy, 0.982, 1);
    eye.z += 0.26 * roomApproach;
    if (portrait > 0) {
      const counter =
        MathUtils.smoothstep(pharmacy, 0.184, 0.231) *
        (1 - MathUtils.smoothstep(pharmacy, 0.45, 0.488));
      eye.z += 0.43 * counter * portrait;
    }
  }
  moveDuringAction(storyProgress, eye, lookAt, tripView);
  return fov;
}
