const settled = new Set([
  "captured",
  "success",
  "not_required",
  "no_payment_required",
  "not_needed",
]);
const joinable = new Set(["confirmed", "checked_in", "in_progress"]);

export function parseAppointmentEnd(appointment) {
  if (!appointment) return 0;
  if (appointment.ends_at) {
    const endTs = Date.parse(appointment.ends_at);
    if (Number.isFinite(endTs) && endTs > 0) return endTs;
  }
  if (appointment.starts_at) {
    const startTs = Date.parse(appointment.starts_at);
    if (Number.isFinite(startTs) && startTs > 0) {
      const duration = parseInt(appointment.duration_minutes || appointment.duration || 30, 10) || 30;
      return startTs + duration * 60000;
    }
  }
  return 0;
}

export function appointmentCategory(appointment, now = Date.now()) {
  if (!appointment) return "past";
  const status = String(
    appointment.rawStatus ?? appointment.status ?? "",
  ).toLowerCase();

  if (status === "cancelled") return "cancelled";
  if (status === "completed" || status === "ended" || status === "no_show") return "past";
  if (status === "in_progress") return "upcoming";

  const nowTs = typeof now === "number" ? now : new Date(now).getTime();
  const endTs = parseAppointmentEnd(appointment);

  if (endTs > 0 && endTs < nowTs) {
    return "past";
  }

  if (["confirmed", "requested", "pending_payment", "checked_in", "scheduled"].includes(status)) {
    return "upcoming";
  }

  return "past";
}

export function canJoinAppointment(appointment, now = Date.now()) {
  if (!appointment) return false;
  const status = String(
    appointment.rawStatus ?? appointment.status ?? "",
  ).toLowerCase();
  if (status === "completed" || status === "ended" || status === "cancelled")
    return false;
  const payment = String(
    appointment.rawPaymentStatus ?? appointment.payment_status ?? "",
  ).toLowerCase();

  const nowTs = typeof now === "number" ? now : new Date(now).getTime();
  const startTs = Date.parse(appointment.starts_at);
  const endTs = parseAppointmentEnd(appointment);

  if (!Number.isFinite(startTs) || endTs <= 0) return false;

  const minutes = Number.isFinite(appointment.join_window_minutes)
    ? appointment.join_window_minutes
    : 15;

  return (
    joinable.has(status) &&
    settled.has(payment) &&
    nowTs >= startTs - minutes * 60000 &&
    nowTs <= endTs
  );
}
