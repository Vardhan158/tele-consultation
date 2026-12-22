import { useMemo } from "react";
import { CanvasTexture, DoubleSide, RepeatWrapping, SRGBColorSpace } from "three";

function gardenRandom() {
  let seed = 1729;
  return () => {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    return seed / 4294967296;
  };
}

// The terrain UVs span two metres per tile. Wrap the broad patches at the edges.
export function lawnTexture() {
  const random = gardenRandom();
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 1024;
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#657b43";
  ctx.fillRect(0, 0, 1024, 1024);
  for (let i = 0; i < 460; i++) {
    const x = random() * 1024, y = random() * 1024;
    const r = 9 + random() ** 3 * 150;
    const tint = random() < 0.5 ? "49,80,42" : "163,155,76";
    for (const u of [x, x < 512 ? x + 1024 : x - 1024]) {
      for (const v of [y, y < 512 ? y + 1024 : y - 1024]) {
        if (u + r < 0 || v + r < 0 || u - r > 1024 || v - r > 1024) continue;
        const patch = ctx.createRadialGradient(u, v, 0, u, v, r);
        patch.addColorStop(0, `rgba(${tint},0.54)`);
        patch.addColorStop(1, `rgba(${tint},0)`);
        ctx.fillStyle = patch;
        ctx.fillRect(u - r, v - r, 2 * r, 2 * r);
      }
    }
  }
  ctx.globalAlpha = 0.42;
  for (let i = 0; i < 80; i++) {
    ctx.strokeStyle = ["#334822", "#b9ba69", "#477237", "#8fa657"][i % 4];
    ctx.beginPath();
    for (let j = 0; j < 1300; j++) {
      const x = random() * 1024, y = random() * 1024;
      ctx.moveTo(x, y);
      ctx.lineTo(x + random() * 8 - 4, y - random() * 7);
    }
    ctx.stroke();
  }
  const map = new CanvasTexture(canvas);
  map.colorSpace = SRGBColorSpace;
  map.wrapS = map.wrapT = RepeatWrapping;
  map.repeat.setScalar(0.16);
  map.anisotropy = 4;
  return map;
}

function groundCover() {
  const random = gardenRandom();
  const positions = [], colors = [];
  // Keep the accessible approach, driveway and sidewalk clear.
  for (const [cx, cz, width, depth, count, bed] of [
    [4.92, 7.73, 4.38, 4.2, 1850, true],
    [-0.88, 7.6, 1.38, 3.9, 640, true],
    [8.35, 0, 1.8, 11.8, 1100, true],
    [4.95, 5, 4.56, 0.95, 1800, false],
    [9.85, 7.91, 5.2, 3.9, 4200, false],
    [-9.5, 7.9, 4.35, 3.9, 2600, false],
  ]) {
    for (let i = 0; i < count; i++) {
      const x = cx + (random() - 0.5) * width;
      const z = cz + (random() - 0.5) * depth;
      const y = bed ? 0.048 : -0.032;
      const height = (bed ? 0.21 : 0.058) * (0.55 + random());
      const shade = 0.65 + random() * 0.65;
      for (let j = 0; j < 5; j++) {
        const angle = random() * Math.PI * 2;
        const dx = Math.cos(angle), dz = Math.sin(angle);
        const w = bed ? 0.012 : 0.005;
        const lean = Math.min(random() * height, x - cx + width / 2, cx + width / 2 - x,
          z - cz + depth / 2, cz + depth / 2 - z);
        positions.push(x - dz*w, y, z + dx*w, x + dz*w, y, z - dx*w,
          x + dx*lean, y + height*(0.6 + random()*0.4), z + dz*lean);
        colors.push(0.035, 0.065, 0.018, 0.035, 0.065, 0.018,
          0.27*shade, 0.39*shade, 0.085*shade);
      }
    }
  }
  return [new Float32Array(positions), new Float32Array(colors)];
}

export default function Garden({ house }) {
  const [positions, colors] = useMemo(() => groundCover(), []);
  const grove = useMemo(() => house.children.filter(
    (node) => node.name.startsWith("GARDEN_Olive_"),
  ), [house]);
  return (
    <group>
      <mesh receiveShadow>
        <bufferGeometry onUpdate={(geometry) => geometry.computeVertexNormals()}>
          <bufferAttribute attach="attributes-position" args={[positions, 3]} />
          <bufferAttribute attach="attributes-color" args={[colors, 3]} />
        </bufferGeometry>
        <meshLambertMaterial vertexColors side={DoubleSide} />
      </mesh>
      {[
        [-18, -8, 0.85, 0.22],
        [1, -20, 1.32, -0.36],
        [21, -9, 1.1, 0.42],
        [-26, -24, 1.42, 0.8],
      ].map(([x, z, scale, yaw]) => (
        <group key={x} position={[x, -0.035, z]} scale={scale} rotation-y={yaw} dispose={null}>
          {grove.map((part) => (
            <mesh key={part.uuid} geometry={part.geometry} material={part.material}
              position={part.position} quaternion={part.quaternion} scale={part.scale}
              castShadow receiveShadow />
          ))}
        </group>
      ))}
    </group>
  );
}
