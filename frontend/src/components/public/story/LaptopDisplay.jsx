import { useEffect, useMemo } from "react";
import { createPortal, useFrame, useLoader } from "@react-three/fiber";
import {
  CanvasTexture,
  ImageLoader,
  MathUtils,
  MeshBasicMaterial,
  PlaneGeometry,
  SRGBColorSpace,
} from "three";
import { screenFrame } from "./laptopTimeline";
import {
  bookingProgress,
  callTurn,
  joinStart,
  joinClick,
  sampleCall,
} from "./consultationTimeline";
import { drawDemoCall, drawBooking } from "./drawDemoCall";
import { earlierProgress, prescriptionFrame } from "./prescriptionTimeline";
import { drawPrescription } from "./drawPrescription";
import { preTravelProgress } from "./travelTimeline";
import { previousJourney } from "./pharmacyTimeline";

const urls = [
  "/assets/house/laptop-ui/doctor-0.webp",
  "/assets/house/laptop-ui/doctor-1.webp",
];

function drawCursor(context, x, y, click) {
  if (click > 0) {
    context.beginPath();
    context.arc(x, y, 12 + click * 9, 0, Math.PI * 2);
    context.strokeStyle = `rgba(37,131,111,${click})`;
    context.lineWidth = 4;
    context.stroke();
  }
  context.save();
  context.translate(x, y);
  context.beginPath();
  context.moveTo(0, 0);
  context.lineTo(0, 28);
  context.lineTo(7, 20);
  context.lineTo(13, 31);
  context.lineTo(18, 28);
  context.lineTo(12, 17);
  context.lineTo(24, 17);
  context.closePath();
  context.lineJoin = "round";
  context.lineWidth = 2;
  context.fillStyle = "white";
  context.strokeStyle = "#162623";
  context.fill();
  context.stroke();
  context.restore();
}

export default function LaptopDisplay({ hinge, controller }) {
  const frames = useLoader(ImageLoader, urls);
  const surface = useMemo(() => {
    const canvas = document.createElement("canvas");
    canvas.width = 960;
    canvas.height = 624;
    const texture = new CanvasTexture(canvas);
    texture.colorSpace = SRGBColorSpace;
    texture.anisotropy = 4;
    const material = new MeshBasicMaterial({
      map: texture,
      color: 0x000000,
      toneMapped: false,
    });
    const geometry = new PlaneGeometry(0.31, 0.201);
    // Display coordinates: screen right is -Z and screen up is +X in lid space.
    geometry.rotateZ(-Math.PI / 2).rotateX(Math.PI / 2);
    return {
      canvas,
      context: canvas.getContext("2d"),
      texture,
      material,
      geometry,
      last: "",
      motion: window.matchMedia("(prefers-reduced-motion: reduce)"),
      timer: null,
      started: null,
    };
  }, []);
  useEffect(
    () => () => {
      clearTimeout(surface.timer);
      surface.texture.dispose();
      surface.material.dispose();
      surface.geometry.dispose();
    },
    [surface],
  );

  /* eslint-disable react-hooks/immutability -- Three.js texture updates are imperative. */
  useFrame(({ invalidate }) => {
    const stage = preTravelProgress(previousJourney(controller.progress));
    const progress = earlierProgress(stage);
    const prescription = prescriptionFrame(stage);
    const call = sampleCall(progress);
    const active = call.phase === "active" && !prescription.phase;
    clearTimeout(surface.timer);
    if (active && !surface.motion.matches) {
      surface.started ??= performance.now();
      surface.timer = setTimeout(() => invalidate(), 95);
    } else {
      surface.started = null;
    }
    const seconds = surface.started === null ? 0 : (performance.now() - surface.started) / 1000;
    const turn = callTurn(call.dialogue, seconds);
    const { index, cursor, click, power } = screenFrame(
      bookingProgress(progress),
    );
    surface.material.color.setScalar(0.018 + 0.982 * power);
    const key = prescription.phase
      ? `${prescription.phase}:${Math.round(prescription.cursor * 160)}:${Math.round(prescription.printCursor * 160)}`
      : call.phase === "booking"
        ? `${index}:${Math.round(cursor * 160)}:${Math.round(click * 20)}:${progress >= joinStart}:${Math.round(call.join * 160)}:${Math.round(Math.max(0, 1 - Math.abs(progress - joinClick) / 0.005) * 20)}`
        : `${call.phase}:${turn.frame}`;
    if (!power || surface.last === key) return;
    surface.last = key;
    const { context } = surface;
    if (prescription.phase) {
      drawPrescription(context, prescription);
      if (prescription.phase === "prescription") {
        drawCursor(
          context,
          MathUtils.lerp(456, 578, prescription.cursor),
          MathUtils.lerp(414, 542, prescription.cursor),
          prescription.cursor ** 20,
        );
      } else if (prescription.phase === "downloaded") {
        drawCursor(
          context,
          MathUtils.lerp(578, 814, prescription.printCursor),
          542,
          prescription.printCursor ** 20,
        );
      }
    } else if (call.phase !== "booking") {
      drawDemoCall(
        context,
        { ...call, ...turn },
        frames[Math.floor(turn.frame / 18)],
      );
    } else {
      drawBooking(context, index, progress >= joinStart);
      if (progress >= joinStart) {
        drawCursor(
          context,
          MathUtils.lerp(866, 782, call.join),
          MathUtils.lerp(404, 515, call.join),
          1 - Math.min(1, Math.abs(progress - joinClick) / 0.005),
        );
      } else if (cursor > 0) {
        drawCursor(context, 866 - 84 * cursor, 404 + 111 * cursor, click);
      }
    }
    surface.texture.needsUpdate = true;
  });
  /* eslint-enable react-hooks/immutability */

  return createPortal(
    <mesh
      position={[0.112, -0.0016, 0]}
      geometry={surface.geometry}
      material={surface.material}
    />,
    hinge,
  );
}
