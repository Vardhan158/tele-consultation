import { useLayoutEffect, useMemo, useRef } from "react";
import { Color, Matrix4, RepeatWrapping, SRGBColorSpace } from "three";

function asphalt() {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 512;
  const ctx = canvas.getContext("2d");
  const pixels = ctx.createImageData(512, 512);
  let seed = 71;
  for (let y = 0; y < 512; y++) {
    const lane = (y % 256) / 256;
    const wear = 9 * Math.exp(-(((Math.abs(lane - 0.5) - 0.27) / 0.087) ** 2));
    for (let x = 0; x < 512; x++) {
      seed = (Math.imul(1664525, seed) + 1013904223) >>> 0;
      const grain = 70 + (seed >>> 27) - wear + 2 * Math.sin((x + y) * Math.PI / 32);
      const i = (y * 512 + x) * 4;
      pixels.data[i] = grain;
      pixels.data[i + 1] = grain + 3;
      pixels.data[i + 2] = grain + 5;
      pixels.data[i + 3] = 255;
    }
  }
  ctx.putImageData(pixels, 0, 0);
  return canvas;
}

// Batch the static streetscape into a single draw call.
function streetParts() {
  const parts = [];
  const box = (x, y, z, w, h, d, color) => {
    parts.push([new Matrix4().makeScale(w, h, d).setPosition(x, y, z), new Color(color)]);
  };
  box(12, 0.035, 17.87, 66, 0.13, 1.7, "#bbb9ae");
  box(12, 0.008, 16.76, 66, 0.003, 0.085, "#deddd0");
  for (let x = -20; x < 45; x++) {
    box(x, 0.065, 17.07, 0.986, 0.154, 0.21, "#d5d1c4");
    if (x > 7 && x < 28) box(x, 0.01, 11.18, 0.997, 0.003, 0.085, "#e1dfd1");
  }
  for (const x of [-11, 9, 20, 39, 45]) {
    box(x, 0.28, 10.36, 0.26, 0.56, 0.26, "#535e5c");
    box(x, 2.55, 10.36, 0.095, 5, 0.095, "#455355");
    box(x, 5.01, 10.98, 0.085, 0.09, 1.3, "#455355");
    box(x, 4.97, 11.62, 0.35, 0.13, 0.73, "#354346");
    box(x, 4.9, 11.62, 0.29, 0.02, 0.61, "#fff1c8");
  }
  for (const [x, z, w, floors, stucco, trim] of [
    [-18, 2, 10, 2, "#d9c8ac", "#646e65"],
    [14.6, 0.4, 6.6, 2, "#e7ded0", "#875a42"],
    [22, 1.2, 7.3, 3, "#c3cec6", "#53695f"],
    [42.8, 1, 8.8, 2, "#eedcca", "#925d45"],
    [52, -1, 8.5, 3, "#cccac2", "#5a665f"],
  ]) {
    const height = floors * 3.1;
    box(x, height / 2, z, w, height, 7, stucco);
    box(x, height + 0.14, z, w + 0.38, 0.28, 7.5, trim);
    box(x, height + 0.52, z - 1, w * 0.48, 0.95, 3, stucco);
    for (let floor = 0; floor < floors; floor++) {
      const y = floor * 3.1;
      box(x, y + 2.75, z + 3.74, w, 0.14, 0.68, trim);
      for (const col of [-1, 0, 1]) {
        const cx = x + col * w * 0.31;
        const door = !floor && !col;
        box(cx, y + (door ? 1.23 : 1.65), z + 3.54, w * 0.23,
          door ? 2.46 : 1.57, 0.1, door ? trim : "#415859");
        box(cx, y + 1.65, z + 3.61, 0.055, 1.6, 0.06, stucco);
        if (!door) box(cx, y + 0.83, z + 3.65, w * 0.25, 0.1, 0.32, trim);
      }
    }
  }
  return parts;
}

export default function Streetscape() {
  const parts = useMemo(() => streetParts(), []);
  const pavement = useMemo(() => asphalt(), []);
  const street = useRef();
  useLayoutEffect(() => {
    const mesh = street.current;
    parts.forEach(([matrix, color], index) => {
      mesh.setMatrixAt(index, matrix);
      mesh.setColorAt(index, color);
    });
    mesh.instanceMatrix.needsUpdate = true;
    mesh.instanceColor.needsUpdate = true;
    mesh.computeBoundingSphere();
  }, [parts]);
  return (
    <>
      <mesh rotation-x={-Math.PI / 2} position={[0, 0.006, 14]} receiveShadow>
        <planeGeometry args={[90, 5.99]} />
        <meshStandardMaterial roughness={0.94}>
          <canvasTexture args={[pavement]} attach="map" colorSpace={SRGBColorSpace}
            wrapS={RepeatWrapping} repeat={[15, 1]} anisotropy={4} />
        </meshStandardMaterial>
      </mesh>
      <instancedMesh ref={street} args={[undefined, undefined, parts.length]} castShadow receiveShadow>
        <boxGeometry />
        <meshStandardMaterial roughness={0.83} />
      </instancedMesh>
    </>
  );
}
