import { useEffect, useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import { useGLTF } from "@react-three/drei";
import { cupOnTable, finaleFrame, finaleProgress, finaleStart, planOnTable } from "./finaleTimeline";

export default function FinaleProps({ controller }) {
  const { scene } = useGLTF("/assets/house/care-finale.glb", false);
  const { scene: glass } = useGLTF("/assets/house/water-glass.glb", false);
  const container = useRef(null);
  const mug = useRef(null);
  const props = useMemo(() => {
    const model = scene.clone(true);
    const cup = glass.clone(true);
    const liquid = cup.getObjectByName("Water_fill_and_curved_meniscus");
    liquid.geometry = liquid.geometry.clone();
    const position = liquid.geometry.attributes.position;
    return {
      cup,
      plan: model.getObjectByName("CarePlanCard"),
      liquid: liquid.geometry,
      position,
      rest: position.array.slice(),
      tilt: 0,
    };
  }, [scene, glass]);
  useEffect(() => () => props.liquid.dispose(), [props]);
  /* eslint-disable react-hooks/immutability -- The water mesh follows the scroll pose. */
  useFrame(() => {
    if (!container.current || !mug.current) return;
    container.current.visible = controller.progress >= finaleStart;
    mug.current.position.set(...cupOnTable);
    mug.current.rotation.set(0, 0, 0);
    if (!container.current.visible) return;
    const tilt = -0.64 * finaleFrame(finaleProgress(controller.progress)).drinkTilt;
    if (tilt === props.tilt) return;
    props.tilt = tilt;
    const slope = Math.tan(tilt);
    // Keep the free surface level in world space and inside the tapered glass.
    for (let i = 0; i < props.position.count; i++) {
      const x = props.rest[3 * i], y = props.rest[3 * i + 1], z = props.rest[3 * i + 2];
      if (y < 0.06) continue;
      const height = y + z * slope;
      const innerRadius = 0.039 + (height - 0.016) * 0.059;
      const scale = tilt === 0 ? 1 : Math.min(1.08, innerRadius / 0.0425);
      props.position.setXYZ(i, x * scale, y + z * scale * slope, z * scale);
    }
    props.position.needsUpdate = true;
    props.liquid.computeVertexNormals();
  }, -1);
  /* eslint-enable react-hooks/immutability */
  return (
    <group ref={container} visible={false}>
      <group ref={mug} name="FinaleCup">
        <primitive object={props.cup} position={[0, 0, 0]} dispose={null} />
      </group>
      <group position={planOnTable} rotation-y={0.12}>
        <primitive object={props.plan} position={[0, 0, 0]} dispose={null} />
      </group>
    </group>
  );
}
