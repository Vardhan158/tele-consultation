import { useEffect, useState } from "react";
import {
  clinicalApi,
  notificationApi,
  patientApi,
  paymentApi,
  recordsApi,
  supportApi,
} from "../../lib/api";
import { appointmentCategory } from "../../lib/appointmentRules";
import EmergencyModal from "../common/EmergencyModal";
import { Shimmer, SkeletonCard, SkeletonWidget } from "../common/LoadingSystem";

export default function DashboardScreen({ onNavigate }) {
  const [data, setData] = useState(null);
  const [state, setState] = useState("loading");
  const [selectedRecord, setSelectedRecord] = useState(null);
  const [tasks, setTasks] = useState([]);
  const [emergencyModalOpen, setEmergencyModalOpen] = useState(false);

  useEffect(() => {
    Promise.all([
      patientApi.profile().catch(() => ({})),
      patientApi.appointments().catch(() => []),
      recordsApi.list().catch(() => []),
      clinicalApi.summaries().catch(() => []),
      clinicalApi.prescriptions().catch(() => []),
      notificationApi.list().catch(() => []),
      supportApi.followUp().catch(() => []),
      paymentApi.list().catch(() => []),
    ])
      .then(
        ([
          profile,
          appointments,
          documents,
          summaries,
          prescriptions,
          notifications,
          followUp,
          payments,
        ]) => {
          const followUpTasks =
            Array.isArray(followUp) && followUp.length > 0
              ? followUp.map((item) => ({
                  id: item.id,
                  title: item.advice || item.title,
                  meta: item.status || "",
                  done: item.status === "completed" || Boolean(item.done),
                }))
              : [];
          setTasks(followUpTasks);
          setData({
            profile,
            appointments: Array.isArray(appointments) ? appointments : [],
            documents: Array.isArray(documents) ? documents : [],
            summaries: Array.isArray(summaries) ? summaries : [],
            prescriptions: Array.isArray(prescriptions) ? prescriptions : [],
            notifications: Array.isArray(notifications) ? notifications : [],
            followUp,
            payments: Array.isArray(payments) ? payments : [],
          });
          setState("ready");
        },
      )
      .catch(() => {
        setState("ready");
      });
  }, []);

  const toggleTask = (id) => {
    setTasks((prev) =>
      prev.map((t) => (t.id === id ? { ...t, done: !t.done } : t)),
    );
  };

  if (state === "loading") {
    return (
      <div className="space-y-6 font-sans">
        <div className="rounded-2xl bg-gradient-to-r from-[#25836F] via-[#1F6E5E] to-[#185A4D] p-6 sm:p-8 space-y-3 shadow-sm">
          <Shimmer className="h-4 w-48 bg-white/20 rounded-md" />
          <Shimmer className="h-8 w-64 bg-white/30 rounded-lg" />
          <Shimmer className="h-4 w-96 bg-white/20 rounded-md" />
        </div>
        <SkeletonWidget count={4} />
        <SkeletonCard count={2} columns={2} />
      </div>
    );
  }

  const {
    profile = {},
    appointments = [],
    documents = [],
    summaries = [],
    prescriptions = [],
    notifications = [],
    payments = [],
  } = data || {};

  const now = new Date();

  const intVal = (v) => {
    const n = parseInt(v, 10);
    return isNaN(n) ? 0 : n;
  };

  // Status formatting helper (PD-02)
  const formatStatus = (rawStr) => {
    if (!rawStr) return "";
    const s = String(rawStr).toLowerCase().replace(/\s+/g, "_");
    const map = {
      checked_in: "Checked In",
      in_progress: "In Progress",
      pending_payment: "Pending Payment",
      confirmed: "Confirmed",
      completed: "Completed",
      cancelled: "Cancelled",
      requested: "Requested",
      scheduled: "Scheduled",
      no_show: "No Show",
    };
    return map[s] || rawStr.charAt(0).toUpperCase() + rawStr.slice(1).replace(/_/g, " ");
  };

  // Doctor name formatting helper (PD-04)
  const formatDoctorName = (rawName) => {
    if (!rawName) return "";
    let clean = String(rawName).trim();
    clean = clean.replace(/^(Dr\.?\s*)+/i, "Dr. ").trim();
    return clean.startsWith("Dr. ") ? clean : `Dr. ${clean}`;
  };

  // Filter active upcoming visits using unified appointmentCategory rule (PD-01, PD-05)
  const upcoming = appointments
    .filter((a) => appointmentCategory(a, now) === "upcoming")
    .sort((a, b) => new Date(a.starts_at || 0) - new Date(b.starts_at || 0));

  const completedAppointments = appointments.filter((a) =>
    ["completed"].includes(String(a.rawStatus || a.status || "").toLowerCase()),
  );

  const nextVisit = upcoming[0];

  const isExpired =
    nextVisit &&
    nextVisit.starts_at &&
    new Date(nextVisit.starts_at).getTime() + (intVal(nextVisit.duration_minutes) || 30) * 60000 < now.getTime();

  const isPendingPayment =
    nextVisit &&
    (nextVisit.status === "pending_payment" ||
      nextVisit.payment_status === "pending" ||
      nextVisit.payment_status === "pending_payment");

  const videoEligible =
    nextVisit &&
    !isExpired &&
    !isPendingPayment &&
    ["confirmed", "checked_in", "in_progress", "rescheduled"].includes(nextVisit.status);

  const doctorFullName = formatDoctorName(
    nextVisit?.doctor?.full_name ||
    nextVisit?.doctor?.name ||
    nextVisit?.doctor_name ||
    "",
  );

  const doctorSpecialty = nextVisit?.doctor?.specialty || "";

  const clinicName = nextVisit?.doctor?.clinic_name || "";

  const tz = nextVisit?.doctor?.timezone || "Asia/Kolkata";
  const visitDateObj = nextVisit?.starts_at
    ? new Date(nextVisit.starts_at)
    : null;
  const visitDateFormatted = visitDateObj
    ? visitDateObj.toLocaleDateString("en-US", {
        timeZone: tz,
        weekday: "short",
        month: "short",
        day: "numeric",
      }) +
      ", " +
      visitDateObj.toLocaleTimeString("en-US", {
        timeZone: tz,
        hour: "numeric",
        minute: "2-digit",
      }) +
      " IST"
    : "";

  const firstName = profile?.full_name ? profile.full_name.split(" ")[0] : "";
  const completedTaskCount = tasks.filter((t) => t.done).length;
  const progressPercent = tasks.length
    ? Math.round((completedTaskCount / tasks.length) * 100)
    : 0;
  const pendingPayments = payments.filter((payment) =>
    ["pending", "failed"].includes(payment.status),
  );

  const activeRxCount = prescriptions.length;
  const rxSubtext =
    activeRxCount > 0
      ? `${prescriptions[0].medication_name || prescriptions[0].title || ""}${prescriptions[0].refills_remaining != null ? ` · ${prescriptions[0].refills_remaining} Refills left` : ""}`
      : "No active prescriptions";

  // Dynamic health plan status validation (PD-06 & Concern 2 fix)
  const confirmedUpcomingCount = upcoming.filter(a => !["pending_payment"].includes(String(a.rawStatus || a.status || "").toLowerCase())).length;
  const pendingUpcomingCount = upcoming.length - confirmedUpcomingCount;

  const allPreviousVisitsCompleted =
    appointments.length > 0 &&
    appointments.every(
      (a) => String(a.rawStatus || a.status || "").toLowerCase() === "completed",
    );

  const healthPlanStatusText =
    upcoming.length > 0
      ? confirmedUpcomingCount > 0
        ? `Your care plan is on schedule with ${confirmedUpcomingCount} confirmed visit${confirmedUpcomingCount === 1 ? "" : "s"}${pendingUpcomingCount > 0 ? ` (${pendingUpcomingCount} pending payment)` : ""}.`
        : `You have ${pendingUpcomingCount} visit${pendingUpcomingCount === 1 ? "" : "s"} awaiting payment completion.`
      : allPreviousVisitsCompleted
        ? "All previous visits completed. Schedule a follow-up anytime."
        : "You have no upcoming appointments.";

  const today = new Date();
  const greeting =
    today.getHours() < 12
      ? "Good morning"
      : today.getHours() < 18
        ? "Good afternoon"
        : "Good evening";
  const todayLabel = today.toLocaleDateString("en-US", {
    timeZone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    weekday: "long",
    month: "long",
    day: "numeric",
    year: "numeric",
  });

  return (
    <div className="space-y-6 font-sans text-[#162623] max-w-full overflow-x-hidden">
      {/* Top Greeting & Date Banner matching Portal Brand System */}
      <div
        title={todayLabel}
        className="rounded-2xl bg-gradient-to-r from-[#25836F] via-[#1F6E5E] to-[#185A4D] text-white px-6 py-5 sm:px-8 sm:py-6 shadow-sm border border-[#185A4D]/30 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4"
      >
        <div className="space-y-1">
          <div className="inline-flex items-center gap-2 text-[11px] font-semibold tracking-wider uppercase text-[#F0F5F7]/85">
            <span className="w-1.5 h-1.5 rounded-full bg-[#A3E2D4]" />
            Personal Health Overview · Patient Dashboard
          </div>
          <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-white">
            {greeting}
            {firstName ? `, ${firstName}` : ""}
          </h1>
          <p className="text-xs sm:text-sm text-[#F0F5F7]/90 max-w-2xl leading-relaxed">
            {todayLabel} · {healthPlanStatusText}
          </p>
        </div>

        <button
          type="button"
          onClick={() => onNavigate("find-doctors")}
          className="px-5 py-2.5 rounded-xl font-semibold text-xs bg-white text-[#185A4D] hover:bg-[#F0F5F7] flex items-center gap-2 shadow-xs transition cursor-pointer shrink-0 self-start sm:self-center"
        >
          <span className="material-symbols-outlined text-base !text-[#185A4D]">
            add_circle
          </span>
          <span>Book New Visit</span>
        </button>
      </div>

      {/* Hero Upcoming Appointment Banner */}
      {nextVisit ? (
        <div className="rounded-2xl bg-white border border-[#577877]/20 p-6 sm:p-8 shadow-[0_4px_20px_-2px_rgba(22,38,35,0.06)] relative overflow-hidden">
          <div className={`absolute right-0 top-0 bottom-0 w-2 ${isPendingPayment ? "bg-amber-500" : "bg-[#25836F]"}`} />
          <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-6">
            <div className="space-y-3 max-w-2xl">
              {isPendingPayment ? (
                <div className="inline-flex items-center gap-2 px-3 py-1 rounded-full bg-amber-50 border border-amber-300 text-xs font-semibold text-amber-800">
                  <span className="w-2 h-2 rounded-full bg-amber-500 animate-pulse" />
                  Action Required · Payment Pending
                </div>
              ) : (
                <div className="inline-flex items-center gap-2 px-3 py-1 rounded-full bg-[#F0F5F7] border border-[#577877]/25 text-xs font-semibold text-[#25836F]">
                  <span className="w-2 h-2 rounded-full bg-emerald-500 animate-ping" />
                  {formatStatus(nextVisit.rawStatus || nextVisit.status)}
                </div>
              )}
              <h2 className="text-xl sm:text-2xl font-bold text-[#162623]">
                {isPendingPayment ? "Complete Payment for Consultation" : (nextVisit.reason || "Consultation")}{" "}
                {doctorFullName && `with ${doctorFullName}`}
              </h2>
              <div className="flex flex-wrap items-center gap-4 text-xs sm:text-sm text-[#577877]">
                <span className="flex items-center gap-1.5 font-semibold text-[#162623]">
                  <span className="material-symbols-outlined !text-[#25836F] text-lg">
                    calendar_today
                  </span>
                  {visitDateFormatted}
                </span>
                <span className="flex items-center gap-1.5">
                  <span className="material-symbols-outlined !text-[#577877] text-lg">
                    stethoscope
                  </span>
                  {doctorSpecialty}
                </span>
                <span className="flex items-center gap-1.5">
                  <span className="material-symbols-outlined !text-[#577877] text-lg">
                    domain
                  </span>
                  {clinicName}
                </span>
              </div>
              <p className="text-xs text-[#577877]">
                {isPendingPayment
                  ? "Payment confirmation is required before this consultation is confirmed."
                  : "Review your appointment details before joining."}
              </p>
            </div>

            <div className="flex flex-col sm:flex-row lg:flex-col gap-3 shrink-0">
              {isExpired ? (
                <div className="p-3 rounded-xl bg-amber-50 border border-amber-200 text-amber-900 text-xs font-semibold text-center">
                  ⚠️ Appointment time has passed.
                </div>
              ) : isPendingPayment ? (
                <button
                  type="button"
                  onClick={() => onNavigate("appointments")}
                  className="rounded-xl bg-amber-700 px-5 py-3 text-xs font-bold text-white shadow hover:bg-amber-800 cursor-pointer flex items-center justify-center gap-2"
                >
                  <span className="material-symbols-outlined text-base !text-white">credit_card</span>
                  <span>Complete Payment {nextVisit.fee ? `(${nextVisit.fee})` : ""}</span>
                </button>
              ) : videoEligible ? (
                <button
                  type="button"
                  onClick={() =>
                    onNavigate("appointments", {
                      view: "waiting-room",
                      appointment: nextVisit,
                    })
                  }
                  className="btn-primary !py-3.5 !px-6 text-sm sm:text-base font-semibold cursor-pointer"
                >
                  <span className="material-symbols-outlined !text-white text-xl">
                    videocam
                  </span>
                  Enter Video Waiting Room
                </button>
              ) : null}

              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={() => onNavigate("appointments")}
                  className="btn-secondary flex-1 text-xs cursor-pointer"
                >
                  Reschedule
                </button>
                <button
                  type="button"
                  onClick={() => onNavigate("appointments")}
                  className="btn-secondary flex-1 text-xs cursor-pointer"
                >
                  View History
                </button>
              </div>
            </div>
          </div>
        </div>
      ) : (
        <div className="care-card p-6 sm:p-8 flex items-center justify-between">
          <div>
            <h2 className="text-xl font-bold text-[#162623]">
              No upcoming appointments
            </h2>
            <p className="text-sm text-[#577877] mt-1">
              Schedule a consultation with an approved clinic specialist.
            </p>
          </div>
          <button
            onClick={() => onNavigate("find-doctors")}
            className="btn-primary"
          >
            Find a Doctor
          </button>
        </div>
      )}

      {/* 4 Primary Stats Metric Cards */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-5">
        <div
          onClick={() => onNavigate("appointments")}
          className="care-card-interactive p-6 space-y-4"
        >
          <div className="flex items-center justify-between">
            <span className="w-12 h-12 rounded-xl bg-[#F0F5F7] flex items-center justify-center">
              <span className="material-symbols-outlined !text-[#25836F] text-2xl">
                calendar_month
              </span>
            </span>
            <span className="text-xs font-semibold px-2.5 py-1 rounded-full bg-[#F0F5F7] text-[#25836F]">
              Scheduled
            </span>
          </div>
          <div>
            <p className="text-3xl font-bold text-[#162623]">
              {upcoming.length}
            </p>
            <p className="text-sm font-medium text-[#162623] mt-1">
              Upcoming Appointments
            </p>
            <p className="text-xs text-[#577877] mt-0.5">
              {completedAppointments.length} completed consultation
              {completedAppointments.length === 1 ? "" : "s"}
            </p>
          </div>
        </div>

        <div
          onClick={() => onNavigate("medical-records")}
          className="care-card-interactive p-6 space-y-4"
        >
          <div className="flex items-center justify-between">
            <span className="w-12 h-12 rounded-xl bg-[#F0F5F7] flex items-center justify-center">
              <span className="material-symbols-outlined !text-[#25836F] text-2xl">
                folder_shared
              </span>
            </span>
            <span className="text-xs font-semibold px-2.5 py-1 rounded-full bg-[#F0F5F7] text-[#25836F]">
              Verified
            </span>
          </div>
          <div>
            <p className="text-3xl font-bold text-[#162623]">
              {documents.length}
            </p>
            <p className="text-sm font-medium text-[#162623] mt-1">
              Medical Records
            </p>
            <p className="text-xs text-[#577877] mt-0.5">
              {documents.length
                ? "Released records available"
                : "No released records"}
            </p>
          </div>
        </div>

        <div
          onClick={() => onNavigate("prescriptions")}
          className="care-card-interactive p-6 space-y-4"
        >
          <div className="flex items-center justify-between">
            <span className="w-12 h-12 rounded-xl bg-[#F0F5F7] flex items-center justify-center">
              <span className="material-symbols-outlined !text-[#25836F] text-2xl">
                medication
              </span>
            </span>
            <span className="text-xs font-semibold px-2.5 py-1 rounded-full bg-[#F0F5F7] text-[#25836F]">
              Active Rx
            </span>
          </div>
          <div>
            <p className="text-3xl font-bold text-[#162623]">{activeRxCount}</p>
            <p className="text-sm font-medium text-[#162623] mt-1">
              Active Prescriptions
            </p>
            <p className="text-xs text-[#577877] mt-0.5">{rxSubtext}</p>
          </div>
        </div>

        <div
          onClick={() => onNavigate("follow-up")}
          className="care-card-interactive p-6 space-y-4"
        >
          <div className="flex items-center justify-between">
            <span className="w-12 h-12 rounded-xl bg-[#F0F5F7] flex items-center justify-center">
              <span className="material-symbols-outlined !text-[#25836F] text-2xl">
                task_alt
              </span>
            </span>
            <span className="text-xs font-semibold px-2.5 py-1 rounded-full bg-[#F0F5F7] text-[#25836F]">
              {tasks.length ? `${progressPercent}%` : "—"}
            </span>
          </div>
          <div>
            <p className="text-3xl font-bold text-[#162623]">
              {completedTaskCount}/{tasks.length}
            </p>
            <p className="text-sm font-medium text-[#162623] mt-1">
              Care Plan Progress
            </p>
            <p className="text-xs text-[#577877] mt-0.5">
              {tasks.length ? "Follow-up tasks" : "No follow-up tasks"}
            </p>
          </div>
        </div>
      </div>

      {/* 2-Column Main Section: Follow-up Plan & Quick Actions */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        {/* Care Plan & Routine Tracker (Col 1 & 2) */}
        <div className="lg:col-span-2 care-card p-6 sm:p-8 space-y-6">
          <div className="flex items-center justify-between">
            <div>
              <span className="text-xs font-semibold uppercase tracking-wider text-[#577877]">
                Care That Connects
              </span>
              <h2 className="text-xl font-bold text-[#162623] mt-0.5">
                Personalized Follow-Up Routine
              </h2>
            </div>
            <button
              type="button"
              onClick={() => onNavigate("follow-up")}
              className="text-xs font-semibold text-[#25836F] hover:underline flex items-center gap-1 cursor-pointer"
            >
              Care Guidance
              <span className="material-symbols-outlined text-sm">
                arrow_forward
              </span>
            </button>
          </div>

          {tasks.length > 0 ? (
            <>
              {/* Progress Meter */}
              <div className="p-4 rounded-xl bg-[#F0F5F7] border border-[#577877]/15 space-y-2">
                <div className="flex items-center justify-between text-xs">
                  <span className="font-semibold text-[#162623]">
                    {tasks[0]?.meta || tasks[0]?.title || "Physician Assigned Care Routine"}
                  </span>
                  <span className="font-bold text-[#25836F]">
                    {completedTaskCount} of {tasks.length} Completed
                  </span>
                </div>
                <div className="w-full h-2.5 bg-white rounded-full overflow-hidden border border-[#577877]/20">
                  <div
                    className="h-full bg-[#25836F] rounded-full transition-all duration-500"
                    style={{ width: `${progressPercent}%` }}
                  />
                </div>
                <p className="text-xs text-[#577877]">
                  Consistent tracking helps your doctor optimize your medication
                  dosage during your visit.
                </p>
              </div>

              {/* Interactive Tasks Checklist */}
              <div className="space-y-3">
                {tasks.map((task) => (
                  <div
                    key={task.id}
                    onClick={() => toggleTask(task.id)}
                    className={`flex items-start gap-3.5 p-3.5 rounded-xl border transition-all cursor-pointer ${
                      task.done
                        ? "bg-white border-[#577877]/15 opacity-80"
                        : "bg-[#F0F5F7]/70 border-[#577877]/30 hover:border-[#25836F]"
                    }`}
                  >
                    <button
                      type="button"
                      className={`mt-0.5 w-5 h-5 rounded-md flex items-center justify-center border transition ${
                        task.done
                          ? "bg-[#25836F] border-[#25836F] text-white"
                          : "bg-white border-[#577877]/40"
                      }`}
                    >
                      {task.done && (
                        <span className="material-symbols-outlined text-xs font-bold">
                          check
                        </span>
                      )}
                    </button>
                    <div className="flex-1 space-y-0.5">
                      <p
                        className={`text-xs font-semibold ${
                          task.done
                            ? "line-through text-[#577877]"
                            : "text-[#162623]"
                        }`}
                      >
                        {task.title}
                      </p>
                    </div>
                  </div>
                ))}
              </div>
            </>
          ) : (
            <div className="p-6 rounded-xl bg-[#F0F5F7]/60 border border-dashed border-[#577877]/25 text-center space-y-2">
              <span className="material-symbols-outlined text-3xl text-[#577877]">
                assignment_turned_in
              </span>
              <h3 className="text-sm font-bold text-[#162623]">
                No Active Care Plan Tasks Assigned
              </h3>
              <p className="text-xs text-[#577877] max-w-md mx-auto">
                Care plan routines and follow-up tasks assigned by your consulting physician will appear here.
              </p>
            </div>
          )}
        </div>

        {/* Quick Actions & Vitals Summary (Col 3) */}
        <div className="care-card p-6 sm:p-8 space-y-6">
          <div>
            <span className="text-xs font-semibold uppercase tracking-wider text-[#577877]">
              Instant Access
            </span>
            <h2 className="text-xl font-bold text-[#162623] mt-0.5">
              Quick Actions
            </h2>
          </div>

          <div className="space-y-2.5">
            {[
              {
                title: "Find a Specialist",
                subtitle: "Browse verified clinic doctors",
                icon: "person_search",
                tab: "find-doctors",
              },
              ...(videoEligible
                ? [
                    {
                      title: "Join Consultation",
                      subtitle: "Open your appointment waiting room",
                      icon: "videocam",
                      tab: "appointments",
                      params: {
                        view: "waiting-room",
                        appointment: nextVisit,
                      },
                    },
                  ]
                : []),
              {
                title: "Upload Health Report",
                subtitle: "PDF, JPG up to 25 MB",
                icon: "upload_file",
                tab: "medical-records",
              },
              {
                title: "Prescriptions & Rx",
                subtitle: "Download active medication slips",
                icon: "prescriptions",
                tab: "prescriptions",
              },
              {
                title: "View Invoices",
                subtitle: "Payment receipts & verification",
                icon: "payments",
                tab: "payments",
              },
            ].map((item) => (
              <button
                key={item.title}
                type="button"
                onClick={() => onNavigate(item.tab, item.params)}
                className="w-full flex items-center justify-between p-3.5 rounded-xl border border-[#577877]/15 hover:border-[#25836F] hover:bg-[#F0F5F7] transition text-left group cursor-pointer"
              >
                <div className="flex items-center gap-3">
                  <span className="w-9 h-9 rounded-lg bg-[#F0F5F7] group-hover:bg-[#25836F] transition flex items-center justify-center">
                    <span className="material-symbols-outlined !text-[#25836F] group-hover:!text-white text-xl transition">
                      {item.icon}
                    </span>
                  </span>
                  <div>
                    <p className="text-xs font-semibold text-[#162623]">
                      {item.title}
                    </p>
                    <p className="text-[11px] text-[#577877]">
                      {item.subtitle}
                    </p>
                  </div>
                </div>
                <span className="material-symbols-outlined !text-[#577877] group-hover:!text-[#25836F] text-lg transition">
                  chevron_right
                </span>
              </button>
            ))}
          </div>

          <button
            type="button"
            onClick={() => onNavigate("payments")}
            className="w-full p-3.5 rounded-xl border border-[#577877]/15 hover:border-[#25836F] hover:bg-[#F0F5F7] transition text-left cursor-pointer"
          >
            <p className="text-xs font-semibold text-[#162623]">
              Pending payments
            </p>
            <p className="text-[11px] text-[#577877] mt-0.5">
              {pendingPayments.length
                ? `${pendingPayments.length} payment${pendingPayments.length === 1 ? "" : "s"} need attention`
                : "No pending payments"}
            </p>
          </button>

          {/* Emergency Info Card with Paramedic Modal Trigger */}
          <div className="p-4 rounded-xl bg-red-50/70 border border-red-200/80 space-y-2.5">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <span className="material-symbols-outlined text-red-600 text-base animate-pulse">
                  emergency
                </span>
                <span className="text-xs font-bold text-red-950 uppercase tracking-wider">
                  Emergency Advisory
                </span>
              </div>
              <span className="text-[10px] font-bold text-red-700 bg-red-100 px-2 py-0.5 rounded-full">
                24/7 Access
              </span>
            </div>
            <p className="text-xs text-red-900/80 leading-relaxed">
              Telehealth is strictly for non-emergencies. For acute respiratory
              distress, severe chest pain, or trauma, access your emergency card
              or call 112 / 108 immediately.
            </p>
            <button
              type="button"
              onClick={() => setEmergencyModalOpen(true)}
              className="w-full mt-1 py-2 px-3 rounded-xl bg-red-600 hover:bg-red-700 text-white font-bold text-xs flex items-center justify-center gap-1.5 shadow-2xs transition cursor-pointer"
            >
              <span className="material-symbols-outlined text-sm">
                medical_services
              </span>
              <span>Open Paramedic Card &amp; Hospital Finder</span>
            </button>
          </div>
        </div>
      </div>

      {/* Bottom 2 Cards: Recent Activity & Notifications */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* Released Health Records & Summaries */}
        <div className="care-card p-6 sm:p-8 space-y-5">
          <div className="flex items-center justify-between">
            <div>
              <span className="text-xs font-semibold uppercase tracking-wider text-[#577877]">
                Clinical Records
              </span>
              <h2 className="text-xl font-bold text-[#162623] mt-0.5">
                Recent Activity &amp; Documents
              </h2>
            </div>
            <button
              type="button"
              onClick={() => onNavigate("medical-records")}
              className="text-xs font-semibold text-[#25836F] hover:underline cursor-pointer"
            >
              All Records →
            </button>
          </div>

          <div className="space-y-3">
            {summaries.slice(0, 1).map((s) => (
              <div
                key={s.id}
                className="flex items-center justify-between p-3.5 rounded-xl border border-[#577877]/15 bg-[#F0F5F7]/40 hover:bg-[#F0F5F7] transition"
              >
                <div className="flex items-center gap-3">
                  <span className="w-10 h-10 rounded-lg bg-[#F0F5F7] flex items-center justify-center">
                    <span className="material-symbols-outlined !text-[#25836F] text-xl">
                      note_alt
                    </span>
                  </span>
                  <div>
                    <p className="text-xs font-semibold text-[#162623] truncate max-w-[220px] sm:max-w-xs">
                      Clinical Encounter Note{" "}
                      {s.doctor_name ? `(${s.doctor_name})` : ""}
                    </p>
                    <p className="text-[11px] text-[#577877]">
                      Released{" "}
                      {new Date(s.released_at).toLocaleDateString([], {
                        month: "short",
                        day: "numeric",
                      })}{" "}
                      · Doctor Summary
                    </p>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => onNavigate("prescriptions")}
                  className="btn-secondary !py-1.5 !px-3 text-xs"
                >
                  Review
                </button>
              </div>
            ))}
            {documents.slice(0, 2).map((doc) => (
              <div
                key={doc.id}
                className="flex items-center justify-between p-3.5 rounded-xl border border-[#577877]/15 hover:bg-[#F0F5F7] transition"
              >
                <div className="flex items-center gap-3">
                  <span className="w-10 h-10 rounded-lg bg-[#F0F5F7] flex items-center justify-center">
                    <span className="material-symbols-outlined !text-[#25836F] text-xl">
                      description
                    </span>
                  </span>
                  <div>
                    <p className="text-xs font-semibold text-[#162623] truncate max-w-[220px] sm:max-w-xs">
                      {doc.file_name}
                    </p>
                    <p className="text-[11px] text-[#577877]">
                      {doc.category} ·{" "}
                      {(doc.size_bytes / (1024 * 1024)).toFixed(1)} MB ·
                      Verified
                    </p>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setSelectedRecord(doc)}
                  className="btn-secondary !py-1.5 !px-3 text-xs cursor-pointer"
                >
                  View
                </button>
              </div>
            ))}
          </div>
        </div>

        {/* Care Updates & Alerts */}
        <div className="care-card p-6 sm:p-8 space-y-5">
          <div className="flex items-center justify-between">
            <div>
              <span className="text-xs font-semibold uppercase tracking-wider text-[#577877]">
                Communications
              </span>
              <h2 className="text-xl font-bold text-[#162623] mt-0.5">
                Care Updates &amp; Alerts
              </h2>
            </div>
            <button
              type="button"
              onClick={() => onNavigate("notifications")}
              className="text-xs font-semibold text-[#25836F] hover:underline cursor-pointer"
            >
              View All →
            </button>
          </div>

          <div className="space-y-3">
            {notifications.slice(0, 3).map((n) => (
              <div
                key={n.id}
                className="p-3.5 rounded-xl border border-[#577877]/15 bg-white space-y-1"
              >
                <div className="flex items-center justify-between">
                  <span className="text-[10px] font-bold uppercase tracking-wider text-[#25836F] px-2 py-0.5 rounded bg-[#F0F5F7]">
                    {n.event_type.replace("_", " ")}
                  </span>
                  <span className="text-[11px] text-[#577877]">
                    {new Date(n.created_at).toLocaleTimeString([], {
                      hour: "2-digit",
                      minute: "2-digit",
                    })}
                  </span>
                </div>
                <p className="text-xs font-semibold text-[#162623] mt-1">
                  {n.subject}
                </p>
                <p className="text-xs text-[#577877] leading-relaxed line-clamp-2">
                  {n.body}
                </p>
              </div>
            ))}
          </div>
        </div>
      </div>

      {/* Authorized Document Preview Modal */}
      {selectedRecord && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-[#162623]/60 backdrop-blur-sm">
          <div className="w-full max-w-xl rounded-2xl bg-white border border-[#577877]/20 p-6 sm:p-8 shadow-2xl space-y-6">
            <div className="flex items-center justify-between pb-4 border-b border-[#577877]/20">
              <div className="flex items-center gap-3">
                <span className="w-10 h-10 rounded-xl bg-[#F0F5F7] flex items-center justify-center">
                  <span className="material-symbols-outlined !text-[#25836F] text-2xl">
                    verified_user
                  </span>
                </span>
                <div>
                  <h3 className="text-base font-bold text-[#162623]">
                    {selectedRecord.file_name}
                  </h3>
                  <p className="text-xs text-[#577877]">
                    Authorized Clinical Record View
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setSelectedRecord(null)}
                className="p-2 rounded-lg text-[#577877] hover:bg-[#F0F5F7] cursor-pointer"
              >
                <span className="material-symbols-outlined text-xl">close</span>
              </button>
            </div>

            <div className="p-4 rounded-xl bg-[#F0F5F7] border border-[#577877]/15 space-y-2 text-xs">
              <div className="flex justify-between">
                <span className="text-[#577877]">Category:</span>
                <span className="font-semibold text-[#162623]">
                  {selectedRecord.category}
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-[#577877]">Released By:</span>
                <span className="font-semibold text-[#162623]">
                  {selectedRecord.released_by || ""}
                </span>
              </div>
            </div>

            <div className="flex justify-end gap-3 pt-2 border-t border-[#577877]/20">
              <button
                type="button"
                onClick={() => setSelectedRecord(null)}
                className="btn-secondary text-xs"
              >
                Close
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Emergency First Responder & Paramedic Modal */}
      <EmergencyModal
        isOpen={emergencyModalOpen}
        onClose={() => setEmergencyModalOpen(false)}
      />
    </div>
  );
}
