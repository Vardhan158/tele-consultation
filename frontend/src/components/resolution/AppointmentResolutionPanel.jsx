import { useCallback, useEffect, useRef, useState } from "react";
import { patientApi, resolutionApi } from "../../lib/api";
import {
  formatAppointmentStatusLabel,
  formatCurrencyAmount,
  formatResolutionStatusLabel,
} from "../../lib/formatters";
import { getAppointmentStatusBadgeClasses } from "../../lib/appointmentRules";

export default function AppointmentResolutionPanel({
  appointmentId,
  initialMode = "overview",
  onClose,
  onResolved,
}) {
  const [mode, setMode] = useState(initialMode); // overview | refund | reschedule | report
  const [loading, setLoading] = useState(true);
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  // Refund state
  const [quote, setQuote] = useState(null);
  const [quoteLoading, setQuoteLoading] = useState(false);
  const [refundReason, setRefundReason] = useState("");
  const [submitting, setSubmitting] = useState(false);

  // Reschedule transfer state
  const [altDoctors, setAltDoctors] = useState([]);
  const [selectedDoctorId, setSelectedDoctorId] = useState("");
  const [useAlternateDoctor, setUseAlternateDoctor] = useState(false);
  const [altConsent, setAltConsent] = useState(false);
  const [slots, setSlots] = useState([]);
  const [slotsLoading, setSlotsLoading] = useState(false);
  const [selectedSlotId, setSelectedSlotId] = useState("");
  const [rescheduleReason, setRescheduleReason] = useState(
    "Rescheduling missed consultation",
  );

  // Report issue state
  const [issueType, setIssueType] = useState("technical_failure");
  const [issueDesc, setIssueDesc] = useState("");

  const quoteRequestedRef = useRef(false);

  const loadDetail = useCallback(async () => {
    if (!appointmentId) return;
    setLoading(true);
    setError("");
    try {
      const res = await resolutionApi.getAppointmentResolution(appointmentId);
      setData(res);
    } catch (err) {
      setError(err.message || "Unable to load resolution details.");
    } finally {
      setLoading(false);
    }
  }, [appointmentId]);

  useEffect(() => {
    quoteRequestedRef.current = false;
    loadDetail();
  }, [loadDetail]);

  const loadQuote = useCallback(async () => {
    setQuoteLoading(true);
    setError("");
    try {
      const q = await resolutionApi.getRefundQuote(appointmentId, {});
      setQuote(q);
    } catch (err) {
      setError(err.message || "Unable to calculate refund quotation.");
    } finally {
      setQuoteLoading(false);
    }
  }, [appointmentId]);

  const loadAlternateDoctorsAndSlots = useCallback(
    async (targetDocId = null) => {
      setSlotsLoading(true);
      setError("");
      try {
        const altList = await resolutionApi.listAlternateDoctors(appointmentId);
        setAltDoctors(Array.isArray(altList) ? altList : []);
        const docId =
          targetDocId ||
          (useAlternateDoctor && selectedDoctorId ? selectedDoctorId : null) ||
          data?.doctor_id ||
          altList?.[0]?.id;
        if (docId) {
          const av = await patientApi.doctorAvailability(docId);
          setSlots(Array.isArray(av) ? av : []);
        } else {
          setSlots([]);
        }
      } catch (err) {
        setError(err.message || "Unable to load available slots.");
      } finally {
        setSlotsLoading(false);
      }
    },
    [appointmentId, data, selectedDoctorId, useAlternateDoctor],
  );

  useEffect(() => {
    if (mode === "refund" && data && !quote && !quoteRequestedRef.current) {
      quoteRequestedRef.current = true;
      loadQuote();
    }
    if (mode === "reschedule" && data) {
      loadAlternateDoctorsAndSlots(
        useAlternateDoctor ? selectedDoctorId : null,
      );
    }
  }, [
    mode,
    data,
    quote,
    loadQuote,
    loadAlternateDoctorsAndSlots,
    useAlternateDoctor,
    selectedDoctorId,
  ]);

  const handleSubmitRefund = async (e) => {
    e.preventDefault();
    if (refundReason.trim().length < 3) {
      setError("Please enter a brief reason (at least 3 characters).");
      return;
    }
    setSubmitting(true);
    setError("");
    try {
      const idempKey = `rfd-${appointmentId}-${Date.now()}`;
      const res = await resolutionApi.requestRefund(
        appointmentId,
        {
          reason: refundReason.trim(),
          reason_code: quote?.reason_code,
        },
        idempKey,
      );
      setNotice(
        `Refund request submitted (${res?.refund?.status || "Pending Approval"}).`,
      );
      await loadDetail();
      setMode("overview");
      if (onResolved) onResolved();
    } catch (err) {
      setError(err.message || "Could not submit refund request.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleSubmitReschedule = async (e) => {
    e.preventDefault();
    if (!selectedSlotId) {
      setError("Please choose an available time slot.");
      return;
    }
    if (useAlternateDoctor && (!selectedDoctorId || !altConsent)) {
      setError(
        "Please select an alternate doctor and confirm consent for reassignment.",
      );
      return;
    }
    const chosenSlot = slots.find((s) => String(s.id) === String(selectedSlotId));
    setSubmitting(true);
    setError("");
    try {
      const idempKey = `rsch-${appointmentId}-${Date.now()}`;
      const res = await resolutionApi.rescheduleWithTransfer(
        appointmentId,
        {
          slot_id: String(selectedSlotId),
          starts_at: chosenSlot?.starts_at,
          alternate_doctor_id: useAlternateDoctor ? selectedDoctorId : null,
          patient_consent_alternate_doctor: useAlternateDoctor ? altConsent : false,
          reason: rescheduleReason.trim() || "Rescheduling missed consultation",
        },
        idempKey,
      );
      setNotice(
        `Rescheduled to appointment #${res.replacement_appointment_id}. Payment transferred: ${formatCurrencyAmount(res.payment_transferred_paise || 0)}.`,
      );
      await loadDetail();
      setMode("overview");
      if (onResolved) onResolved();
    } catch (err) {
      setError(err.message || "Could not reschedule appointment.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleSubmitIssue = async (e) => {
    e.preventDefault();
    if (issueDesc.trim().length < 5) {
      setError("Please describe the issue (at least 5 characters).");
      return;
    }
    setSubmitting(true);
    setError("");
    try {
      await resolutionApi.patientReportIssue(appointmentId, {
        issue_type: issueType,
        description: issueDesc.trim(),
      });
      setNotice("Issue submitted for review.");
      setIssueDesc("");
      await loadDetail();
      setMode("overview");
      if (onResolved) onResolved();
    } catch (err) {
      setError(err.message || "Could not submit issue report.");
    } finally {
      setSubmitting(false);
    }
  };

  const actions = new Set(data?.available_actions || []);
  const selectedAltDoc = altDoctors.find(
    (d) => String(d.id) === String(selectedDoctorId),
  );
  const origPaidPaise = Number(data?.payment?.amount_paise || 0);
  const feeDiffPaise =
    useAlternateDoctor && selectedAltDoc
      ? Number(selectedAltDoc.total_payable_paise || 0) - origPaidPaise
      : 0;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-3 sm:p-6"
      role="dialog"
      aria-modal="true"
      aria-label="Appointment Resolution"
    >
      <div className="w-full max-w-2xl max-h-[92vh] overflow-y-auto rounded-2xl bg-white shadow-2xl border border-slate-200">
        {/* Header */}
        <div className="sticky top-0 z-10 flex items-center justify-between gap-3 border-b border-slate-200 bg-white px-5 py-4">
          <div>
            <h3 className="text-base font-bold text-[#123C40]">
              Appointment Resolution
            </h3>
            <p className="text-xs text-[#577877]">
              Booking #{String(appointmentId).slice(0, 12)}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-semibold text-slate-600 hover:bg-slate-50 cursor-pointer"
          >
            Close
          </button>
        </div>

        {/* Mode Tabs */}
        <div className="flex flex-wrap gap-2 border-b border-slate-100 bg-slate-50 px-5 py-2.5 text-xs">
          {[
            { id: "overview", label: "Summary & Timeline" },
            ...(actions.has("request_refund")
              ? [{ id: "refund", label: "Request Refund" }]
              : []),
            ...(actions.has("reschedule_transfer")
              ? [{ id: "reschedule", label: "Reschedule & Transfer" }]
              : []),
            ...(actions.has("report_issue")
              ? [{ id: "report", label: "Report Issue" }]
              : []),
          ].map((tab) => (
            <button
              key={tab.id}
              type="button"
              onClick={() => {
                setError("");
                setMode(tab.id);
              }}
              className={`rounded-lg px-3 py-1.5 font-semibold cursor-pointer ${
                mode === tab.id
                  ? "bg-[#25836F] text-white"
                  : "bg-white text-slate-700 border border-slate-200 hover:bg-slate-100"
              }`}
            >
              {tab.label}
            </button>
          ))}
        </div>

        <div className="p-5 space-y-4">
          {notice && (
            <div className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs font-semibold text-emerald-800">
              {notice}
            </div>
          )}
          {error && (
            <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-2.5 text-xs font-semibold text-rose-700">
              {error}
            </div>
          )}

          {loading ? (
            <div className="py-8 text-center text-xs text-slate-500">
              Loading appointment resolution details...
            </div>
          ) : !data ? null : mode === "overview" ? (
            <div className="space-y-4 text-xs">
              <div className="flex flex-wrap items-center gap-2">
                <span
                  className={`rounded-full px-2.5 py-0.5 font-bold text-[11px] ${getAppointmentStatusBadgeClasses(data.status)}`}
                >
                  {formatAppointmentStatusLabel(data.status)}
                </span>
                {data.resolution_status && data.resolution_status !== "none" && (
                  <span className="rounded-full bg-amber-50 border border-amber-200 px-2.5 py-0.5 font-semibold text-[11px] text-amber-800">
                    {formatResolutionStatusLabel(data.resolution_status)}
                  </span>
                )}
                {data.payment_transferred_to_appointment_id && (
                  <span className="rounded-full bg-indigo-50 border border-indigo-200 px-2.5 py-0.5 font-semibold text-[11px] text-indigo-700">
                    Payment Transferred → #{String(data.payment_transferred_to_appointment_id).slice(0, 10)}
                  </span>
                )}
                {data.payment_transferred_from_appointment_id && (
                  <span className="rounded-full bg-emerald-50 border border-emerald-200 px-2.5 py-0.5 font-semibold text-[11px] text-emerald-700">
                    Payment Carried Over ← #{String(data.payment_transferred_from_appointment_id).slice(0, 10)}
                  </span>
                )}
              </div>

              {data.resolution_reason && (
                <p className="rounded-xl border border-slate-200 bg-slate-50 p-3 text-slate-700">
                  {data.resolution_reason}
                </p>
              )}

              {/* Attendance Summary */}
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div className="rounded-xl border border-slate-200 p-3">
                  <div className="font-bold text-[#123C40] mb-1">
                    Patient Attendance
                  </div>
                  <div className="text-slate-600">
                    {data.patient_attendance?.attended
                      ? `Joined${data.patient_attendance?.joined_at ? ` · ${new Date(data.patient_attendance.joined_at).toLocaleString()}` : ""}`
                      : "No join event recorded"}
                  </div>
                </div>
                <div className="rounded-xl border border-slate-200 p-3">
                  <div className="font-bold text-[#123C40] mb-1">
                    Doctor Attendance
                  </div>
                  <div className="text-slate-600">
                    {data.doctor_attendance?.attended
                      ? `Joined${data.doctor_attendance?.joined_at ? ` · ${new Date(data.doctor_attendance.joined_at).toLocaleString()}` : ""}`
                      : "No join event recorded"}
                  </div>
                </div>
              </div>

              {/* Payment & Policy Snapshot */}
              {data.payment && (
                <div className="rounded-xl border border-slate-200 p-3 space-y-1">
                  <div className="font-bold text-[#123C40]">
                    Payment &amp; Policy Snapshot (v{data.policy_disclosure?.policy_version ?? 1})
                  </div>
                  <div className="flex justify-between text-slate-600">
                    <span>Captured Amount</span>
                    <strong className="text-slate-900">
                      {formatCurrencyAmount(data.payment.amount_paise, data.payment.currency)}
                    </strong>
                  </div>
                  <div className="flex justify-between text-slate-600">
                    <span>Refunded Amount</span>
                    <strong className="text-slate-900">
                      {formatCurrencyAmount(data.payment.refunded_amount_paise || 0, data.payment.currency)}
                    </strong>
                  </div>
                  <div className="flex justify-between text-slate-600">
                    <span>Reserved / Pending Refund</span>
                    <strong className="text-slate-900">
                      {formatCurrencyAmount(data.payment.refund_reserved_paise || 0, data.payment.currency)}
                    </strong>
                  </div>
                </div>
              )}

              {/* Refund Records & Acknowledgement Download */}
              {Array.isArray(data.refunds) && data.refunds.length > 0 && (
                <div className="space-y-2">
                  <div className="font-bold text-[#123C40]">Refund History</div>
                  {data.refunds.map((r) => (
                    <div
                      key={r.id}
                      className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 p-3"
                    >
                      <div>
                        <div className="font-semibold text-slate-900">
                          {formatCurrencyAmount(r.amount_paise, r.currency)} · {r.status}
                        </div>
                        <div className="text-[11px] text-slate-500">
                          Ref: {r.provider_refund_id || "Pending settlement"} · Policy v{r.policy_version || 1}
                        </div>
                      </div>
                      <a
                        href={resolutionApi.downloadRefundAcknowledgementUrl(r.id)}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="rounded-lg border border-[#25836F]/30 px-2.5 py-1 text-[11px] font-semibold text-[#25836F] hover:bg-[#F4FAF8]"
                      >
                        Download Acknowledgement
                      </a>
                    </div>
                  ))}
                </div>
              )}

              {/* Timeline */}
              {Array.isArray(data.timeline) && data.timeline.length > 0 && (
                <div className="space-y-1.5">
                  <div className="font-bold text-[#123C40]">Status Timeline</div>
                  <div className="space-y-1.5 border-l-2 border-[#25836F]/25 pl-3">
                    {data.timeline.map((ev, i) => (
                      <div key={i} className="text-[11px] text-slate-600">
                        <strong className="text-slate-800">
                          {formatAppointmentStatusLabel(ev.to_status)}
                        </strong>{" "}
                        {ev.reason ? `— ${ev.reason}` : ""}{" "}
                        <span className="text-slate-400">
                          ({ev.created_at ? new Date(ev.created_at).toLocaleString() : ""})
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          ) : mode === "refund" ? (
            <form onSubmit={handleSubmitRefund} className="space-y-4 text-xs">
              {quoteLoading ? (
                <div className="py-6 text-center text-slate-500">
                  Calculating authoritative refund quotation...
                </div>
              ) : quote ? (
                <div className="rounded-xl border border-[#25836F]/25 bg-[#F4FAF8] p-4 space-y-1.5">
                  <div className="flex items-center justify-between">
                    <span className="font-bold text-[#123C40]">
                      Policy Refund Quotation (v{quote.policy_version})
                    </span>
                    <span className="rounded-full bg-white border border-slate-200 px-2 py-0.5 text-[10px] font-semibold text-slate-700">
                      {quote.reason_code}
                    </span>
                  </div>
                  <p className="text-slate-600">{quote.explanation}</p>
                  <div className="border-t border-[#25836F]/15 pt-2 space-y-1">
                    <div className="flex justify-between">
                      <span>Consultation Fee Refund ({quote.consultation_fee_refund_pct}%)</span>
                      <strong>{formatCurrencyAmount(quote.consultation_fee_refund_paise, quote.currency)}</strong>
                    </div>
                    <div className="flex justify-between">
                      <span>Platform Fee Refund ({quote.platform_fee_refund_pct}%)</span>
                      <strong>{formatCurrencyAmount(quote.platform_fee_refund_paise, quote.currency)}</strong>
                    </div>
                    <div className="flex justify-between text-slate-500">
                      <span>Gateway / Processing Deduction</span>
                      <span>
                        -{formatCurrencyAmount((quote.gateway_fee_deduction_paise || 0) + (quote.processing_fee_deduction_paise || 0), quote.currency)}
                      </span>
                    </div>
                    <div className="flex justify-between border-t border-[#25836F]/15 pt-1.5 text-sm font-bold text-[#25836F]">
                      <span>Estimated Refund Amount</span>
                      <span>{formatCurrencyAmount(quote.refundable_amount_paise, quote.currency)}</span>
                    </div>
                  </div>
                  {quote.requires_manual_review && (
                    <p className="rounded-lg bg-amber-50 border border-amber-200 px-2.5 py-1.5 text-[11px] text-amber-800">
                      Manual finance review required: {quote.manual_review_reason}
                    </p>
                  )}
                </div>
              ) : null}

              <div>
                <label className="block font-semibold text-slate-700 mb-1">
                  Reason for refund request
                </label>
                <textarea
                  rows={3}
                  value={refundReason}
                  onChange={(e) => setRefundReason(e.target.value)}
                  placeholder="Briefly describe why you are requesting a refund..."
                  className="w-full rounded-xl border border-slate-200 p-2.5 text-xs focus:border-[#25836F] focus:outline-none"
                  required
                />
              </div>

              <button
                type="submit"
                disabled={submitting || !quote?.eligible}
                className="w-full rounded-xl bg-[#25836F] py-2.5 text-xs font-bold text-white hover:bg-[#1d6e5d] disabled:opacity-40 cursor-pointer"
              >
                {submitting ? "Submitting Refund Request..." : "Confirm & Submit Refund Request"}
              </button>
            </form>
          ) : mode === "reschedule" ? (
            <form onSubmit={handleSubmitReschedule} className="space-y-4 text-xs">
              <div className="rounded-xl border border-slate-200 bg-slate-50 p-3 text-slate-700">
                Your existing payment of{" "}
                <strong>
                  {formatCurrencyAmount(origPaidPaise, data?.payment?.currency)}
                </strong>{" "}
                will transfer to the replacement slot with no double charge.
              </div>

              <label className="flex items-center gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={useAlternateDoctor}
                  onChange={(e) => {
                    setUseAlternateDoctor(e.target.checked);
                    setSelectedSlotId("");
                    setAltConsent(false);
                  }}
                />
                <span className="font-semibold text-slate-700">
                  Choose an alternate approved doctor (requires explicit consent)
                </span>
              </label>

              {useAlternateDoctor && (
                <div className="space-y-2 rounded-xl border border-slate-200 p-3">
                  <select
                    value={selectedDoctorId}
                    onChange={(e) => {
                      setSelectedDoctorId(e.target.value);
                      setSelectedSlotId("");
                    }}
                    className="w-full rounded-lg border border-slate-200 p-2 text-xs"
                  >
                    <option value="">Select alternate doctor...</option>
                    {altDoctors.map((d) => (
                      <option key={d.id} value={d.id}>
                        {d.full_name} — {d.specialty} ({formatCurrencyAmount(d.total_payable_paise, d.currency)})
                      </option>
                    ))}
                  </select>
                  {selectedAltDoc && (
                    <div className="text-[11px] text-slate-600">
                      Fee difference:{" "}
                      <strong className={feeDiffPaise > 0 ? "text-amber-700" : "text-emerald-700"}>
                        {feeDiffPaise === 0
                          ? "₹0.00 (no extra fee)"
                          : feeDiffPaise > 0
                            ? `+${formatCurrencyAmount(feeDiffPaise, selectedAltDoc.currency)} balance payable`
                            : `${formatCurrencyAmount(Math.abs(feeDiffPaise), selectedAltDoc.currency)} credit`}
                      </strong>
                    </div>
                  )}
                  <label className="flex items-start gap-2 cursor-pointer text-[11px]">
                    <input
                      type="checkbox"
                      checked={altConsent}
                      onChange={(e) => setAltConsent(e.target.checked)}
                      className="mt-0.5"
                    />
                    <span>
                      I explicitly consent to transferring my consultation to this alternate clinician.
                    </span>
                  </label>
                </div>
              )}

              <div>
                <label className="block font-semibold text-slate-700 mb-1">
                  Select New Available Slot
                </label>
                {slotsLoading ? (
                  <p className="text-slate-500 py-2">Loading slots...</p>
                ) : slots.length === 0 ? (
                  <p className="text-slate-500 py-2">No open slots currently available.</p>
                ) : (
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 max-h-44 overflow-y-auto">
                    {slots.map((s) => (
                      <button
                        key={s.id}
                        type="button"
                        onClick={() => setSelectedSlotId(String(s.id))}
                        className={`rounded-lg border p-2 text-left cursor-pointer ${
                          String(selectedSlotId) === String(s.id)
                            ? "border-[#25836F] bg-[#F4FAF8] font-bold text-[#123C40]"
                            : "border-slate-200 hover:bg-slate-50"
                        }`}
                      >
                        {new Date(s.starts_at).toLocaleString()}
                      </button>
                    ))}
                  </div>
                )}
              </div>

              <input
                type="text"
                value={rescheduleReason}
                onChange={(e) => setRescheduleReason(e.target.value)}
                placeholder="Reason for rescheduling"
                className="w-full rounded-xl border border-slate-200 p-2.5 text-xs"
              />

              <button
                type="submit"
                disabled={submitting || !selectedSlotId}
                className="w-full rounded-xl bg-[#25836F] py-2.5 text-xs font-bold text-white hover:bg-[#1d6e5d] disabled:opacity-40 cursor-pointer"
              >
                {submitting ? "Transferring & Rescheduling..." : "Confirm Reschedule & Transfer Payment"}
              </button>
            </form>
          ) : (
            <form onSubmit={handleSubmitIssue} className="space-y-4 text-xs">
              <div>
                <label className="block font-semibold text-slate-700 mb-1">
                  Issue Type
                </label>
                <select
                  value={issueType}
                  onChange={(e) => setIssueType(e.target.value)}
                  className="w-full rounded-xl border border-slate-200 p-2.5 text-xs"
                >
                  <option value="technical_failure">Technical failure (audio/video/connection)</option>
                  <option value="doctor_no_show">Doctor did not join</option>
                </select>
              </div>
              <div>
                <label className="block font-semibold text-slate-700 mb-1">
                  Description
                </label>
                <textarea
                  rows={3}
                  value={issueDesc}
                  onChange={(e) => setIssueDesc(e.target.value)}
                  placeholder="Describe what happened during your scheduled slot..."
                  className="w-full rounded-xl border border-slate-200 p-2.5 text-xs"
                  required
                />
              </div>
              <button
                type="submit"
                disabled={submitting}
                className="w-full rounded-xl bg-[#25836F] py-2.5 text-xs font-bold text-white hover:bg-[#1d6e5d] disabled:opacity-40 cursor-pointer"
              >
                {submitting ? "Submitting..." : "Submit Issue Report"}
              </button>
            </form>
          )}
        </div>
      </div>
    </div>
  );
}
