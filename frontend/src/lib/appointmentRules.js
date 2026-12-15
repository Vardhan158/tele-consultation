/**
 * Approved Telemedicine Consultation Slot & Appointment Rules Policy.
 * Approved default consultation duration: 30 minutes (Telemedicine Practice Guidelines & Service Fee Config).
 * Approved join window: 15 minutes prior to scheduled start time.
 */

export const APPROVED_DEFAULT_DURATION_MINUTES = 30;
export const APPROVED_DEFAULT_JOIN_WINDOW_MINUTES = 15;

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
      const duration = parseInt(appointment.duration_minutes || appointment.duration || APPROVED_DEFAULT_DURATION_MINUTES, 10) || APPROVED_DEFAULT_DURATION_MINUTES;
      return startTs + duration * 60000;
    }
  }
  return 0;
}

export function hasActiveSessionEvidence(appointment) {
  if (!appointment) return false;
  if (appointment.has_active_session || appointment.is_session_active || appointment.session_active) return true;
  if (appointment.video_session_status === "active" || appointment.video_status === "in_progress") return true;
  return false;
}

export function appointmentCategory(appointment, now = Date.now()) {
  if (!appointment) return "past";
  const status = String(
    appointment.rawStatus ?? appointment.status ?? "",
  ).toLowerCase();

  if (status === "cancelled") return "cancelled";
  if (status === "completed" || status === "ended" || status === "no_show") return "past";

  const nowTs = typeof now === "number" ? now : new Date(now).getTime();
  const endTs = parseAppointmentEnd(appointment);

  // Exemption for in_progress requires genuine active session evidence or active time window (Validation 2)
  if (status === "in_progress") {
    if (hasActiveSessionEvidence(appointment)) return "upcoming";
    // If no active session evidence, check if within scheduled end time (+ 30 min grace window)
    if (endTs > 0 && endTs + 30 * 60000 >= nowTs) return "upcoming";
    return "past"; // Stale in_progress without active session evidence is treated as past!
  }

  // Invalid or missing timestamp cannot be a valid upcoming appointment (Validation 3)
  if (endTs <= 0) return "past";

  if (endTs < nowTs) {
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
    : APPROVED_DEFAULT_JOIN_WINDOW_MINUTES;

  return (
    joinable.has(status) &&
    settled.has(payment) &&
    nowTs >= startTs - minutes * 60000 &&
    nowTs <= endTs
  );
}
