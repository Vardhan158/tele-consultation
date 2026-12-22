function box(ctx, x, y, w, h, color) {
  ctx.beginPath();
  ctx.roundRect(x, y, w, h, 14);
  ctx.fillStyle = color;
  ctx.fill();
}

function text(ctx, message, x, y, size, color = "#162623", weight = 500) {
  ctx.font = `${weight} ${size}px system-ui, sans-serif`;
  ctx.fillStyle = color;
  ctx.fillText(message, x, y);
}

const pickup = "Collect the prescribed medicines at the pharmacy.";
const demo = "Demo only · Not valid for dispensing";

export function printedPrescription() {
  const canvas = document.createElement("canvas");
  canvas.width = 720;
  canvas.height = 1024;
  const ctx = canvas.getContext("2d");
  text(ctx, "Kaizen Care", 52, 104, 46, "#145548", 750);
  text(ctx, "Demo prescription", 52, 208, 52, "#162623", 700);
  text(ctx, "Dr. Asha Rao", 52, 282, 38);
  text(ctx, "Demo Patient", 52, 348, 38);
  box(ctx, 52, 410, 616, 5, "#145548");
  text(ctx, "Pharmacy pickup", 52, 510, 40, "#145548", 700);
  text(ctx, "Collect the prescribed medicines", 52, 587, 35);
  text(ctx, "at the pharmacy.", 52, 642, 35);
  text(ctx, demo, 52, 915, 31, "#145548", 700);
  return canvas;
}

export function drawPrescription(ctx, { phase }) {
  box(ctx, -15, -15, 990, 654, "#eef5f3");
  text(ctx, "Kaizen Care", 36, 52, 32, "#162623", 750);
  box(ctx, 744, 19, 181, 43, "#d9eee5");
  text(ctx, "DEMO ONLY", 782, 47, 20, "#145548", 750);
  box(ctx, 36, 92, 888, 386, "#fff");
  if (phase === "ended") {
    text(ctx, "Consultation ended", 88, 205, 38, "#162623", 750);
    text(
      ctx,
      "Dr. Asha Rao has ended the simulated call.",
      88,
      258,
      25,
      "#577877",
    );
    return;
  }
  text(ctx, "Digital prescription", 76, 164, 38, "#162623", 750);
  text(ctx, "Dr. Asha Rao  /  Demo Patient", 76, 220, 25, "#577877");
  box(ctx, 76, 251, 805, 2, "#dce9e4");
  text(ctx, "Pharmacy pickup", 76, 307, 34, "#145548", 700);
  text(ctx, pickup, 76, 362, 31);
  text(ctx, demo, 76, 430, 29, "#435e59");
  const downloaded = phase !== "prescription";
  box(ctx, 452, 513, 253, 57, downloaded ? "#d9eee5" : "#25836f");
  text(
    ctx,
    downloaded ? "Demo copy ready" : "Download demo copy",
    474,
    548,
    20,
    downloaded ? "#145548" : "#fff",
    700,
  );
  box(ctx, 722, 513, 202, 57, downloaded ? "#25836f" : "#dde8e5");
  text(
    ctx,
    phase === "printing"
      ? "Printing…"
      : phase === "printed"
        ? "Demo printed"
        : "Print demo copy",
    737,
    548,
    20,
    downloaded ? "#fff" : "#577877",
    700,
  );
}
