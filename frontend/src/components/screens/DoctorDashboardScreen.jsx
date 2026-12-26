import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { doctorApi, resolveAvatarUrl } from "../../lib/api";
import {
  formatAppointmentStatusLabel,
  formatDoctorName,
  formatPaymentStatusLabel,
  getPersonInitials,
} from "../../lib/formatters";
import { SkeletonTable, SkeletonWidget } from "../common/LoadingSystem";

function formatShortTzLabel(timeZone) {
  if (!timeZone) return "IST";
  if (timeZone.toLowerCase().includes("kolkata") || timeZone.toLowerCase() === "ist") {
    return "IST";
  }
  try {
    const parts = new Intl.DateTimeFormat("en-US", {
      timeZone,
      timeZoneName: "short",
    }).formatToParts(new Date());
    return parts.find((p) => p.type === "timeZoneName")?.value || timeZone;
  } catch {
    return timeZone;
  }
}

function formatAptDate(startsAt, timeZone = "Asia/Kolkata") {
  if (!startsAt) return "Time not set";
  const dt = new Date(startsAt);
  if (Number.isNaN(dt.getTime())) return "Invalid date";
  try {
    const datePart = dt.toLocaleDateString("en-US", {
      timeZone,
      weekday: "short",
      month: "short",
      day: "numeric",
      year: "numeric",
    });
    const timePart = dt.toLocaleTimeString("en-US", {
      timeZone,
      hour: "numeric",
      minute: "2-digit",
    });
    const tzLabel = formatShortTzLabel(timeZone);
    return `${datePart}, ${timePart} ${tzLabel}`;
  } catch {
    return dt.toLocaleString("en-US");
  }
}

function formatQueueTime(createdAt, timeZone = "Asia/Kolkata") {
  if (!createdAt) return "Time unavailable";
  const dt = new Date(createdAt);
  if (Number.isNaN(dt.getTime())) return "Time unavailable";
  try {
    return `${dt.toLocaleTimeString("en-US", {
      timeZone,
      hour: "numeric",
      minute: "2-digit",
    })} ${formatShortTzLabel(timeZone)}`;
  } catch {
    return dt.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  }
}

function getAppointmentStatusClasses(rawStatus, isSessionEnded) {
  const key = String(rawStatus || "").trim().toLowerCase();
  if (key === "completed") {
    return "bg-emerald-100 text-emerald-800 border border-emerald-200";
  }
  if (key === "checked_in") {
    return isSessionEnded
      ? "bg-sky-50 text-sky-900 border border-sky-200"
      : "bg-blue-100 text-blue-800 border border-blue-200";
  }
  if (key === "in_progress") {
    return "bg-cyan-100 text-cyan-800 border border-cyan-200";
  }
  if (key === "confirmed" || key === "rescheduled") {
    return "bg-indigo-50 text-indigo-800 border border-indigo-200";
  }
  if (key === "requested" || key === "pending_payment" || key === "pending") {
    return "bg-amber-100 text-amber-800 border border-amber-200";
  }
  if (key === "cancelled") {
    return "bg-rose-50 text-rose-700 border border-rose-200";
  }
  if (key === "expired" || key === "no_show") {
    return "bg-slate-100 text-slate-700 border border-slate-200";
  }
  return "bg-slate-100 text-slate-700 border border-slate-200";
}

function getPaymentStatusClasses(rawStatus) {
  const p = String(rawStatus || "").trim().toLowerCase();
  if (p === "captured" || p === "success" || p === "paid") {
    return "bg-white text-emerald-700 border border-emerald-300";
  }
  if (p === "refunded") {
    return "bg-purple-50 text-purple-700 border border-purple-200";
  }
  if (p === "failed" || p === "payment failed") {
    return "bg-red-50 text-red-700 border border-red-200";
  }
  if (p === "expired" || p === "payment expired") {
    return "bg-slate-50 text-slate-600 border border-slate-300";
  }
  if (p === "not_required" || p === "no_payment_required" || p === "not_needed") {
    return "bg-slate-50 text-slate-600 border border-slate-200";
  }
  return "bg-amber-50 text-amber-700 border border-amber-300";
}

function formatVisitType(rawType) {
  if (!rawType) return "Consultation";
  const value = String(rawType).trim();
  if (!value) return "Consultation";
  if (value.includes("_")) {
    return value
      .split("_")
      .filter(Boolean)
      .map((w) => w.charAt(0).toUpperCase() + w.slice(1).toLowerCase())
      .join(" ");
  }
  return value;
}

function isAppointmentSessionEnded(item) {
  if (typeof item?.is_session_ended === "boolean") {
    return item.is_session_ended;
  }
  const refTime = item?.ends_at || item?.starts_at;
  if (!refTime) return false;
  const ms = new Date(refTime).getTime();
  if (Number.isNaN(ms)) return false;
  const effectiveEnd = item?.ends_at ? ms : ms + 30 * 60 * 1000;
  return effectiveEnd <= Date.now();
}

export default function DoctorDashboardScreen({ onNavigate, user }) {
  const [state, setState] = useState("loading");
  const [dashboard, setDashboard] = useState(null);
  const [appointments, setAppointments] = useState([]);
  const [appointmentsError, setAppointmentsError] = useState("");
  const [error, setError] = useState("");
  const [avatarError, setAvatarError] = useState(false);

  // Urgent Care On-Demand State
  const [urgentDuty, setUrgentDuty] = useState(false);
  const [urgentEligible, setUrgentEligible] = useState(true);
  const [urgentQueue, setUrgentQueue] = useState([]);
  const [urgentError, setUrgentError] = useState("");
  const [togglingDuty, setTogglingDuty] = useState(false);
  const [claimingTicketId, setClaimingTicketId] = useState(null);
  const toggleInFlightRef = useRef(false);
  const claimInFlightRef = useRef(null);

  const loadDashboard = useCallback(async () => {
    setState("loading");
    setError("");
    setAppointmentsError("");
    setUrgentError("");

    const [dashRes, aptRes, queueRes] = await Promise.allSettled([
      doctorApi.dashboard(),
      doctorApi.appointments(),
      doctorApi.getUrgentCareQueue(),
    ]);

    if (dashRes.status === "rejected") {
      setError(
        dashRes.reason?.message || "Unable to load doctor dashboard metrics.",
      );
      setState("error");
      return;
    }

    const summary = dashRes.value || null;
    setDashboard(summary);
    if (typeof summary?.urgent_care_eligible === "boolean") {
      setUrgentEligible(summary.urgent_care_eligible);
    }
    if (typeof summary?.urgent_care_duty === "boolean") {
      setUrgentDuty(summary.urgent_care_duty);
    }

    if (aptRes.status === "fulfilled") {
      setAppointments(Array.isArray(aptRes.value) ? aptRes.value : []);
    } else {
      setAppointments([]);
      setAppointmentsError(
        aptRes.reason?.message || "Unable to load consultation schedule.",
      );
    }

    if (queueRes.status === "fulfilled" && queueRes.value) {
      setUrgentDuty(Boolean(queueRes.value.doctor_on_duty));
      if (typeof queueRes.value.urgent_care_eligible === "boolean") {
        setUrgentEligible(queueRes.value.urgent_care_eligible);
      }
      setUrgentQueue(
        Array.isArray(queueRes.value.waiting_patients)
          ? queueRes.value.waiting_patients
          : [],
      );
    } else if (queueRes.status === "rejected") {
      setUrgentError(
        queueRes.reason?.message ||
          "Unable to load Express Urgent Care queue status.",
      );
    }

    setState("ready");
  }, []);

  useEffect(() => {
    loadDashboard();
  }, [loadDashboard]);

  // Poll urgent care queue when on duty
  useEffect(() => {
    if (!urgentDuty || state !== "ready") return;
    const interval = setInterval(() => {
      doctorApi
        .getUrgentCareQueue()
        .then((qData) => {
          if (qData) {
            setUrgentDuty(Boolean(qData.doctor_on_duty));
            if (typeof qData.urgent_care_eligible === "boolean") {
              setUrgentEligible(qData.urgent_care_eligible);
            }
            setUrgentQueue(
              Array.isArray(qData.waiting_patients)
                ? qData.waiting_patients
                : [],
            );
            setUrgentError("");
          }
        })
        .catch((err) => {
          setUrgentError(
            err?.message || "Unable to refresh urgent care queue.",
          );
        });
    }, 4000);
    return () => clearInterval(interval);
  }, [urgentDuty, state]);

  const handleToggleDuty = async () => {
    if (toggleInFlightRef.current || togglingDuty || !urgentEligible) return;
    toggleInFlightRef.current = true;
    setTogglingDuty(true);
    setUrgentError("");
    const nextState = !urgentDuty;
    try {
      const res = await doctorApi.toggleUrgentCareDuty(nextState);
      setUrgentDuty(
        typeof res?.urgent_care_duty === "boolean"
          ? res.urgent_care_duty
          : nextState,
      );
      if (nextState) {
        try {
          const qData = await doctorApi.getUrgentCareQueue();
          if (qData) {
            setUrgentQueue(
              Array.isArray(qData.waiting_patients)
                ? qData.waiting_patients
                : [],
            );
          }
        } catch (qErr) {
          setUrgentError(
            qErr?.message ||
              "On-duty status saved, but the queue could not be loaded.",
          );
        }
      } else {
        setUrgentQueue([]);
      }
    } catch (err) {
      setUrgentError(
        err?.message || "Unable to update Express Urgent Care availability.",
      );
    } finally {
      toggleInFlightRef.current = false;
      setTogglingDuty(false);
    }
  };

  const handleClaimUrgentCare = async (ticketId) => {
    if (claimInFlightRef.current) return;
    claimInFlightRef.current = ticketId;
    setClaimingTicketId(ticketId);
    setUrgentError("");
    try {
      const res = await doctorApi.claimUrgentCareTicket(ticketId);
      if (res?.appointment_id) {
        onNavigate("doctor-consultation", {
          id: res.appointment_id,
          patient_name: res.patient_name,
          status: "confirmed",
          type: "urgent_care",
          chief_complaint: res.chief_complaint,
        });
      }
    } catch (err) {
      setUrgentError(err?.message || "Failed to claim urgent care ticket.");
    } finally {
      claimInFlightRef.current = null;
      setClaimingTicketId(null);
    }
  };

  const doctorTimeZone =
    dashboard?.timezone ||
    appointments.find((a) => a.timezone)?.timezone ||
    "Asia/Kolkata";
  const tzShortLabel = formatShortTzLabel(doctorTimeZone);

  const rawDoctorName = user?.full_name || dashboard?.doctor_name || "";
  const formattedDoctorName = rawDoctorName
    ? formatDoctorName(rawDoctorName)
    : "Clinician";
  const doctorInitials = getPersonInitials(formattedDoctorName, {
    stripDoctorPrefix: true,
    fallback: "D",
  });
  const avatarUrl = resolveAvatarUrl(user?.avatar_url || dashboard?.avatar_url);

  useEffect(() => {
    setAvatarError(false);
  }, [avatarUrl]);

  const recentAppointments = useMemo(() => {
    return [...appointments]
      .sort((a, b) => {
        const aTime = a?.starts_at ? new Date(a.starts_at).getTime() : 0;
        const bTime = b?.starts_at ? new Date(b.starts_at).getTime() : 0;
        return bTime - aTime;
      })
      .slice(0, 5);
  }, [appointments]);

  const expiredCheckedInCount = useMemo(() => {
    if (typeof dashboard?.expired_checked_in_count === "number") {
      return dashboard.expired_checked_in_count;
    }
    return appointments.filter(
      (a) =>
        String(a?.status || "").toLowerCase() === "checked_in" &&
        isAppointmentSessionEnded(a),
    ).length;
  }, [appointments, dashboard]);

  if (state === "loading") {
    return (
      <div className="mx-auto max-w-7xl space-y-5 font-sans">
        <SkeletonWidget count={4} />
        <SkeletonTable rows={5} cols={5} />
      </div>
    );
  }

  if (state === "error") {
    return (
      <div className="mx-auto max-w-7xl font-sans">
        <div className="rounded-2xl bg-white border border-red-200 p-6 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div className="flex items-start gap-3">
            <span className="material-symbols-outlined text-red-600 text-2xl shrink-0">
              error
            </span>
            <div>
              <h2 className="text-sm font-bold text-red-800">
                Unable to load Doctor Dashboard
              </h2>
              <p className="text-xs text-red-700 mt-1">{error}</p>
            </div>
          </div>
          <button
            type="button"
            onClick={loadDashboard}
            className="px-4 py-2 rounded-xl bg-[#25836F] hover:bg-[#1E6B5A] text-white text-xs font-bold transition cursor-pointer shrink-0"
          >
            Retry
          </button>
        </div>
      </div>
    );
  }

  const formatKpiValue = (val) =>
    typeof val === "number" && Number.isFinite(val) ? val : "—";

  const kpiCards = [
    {
      label: "Today",
      value: formatKpiValue(dashboard?.today),
      hint: `Scheduled (${tzShortLabel})`,
      icon: "today",
    },
    {
      label: "Upcoming",
      value: formatKpiValue(dashboard?.upcoming),
      hint: "Active future visits",
      icon: "event_upcoming",
    },
    {
      label: "Completed",
      value: formatKpiValue(dashboard?.completed),
      hint: "Finalized consultations",
      icon: "task_alt",
    },
    {
      label: "Pending Notes",
      value: formatKpiValue(dashboard?.pending_notes),
      hint: "Draft clinical notes",
      icon: "edit_note",
    },
  ];

  const hasRating =
    typeof dashboard?.avg_rating === "number" &&
    Number.isFinite(dashboard.avg_rating);
  const hasOnTimeRate =
    typeof dashboard?.on_time_rate === "number" &&
    Number.isFinite(dashboard.on_time_rate);

  const quickActions = [
    {
      target: "doctor-availability",
      icon: "schedule",
      title: "Manage Availability",
      description: "Set consultation shifts & recurring slots",
    },
    {
      target: "doctor-patients",
      icon: "groups",
      title: "Patient Directory",
      description: "Review medical records & consultation history",
    },
    {
      target: "doctor-appointments",
      icon: "calendar_month",
      title: "Consultation Schedule",
      description: "Manage upcoming & completed appointments",
    },
    {
      target: "doctor-settings",
      icon: "settings",
      title: "Clinician Profile & Settings",
      description: "Update fee structure & clinic settings",
    },
  ];

  return (
    <div className="w-full font-sans text-[#162623]">
      <div className="mx-auto max-w-7xl space-y-5">
        {/* Top Row: Heading + Doctor Profile aligned horizontally with Express Urgent Care */}
        <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-3">
          <div className="flex items-center gap-3 min-w-0">
            {avatarUrl && !avatarError ? (
              <img
                src={avatarUrl}
                alt={formattedDoctorName}
                onError={() => setAvatarError(true)}
                referrerPolicy="no-referrer"
                className="w-11 h-11 rounded-full object-cover shadow-xs ring-1 ring-[#577877]/20 shrink-0"
              />
            ) : (
              <div
                className="w-11 h-11 rounded-full bg-[#185A4D] text-white flex items-center justify-center font-bold text-sm shadow-xs shrink-0"
                aria-label={`${formattedDoctorName} initials`}
              >
                {doctorInitials}
              </div>
            )}
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                <p className="text-[11px] font-semibold uppercase tracking-wider text-[#577877]">
                  Clinician Workspace
                </p>
                <span className="text-[#577877]/40 text-xs">·</span>
                <p className="text-xs font-semibold text-[#185A4D] truncate">
                  {formattedDoctorName}
                </p>
              </div>
              <h1 className="text-2xl font-bold tracking-tight text-[#162623] leading-tight">
                Doctor Dashboard
              </h1>
            </div>
          </div>

          {/* Urgent Care Duty Control */}
          <div className="flex flex-wrap items-center justify-between md:justify-end gap-3 bg-white px-3.5 py-2.5 rounded-2xl border border-[#577877]/15 shadow-2xs w-full md:w-auto shrink-0">
            <div className="flex items-center gap-2 min-w-0">
              <span
                className={`w-2.5 h-2.5 rounded-full shrink-0 ${urgentDuty ? "bg-emerald-500 animate-pulse" : "bg-zinc-300"}`}
              />
              <span className="text-xs font-bold text-[#162623] whitespace-nowrap">
                Express Urgent Care: {urgentDuty ? "ON DUTY" : "OFF DUTY"}
              </span>
            </div>
            <button
              type="button"
              disabled={togglingDuty || !urgentEligible}
              onClick={handleToggleDuty}
              title={
                !urgentEligible
                  ? "Only approved and active clinicians can go on duty"
                  : undefined
              }
              className={`px-3 py-1.5 rounded-xl font-bold text-xs transition shrink-0 whitespace-nowrap ${
                togglingDuty || !urgentEligible
                  ? "bg-slate-200 text-slate-500 cursor-not-allowed"
                  : urgentDuty
                    ? "bg-rose-100 hover:bg-rose-200 text-rose-800 cursor-pointer"
                    : "bg-[#25836F] hover:bg-[#1E6B5A] text-white cursor-pointer"
              }`}
            >
              {togglingDuty
                ? "Updating…"
                : urgentDuty
                  ? "Go Off-Duty"
                  : "Go On-Duty"}
            </button>
          </div>
        </div>

        {/* Urgent Care Error Banner */}
        {urgentError && (
          <div
            role="alert"
            className="px-4 py-2.5 rounded-xl bg-red-50 border border-red-200 text-red-700 text-xs font-medium flex items-center justify-between gap-3"
          >
            <span className="flex items-center gap-2 min-w-0">
              <span className="material-symbols-outlined text-base shrink-0">
                warning
              </span>
              <span className="truncate">{urgentError}</span>
            </span>
            <button
              type="button"
              onClick={() => setUrgentError("")}
              className="text-red-700 hover:text-red-900 font-bold text-xs cursor-pointer shrink-0"
            >
              Dismiss
            </button>
          </div>
        )}

        {/* Live Urgent Care Queue (When On-Duty) */}
        {urgentDuty && (
          <div className="care-card p-4 sm:p-5 rounded-2xl bg-gradient-to-br from-emerald-50/90 to-teal-50/50 border border-emerald-300/60 shadow-xs space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-emerald-200/60 pb-2.5">
              <div className="flex items-center gap-2.5 min-w-0">
                <span className="material-symbols-outlined text-xl text-[#185A4D] shrink-0">
                  bolt
                </span>
                <div className="min-w-0">
                  <h2 className="font-bold text-sm sm:text-base text-[#185A4D]">
                    Incoming Urgent Care Queue ({urgentQueue.length})
                  </h2>
                  <p className="text-xs text-[#577877]">
                    Instant consultation requests waiting for clinician claim
                  </p>
                </div>
              </div>
              <span className="px-2.5 py-0.5 rounded-full bg-emerald-600 text-white font-bold text-[11px] animate-pulse shrink-0">
                Live Dispatch
              </span>
            </div>

            {urgentQueue.length === 0 ? (
              <div className="py-4 text-center space-y-1">
                <span className="material-symbols-outlined text-2xl text-emerald-600">
                  check_circle
                </span>
                <p className="font-bold text-xs text-[#162623]">
                  Queue is currently clear
                </p>
                <p className="text-[11px] text-[#577877]">
                  You are on duty. Incoming patients will appear here instantly.
                </p>
              </div>
            ) : (
              <div className="space-y-2.5">
                {urgentQueue.map((item) => (
                  <div
                    key={item.ticket_id}
                    className="p-3.5 rounded-xl bg-white border border-emerald-200 shadow-2xs flex flex-col sm:flex-row sm:items-center justify-between gap-3 text-xs"
                  >
                    <div className="space-y-1 min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="px-2 py-0.5 rounded-full bg-amber-100 text-amber-900 font-bold text-[10px] uppercase">
                          Queue #{item.queue_position}
                        </span>
                        <span className="font-bold text-sm text-[#162623]">
                          {item.patient_name || "Patient"}
                        </span>
                        <span className="px-2 py-0.5 rounded-full bg-rose-100 text-rose-800 font-bold text-[10px] uppercase">
                          {item.urgency_level || "moderate"}
                        </span>
                      </div>
                      <p className="text-[#577877]">
                        <span className="font-semibold text-[#162623]">
                          Complaint:
                        </span>{" "}
                        {item.chief_complaint}
                      </p>
                      <p className="text-[11px] text-[#577877]">
                        Requested: {formatQueueTime(item.created_at, doctorTimeZone)}
                      </p>
                    </div>

                    <button
                      type="button"
                      disabled={claimingTicketId === item.ticket_id}
                      onClick={() => handleClaimUrgentCare(item.ticket_id)}
                      className="bg-[#185A4D] hover:bg-[#12443A] disabled:opacity-60 text-white px-4 py-2 rounded-xl font-bold text-xs shadow-xs transition flex items-center justify-center gap-1.5 shrink-0 cursor-pointer"
                    >
                      <span className="material-symbols-outlined text-base">
                        videocam
                      </span>
                      <span>
                        {claimingTicketId === item.ticket_id
                          ? "Claiming…"
                          : "Claim & Start Video Consult"}
                      </span>
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {/* Compact KPI Cards */}
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-3.5 sm:gap-4">
          {kpiCards.map(({ label, value, hint, icon }) => (
            <div
              key={label}
              className="care-card px-4 py-3.5 rounded-2xl bg-white border border-[#577877]/15 flex items-center justify-between gap-3"
            >
              <div className="min-w-0">
                <p className="text-xs font-semibold text-[#577877] truncate">
                  {label}
                </p>
                <p className="text-2xl font-bold text-[#162623] leading-tight mt-0.5 tabular-nums">
                  {value}
                </p>
                <p className="text-[11px] text-[#577877]/85 truncate mt-0.5">
                  {hint}
                </p>
              </div>
              <div className="w-9 h-9 rounded-xl bg-[#EEF6F3] text-[#25836F] flex items-center justify-center shrink-0 overflow-hidden select-none">
                <span className="material-symbols-outlined text-lg leading-none">
                  {icon}
                </span>
              </div>
            </div>
          ))}
        </div>

        {/* Recent Consultation Schedule */}
        <div className="care-card p-4 sm:p-5 rounded-2xl bg-white border border-[#577877]/15 space-y-3.5">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#577877]/15 pb-3">
            <div>
              <h2 className="font-bold text-base text-[#162623]">
                Recent Consultation Schedule
              </h2>
              <p className="text-[11px] text-[#577877]">
                Showing latest {Math.min(recentAppointments.length, 5)} of{" "}
                {appointments.length} appointments ({tzShortLabel})
              </p>
            </div>
            <button
              type="button"
              onClick={() => onNavigate("doctor-appointments")}
              className="text-xs font-bold text-[#25836F] hover:underline cursor-pointer shrink-0"
            >
              View All Appointments →
            </button>
          </div>

          {expiredCheckedInCount > 0 && (
            <div className="px-3.5 py-2 rounded-xl bg-sky-50 border border-sky-200 text-sky-900 text-xs flex flex-wrap items-center justify-between gap-2">
              <span className="flex items-center gap-2">
                <span className="material-symbols-outlined text-base text-sky-700 shrink-0">
                  info
                </span>
                <span>
                  {expiredCheckedInCount} past checked-in{" "}
                  {expiredCheckedInCount === 1 ? "encounter has" : "encounters have"}{" "}
                  ended without completion and await clinical review.
                </span>
              </span>
              <button
                type="button"
                onClick={() => onNavigate("doctor-appointments")}
                className="font-bold text-sky-800 hover:underline cursor-pointer shrink-0"
              >
                Review
              </button>
            </div>
          )}

          {appointmentsError ? (
            <div className="p-4 rounded-xl bg-red-50 border border-red-200 text-red-700 text-xs flex items-center justify-between gap-3">
              <span>{appointmentsError}</span>
              <button
                type="button"
                onClick={loadDashboard}
                className="font-bold underline cursor-pointer shrink-0"
              >
                Retry
              </button>
            </div>
          ) : recentAppointments.length === 0 ? (
            <div className="py-8 px-4 text-center space-y-2">
              <span className="material-symbols-outlined text-3xl text-[#577877]/60">
                calendar_today
              </span>
              <p className="text-sm font-semibold text-[#162623]">
                No consultations scheduled yet
              </p>
              <p className="text-xs text-[#577877] max-w-sm mx-auto">
                Publish consultation slots to make your schedule available to
                patients.
              </p>
              <button
                type="button"
                onClick={() => onNavigate("doctor-availability")}
                className="mt-1 inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-[#25836F] hover:bg-[#1E6B5A] text-white text-xs font-bold transition cursor-pointer"
              >
                <span className="material-symbols-outlined text-base">
                  schedule
                </span>
                Manage Availability
              </button>
            </div>
          ) : (
            <div className="space-y-2">
              {recentAppointments.map((item, idx) => {
                const displayRef = item.id
                  ? `KC-APT-${String(item.id).slice(-6).toUpperCase()}`
                  : "ID unavailable";
                const patientName = item.patient_name || "Patient";
                const visitType = formatVisitType(item.type);
                const sessionEnded = isAppointmentSessionEnded(item);
                const aptLabel = formatAppointmentStatusLabel(item.status, {
                  isSessionEnded: sessionEnded,
                });
                const paySource = item.raw_payment_status || item.payment_status;
                const payLabel = formatPaymentStatusLabel(paySource);

                return (
                  <div
                    key={`${item.id || "apt"}-${idx}`}
                    className="px-3.5 py-2.5 rounded-xl border border-[#577877]/15 bg-[#F0F5F7]/40 hover:bg-[#F0F5F7] transition grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)_minmax(0,1.35fr)_auto] gap-x-4 gap-y-2 items-start xl:items-center text-xs overflow-hidden"
                  >
                    <div className="min-w-0">
                      <span className="block font-mono text-[#577877] text-[11px] truncate">
                        {displayRef}
                      </span>
                      <span className="block font-bold text-[#162623] text-sm truncate">
                        {patientName}
                      </span>
                    </div>

                    <div className="min-w-0 sm:text-right xl:text-left">
                      <p className="text-[#25836F] font-semibold truncate">
                        {visitType}
                      </p>
                    </div>

                    <div className="min-w-0">
                      <p className="text-[#577877] flex items-center gap-1.5 min-w-0">
                        <span className="material-symbols-outlined text-sm text-[#577877]/80 shrink-0">
                          event
                        </span>
                        <span className="truncate">
                          {formatAptDate(item.starts_at, item.timezone || doctorTimeZone)}
                        </span>
                      </p>
                    </div>

                    <div className="flex flex-wrap items-center sm:justify-end gap-1.5 min-w-0">
                      <span
                        title={
                          String(item.status || "").toLowerCase() === "checked_in" &&
                          sessionEnded
                            ? "Consultation window ended without completion. Review in Appointments."
                            : `Appointment status: ${aptLabel}`
                        }
                        className={`px-2.5 py-0.5 rounded-full font-semibold text-[11px] whitespace-nowrap ${getAppointmentStatusClasses(item.status, sessionEnded)}`}
                      >
                        {aptLabel}
                      </span>
                      <span
                        title={`Payment status: ${payLabel}`}
                        className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md font-semibold text-[11px] whitespace-nowrap ${getPaymentStatusClasses(paySource)}`}
                      >
                        <span className="material-symbols-outlined text-[12px]">
                          payments
                        </span>
                        {payLabel}
                      </span>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        {/* Quick Clinical Actions Grid */}
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3.5 sm:gap-4 items-stretch">
          {quickActions.map((action) => (
            <button
              key={action.target}
              type="button"
              onClick={() => onNavigate(action.target)}
              className="care-card p-4 text-left rounded-2xl bg-white border border-[#577877]/15 hover:border-[#25836F] transition-all group cursor-pointer flex flex-col h-full w-full"
            >
              <div className="w-9 h-9 rounded-xl bg-[#EEF6F3] text-[#25836F] group-hover:bg-[#25836F] group-hover:text-white flex items-center justify-center transition-colors mb-2.5 shrink-0 overflow-hidden select-none">
                <span className="material-symbols-outlined text-lg leading-none">
                  {action.icon}
                </span>
              </div>
              <h3 className="font-bold text-sm text-[#162623] group-hover:text-[#25836F] transition-colors leading-snug">
                {action.title}
              </h3>
              <p className="text-xs text-[#577877] mt-1 leading-relaxed">
                {action.description}
              </p>
            </button>
          ))}
        </div>

        {/* Compact Clinical Practice Banner (Verified Backend Metrics Only) */}
        <div className="rounded-2xl bg-gradient-to-r from-[#185A4D] via-[#1F6E5E] to-[#25836F] text-white px-5 py-4 sm:px-6 sm:py-4.5 shadow-xs flex flex-col md:flex-row md:items-center justify-between gap-4">
          <div className="space-y-1 text-center md:text-left min-w-0">
            <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full bg-white/15 text-white text-[10px] font-semibold tracking-wider uppercase">
              <span className="w-1.5 h-1.5 rounded-full bg-[#20C7A7]" />
              Kaizen Care Clinician Network
            </span>
            <h3 className="text-base sm:text-lg font-bold text-white leading-snug">
              Encrypted Teleconsultation Workspace
            </h3>
            <p className="text-xs text-[#F0F5F7]/85 max-w-xl">
              Manage live video consultations, digital clinical notes, and
              patient follow-ups from one dashboard.
            </p>
          </div>

          <div className="flex items-center justify-center gap-6 text-center shrink-0 border-t md:border-t-0 md:border-l border-white/20 pt-3 md:pt-0 md:pl-6">
            <div>
              <p className="text-base sm:text-lg font-bold text-white">
                {hasRating ? `${dashboard.avg_rating.toFixed(1)} ★` : "—"}
              </p>
              <p className="text-[11px] text-[#F0F5F7]/85">
                {hasRating
                  ? `Patient Rating${dashboard?.ratings_count ? ` (${dashboard.ratings_count})` : ""}`
                  : "No ratings yet"}
              </p>
            </div>
            <div>
              <p className="text-base sm:text-lg font-bold text-white">
                {hasOnTimeRate ? `${dashboard.on_time_rate.toFixed(1)}%` : "—"}
              </p>
              <p className="text-[11px] text-[#F0F5F7]/85">
                {hasOnTimeRate ? "On-Time Visits" : "No timing data yet"}
              </p>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
