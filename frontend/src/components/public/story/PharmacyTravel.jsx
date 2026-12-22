import { useEffect, useMemo, useRef } from "react";
import { MathUtils } from "three";
import Streetscape from "./Streetscape";
import { useFrame } from "@react-three/fiber";
import { useGLTF } from "@react-three/drei";
import { refineStorySurface } from "./storySurfaces";
import { carLaneZ, sampleTravel, travelProgress } from "./travelTimeline";
import {
  pharmacyFrame,
  pharmacyProgress,
  pharmacyStart,
  previousJourney,
} from "./pharmacyTimeline";

const contactVertex = `
  varying vec2 stamp;
  void main() {
    stamp = uv * 2.0 - 1.0;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  }
`;
const contactFragment = `
  varying vec2 stamp;
  void main() {
    float falloff = 1.0 - smoothstep(0.30, 1.0, dot(stamp, stamp));
    gl_FragColor = vec4(.045, .066, .064, .52 * falloff);
  }
`;

export default function PharmacyTravel({ controller }) {
  const { scene } = useGLTF("/assets/house/pharmacy-travel.glb", false);
  const { scene: suv } = useGLTF("/assets/house/journey-suv.glb", false);
  const { scene: sign } = useGLTF("/assets/house/pharmacy-sign.glb", false);
  const assets = useMemo(() => {
    const copy = scene.clone(true);
    const car = suv.getObjectByName("TravelCar").clone(true);
    const door = car.getObjectByName("TravelDoor");
    const pull = door.getObjectByName("Handle").clone();
    pull.name = "InteriorPull";
    pull.position.set(-0.36, -0.095, 0.105);
    door.add(pull);
    const finishes = new Map();
    car.traverse((mesh) => {
      if (!mesh.isMesh) return;
      mesh.receiveShadow = true;
      const name = mesh.material.name;
      if (!["Ocean metallic enamel", "Tail lamp lens", "Headlamp lens"].includes(name)) return;
      if (!finishes.has(name)) {
        const finish = mesh.material.clone();
        if (name === "Ocean metallic enamel") {
          finish.roughness = 0.24;
          finish.envMapIntensity = 1.35;
        } else {
          finish.emissive.set(name === "Tail lamp lens" ? "#ff230d" : "#fff1cf");
          finish.emissiveIntensity = 0.55;
        }
        finishes.set(name, finish);
      }
      mesh.material = finishes.get(name);
    });
    const street = copy.getObjectByName("PharmacyStreet");
    // In the original export these material batches contain the solid shell,
    // fixed glass, mullions and handles. The new shell preserves their facade.
    for (const name of [
      "Canopy",
      "Glazed frontage",
      "Facade mullion",
      "Entry door pull",
    ]) {
      // GLTFLoader sanitizes spaces in node names.
      const node = street.getObjectByName(name.replaceAll(" ", "_"));
      node?.removeFromParent();
    }
    street.traverse((mesh) => {
      if (!mesh.isMesh) return;
      mesh.receiveShadow = true;
      refineStorySurface(mesh);
    });
    return {
      car,
      finishes,
      street,
      door,
      wheels: ["00", "01", "10", "11"].map((id) =>
        car.getObjectByName(`TravelWheel${id}`),
      ),
    };
  }, [scene, suv]);
  useEffect(() => () => assets.finishes.forEach((material) => material.dispose()), [assets]);
  const moving = useRef(null);
  /* eslint-disable react-hooks/immutability -- Animated Three.js transforms are mutable. */
  useFrame(() => {
    if (!moving.current) return;
    const travel = travelProgress(previousJourney(controller.progress));
    const frame = sampleTravel(travel);
    let brake = MathUtils.smoothstep(travel, 0.805, 0.908);
    if (controller.progress > pharmacyStart) {
      const next = pharmacyFrame(pharmacyProgress(controller.progress));
      frame.carX = next.carX;
      frame.carZ = next.carZ;
      frame.heading = next.heading;
      frame.door = next.carDoor;
      frame.wheel += next.wheelOffset;
      const t = pharmacyProgress(controller.progress);
      brake = 1 - MathUtils.smoothstep(t, 0, 0.032) + MathUtils.smoothstep(t, 0.79, 0.85);
    }
    assets.finishes.get("Tail lamp lens").emissiveIntensity = 0.24 + 1.6 * brake;
    moving.current.position.set(frame.carX, 0.007, frame.carZ);
    moving.current.rotation.y = frame.heading;
    assets.door.rotation.y = -frame.door;
    for (const wheel of assets.wheels) wheel.rotation.z = frame.wheel;
  }, -1);
  /* eslint-enable react-hooks/immutability */
  return (
    <>
      <Streetscape />
      <group position={[0, -0.026, 14]}>
        <primitive object={assets.street} position={[0, 0, 0]} dispose={null} />
      </group>
      <primitive object={sign} position={[32, 2.94, 8.61]} dispose={null} />
      <group position={[32, 0.014, 12.94]}>
        <mesh rotation-x={-Math.PI / 2}>
          <planeGeometry args={[5.35, 0.065]} />
          <meshBasicMaterial color="#e6e8da" />
        </mesh>
        {[-2.675, 2.675].map((x) => (
          <mesh key={x} position={[x, 0, -0.84]} rotation-x={-Math.PI / 2}>
            <planeGeometry args={[0.065, 1.68]} />
            <meshBasicMaterial color="#e6e8da" />
          </mesh>
        ))}
      </group>
      <group ref={moving} position={[-5, 0.012, carLaneZ]}>
        <mesh rotation-x={-Math.PI / 2} position-y={0.018}>
          <planeGeometry args={[5.65, 2.94]} />
          <shaderMaterial
            vertexShader={contactVertex}
            fragmentShader={contactFragment}
            transparent
            depthWrite={false}
          />
        </mesh>
        {assets.wheels.map((wheel) => (
          <mesh key={wheel.name} rotation-x={-Math.PI / 2}
            position={[wheel.position.x, 0.019, wheel.position.z]}>
            <planeGeometry args={[0.88, 0.56]} />
            <shaderMaterial vertexShader={contactVertex} fragmentShader={contactFragment}
              transparent depthWrite={false} />
          </mesh>
        ))}
        <primitive object={assets.car} position={[0, 0, 0]} dispose={null} />
      </group>
    </>
  );
}
