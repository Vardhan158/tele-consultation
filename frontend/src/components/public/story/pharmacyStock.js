import { CanvasTexture, Float32BufferAttribute, SRGBColorSpace } from "three";

// The GLB batches hundreds of cartons by material. Give each connected
// surface a label from one atlas, keeping the original draw count.
function labelAtlas() {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 1024;
  const ctx = canvas.getContext("2d");
  const inks = ["#217765", "#67598d", "#bd623a", "#285d89", "#a44962", "#458089"];
  for (let i = 0; i < 16; i++) {
    ctx.save();
    ctx.translate((i % 4) * 256, Math.floor(i / 4) * 256);
    ctx.fillStyle = ["#fffaf1", "#e2eceb", "#e8edf6", "#fffdf9"][i % 4];
    ctx.fillRect(0, 0, 256, 256);
    // Blender's cube unwrap runs the height of the front panel along U.
    for (let face = 0; face < 4; face++) {
      ctx.save();
      ctx.translate(96, 256 - face * 64);
      ctx.rotate(-Math.PI / 2);
      ctx.fillStyle = inks[i % inks.length];
      ctx.fillRect(0, 0, 64, 8 + (i % 3) * 5);
      ctx.fillRect(i % 2 ? 48 : 5, 24, 10, 10);
      ctx.fillRect(0, 54 - (i % 3), 64, 4);
      ctx.fillStyle = "#354956";
      ctx.fillRect(i % 2 ? 6 : 19, 25, 34, 4);
      for (let row = 0; row < 3; row++)
        ctx.fillRect(6, 38 + row * 4, 24 + ((row * 9 + i * 7) % 26), 1.6);
      ctx.restore();
    }
    ctx.restore();
  }
  const map = new CanvasTexture(canvas);
  map.colorSpace = SRGBColorSpace;
  map.anisotropy = 4;
  return map;
}

export function dressStock(interior) {
  const map = labelAtlas();
  const resources = [map];
  interior.traverse((mesh) => {
    // The ivory batch also contains shelf headers and separate label strips.
    if (!/^Boxed_stock\d+$/.test(mesh.name)) return;
    const geometry = mesh.geometry.clone();
    const { uv } = geometry.attributes;
    const parents = Uint32Array.from({ length: uv.count }, (_, i) => i);
    function root(i) {
      while (parents[i] !== i) {
        parents[i] = parents[parents[i]];
        i = parents[i];
      }
      return i;
    }
    const indices = geometry.index.array;
    for (let i = 0; i < indices.length; i += 3) {
      const a = root(indices[i]);
      parents[root(indices[i + 1])] = a;
      parents[root(indices[i + 2])] = a;
    }
    const coords = new Float32Array(uv.count * 2);
    for (let i = 0; i < uv.count; i++) {
      const tile = Math.imul(root(i) + 1, 2654435761) >>> 28;
      coords[2 * i] = (tile % 4 + 0.01 + uv.getX(i) * 0.98) / 4;
      coords[2 * i + 1] = (Math.floor(tile / 4) + 0.01 + uv.getY(i) * 0.98) / 4;
    }
    geometry.setAttribute("uv", new Float32BufferAttribute(coords, 2));
    const material = mesh.material.clone();
    material.color.lerp({ r: 1, g: 1, b: 1 }, 0.82);
    material.map = map;
    mesh.geometry = geometry;
    mesh.material = material;
    resources.push(geometry, material);
  });
  return resources;
}
