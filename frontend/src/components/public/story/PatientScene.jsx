import { useEffect, useMemo, useRef } from "react";
import { RoundedBox, useGLTF } from "@react-three/drei";
import { createPortal, useFrame } from "@react-three/fiber";
import {
  AnimationMixer,
  InstancedMesh,
  LineCurve3,
  MathUtils,
  Quaternion,
  Raycaster,
  Vector3,
} from "three";
import { clone } from "three/addons/utils/SkeletonUtils.js";
import { beat, pulledChair } from "./patientTimeline";
import { patientProgress } from "./laptopTimeline";
import { bookingProgress, sampleCall } from "./consultationTimeline";
import { earlierProgress, prescriptionFrame } from "./prescriptionTimeline";
import {
  departureTrack,
  preTravelProgress,
  sampleTravel,
  travelProgress,
  travelStart,
  walkPose,
} from "./travelTimeline";
import {
  homeEntry,
  counterPaper,
  pharmacyFrame,
  pharmacyProgress,
  pharmacyStart,
  previousJourney,
  samplePharmacyPatient,
  sampleBagOffer,
} from "./pharmacyTimeline";
import {
  bagOnTable,
  cupOnTable,
  finaleFrame,
  finaleProgress,
  finaleStart,
  sampleFinalePatient,
} from "./finaleTimeline";
import cabinTargets from "./cabinTargets.json";
import { gaitContact } from "./characterMotion";
import calibration from "./rigCalibration.json";
import ContactShadow from "./ContactShadow";
import LaptopDisplay from "./LaptopDisplay";

const approach = new Vector3(4.86, 0.19, 1.92);
const stoppingPoint = new Vector3(4.86, 0.19, -0.8);
const chairPadTop = 0.608 + 0.061 / 2;
const seatedHipHeight = chairPadTop + 0.115;
const approachTrack = new LineCurve3(approach, stoppingPoint);
const tabletop = new Vector3(3.22, 0.952, -1.34);
const livingRoomRugTop = 0.2085;
const chairFrontClearance = 0.36;
const up = new Vector3(0, 1, 0);
const sideAxis = new Vector3(0, 0, 1);
const level = new Quaternion();
// The hand bone points down its local Y axis toward the fingertips.
const palmUnderLaptop = new Quaternion().setFromAxisAngle(
  new Vector3(1, 0, 0),
  Math.PI / 2,
);
function instanceLaptopKeys(model) {
  const keys = model.children.filter(
    (mesh) => mesh.isMesh && /^Key(?:[._]?\d+)?$/.test(mesh.name),
  );
  if (keys.length < 2) return;
  const [first] = keys;
  const instances = new InstancedMesh(
    first.geometry,
    first.material,
    keys.length,
  );
  instances.name = "Laptop keys";
  keys.forEach((key, index) => {
    key.updateMatrix();
    instances.setMatrixAt(index, key.matrix);
    key.removeFromParent();
  });
  instances.computeBoundingSphere();
  model.add(instances);
  return instances;
}

function LaptopDetails({ hinge }) {
  return (
    <>
      <RoundedBox args={[0.061, 0.0008, 0.109]} radius={0.00035} position={[0.184, 0.0188, 0]}>
        <meshStandardMaterial color="#535d68" metalness={0.45} roughness={0.42} />
      </RoundedBox>
      {[-1, 1].map((side) => (
        <group key={side}>
          <mesh position={[0.004, 0.021, side * 0.115]} rotation={[Math.PI / 2, 0, 0]}>
            <cylinderGeometry args={[0.006, 0.006, 0.047, 16]} />
            <meshStandardMaterial color="#828d98" metalness={0.65} roughness={0.32} />
          </mesh>
          {[0.045, 0.067].map((x) => (
            <RoundedBox key={x} position={[x, 0.009, side * 0.1665]} args={[0.012, 0.004, 0.001]} radius={0.00045}>
              <meshStandardMaterial color="#11161c" />
            </RoundedBox>
          ))}
        </group>
      ))}
      {createPortal(
        <group>
          <RoundedBox position={[0.112, 0.0101, 0]} args={[0.221, 0.0008, 0.33]} radius={0.00035}>
            <meshStandardMaterial color="#86929f" metalness={0.58} roughness={0.34} />
          </RoundedBox>
          <mesh position={[0.112, 0.0106, 0]} rotation={[-Math.PI / 2, 0, 0]}>
            <ringGeometry args={[0.012, 0.015, 48]} />
            <meshStandardMaterial color="#cad2db" metalness={0.7} roughness={0.24} />
          </mesh>
          <mesh position={[0.218, 0, 0]}>
            <sphereGeometry args={[0.002, 12, 8]} />
            <meshStandardMaterial color="#101621" roughness={0.15} />
          </mesh>
        </group>,
        hinge,
      )}
    </>
  );
}

function updatePatientShadow(gl, rig, actor, progress) {
  const outdoors =
    actor.visible &&
    actor.position.z > 4.15 &&
    actor.position.x < 12 &&
    actor.position.z < 14;
  const frame = outdoors ? Math.round(progress * 5000) : -1;
  if (frame === rig.shadowFrame) return;
  if (outdoors !== rig.shadowFrame >= 0) {
    rig.model.traverse((object) => {
      if (object.isMesh) object.castShadow = outdoors;
    });
  }
  rig.shadowFrame = frame;
  gl.shadowMap.needsUpdate = true;
}

const carHandle = (world) =>
  world.getObjectByName("TravelDoor")?.getObjectByName("Handle");

// Aim each joint in world space while preserving the rig's local bone axes.
const from = new Vector3(),
  to = new Vector3(),
  origin = new Vector3();
const worldRotation = new Quaternion(),
  parentRotation = new Quaternion();
const delta = new Quaternion();
export function aim(bone, child, point, weight) {
  bone.getWorldPosition(origin);
  child.getWorldPosition(from).sub(origin).normalize();
  to.copy(point).sub(origin).normalize();
  delta.setFromUnitVectors(from, to);
  bone.getWorldQuaternion(worldRotation).premultiply(delta);
  bone.parent.getWorldQuaternion(parentRotation).invert();
  bone.quaternion.slerp(parentRotation.multiply(worldRotation), weight);
  bone.updateWorldMatrix(false, true);
}

const a = new Vector3(),
  b = new Vector3(),
  c = new Vector3();
const direction = new Vector3(),
  bend = new Vector3(),
  elbow = new Vector3(),
  end = new Vector3();
export function reach(chain, target, pole, weight) {
  if (weight <= 0) return;
  const [upper, lower, tip] = chain;
  upper.getWorldPosition(a);
  lower.getWorldPosition(b);
  tip.getWorldPosition(c);
  const first = a.distanceTo(b),
    second = b.distanceTo(c);
  direction.copy(target).sub(a);
  const distance = MathUtils.clamp(
    direction.length(),
    Math.abs(first - second) + 0.002,
    first + second - 0.002,
  );
  if (direction.lengthSq() < 1e-8) return;
  direction.normalize();
  bend.copy(pole).addScaledVector(direction, -pole.dot(direction));
  if (bend.lengthSq() < 1e-6) {
    // At a straight reach, retain the current elbow or knee plane.
    bend.copy(b).sub(a);
    bend.addScaledVector(direction, -bend.dot(direction));
    if (bend.lengthSq() < 1e-6) return;
  }
  bend.normalize();
  const along =
    (first * first - second * second + distance * distance) / (2 * distance);
  elbow
    .copy(a)
    .addScaledVector(direction, along)
    .addScaledVector(
      bend,
      Math.sqrt(Math.max(0, first * first - along * along)),
    );
  end.copy(a).addScaledVector(direction, distance);
  aim(upper, lower, elbow, weight);
  aim(lower, tip, end, weight);
}

// Orient the fixed hand mesh so the fingers extend over the short edge.
// Use the same edge offset during the lift, the walk and the pharmacy handoff.
function holdPrescription(
  sheet,
  wrist,
  heading,
  tilt,
  reachWeight,
  liftWeight,
) {
  const frame = sheetGripFrame
    .setFromAxisAngle(up, heading)
    .multiply(sheetPitch.setFromAxisAngle(sheetRight, tilt));
  wrist.parent.getWorldQuaternion(parentRotation).invert();
  worldRotation.copy(parentRotation).multiply(frame).multiply(companionPalm);
  wrist.quaternion.slerp(worldRotation, reachWeight);
  wrist.getWorldPosition(origin);
  origin.add(to.set(0, 0.024, 0.234).applyQuaternion(frame));
  sheet.position.lerp(origin, liftWeight);
  sheet.quaternion.slerp(
    worldRotation.copy(frame).multiply(sheetFacing),
    liftWeight,
  );
}
const sheetGripFrame = new Quaternion(),
  sheetPitch = new Quaternion();
const cupGrip = new Quaternion()
  .setFromAxisAngle(new Vector3(0, 1, 0), 0.25)
  .multiply(palmUnderLaptop);
const sheetRight = new Vector3(1, 0, 0);
const sheetFacing = new Quaternion().setFromAxisAngle(up, Math.PI);
const prescriptionHandoff = new Vector3(3.74, 1.19, -0.84);
const handoffOrientation = new Quaternion()
  .setFromAxisAngle(up, Math.PI)
  .multiply(new Quaternion().setFromAxisAngle(sheetRight, 0.14));
const prescriptionPalm = new Quaternion()
  .setFromAxisAngle(sheetRight, 1.4)
  .multiply(new Quaternion().setFromAxisAngle(up, 0.68));
const companionPalm = new Quaternion()
  .setFromAxisAngle(sheetRight, 1.7)
  .multiply(new Quaternion().setFromAxisAngle(up, 0.68));
const paperWristTarget = new Vector3();

function gripPrescription(sheet, chain, edge, pole, weight) {
  if (weight <= 0) return;
  // The sheet is 21 cm long. The wrist sits behind the edge so the fingertips meet it.
  paperWristTarget
    .set(0, -0.024, edge > 0 ? 0.205 : -0.234)
    .applyQuaternion(sheet.quaternion)
    .add(sheet.position);
  reach(chain, paperWristTarget, pole, weight);
  const wrist = chain[2];
  wrist.parent.getWorldQuaternion(parentRotation).invert();
  worldRotation.copy(parentRotation).multiply(sheet.quaternion);
  if (edge > 0) worldRotation.multiply(sheetFacing);
  worldRotation.multiply(edge > 0 ? prescriptionPalm : companionPalm);
  wrist.quaternion.slerp(worldRotation, weight);
  wrist.updateWorldMatrix(false, true);
}

function sampleRig(rig, phase) {
  for (const [bone, sampled] of rig.rotations) bone.quaternion.copy(sampled);
  rig.hips.position.copy(rig.hipSample);
  rig.action.time = (phase % 1) * rig.clip.duration;
  rig.mixer.update(0);
  for (const [bone, sampled] of rig.rotations) sampled.copy(bone.quaternion);
  rig.hipSample.copy(rig.hips.position);
  rig.hips.position.x = rig.rest.x;
  rig.hips.position.z = rig.rest.z;
}

function rotateJoint(bone, axis, radians) {
  bone.parent.getWorldQuaternion(parentRotation);
  from.copy(axis).applyQuaternion(parentRotation.invert());
  bone.quaternion.premultiply(delta.setFromAxisAngle(from, radians));
}

function storyFloor(x, z, ground) {
  const onLivingRoomRug =
    x > 1.99 && x < 5.82 && z > -3.07 && z < -0.05 && ground >= 0.18;
  return onLivingRoomRug ? Math.max(ground, livingRoomRugTop) : ground;
}

const groundMeshes = new Set([
  "ENV_driveway",
  "ENV_level_approach",
  "ENV_road",
  "ENV_sidewalk",
  "ENV_terrain",
  "HERO_floor",
  "Entry_landing",
  "Parking_lay-by",
  "Terrazzo_tile",
  "Subfloor",
]);

function indoorFootprint(x, z) {
  return x > 1.99 && x < 5.82 && z > -3.07 && z < 1.45;
}

function walkableSurface(scratch, x, z, approximate) {
  if (indoorFootprint(x, z)) return storyFloor(x, z, 0.188);
  const { ray, terrain, groundHits } = scratch;
  ray.ray.origin.set(x, approximate + 0.3, z);
  groundHits.length = 0;
  ray.intersectObjects(terrain, false, groundHits);
  return groundHits[0]?.point.y ?? approximate;
}

function orientShoe(rig, index, heading, weight, pitch = 0) {
  const { bone, neutral } = rig.shoes[index];
  bone.parent.getWorldQuaternion(parentRotation).invert();
  worldRotation
    .copy(parentRotation)
    .multiply(delta.setFromAxisAngle(up, heading))
    .multiply(delta.setFromAxisAngle(sheetRight, pitch))
    .multiply(neutral);
  bone.quaternion.slerp(worldRotation, weight);
  bone.updateWorldMatrix(false, true);
}

function plantFeet(actor, rig, scratch, weight) {
  if (weight <= 0) return;
  const heading = actor.rotation.y;
  const ground = actor.position.y;
  // Keep a little knee flex so a fully extended leg does not suspend the sole.
  actor.position.y -= 0.022 * MathUtils.smoothstep(weight, 0.55, 1);
  actor.updateWorldMatrix(true, true);
  scratch.pole.set(Math.sin(heading), 0, Math.cos(heading));
  for (const [index, leg] of [rig.leftLeg, rig.rightLeg].entries()) {
    const side = index ? -1 : 1;
    scratch.foot
      .set(side * 0.115, 0, side * 0.045)
      .applyAxisAngle(up, heading)
      .add(actor.position);
    scratch.foot.y =
      storyFloor(scratch.foot.x, scratch.foot.z, ground) +
      rig.shoes[index].height;
    reach(leg, scratch.foot, scratch.pole, weight);
    orientShoe(rig, index, heading, weight);
  }
}

const shadowHeel = new Vector3();
const shadowToe = new Vector3();
const strideTangent = new Vector3();
const hipWorld = new Vector3();
const walkingEnd = new Vector3();
const anklePosition = new Vector3();
const soleProbe = new Vector3();
const ankleOrientation = new Quaternion();

function strideAnchor(track, phase, cycles, lateral, target, scratch) {
  const t = MathUtils.clamp(phase / cycles, 0, 1);
  track.getPointAt(t, target);
  track.getTangentAt(t, strideTangent);
  const heading = Math.atan2(strideTangent.x, strideTangent.z);
  target.x += Math.cos(heading) * lateral;
  target.z -= Math.sin(heading) * lateral;
  // At the rug edge use the highest surface under the toe or heel, not just the ankle.
  const ground = target.y;
  const forwardX = Math.sin(heading),
    forwardZ = Math.cos(heading);
  target.y = Math.max(
    walkableSurface(scratch, target.x, target.z, ground),
    walkableSurface(
      scratch,
      target.x + 0.211 * forwardX,
      target.z + 0.211 * forwardZ,
      ground,
    ),
    walkableSurface(
      scratch,
      target.x - 0.101 * forwardX,
      target.z - 0.101 * forwardZ,
      ground,
    ),
  );
  return heading;
}

function walkingFoot(track, phase, cycles, index, shoe, scratch) {
  const profile = calibration.feet[index];
  const { from, to: next, swing } = gaitContact(phase, profile);
  const startHeading = strideAnchor(
    track,
    from,
    cycles,
    profile.ankle[0],
    shoe.target,
    scratch,
  );
  const endHeading =
    from === next
      ? startHeading
      : strideAnchor(
          track,
          next,
          cycles,
          profile.ankle[0],
          walkingEnd,
          scratch,
        );
  const blend = MathUtils.smoothstep(swing, 0, 1);
  if (from !== next) shoe.target.lerp(walkingEnd, blend);
  const lift =
    Math.sin(Math.PI * swing) *
    MathUtils.smoothstep(phase, 0, 0.16) *
    (1 - MathUtils.smoothstep(phase, cycles - 0.18, cycles));
  shoe.target.y += shoe.height + 0.072 * lift ** 1.45;
  shoe.heading =
    startHeading +
    Math.atan2(
      Math.sin(endHeading - startHeading),
      Math.cos(endHeading - startHeading),
    ) *
      blend;
  shoe.pitch = 0.19 * Math.sin(2 * Math.PI * swing) * lift;
}

function allowKneeFlex(rig, weight) {
  let drop = 0;
  for (const [index, shoe] of rig.shoes.entries()) {
    rig.legs[index][0].getWorldPosition(hipWorld);
    const x = hipWorld.x - shoe.target.x,
      z = hipWorld.z - shoe.target.z;
    const extension = Math.sqrt(
      Math.max(0.15, shoe.legLength ** 2 - x * x - z * z),
    );
    drop = Math.max(drop, hipWorld.y - shoe.target.y - extension);
  }
  if (drop <= 0) return;
  rig.hips.getWorldPosition(hipWorld);
  hipWorld.y -= Math.min(drop, 0.13) * weight;
  rig.hips.position.copy(rig.hips.parent.worldToLocal(hipWorld));
  rig.hips.updateWorldMatrix(false, true);
}

function lockWalkingFeet(rig, scratch, track, phase, cycles, strength) {
  if (!track || strength <= 0) return;
  for (const [index, shoe] of rig.shoes.entries()) {
    walkingFoot(track, phase, cycles, index, shoe, scratch);
    if (strength < 1) {
      shoe.bone.getWorldPosition(anklePosition);
      shoe.target.lerp(anklePosition, 1 - strength);
    }
  }
  allowKneeFlex(rig, strength);
  for (const [index, leg] of rig.legs.entries()) {
    const shoe = rig.shoes[index];
    scratch.pole.set(Math.sin(shoe.heading), 0.035, Math.cos(shoe.heading));
    reach(leg, shoe.target, scratch.pole, 1);
    orientShoe(rig, index, shoe.heading, strength, shoe.pitch);
  }
}

function chairFeet(rig, scratch, progress, transfer, scoot, turnBlend) {
  if (turnBlend <= 0) return;
  for (const [index, shoe] of rig.shoes.entries()) {
    const side = index ? -1 : 1;
    walkingFoot(approachTrack, 3, 3, index, shoe, scratch);
    const turnStep = MathUtils.smoothstep(
      progress,
      index ? 0.801 : 0.78,
      index ? 0.824 : 0.801,
    );
    const pivot = Math.PI + (Math.PI / 2) * turnStep;
    const forward = MathUtils.smoothstep(
      transfer,
      index ? 0.175 : 0.02,
      index ? 0.335 : 0.175,
    );
    const sideways = MathUtils.smoothstep(
      transfer,
      index ? 0.335 : 0.47,
      index ? 0.47 : 0.62,
    );
    const scootStep = MathUtils.smoothstep(
      scoot / 0.56,
      index * 0.26,
      0.74 + index * 0.26,
    );
    const seated = MathUtils.smoothstep(transfer, 0.62, 0.95);
    const ankleX = 4.055 + side * 0.026;
    const outerZ = -0.8 + side * 0.118;
    shoe.target.lerp(
      scratch.foot.set(
        4.8 + side * 0.072,
        livingRoomRugTop + shoe.height,
        outerZ,
      ),
      turnStep,
    );
    // Step in front of the chair first. A diagonal cut crosses the side rail.
    shoe.target.x =
      MathUtils.lerp(shoe.target.x, ankleX, forward) - 0.56 * 0.82 * scootStep;
    shoe.target.z = MathUtils.lerp(
      shoe.target.z,
      -1.29 + side * 0.125,
      sideways,
    );
    shoe.target.y +=
      0.044 * Math.sin(Math.PI * turnStep) +
      0.065 * Math.sin(Math.PI * forward) +
      0.05 * Math.sin(Math.PI * sideways) +
      0.03 * Math.sin(Math.PI * scootStep);
    shoe.heading = pivot + side * 0.09 * seated;
    shoe.bone.getWorldPosition(anklePosition);
    shoe.target.lerp(anklePosition, 1 - turnBlend);
  }
  if (transfer < 0.63)
    allowKneeFlex(
      rig,
      turnBlend * (1 - MathUtils.smoothstep(transfer, 0.54, 0.63)),
    );
  for (const [index, leg] of rig.legs.entries()) {
    const shoe = rig.shoes[index];
    const kneeHeading = shoe.heading + (index ? -1 : 1) *
      0.08 * MathUtils.smoothstep(transfer, 0.62, 0.95);
    scratch.pole.set(Math.sin(kneeHeading), 0.035, Math.cos(kneeHeading));
    reach(leg, shoe.target, scratch.pole, 1);
    orientShoe(rig, index, shoe.heading, turnBlend);
  }
}

function protectSoles(actor, rig, scratch, progress) {
  const { x, z } = actor.position;
  // Exterior paths use scene geometry. The car-transfer poses intentionally share neither floor.
  const exteriorWalk =
    (progress > 0.499 && progress < 0.554) ||
    (progress > 0.649 && progress < 0.683) ||
    (progress > 0.733 && progress < 0.758) ||
    (progress > 0.819 && progress < 0.84) ||
    progress > 0.977;
  if (!actor.visible || (!indoorFootprint(x, z) && !exteriorWalk)) return;
  const heading = actor.rotation.y;
  scratch.pole.set(Math.sin(heading), 0.035, Math.cos(heading));
  for (const [index, shoe] of rig.shoes.entries()) {
    let correction = 0;
    for (const point of shoe.sole) {
      shoe.bone.localToWorld(soleProbe.copy(point));
      const ground = walkableSurface(
        scratch,
        soleProbe.x,
        soleProbe.z,
        actor.position.y,
      );
      correction = Math.max(correction, ground - soleProbe.y);
    }
    if (correction <= 0.0012) continue;
    shoe.bone.getWorldQuaternion(ankleOrientation);
    shoe.bone.getWorldPosition(anklePosition);
    anklePosition.y += correction + 0.0012;
    reach(rig.legs[index], anklePosition, scratch.pole, 1);
    shoe.bone.parent.getWorldQuaternion(parentRotation).invert();
    shoe.bone.quaternion.copy(parentRotation.multiply(ankleOrientation));
    shoe.bone.updateWorldMatrix(false, true);
  }
}

function poseExpression(rig, progress, younger = false) {
  if (!rig.expressions.length) return;
  const time = progress * (younger ? 13 : 17);
  const phase =
    (time + 0.14 * Math.sin(time * 1.61) + (younger ? 0.42 : 0)) % 1;
  const blink = 1 - MathUtils.smoothstep(Math.abs(phase - 0.76), 0.009, 0.079);
  const attentive =
    MathUtils.smoothstep(progress, 0.19, 0.26) *
    (1 - MathUtils.smoothstep(progress, 0.45, 0.56));
  const relief =
    MathUtils.smoothstep(progress, 0.855, 0.887) *
    (1 - MathUtils.smoothstep(progress, 0.912, 0.96));
  const greeting = younger
    ? MathUtils.smoothstep(progress, 0.68, 0.69) * (1 - MathUtils.smoothstep(progress, 0.72, 0.74))
    : MathUtils.smoothstep(progress, 0.33, 0.345) * (1 - MathUtils.smoothstep(progress, 0.35, 0.365));
  // Blender splits the face and hair into separate primitives on export.
  for (const { weights, Blink, SoftSmile, Focus } of rig.expressions) {
    weights[Blink] = blink;
    weights[SoftSmile] = (younger ? 0.24 : 0.32) + 0.28 * relief + 0.22 * greeting;
    weights[Focus] = 0.23 * attentive * (1 - blink) * (1 - greeting);
  }
}

function poseFingers(rig, side, amount, pinch = false) {
  if (amount <= 0) return;
  for (const { bone, axis, digit, joint } of rig.fingers[side]) {
    const angle =
      (pinch && digit !== "Thumb" && digit !== "Index" ? 0.28 : 1) *
      (joint === 1 ? 0.43 : 0.68) *
      amount;
    bone.quaternion.multiply(delta.setFromAxisAngle(axis, angle));
  }
}

// All transfer targets are in vehicle coordinates (+X forward, driver on -Z).
// Sample the same poses in reverse for an exit, including after the car turns.
function cabinTransfer(
  actor,
  rig,
  scratch,
  amount,
  car,
  outsideX,
  outsideZ,
  ground,
  outsideHeading,
) {
  const frame = amount * (cabinTargets.length - 1);
  const i = Math.floor(frame);
  const row = cabinTargets[i],
    next = cabinTargets[Math.min(i + 1, cabinTargets.length - 1)];
  const value = (k) => MathUtils.lerp(row[k], next[k], frame - i);
  const outside = 1 - MathUtils.smoothstep(amount, 0, 0.55);
  const turn = MathUtils.smoothstep(amount, 0.02, 0.42);
  const settle = MathUtils.smoothstep(amount, 0.6, 0.98);
  const facing =
    outsideHeading +
    Math.atan2(
      Math.sin(2.82 - outsideHeading),
      Math.cos(2.82 - outsideHeading),
    ) *
      turn +
    (Math.PI / 2 - 2.82) * settle;
  function position(point, x, y, z) {
    point.set(x, y, z).applyAxisAngle(up, car.heading);
    point.x += car.carX;
    point.z += car.carZ;
  }
  position(
    actor.position,
    value(0) + (outsideX + 0.54) * outside,
    ground,
    value(2) + (outsideZ + 1.31) * outside,
  );
  actor.rotation.y = car.heading + facing;
  const seated = MathUtils.smoothstep(amount, 0, 0.45);
  for (const [bone, rest] of rig.posture) bone.quaternion.slerp(rest, seated);
  actor.updateWorldMatrix(true, true);
  rig.hips.getWorldPosition(scratch.hand);
  actor.position.y +=
    (value(1) - scratch.hand.y) * MathUtils.smoothstep(amount, 0, 0.12);
  actor.updateWorldMatrix(true, true);
  // Duck under the roof before the pelvis crosses the sill, then lead the
  // knees into the footwell with the shoulders and gaze.
  const tuck = MathUtils.smoothstep(amount, 0.08, 0.44) *
    (1 - MathUtils.smoothstep(amount, 0.61, 0.94));
  scratch.foot.set(1, 0, 0).applyAxisAngle(up, actor.rotation.y);
  rotateJoint(rig.chest, scratch.foot, 0.32 * tuck + 0.045 * seated);
  rotateJoint(rig.spine, scratch.foot, 0.14 * tuck);
  rotateJoint(rig.head, scratch.foot, 0.12 * tuck);
  rotateJoint(rig.chest, up, -0.22 * tuck);
  rotateJoint(rig.head, up, -0.24 * tuck);
  for (const [index, leg] of rig.legs.entries()) {
    const k = 3 + index * 3;
    const sign = index ? -1 : 1;
    const sx =
      sign *
      (0.115 * Math.cos(outsideHeading) + 0.045 * Math.sin(outsideHeading));
    const sz =
      sign *
      (0.045 * Math.cos(outsideHeading) - 0.115 * Math.sin(outsideHeading));
    const plant =
      1 - MathUtils.smoothstep(amount, index ? 0.22 : 0, index ? 0.42 : 0.24);
    position(
      scratch.foot,
      value(k) + (outsideX + sx - cabinTargets[0][k]) * plant,
      value(k + 1) + (ground + rig.shoes[index].height - 0.115) * plant,
      value(k + 2) + (outsideZ + sz - cabinTargets[0][k + 2]) * plant,
    );
    const yaw =
      MathUtils.lerp(
        facing,
        Math.PI / 2,
        MathUtils.smoothstep(amount, index ? 0.52 : 0.67, index ? 0.82 : 1),
      ) + car.heading;
    scratch.pole.set(Math.sin(yaw), 0.08, Math.cos(yaw));
    reach(leg, scratch.foot, scratch.pole, 1);
    const lift = MathUtils.smoothstep(value(k + 1), 0.24, 0.53);
    orientShoe(rig, index, yaw, 1, -0.19 * lift * (1 - settle));
  }
}

function reachHandle(chain, handle, scratch, weight) {
  if (!handle || weight <= 0) return;
  // Leave room for the palm between the wrist and the bar.
  handle.getWorldPosition(scratch.hand);
  chain[0].getWorldPosition(scratch.foot);
  scratch.foot.sub(scratch.hand).normalize();
  scratch.hand.addScaledVector(scratch.foot, 0.135);
  reach(chain, scratch.hand, scratch.pole, weight);
  const wrist = chain[2];
  wrist.getWorldQuaternion(worldRotation);
  from.copy(up).applyQuaternion(worldRotation);
  wrist.getWorldPosition(origin);
  handle.getWorldPosition(to).sub(origin).normalize();
  worldRotation.premultiply(delta.setFromUnitVectors(from, to));
  wrist.parent.getWorldQuaternion(parentRotation).invert();
  wrist.quaternion.slerp(parentRotation.multiply(worldRotation), weight);
}

function pullDoor(scene, rig, scratch, contact, transfer) {
  const handle = carHandle(scene);
  if (!handle || !contact) return;
  const opening = contact * (1 - MathUtils.smoothstep(transfer, 0.02, 0.22));
  const closing = contact * MathUtils.smoothstep(transfer, 0.6, 0.92);
  scratch.pole.set(0, -1, 0);
  if (opening) {
    reachHandle(rig.right, handle, scratch, opening);
    poseFingers(rig, 1, 0.7 * opening);
  }
  if (closing) {
    const pull = handle.parent.getObjectByName("InteriorPull");
    reachHandle(rig.left, pull, scratch, closing);
    poseFingers(rig, 0, 0.7 * closing);
  }
}

function gripSteering(scene, rig, scratch, amount) {
  if (amount <= 0) return;
  scratch.pole.set(0, -1, 0);
  for (const [index, name, arm] of [
    [0, "SteeringGripLeft", rig.left],
    [1, "SteeringGripRight", rig.right],
  ]) {
    const anchor = scene.getObjectByName(name);
    if (!anchor) continue;
    anchor.getWorldPosition(scratch.hand);
    reach(arm, scratch.hand, scratch.pole, amount);
    poseFingers(rig, index, 0.66 * amount);
  }
}

function pharmacyPose(t, actor, rig, scratch, scene) {
  const state = pharmacyFrame(t);
  const motion = samplePharmacyPatient(
    t,
    state,
    actor.position,
    scratch.tangent,
  );
  actor.rotation.y = motion.heading;
  actor.visible = true;
  const paper = scene.getObjectByName("TravelPrescription");
  const bag = scene.getObjectByName("SealedBagStory");
  if (paper) paper.visible = t >= 0.268 || (motion.visible && state.exit > 0.32);
  if (bag && state.carryBag) bag.visible = motion.visible;

  sampleRig(rig, motion.gait);
  actor.updateWorldMatrix(true, true);
  const transfer =
    t < 0.055 ? 1 - state.exit : t < 0.855 ? state.board : 1 - state.homeExit;
  if (t < 0.055 || (t >= 0.611 && t < 0.898)) {
    const returning = t >= 0.855;
    cabinTransfer(
      actor,
      rig,
      scratch,
      transfer,
      state,
      returning ? -0.55 : -0.48,
      returning ? -1.24 : -1.67,
      returning ? 0.02 : 0.04,
      t < 0.055 || returning ? Math.PI : 0,
    );
    motion.heading = actor.rotation.y;
  }
  scratch.pole.set(0, -1, 0);
  scratch.hand
    .copy(actor.position)
    .add(scratch.foot.set(0.255, 0.9, 0.23).applyAxisAngle(up, motion.heading));
  scratch.hand.lerp(
    scratch.foot.set(counterPaper[0], 1.29, 4.57),
    state.offer * (1 - state.paperRelease),
  );
  const receiveBag = state.bagReach * (1 - state.bagWithdraw);
  if (receiveBag > 0) {
    rotateJoint(rig.chest, sheetRight, -0.26 * receiveBag);
    sampleBagOffer(state, scratch.foot);
    scratch.foot.x -= 0.06;
    scratch.foot.y += 0.24 + 0.04 * Math.sin(Math.PI * state.bagWithdraw);
    // Clear the 4.51 m counter edge before lowering the bag by his side.
    scratch.foot.z += 0.16 + 0.46 * MathUtils.smoothstep(state.bagWithdraw, 0, 0.63);
    const lower = MathUtils.smoothstep(state.bagWithdraw, 0.6, 1);
    scratch.hand.lerp(scratch.foot, state.bagReach * (1 - lower));
  }
  reach(rig.left, scratch.hand, scratch.pole, 0.96 + 0.04 * receiveBag);
  if (receiveBag > 0) {
    const wrist = rig.left[2];
    wrist.parent.getWorldQuaternion(parentRotation).invert();
    wrist.quaternion.slerp(parentRotation.multiply(sheetFacing).multiply(companionPalm), receiveBag);
  }
  const swing = 0.11 * Math.sin(motion.gait * Math.PI * 2);
  scratch.hand
    .copy(actor.position)
    .add(
      scratch.foot
        .set(-0.23, 0.82, 0.07 + swing)
        .applyAxisAngle(up, motion.heading),
    );
  reach(rig.right, scratch.hand, scratch.pole, 0.78);
  const doorContact = Math.max(
    MathUtils.smoothstep(t, 0, 0.009) *
      (1 - MathUtils.smoothstep(t, 0.058, 0.069)),
    MathUtils.smoothstep(t, 0.583, 0.591) *
      (1 - MathUtils.smoothstep(t, 0.651, 0.657)),
    MathUtils.smoothstep(t, 0.855, 0.861) *
      (1 - MathUtils.smoothstep(t, 0.9, 0.908)),
  );
  pullDoor(scene, rig, scratch, doorContact, transfer);
  if (t < 0.055 || (t >= 0.611 && t < 0.898)) {
    gripSteering(
      scene, rig, scratch,
      MathUtils.smoothstep(transfer, 0.84, 1) * (1 - doorContact),
    );
  }
  if (t > 0.95) {
    const grip = homeEntry(t).grip;
    const pull = scene.getObjectByName("EntranceDoor_Handle");
    if (grip && pull) {
      pull.getWorldPosition(scratch.hand);
      scratch.pole.set(0.3, -1, 0.1);
      reach(rig.right, scratch.hand, scratch.pole, grip);
    }
  }
  const planted = Math.max(
    MathUtils.smoothstep(t, 0.205, 0.226) *
      (1 - MathUtils.smoothstep(t, 0.451, 0.474)),
    MathUtils.smoothstep(t, 0.585, 0.597) *
      (1 - MathUtils.smoothstep(t, 0.611, 0.623)),
    MathUtils.smoothstep(t, 0.987, 1),
  );
  const onFoot = Math.max(
    MathUtils.smoothstep(t, 0.055, 0.083) *
      (1 - MathUtils.smoothstep(t, 0.587, 0.611)),
    MathUtils.smoothstep(t, 0.903, 0.929) *
      (1 - MathUtils.smoothstep(t, 0.961, 0.966)) +
      MathUtils.smoothstep(t, 0.975, 0.982),
  );
  lockWalkingFeet(
    rig,
    scratch,
    motion.track,
    motion.gait,
    motion.cycles,
    onFoot * (1 - planted),
  );
  plantFeet(actor, rig, scratch, planted);
  if (t >= 0.23 && t < 0.45) {
    rig.crown.getWorldPosition(scratch.hand);
    scratch.hand.z -= 0.06 * state.verify;
    aim(rig.head, rig.crown, scratch.hand, state.verify);
  }
  if (paper?.visible) {
    holdPrescription(
      paper,
      rig.left[2],
      motion.heading,
      0.58 * (1 - state.offer),
      1 - state.paperRelease,
      1,
    );
    paper.quaternion.multiply(sheetFacing);
    const receivingWrist = scene.getObjectByName("PrescriptionReceivingWrist");
    if (receivingWrist && state.paperGrip > 0) {
      receivingWrist.getWorldPosition(scratch.hand);
      scratch.hand.z += 0.225;
      scratch.hand.y += 0.024;
      paper.position.lerp(scratch.hand, state.paperGrip);
      paper.quaternion.slerp(level, state.paperGrip);
      paper.rotateX(-0.23 * state.verify);
      paper.position.lerp(
        scratch.foot.set(counterPaper[0], counterPaper[1] + 0.003, 3.98),
        state.paperSetDown,
      );
    }
  }
  if (state.bagGrip > 0 && bag) {
    bag.visible = motion.visible;
    rig.left[2].getWorldPosition(scratch.hand);
    const walking = MathUtils.smoothstep(t, 0.471, 0.497);
    const swing = 0.075 * Math.sin(motion.gait * Math.PI * 2) * walking;
    bag.rotation.set(swing, (motion.heading + Math.PI) * walking, 0, "YXZ");
    // Pivot about the grip, keeping the seal fixed relative to the wrist.
    scratch.foot.set(0.06, -0.24, -0.16 + 0.1 * state.bagWithdraw)
      .applyQuaternion(bag.quaternion);
    bag.position.lerp(scratch.hand.add(scratch.foot), state.bagGrip);
  }
}

function finalePose(t, actor, rig, scratch, scene) {
  const state = finaleFrame(t);
  const motion = sampleFinalePatient(t, state, actor.position, scratch.tangent);
  actor.visible = true;
  actor.rotation.y = motion.heading;
  sampleRig(rig, motion.gait);
  actor.updateWorldMatrix(true, true);
  const { place, read, sip, holdCup, rest } = state;
  const sofaStance =
    MathUtils.smoothstep(t, 0.552, 0.568) *
    (1 - MathUtils.smoothstep(t, 0.843, 0.862));
  if (sofaStance > 0) {
    // Shift weight over the feet before lowering onto the center cushion.
    const weightShift = Math.sin(Math.PI * rest);
    rig.hips.getWorldPosition(scratch.hand);
    actor.position.y += (0.93 - scratch.hand.y) * rest;
    actor.position.z -= 0.37 * rest - 0.055 * weightShift;
    actor.updateWorldMatrix(true, true);
    rig.chest.getWorldPosition(scratch.hand);
    scratch.hand.z += 0.2 * weightShift - 0.047 * rest;
    aim(rig.spine, rig.chest, scratch.hand, sofaStance);
  }
  const walking = Math.max(
    MathUtils.smoothstep(t, 0, 0.03) *
      (1 - MathUtils.smoothstep(t, 0.103, 0.13)),
    MathUtils.smoothstep(t, 0.445, 0.47) *
      (1 - MathUtils.smoothstep(t, 0.546, 0.572)),
    MathUtils.smoothstep(t, 0.855, 0.882) *
      (1 - MathUtils.smoothstep(t, 0.95, 0.976)),
  );
  lockWalkingFeet(
    rig,
    scratch,
    motion.track,
    motion.gait,
    motion.cycles,
    walking * (1 - rest),
  );
  const standing = Math.max(
    MathUtils.smoothstep(t, 0.103, 0.13) *
      (1 - MathUtils.smoothstep(t, 0.427, 0.452)),
    MathUtils.smoothstep(t, 0.95, 0.976),
  );
  plantFeet(actor, rig, scratch, standing);
  scratch.pole.set(0, -1, 0);
  scratch.hand
    .copy(actor.position)
    .add(scratch.foot.set(0.24, 0.91, 0.21).applyAxisAngle(up, motion.heading));
  const bagReach =
    MathUtils.smoothstep(t, 0.116, 0.17) *
    (1 - MathUtils.smoothstep(t, 0.23, 0.275));
  scratch.hand.lerp(
    scratch.foot.set(
      bagOnTable[0],
      bagOnTable[1] + 0.235,
      bagOnTable[2] + 0.045,
    ),
    bagReach,
  );
  if (rest > 0) scratch.hand.lerp(scratch.foot.set(4.65, 0.87, -2.82), rest);
  reach(
    rig.left,
    scratch.hand,
    scratch.pole,
    Math.max(0.88 * (1 - place), bagReach, rest),
  );

  if (rest > 0) {
    scratch.hand.set(4.24, 0.87, -2.8);
    reach(rig.right, scratch.hand, scratch.pole, rest);
  }
  rig.crown.getWorldPosition(scratch.hand);
  scratch.hand.z -= 0.087 * read + 0.025 * rest;
  scratch.hand.x += 0.04 * rest - 0.013 * read;
  aim(rig.head, rig.crown, scratch.hand, Math.max(read, rest));
  rig.head.rotateZ(0.045 * read - 0.07 * rest);
  rig.spine.rotateX(0.008 * rest * Math.sin(t * 82));

  if (sofaStance > 0) {
    for (const [index, leg] of [rig.leftLeg, rig.rightLeg].entries()) {
      const side = index ? -1 : 1;
      scratch.pole.set(side * 0.09, 0.08, 1);
      scratch.foot.set(
        4.44 + side * 0.128,
        livingRoomRugTop + rig.shoes[index].height,
        -2.54 + side * 0.032,
      );
      reach(leg, scratch.foot, scratch.pole, sofaStance);
      orientShoe(rig, index, motion.heading, sofaStance);
    }
  }

  const bag = scene.getObjectByName("SealedBagStory");
  if (bag) {
    bag.visible = true;
    rig.left[2].getWorldPosition(scratch.hand);
    scratch.hand.add(
      scratch.foot.set(0.02, -0.216, 0.065).applyAxisAngle(up, motion.heading),
    );
    bag.position
      .copy(scratch.hand)
      .lerp(scratch.foot.set(...bagOnTable), place);
    bag.rotation.set(
      0,
      MathUtils.lerp(motion.heading, 0.07, place),
      0.04 * (1 - place) * Math.sin(motion.gait * Math.PI * 2),
    );
  }
  const cup = scene.getObjectByName("FinaleCup");
  if (cup && holdCup > 0) {
    // Lip landmark in the exported head bone's centimetre coordinates.
    rig.head.rotateX(0.045 * sip - 0.18 * state.drinkTilt);
    rig.head.localToWorld(scratch.hand.set(0.49, 8.62, 10.6));
    const pitch = -0.64 * state.drinkTilt;
    cup.rotation.set(0, motion.heading, 0);
    cup.rotateX(pitch);
    // Pivot around the near edge of the rolled rim while tipping the cup.
    scratch.foot.set(0, 0.113, -0.048).applyQuaternion(cup.quaternion);
    scratch.hand.sub(scratch.foot);
    cup.position.set(...cupOnTable).lerp(scratch.hand, sip);
    const arc = Math.sin(Math.PI * sip);
    cup.position.y += 0.072 * arc;
    cup.position.x += 0.045 * arc;
    // Keep the wrist outside the wall, with the fingers directed along its side.
    scratch.hand
      .set(-0.048, 0.045, -0.092)
      .applyQuaternion(cup.quaternion)
      .add(cup.position);
    scratch.pole.set(-0.45, -0.85, -0.12).applyAxisAngle(up, motion.heading);
    reach(rig.right, scratch.hand, scratch.pole, holdCup);
    const wrist = rig.right[2];
    wrist.parent.getWorldQuaternion(parentRotation).invert();
    worldRotation
      .copy(parentRotation)
      .multiply(cup.quaternion)
      .multiply(cupGrip);
    wrist.quaternion.slerp(worldRotation, holdCup);
    poseFingers(rig, 1, 0.72 * holdCup);
  }
}

function makePatientRig(scene, animations) {
  const model = clone(scene);
  model.traverse((object) => {
    if (object.isMesh) {
      object.castShadow = false;
      object.receiveShadow = true;
      if (object.isSkinnedMesh) object.frustumCulled = false;
    }
  });
  const bones = (names) => names.map((name) => model.getObjectByName(name));
  const mixer = new AnimationMixer(model);
  const clip = animations.find(({ name }) =>
    name.toLowerCase().includes("walk"),
  );
  const action = mixer.clipAction(clip).play();
  const [hips, spine, chest, head, crown, face] = bones([
    "Hips",
    "Spine",
    "Spine02",
    "Head",
    "head_end",
    "headfront",
  ]);
  const left = bones(["LeftArm", "LeftForeArm", "LeftHand"]);
  const right = bones(["RightArm", "RightForeArm", "RightHand"]);
  const leftLeg = bones(["LeftUpLeg", "LeftLeg", "LeftFoot"]);
  const rightLeg = bones(["RightUpLeg", "RightLeg", "RightFoot"]);
  const toes = bones(["LeftToeBase", "RightToeBase"]);
  model.updateMatrixWorld(true);
  const legs = [leftLeg, rightLeg];
  const shoes = legs.map(([upper, lower, bone], index) => {
    const ankle = bone.getWorldPosition(new Vector3());
    const forward = toes[index]
      .getWorldPosition(new Vector3())
      .sub(ankle)
      .setY(0)
      .normalize();
    const across = new Vector3(forward.z, 0, -forward.x);
    const offset = index ? -0.02 : -0.01;
    const sole = [
      [-0.103, 0],
      [0.118, -0.07],
      [0.118, 0.07],
      [0.215, 0],
    ].map(([length, width]) =>
      bone.worldToLocal(
        ankle
          .clone()
          .addScaledVector(forward, length)
          .addScaledVector(across, width + offset)
          .setY(0),
      ),
    );
    const knee = lower.getWorldPosition(new Vector3());
    const legLength =
      ankle.distanceTo(knee) +
      knee.distanceTo(upper.getWorldPosition(new Vector3())) -
      0.004;
    return {
      bone,
      height: ankle.y,
      neutral: bone.getWorldQuaternion(new Quaternion()),
      sole,
      legLength,
      target: new Vector3(),
      heading: 0,
      pitch: 0,
    };
  });
  const fingers = ["Left", "Right"].map((side, index) =>
    ["Thumb", "Index", "Middle", "Ring", "Pinky"].flatMap((digit) =>
      [1, 2, 3].flatMap((joint) => {
        const bone = model.getObjectByName(`${side}${digit}${joint}`);
        if (!bone) return [];
        const inverse = bone.getWorldQuaternion(new Quaternion()).invert();
        const inward = new Vector3(
          index ? 1 : -1,
          0,
          digit === "Thumb" ? -0.65 : 0,
        ).applyQuaternion(inverse);
        const axis = new Vector3(0, 1, 0).cross(inward).normalize();
        return [{ bone, axis, digit, joint }];
      }),
    ),
  );
  const articulatedFingers = fingers.flat().map(({ bone }) => bone);
  const expressions = [];
  model.traverse((object) => {
    if (object.morphTargetDictionary?.Blink !== undefined) {
      expressions.push({
        ...object.morphTargetDictionary,
        weights: object.morphTargetInfluences,
      });
    }
  });
  const middleSpine = model.getObjectByName("Spine01");
  const posture = [hips, chest, middleSpine, spine, head]
    .map((bone) => [bone, bone.quaternion.clone()]);
  const rotations = [
    hips,
    middleSpine,
    spine,
    chest,
    head,
    ...left,
    ...right,
    ...leftLeg,
    ...rightLeg,
    ...articulatedFingers,
  ].map((bone) => [bone, bone.quaternion.clone()]);
  return {
    model,
    shadowFrame: -1,
    mixer,
    action,
    clip,
    hips,
    rest: hips.position.clone(),
    hipSample: hips.position.clone(),
    spine,
    chest,
    head,
    crown,
    face,
    left,
    right,
    leftLeg,
    rightLeg,
    toes,
    legs,
    shoes,
    fingers,
    expressions,
    posture,
    rotations,
  };
}

export default function PatientScene({ controller, finaleController, chair }) {
  const { scene, animations } = useGLTF(
    "/assets/house/elderly_patient.glb?v=5",
    false,
  );
  const { scene: laptopSource } = useGLTF(
    "/assets/house/patient-laptop.glb",
    false,
  );
  const body = useRef(null),
    prop = useRef(null),
    floorContact = useRef(null);
  const { scene: companionScene, animations: companionClips } = useGLTF(
    "/assets/house/companion.glb?v=3",
    false,
  );
  const companion = useRef(null);
  const patientContact = useRef(null);
  const companionContact = useRef(null);
  const companionRig = useMemo(
    () => makePatientRig(companionScene, companionClips),
    [companionScene, companionClips],
  );
  const rig = useMemo(
    () => makePatientRig(scene, animations),
    [scene, animations],
  );
  const laptop = useMemo(() => {
    const model = laptopSource.clone(true);
    const instances = instanceLaptopKeys(model);
    return { model, instances, hinge: model.getObjectByName("LaptopHinge") };
  }, [laptopSource]);
  useEffect(
    () => () => {
      laptop.instances?.dispose();
    },
    [laptop],
  );
  const scratch = useMemo(
    () => ({
      carry: new Vector3(),
      hand: new Vector3(),
      pole: new Vector3(),
      foot: new Vector3(),
      path: new Vector3(),
      tangent: new Vector3(),
      terrain: [],
      groundHits: [],
      ray: new Raycaster(new Vector3(), new Vector3(0, -1, 0), 0, 0.6),
    }),
    [],
  );

  /* eslint-disable react-hooks/immutability -- The frame callback updates mutable Three.js scene objects. */
  useFrame(({ gl, scene: world }) => {
    if (!scratch.terrain.length) {
      world.traverse((object) => {
        if (object.isMesh && groundMeshes.has(object.name)) {
          object.updateWorldMatrix(true, false);
          scratch.terrain.push(object);
        }
      });
    }
    const journey = previousJourney(controller.progress);
    const stage = preTravelProgress(journey);
    const departing = journey > travelStart;
    const travel = travelProgress(journey);
    const delivery = sampleTravel(travel);
    const story = earlierProgress(stage);
    const booking = bookingProgress(story);
    const progress = patientProgress(booking);
    const call = sampleCall(story);
    const prescription = prescriptionFrame(stage);
    if (!body.current || !prop.current) return;
    const actor = body.current;
    const helper = companion.current;
    helper.visible = false;
    const object = prop.current;
    if (controller.progress > pharmacyStart) {
      object.visible = true;
      object.position.copy(tabletop);
      object.rotation.set(0, 0, 0);
      laptop.hinge.rotation.z = 1.83;
      chair.position.setX(3.93 + pulledChair - 0.56 * 0.82);
      if (finaleController.progress > finaleStart) {
        const t = finaleProgress(finaleController.progress);
        finalePose(t, actor, rig, scratch, world);
        helper.visible = true;
        const advance = MathUtils.smoothstep(t, 0, 0.075);
        helper.position.set(2.35 + 0.07 * advance, 0.19, 1.05 - 0.48 * advance);
        helper.rotation.y = MathUtils.lerp(
          Math.atan2(0.95, -1.25),
          Math.PI - 0.32,
          MathUtils.smoothstep(t, 0, 0.042),
        );
        sampleRig(companionRig, 14 + 0.5 * advance);
        helper.updateWorldMatrix(true, true);
        plantFeet(helper, companionRig, scratch, advance);
        const offer = MathUtils.smoothstep(t, 0.025, 0.072);
        const receive = MathUtils.smoothstep(t, 0.055, 0.085);
        const release = MathUtils.smoothstep(t, 0.088, 0.116);
        const bag = world.getObjectByName("SealedBagStory");
        if (bag && t < 0.125) {
          scratch.pole.set(0, -1, 0.15);
          scratch.hand
            .set(0.255, 0.9, 0.23)
            .applyAxisAngle(up, helper.rotation.y)
            .add(helper.position);
          scratch.hand.lerp(scratch.foot.set(2.54, 1.26, 0.2), offer);
          reach(companionRig.left, scratch.hand, scratch.pole, 1 - release);
          companionRig.left[2].getWorldPosition(scratch.carry);
          scratch.carry.add(
            scratch.foot
              .set(0.02, -0.216, 0.065)
              .applyAxisAngle(up, helper.rotation.y),
          );
          scratch.hand
            .copy(scratch.carry)
            .add(scratch.foot.set(0.035, 0.19, -0.075));
          reach(rig.left, scratch.hand, scratch.pole, receive * (1 - release));
          rig.left[2].getWorldPosition(scratch.hand);
          scratch.hand.add(
            scratch.foot
              .set(0.02, -0.216, 0.065)
              .applyAxisAngle(up, actor.rotation.y),
          );
          bag.position.copy(scratch.carry).lerp(scratch.hand, release);
          bag.rotation.y = MathUtils.lerp(
            helper.rotation.y,
            actor.rotation.y,
            release,
          );
        }
      } else {
        const returning = pharmacyProgress(controller.progress);
        actor.visible = returning > 0.92;
        if (actor.visible) {
          actor.position.set(2.55, 0.19, -0.25);
          actor.rotation.y = 0;
          sampleRig(rig, 0);
          actor.updateWorldMatrix(true, true);
          plantFeet(actor, rig, scratch, 1);
        }
        pharmacyPose(
          pharmacyProgress(controller.progress),
          helper,
          companionRig,
          scratch,
          world,
        );
        updatePatientShadow(
          gl,
          companionRig,
          helper,
          finaleController.progress,
        );
      }
      updatePatientShadow(gl, rig, actor, finaleController.progress);
      return;
    }
    const walk = beat(progress, "walk");
    const turn = beat(progress, "turn");
    const pull = beat(progress, "pull");
    const transfer = beat(progress, "sit");
    const sit = MathUtils.smoothstep(transfer, 0.59, 0.94);
    const back = MathUtils.smoothstep(transfer, 0.63, 0.975);
    const gait = walk * 6 * Math.PI;
    const stride = Math.sin(Math.PI * walk);
    const weightShift = Math.cos(gait - 0.3) * stride;
    const sitLean =
      MathUtils.smoothstep(transfer, 0.44, 0.71) *
      (1 - MathUtils.smoothstep(transfer, 0.76, 1));
    const place = beat(progress, "place");
    const open = beat(progress, "open");
    actor.visible = progress >= 0.63;
    object.visible = progress >= 0.63;
    const scoot = 0.56 * MathUtils.smoothstep(progress, 0.906, 0.929);
    chair.position.x = 3.93 + pulledChair * pull - scoot * 0.82;
    if (!actor.visible) {
      updatePatientShadow(gl, rig, actor, finaleController.progress);
      return;
    }

    actor.position.lerpVectors(approach, stoppingPoint, walk);
    actor.position.x += 0.14 * pull + 0.026 * weightShift;
    // Step around the side of the pad before backing onto it.
    actor.position.x = MathUtils.lerp(
      actor.position.x,
      chair.position.x - chairFrontClearance,
      MathUtils.smoothstep(transfer, 0.025, 0.335),
    );
    actor.position.z = MathUtils.lerp(
      actor.position.z,
      -1.29,
      MathUtils.smoothstep(transfer, 0.335, 0.62),
    );
    // Move over the supporting foot before lifting the other one.
    actor.position.z +=
      -0.04 * Math.sin(2 * Math.PI * MathUtils.smoothstep(transfer, 0, 0.335)) +
      0.035 * Math.sin(2 * Math.PI * MathUtils.smoothstep(transfer, 0.335, 0.62));
    actor.position.x += 0.31 * back - 0.032 * sitLean * (1 - sit);
    actor.rotation.y = MathUtils.lerp(
      Math.PI,
      -Math.PI / 2 + Math.PI * 2,
      turn,
    );

    sampleRig(rig, walk * 3);
    // Remove the last stride's pelvic twist before loading the chair.
    const neutral = MathUtils.smoothstep(progress, 0.766, 0.823);
    for (const [bone, rest] of rig.posture) {
      bone.quaternion.slerp(rest, neutral);
    }
    rig.hips.position.y = MathUtils.lerp(rig.hips.position.y, rig.rest.y, sit);
    actor.updateWorldMatrix(true, true);
    if (sit > 0) {
      rig.hips.getWorldPosition(scratch.hand);
      const compression = 0.009 * Math.sin(Math.PI * MathUtils.smoothstep(transfer, 0.87, 1));
      actor.position.y += (seatedHipHeight - scratch.hand.y) * sit - compression;
      actor.updateWorldMatrix(true, true);
    }
    const turnBlend = MathUtils.smoothstep(progress, 0.777, 0.793);
    lockWalkingFeet(rig, scratch, approachTrack, walk * 3, 3, 1 - turnBlend);
    chairFeet(rig, scratch, progress, transfer, scoot, turnBlend);
    // Shift through the lower back as he sits and reaches across the table.
    const tableLean =
      0.15 * MathUtils.smoothstep(place, 0.08, 0.9) * (1 - 0.66 * open) +
      0.075 * Math.sin(Math.PI * open);
    const torsoLean = 0.36 * sitLean + tableLean + 0.065 * sit +
      0.085 * Math.sin(Math.PI * scoot / 0.56);
    // Shoulder rotation leads the pivot. Keep the gaze level during descent.
    rotateJoint(rig.chest, up, 0.12 * Math.sin(Math.PI * turn) - 0.045 * weightShift);
    rotateJoint(rig.chest, sideAxis, 0.72 * torsoLean - 0.022 * weightShift);
    rotateJoint(rig.spine, sideAxis, 0.28 * torsoLean);
    rotateJoint(rig.head, sideAxis, -0.23 * sitLean);
    const attend = MathUtils.smoothstep(progress, 0.905, 0.98) * sit;
    scratch.hand.set(3.2, 1.17, -1.34);
    aim(rig.head, rig.face, scratch.hand, 0.62 * attend);

    // The laptop begins in the left hand, then comes to rest on the tabletop.
    scratch.carry
      .set(
        -0.035,
        1.015 - 0.145 * sit + 0.012 * stride * Math.cos(2 * gait),
        0.36 + 0.018 * stride * Math.sin(gait),
      )
      .applyAxisAngle(up, actor.rotation.y)
      .add(actor.position);
    object.position.copy(scratch.carry).lerp(tabletop, place);
    object.position.y += 0.075 * Math.sin(Math.PI * place);
    object.quaternion
      .setFromAxisAngle(up, actor.rotation.y)
      .slerp(level, place);
    object.rotateX(-0.055 * (1 - place));
    laptop.hinge.rotation.z = open * 1.83;

    const grip = beat(progress, "grip") * (1 - MathUtils.smoothstep(transfer, 0.03, 0.3));
    // Slide the palm clear of the front lip while the base is still lifted.
    const slide = MathUtils.smoothstep(place, 0.53, 0.88);
    const release = MathUtils.smoothstep(progress, 0.951, 0.97);
    const hold = 1 - MathUtils.smoothstep(release, 0.45, 1);
    scratch.hand.set(
      0.311 + 0.13 * slide + 0.035 * release,
      -0.02 + 0.064 * MathUtils.smoothstep(place, 0.79, 1),
      0.044 + 0.06 * slide,
    );
    object.localToWorld(scratch.hand);
    scratch.pole.set(0.38, -1, -0.25).applyAxisAngle(up, actor.rotation.y);
    reach(rig.left, scratch.hand, scratch.pole, hold);
    const wrist = rig.left[2];
    // Keep contact even when the animated shoulder exceeds the IK reach.
    wrist.getWorldPosition(scratch.foot);
    object.position.addScaledVector(scratch.foot.sub(scratch.hand), 1 - slide);
    wrist.parent.getWorldQuaternion(parentRotation).invert();
    worldRotation
      .copy(parentRotation)
      .multiply(object.quaternion)
      .multiply(delta.setFromAxisAngle(sideAxis, -0.18))
      .multiply(delta.setFromAxisAngle(up, -Math.PI / 2))
      .multiply(palmUnderLaptop)
      .multiply(delta.setFromAxisAngle(up, 0.68));
    wrist.quaternion.slerp(worldRotation, hold);
    // Align the pads with the underside and oppose the thumb over the lid.
    const support = hold * (1 - slide);
    if (support > 0) {
      for (const { bone, digit, joint } of rig.fingers[0]) {
        const thumb = digit === "Thumb";
        if (thumb && joint === 1) scratch.foot.set(-0.006, 0.041, 0.005);
        else if (thumb && joint === 2) scratch.foot.set(-0.027, 0.004, 0);
        else scratch.foot.set(-1, thumb ? -0.09 : 0.025, digit === "Pinky" ? -0.1 : 0);
        scratch.foot.normalize().applyQuaternion(object.quaternion);
        bone.getWorldQuaternion(worldRotation);
        from.set(0, 1, 0).applyQuaternion(worldRotation);
        worldRotation.premultiply(delta.setFromUnitVectors(from, scratch.foot));
        bone.parent.getWorldQuaternion(parentRotation).invert();
        bone.quaternion.slerp(parentRotation.multiply(worldRotation), support);
      }
    }
    scratch.pole.set(0, -1, 0.16);
    scratch.hand.set(chair.position.x + 0.245, 1.105, -1.035);
    reach(rig.right, scratch.hand, scratch.pole, grip);
    const lapSupport = MathUtils.smoothstep(transfer, 0.42, 0.84) *
      (1 - MathUtils.smoothstep(progress, 0.942, 0.958));
    scratch.hand.set(
      actor.position.x - 0.2,
      seatedHipHeight + 0.096 + 0.29 * (1 - sit),
      actor.position.z - 0.14,
    );
    reach(rig.right, scratch.hand, scratch.pole, lapSupport);
    laptop.hinge.localToWorld(scratch.hand.set(0.221, 0.004, -0.093));
    scratch.hand.x += 0.035;
    scratch.hand.lerp(
      scratch.foot.set(3.39, 0.99, -1.24),
      MathUtils.smoothstep(progress, 0.986, 1),
    );
    const lowerHand = MathUtils.smoothstep(booking, 0.735, 0.775);
    reach(
      rig.right,
      scratch.hand,
      scratch.pole,
      MathUtils.smoothstep(progress, 0.951, 0.966) * (1 - lowerHand),
    );
    if (call.phase === "active" && !prescription.phase) {
      rig.crown.getWorldPosition(scratch.hand);
      scratch.hand.x -= 0.034 + 0.045 * call.nod;
      scratch.hand.z += 0.022 * call.gesture;
      aim(rig.head, rig.crown, scratch.hand, 1);
      scratch.hand.set(
        3.58,
        0.93 + 0.18 * call.gesture,
        -1.48 + 0.1 * call.gesture,
      );
      reach(rig.right, scratch.hand, scratch.pole, call.gesture);
      rig.right[2].rotateX(-0.19 * call.gesture);
    }
    if (prescription.reach > 0) {
      const printerLean =
        0.29 * prescription.reach * (1 - 0.68 * prescription.pickup);
      rig.chest.getWorldPosition(scratch.foot);
      rig.spine
        .getWorldPosition(scratch.hand)
        .sub(scratch.foot)
        .applyAxisAngle(sideAxis, printerLean)
        .add(scratch.foot);
      aim(rig.chest, rig.spine, scratch.hand, 1);
      scratch.hand.set(
        prescription.paperX,
        prescription.paperY,
        prescription.paperZ,
      );
      aim(rig.head, rig.face, scratch.hand, 0.68 * prescription.reach);
      scratch.hand.set(3.89, 0.79, -1.43);
      reach(rig.right, scratch.hand, scratch.pole, prescription.reach);
    }

    const sheet = world.getObjectByName("TravelPrescription");
    if (sheet && prescription.reach > 0 && !departing) {
      scratch.pole.set(-0.12, -1, 0.32);
      gripPrescription(sheet, rig.left, 1, scratch.pole, prescription.reach);
      poseFingers(rig, 0, 0.32 * prescription.reach, true);
    }
    if (stage >= 0.935) {
      helper.visible = true;
      const approach = MathUtils.smoothstep(stage, 0.935, 0.997);
      const walk = delivery.walk;
      const arrival = walkPose(walk, scratch.path, scratch.tangent);
      const heading = arrival +
        Math.atan2(Math.sin(2.05 - arrival), Math.cos(2.05 - arrival)) *
        MathUtils.smoothstep(walk, 0.93, 1);
      const join = MathUtils.smoothstep(walk, 0, 0.12);
      helper.position.copy(scratch.path);
      helper.position.x += -0.11 * (1 - join);
      helper.position.z += (0.96 + 1.45 * (1 - approach)) * (1 - join);
      helper.rotation.y =
        Math.PI +
        Math.atan2(Math.sin(heading - Math.PI), Math.cos(heading - Math.PI)) *
          join;
      sampleRig(companionRig, approach * 2 + walk * 13);
      helper.updateWorldMatrix(true, true);
      lockWalkingFeet(
        companionRig,
        scratch,
        departureTrack,
        walk * 13,
        13,
        join * (1 - delivery.enter),
      );
      const waitingForPaper =
        MathUtils.smoothstep(approach, 0.88, 1) *
        (1 - MathUtils.smoothstep(walk, 0, 0.035));
      const waitingAtCar =
        MathUtils.smoothstep(travel, 0.424, 0.443) *
        (1 - MathUtils.smoothstep(travel, 0.479, 0.495));
      plantFeet(
        helper,
        companionRig,
        scratch,
        Math.max(waitingForPaper, waitingAtCar),
      );
      if (delivery.enter > 0) {
        cabinTransfer(
          helper,
          companionRig,
          scratch,
          delivery.enter,
          delivery,
          -0.42,
          -1.31,
          0.025,
          heading,
        );
      }
      const contact =
        MathUtils.smoothstep(travel, 0.417, 0.434) *
        (1 - MathUtils.smoothstep(travel, 0.587, 0.593));
      if (departing && sheet) {
        const offer = MathUtils.smoothstep(travel, 0, 0.032);
        const grasp = MathUtils.smoothstep(travel, 0.008, 0.042);
        const release = MathUtils.smoothstep(travel, 0.05, 0.071);
        const take = MathUtils.smoothstep(travel, 0.066, 0.095);
        sheet.position.lerp(prescriptionHandoff, offer);
        sheet.quaternion.slerp(handoffOrientation, offer);

        // Both wrists share the same sheet pose during contact. The receiver moves
        // the sheet away only after the giver has let go.
        scratch.foot
          .set(0.21, 1.02, 0.51)
          .applyAxisAngle(up, helper.rotation.y)
          .add(helper.position);
        const stow = MathUtils.smoothstep(delivery.enter, 0.22, 0.62);
        scratch.foot.lerp(scratch.hand.set(delivery.carX + 0.26, 0.78, delivery.carZ - 0.43), stow);
        sheet.position.lerp(scratch.foot, take);
        sheetPitch.setFromAxisAngle(sheetRight, 0.38 * take);
        sheetGripFrame
          .setFromAxisAngle(up, helper.rotation.y)
          .multiply(sheetPitch);
        sheet.quaternion.slerp(sheetGripFrame, take);

        aim(rig.head, rig.face, sheet.position, 0.55 * offer * (1 - release));
        aim(
          companionRig.head,
          companionRig.face,
          sheet.position,
          0.38 * grasp * (1 - take),
        );
        scratch.pole.set(-0.25, -1, 0.32);
        gripPrescription(sheet, rig.left, 1, scratch.pole, 1 - release);
        poseFingers(rig, 0, 0.32 * (1 - release), true);
        scratch.pole.set(-0.3, -1, -0.12);
        gripPrescription(sheet, companionRig.left, -1, scratch.pole,
          grasp * (1 - MathUtils.smoothstep(delivery.enter, 0.62, 0.78)));
      }
      pullDoor(world, companionRig, scratch, contact, delivery.enter);
      gripSteering(
        world, companionRig, scratch,
        MathUtils.smoothstep(delivery.enter, 0.84, 1) * (1 - contact),
      );
      updatePatientShadow(gl, companionRig, helper, finaleController.progress);
    }
    updatePatientShadow(gl, rig, actor, finaleController.progress);
  });
  useFrame(() => {
    if (!floorContact.current || !body.current) return;
    const progress = finaleController.progress;
    protectSoles(body.current, rig, scratch, progress);
    protectSoles(companion.current, companionRig, scratch, progress);
    if (body.current.visible) poseExpression(rig, progress);
    if (companion.current.visible) poseExpression(companionRig, progress, true);
    const subject = companion.current?.visible
      ? companion.current
      : body.current;
    const { position, visible } = subject;
    const inside = position.x > 1.65 && position.x < 6.4 && position.z < 3.8;
    const onRug =
      position.x > 1.99 &&
      position.x < 5.82 &&
      position.z > -3.07 &&
      position.z < -0.05;
    const inShop = position.x > 28 && position.z < 8.1;
    floorContact.current.visible = visible && (inside || inShop);
    floorContact.current.position.set(
      position.x,
      inShop ? 0.076 : onRug ? livingRoomRugTop + 0.001 : 0.189,
      position.z,
    );
    floorContact.current.rotation.y = subject.rotation.y;

    for (const [actor, actorRig, shadows] of [
      [body.current, rig, patientContact.current],
      [companion.current, companionRig, companionContact.current],
    ]) {
      const { x, z } = actor.position;
      shadows.visible =
        actor.visible && x > 1.65 && x < 6.4 && z > -3.07 && z < 3.8;
      if (!shadows.visible) continue;
      for (const [index, { bone, sole }] of actorRig.shoes.entries()) {
        bone.localToWorld(shadowHeel.copy(sole[0]));
        bone.localToWorld(shadowToe.copy(sole[3]));
        const centerX = (shadowHeel.x + shadowToe.x) / 2;
        const centerZ = (shadowHeel.z + shadowToe.z) / 2;
        const floor = storyFloor(centerX, centerZ, 0.188);
        const height = Math.min(shadowHeel.y, shadowToe.y) - floor;
        const marker = shadows.children[index];
        marker.position.set(centerX, floor + 0.0014, centerZ);
        marker.rotation.y = Math.atan2(
          shadowToe.x - shadowHeel.x,
          shadowToe.z - shadowHeel.z,
        );
        marker.children[0].material.opacity =
          0.34 * (1 - MathUtils.smoothstep(height, 0.008, 0.1));
      }
    }
  });
  /* eslint-enable react-hooks/immutability */

  return (
    <>
      <group ref={floorContact} visible={false}>
        <ContactShadow size={[0.95, 0.82]} opacity={0.4} />
      </group>
      <group ref={patientContact} visible={false}>
        {[0, 1].map((side) => (
          <group key={side}>
            <ContactShadow size={[0.28, 0.43]} opacity={0} />
          </group>
        ))}
      </group>
      <group ref={companionContact} visible={false}>
        {[0, 1].map((side) => (
          <group key={side}>
            <ContactShadow size={[0.28, 0.43]} opacity={0} />
          </group>
        ))}
      </group>
      <group ref={companion} visible={false}>
        <primitive object={companionRig.model} dispose={null} />
      </group>
      <group ref={body} visible={false}>
        <primitive object={rig.model} dispose={null} />
      </group>
      <group ref={prop} visible={false}>
        <primitive object={laptop.model} dispose={null} />
        <LaptopDetails hinge={laptop.hinge} />
      </group>
      <LaptopDisplay hinge={laptop.hinge} controller={controller} />
    </>
  );
}
