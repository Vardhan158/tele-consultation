function panel(ctx, x, y, width, height, fill, border) {
  ctx.beginPath();
  ctx.roundRect(x, y, width, height, 15);
  ctx.fillStyle = fill;
  ctx.fill();
  if (border) {
    ctx.strokeStyle = border;
    ctx.stroke();
  }
}

function label(ctx, value, x, y, size, color, weight = 600) {
  ctx.font = `${weight} ${size}px system-ui, sans-serif`;
  ctx.fillStyle = color;
  ctx.fillText(value, x, y);
}

const bookingSteps = [
  ["Book a video visit", "Choose a doctor and a time", "that works for you.", "Find doctors"],
  ["Choose a doctor", "Dr. Asha Rao", "General Medicine", "Book a visit"],
  ["Choose a time", "Tuesday, April 9", "Dr. Asha Rao", "11:00 AM IST"],
  ["Review your visit", "Dr. Asha Rao", "April 9 · 11:00 AM IST", "Confirm demo visit"],
  ["Demo visit confirmed", "April 9 · 11:00 AM IST", "No booking or payment was made.", "Ready for your visit"],
];

export function drawBooking(ctx, index, joining) {
  const [title, detail, note, action] = bookingSteps[index];
  ctx.save();
  ctx.fillStyle = "#edf6f2";
  ctx.fillRect(0, 0, 960, 624);
  label(ctx, "Kaizen Care", 48, 64, 38, "#125747", 750);
  label(ctx, "DEMO", 790, 64, 34, "#125747", 750);
  for (let i = 0; i < bookingSteps.length; i++) {
    panel(ctx, 48 + i * 176, 94, 160, 12, i <= index ? "#167560" : "#c3d9d2");
  }
  panel(ctx, 48, 138, 864, 295, "#fff");
  ctx.textAlign = "center";
  label(ctx, title, 480, 222, 60, "#142e29", 750);
  label(ctx, detail, 480, 311, 47, "#174e42");
  label(ctx, note, 480, 382, 40, "#354f4c", 500);
  const confirmed = index === bookingSteps.length - 1 && !joining;
  panel(ctx, 100, 465, 760, 112, confirmed ? "#d0ebdf" : "#105e4e");
  label(ctx, joining ? "Join demo consultation" : action, 480, 537, 48,
    confirmed ? "#124c40" : "#fff", 700);
  ctx.restore();
}

export function drawDemoCall(ctx, state, atlas) {
  ctx.fillStyle = "#f0f5f7";
  ctx.fillRect(0, 0, 960, 624);
  label(ctx, "Kaizen Care", 28, 42, 27, "#162623", 750);
  label(ctx, "Video consultation · Dr. Asha Rao", 28, 73, 19, "#577877");
  panel(ctx, 705, 24, 226, 41, "#d9efe6");
  label(ctx, "SIMULATED CALL", 735, 50, 18, "#145548", 750);
  panel(ctx, 28, 96, 904, 435, "#162623");
  if (state.phase === "active") {
    const tile = state.frame % 18;
    ctx.save();
    ctx.beginPath();
    ctx.roundRect(28, 96, 904, 435, 15);
    ctx.clip();
    // Crop the feed to the player aperture while preserving facial and hand proportions.
    const sourceHeight = (480 * 435) / 904;
    ctx.drawImage(
      atlas,
      (tile % 6) * 480,
      Math.floor(tile / 6) * 270 + 15,
      480,
      sourceHeight,
      28,
      96,
      904,
      435,
    );
    ctx.restore();
    panel(ctx, 45, 460, 212, 54, "#162623");
    label(ctx, "Dr. Asha Rao", 60, 496, 27, "#fff");
    panel(ctx, 28, 540, 904, 74, "#123c35");
    label(ctx, state.speaker, 48, 589, 34, "#a5f3cf", 700);
    label(ctx, state.line, 208, 589, 36, "#fff");
    return;
  } else {
    label(
      ctx,
      "Joining the simulated consultation…",
      244,
      317,
      26,
      "#fff",
      650,
    );
  }
  panel(ctx, 28, 544, 904, 62, "#fff", "#d3dedb");
  panel(ctx, 44, 555, 121, 40, "#fff", "#9baea9");
  panel(ctx, 178, 555, 148, 40, "#fff", "#9baea9");
  panel(ctx, 781, 555, 135, 40, "#be123c");
  label(ctx, "Mic On", 72, 581, 20, "#162623");
  label(ctx, "Camera On", 198, 581, 20, "#162623");
  label(ctx, "Leave Call", 799, 581, 20, "#fff");
}
