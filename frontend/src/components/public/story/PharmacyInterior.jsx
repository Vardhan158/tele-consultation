import { useEffect, useMemo, useRef } from "react";
import { dressStock } from "./pharmacyStock";
import { useFrame } from "@react-three/fiber";
import { useGLTF } from "@react-three/drei";
import { MathUtils, Object3D, Quaternion, Vector3 } from "three";
import { clone } from "three/addons/utils/SkeletonUtils.js";
import { refineStorySurface } from "./storySurfaces";
import { aim, reach } from "./PatientScene";
import {
  bagCounter,
  counterPaper,
  pharmacyFrame,
  pharmacyProgress,
  pharmacyStart,
  sampleBagOffer,
} from "./pharmacyTimeline";

export default function PharmacyInterior({ controller }) {
  const { scene } = useGLTF("/assets/house/pharmacy-interior.glb", false);
  const { scene: person } = useGLTF("/assets/house/pharmacist.glb?v=2", false);
  const { scene: sign } = useGLTF("/assets/house/pharmacy-sign.glb", false);
  const { scene: packages } = useGLTF("/assets/house/medicine-packages.glb", false);
  const counterSign = useMemo(() => sign.clone(true), [sign]);
  const display = useRef(null);
  const sceneProps = useMemo(() => {
    const building = scene.clone(true);
    const interior = building.getObjectByName("PharmacyInterior");
    interior.traverse((object) => {
      if (!object.isMesh) return;
      object.receiveShadow = true;
      refineStorySurface(object);
    });
    const bag = building.getObjectByName("SealedMedicineBag");
    bag.getObjectByName("KAIZEN_CARE")?.removeFromParent();
    const doors = ["PharmacySliderLeft", "PharmacySliderRight"].map((name) =>
      interior.getObjectByName(name),
    );
    const closedX = doors.map((door) => door.position.x);
    const pharmacist = clone(person);
    pharmacist.traverse((mesh) => {
      if (mesh.isMesh) mesh.receiveShadow = true;
    });
    const bone = (name) => pharmacist.getObjectByName(name);
    const left = ["LeftArm", "LeftForeArm", "LeftHand"].map(bone);
    const right = ["RightArm", "RightForeArm", "RightHand"].map(bone);
    const anchor = new Object3D();
    anchor.name = "PrescriptionReceivingWrist";
    right[2].add(anchor);
    const head = bone("Head"),
      crown = bone("head_end"),
      face = bone("headfront");
    const spine = bone("Spine");
    const lowerBack = bone("Spine02");
    const rest = [...left, ...right, head, spine, lowerBack].map((part) => [
      part,
      new Quaternion().copy(part.quaternion),
    ]);
    return {
      interior,
      stock: dressStock(interior),
      bag,
      doors,
      closedX,
      pharmacist,
      left,
      right,
      head,
      crown,
      face,
      spine,
      lowerBack,
      rest,
      target: new Vector3(),
      pole: new Vector3(0, -1, 0.1),
      wristRotation: new Quaternion(),
      palm: new Quaternion().setFromAxisAngle(new Vector3(1, 0, 0), 1.84)
        .multiply(new Quaternion().setFromAxisAngle(new Vector3(0, 1, 0), 0.68)),
    };
  }, [scene, person]);
  useEffect(() => () => sceneProps.stock.forEach((resource) => resource.dispose()), [sceneProps]);
  /* eslint-disable react-hooks/immutability -- Updating mutable Three.js scene objects in a frame. */
  useFrame(() => {
    const progress = pharmacyProgress(controller.progress);
    const state = pharmacyFrame(progress);
    sceneProps.doors[0].position.setX(
      sceneProps.closedX[0] - 1.06 * state.shopDoor,
    );
    sceneProps.doors[1].position.setX(
      sceneProps.closedX[1] + 1.06 * state.shopDoor,
    );
    if (display.current) {
      display.current.visible =
        controller.progress > pharmacyStart && !state.carryBag;
      sampleBagOffer(state, display.current.position);
      display.current.rotation.set(0, 0, 0);
    }
    for (const [bone, rotation] of sceneProps.rest)
      bone.quaternion.copy(rotation);
    if (controller.progress <= pharmacyStart) return;
    const offerBag = MathUtils.smoothstep(progress, 0.36, 0.379) * (1 - state.bagRelease);
    const lean = offerBag * state.handoff;
    sceneProps.pharmacist.position.set(-0.08 * lean, 0, 0.2 * lean);
    sceneProps.lowerBack.rotateX(0.32 * lean);
    sceneProps.spine.rotateX(0.075 * state.verify + 0.12 * state.handoff * offerBag);
    sceneProps.pharmacist.updateWorldMatrix(true, true);
    const { target, pole } = sceneProps;
    const receive = state.offer * (1 - state.paperSetDown);
    target.set(
      counterPaper[0],
      1.18 + 0.11 * receive + 0.08 * state.verify,
      3.83 + 0.28 * receive - 0.18 * state.verify,
    );
    reach(sceneProps.right, target, pole, 0.6 + 0.4 * state.offer);
    const greet =
      MathUtils.smoothstep(progress, 0.171, 0.224) *
      (1 - MathUtils.smoothstep(progress, 0.44, 0.484));
    sampleBagOffer(state, target);
    target.x += 0.067;
    target.y += 0.24;
    target.z -= 0.16 + 0.28 * state.bagRelease;
    reach(sceneProps.left, target, pole, 0.65 + 0.35 * offerBag);
    target.set(31.82, 1.58, 4.75);
    aim(
      sceneProps.head,
      sceneProps.face,
      target,
      0.54 * greet * (1 - state.verify),
    );
    sceneProps.crown.getWorldPosition(target);
    target.z += 0.05 * state.verify;
    aim(sceneProps.head, sceneProps.crown, target, state.verify);
    sceneProps.head.rotateZ(-0.09 * state.verify + 0.06 * state.handoff);
    const offering = sceneProps.left[2];
    offering.parent.getWorldQuaternion(sceneProps.wristRotation).invert();
    offering.quaternion.slerp(sceneProps.wristRotation.multiply(sceneProps.palm), offerBag);
    const wrist = sceneProps.right[2];
    wrist.parent.getWorldQuaternion(sceneProps.wristRotation).invert();
    wrist.quaternion.slerp(sceneProps.wristRotation.multiply(sceneProps.palm), receive);
  }, -1);
  /* eslint-enable react-hooks/immutability */
  return (
    <>
      <group position={[32, 0.052, 8.17]}>
        <primitive
          object={counterSign}
          position={[0.09, 0.78, -3.659]}
          scale={[0.089, 0.19, 0.09]}
        />
        <primitive object={sceneProps.interior} dispose={null} />
      </group>
      <primitive object={packages} position={[32.46, bagCounter[1], 4.69]} rotation-y={-0.16} dispose={null} />
      <group ref={display} name="SealedBagStory" visible={false}>
        <primitive
          object={sceneProps.bag}
          position={[0, 0, 0]}
          dispose={null}
        />
      </group>
      <group position={[32.02, 0.055, 3.49]}>
        <primitive object={sceneProps.pharmacist} dispose={null} />
      </group>
      <pointLight
        position={[32, 2.72, 6.75]}
        color="#ffefda"
        intensity={18}
        distance={7}
      />
      <pointLight
        position={[30.3, 2.66, 4.65]}
        color="#f4fffa"
        intensity={25}
        distance={6}
      />
      <pointLight
        position={[34.4, 2.71, 3.43]}
        color="#e1f7ff"
        intensity={26}
        distance={6}
      />
    </>
  );
}
