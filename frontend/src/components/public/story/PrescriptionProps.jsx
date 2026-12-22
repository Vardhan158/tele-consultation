import { useMemo, useRef } from "react";
import { SRGBColorSpace } from "three";
import { printedPrescription } from "./drawPrescription";
import { useFrame } from "@react-three/fiber";
import { useGLTF } from "@react-three/drei";
import { printerPosition, prescriptionFrame } from "./prescriptionTimeline";
import {
  preTravelProgress,
  sampleTravel,
  travelProgress,
} from "./travelTimeline";
import { pharmacyStart, previousJourney } from "./pharmacyTimeline";

export default function PrescriptionProps({ controller }) {
  const { scene: printer } = useGLTF("/assets/house/demo-printer.glb", false);
  const { scene: paper } = useGLTF(
    "/assets/house/demo-prescription-paper.glb",
    false,
  );
  const sheet = useRef();
  const stock = useMemo(() => paper.getObjectByName("Paper").clone(), [paper]);
  const print = useMemo(() => printedPrescription(), []);
  useFrame(() => {
    if (!sheet.current) return;
    const journey = previousJourney(controller.progress);
    const progress = preTravelProgress(journey);
    const frame = prescriptionFrame(progress);
    sheet.current.visible =
      controller.progress <= pharmacyStart &&
      progress >= 0.913 &&
      sampleTravel(travelProgress(journey)).enter < 0.68;
    sheet.current.position.set(frame.paperX, frame.paperY, frame.paperZ);
    sheet.current.rotation.set(0, Math.PI / 2, frame.pickup * 0.38);
  }, -2);
  return (
    <>
      <group position={printerPosition} rotation-y={Math.PI / 2}>
        <primitive object={printer} dispose={null} />
      </group>
      <group ref={sheet} name="TravelPrescription" visible={false}>
        <primitive object={stock} dispose={null} />
        <mesh rotation-x={-Math.PI / 2} position-y={0.0023}>
          <planeGeometry args={[0.144, 0.205]} />
          <meshBasicMaterial transparent depthWrite={false} toneMapped={false}>
            <canvasTexture attach="map" args={[print]} colorSpace={SRGBColorSpace} />
          </meshBasicMaterial>
        </mesh>
      </group>
    </>
  );
}
