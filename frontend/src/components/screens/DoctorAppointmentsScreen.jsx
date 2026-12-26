import { useEffect, useState } from "react";
import { doctorApi, resolutionApi } from "../../lib/api";
import { ButtonLoader, ModalLoader, SkeletonTable } from "../common/LoadingSystem";
import {
  CLINICAL_NOTE_FIELDS,
  emptyClinicalNote,
  parseAmendment,
  parseClinicalNote,
  serializeClinicalNote,
} from "../../lib/clinicalNotes";

import {
  getAppointmentStatusBadgeClasses,
  isAppointmentEnded,
} from "../../lib/appointmentRules";
import {
  formatAppointmentStatusLabel,
  formatPaymentStatusLabel,
} from "../../lib/formatters";

function formatPaymentLabel(raw) {
  return formatPaymentStatusLabel(raw);
}

function formatAptDate(startsAt) {
  if (!startsAt) return "Time not set";
  const dt = new Date(startsAt);
  return (
    dt.toLocaleDateString("en-US", {
      timeZone: "Asia/Kolkata",
      weekday: "short",
      month: "short",
      day: "numeric",
      year: "numeric",
    }) +
    ", " +
    dt.toLocaleTimeString("en-US", {
      timeZone: "Asia/Kolkata",
      hour: "numeric",
      minute: "2-digit",
    }) +
    " IST"
  );
}

export default function DoctorAppointmentsScreen({ onNavigate }) {
  const [items, setItems] = useState(null);
  const [filter, setFilter] = useState("all");
  const [selected, setSelected] = useState(null);
  const [noteFields, setNoteFields] = useState(emptyClinicalNote);
  const [prescriptionRequired, setPrescriptionRequired] = useState(null);
  const [noteLoading, setNoteLoading] = useState(false);
  const [saveLoading, setSaveLoading] = useState(false);
  const [finalizeLoading, setFinalizeLoading] = useState(false);
  const [amendments, setAmendments] = useState([]);
  const [amendmentOpen, setAmendmentOpen] = useState(false);
  const [amendmentReason, setAmendmentReason] = useState("");
  const [amendmentFields, setAmendmentFields] = useState(emptyClinicalNote);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [issueApt, setIssueApt] = useState(null);
  const [issueType, setIssueType] = useState("technical_failure");
  const [issueDesc, setIssueDesc] = useState("");
  const [issueSaving, setIssueSaving] = useState(false);
  const [attendanceModal, setAttendanceModal] = useState(null);

  const fetchAppointments = () => {
    doctorApi
      .appointments()
      .then((res) => setItems(Array.isArray(res) ? res : []))
      .catch((err) => setError(err.message || "Failed to load appointments."));
  };

  useEffect(() => {
    fetchAppointments();
  }, []);

  if (!items && !error) {
    return (
      <div className="space-y-6 font-sans">
        <SkeletonTable rows={5} cols={5} />
      </div>
    );
  }

  const visible =
    items?.filter((item) => filter === "all" || item.status === filter) || [];

  const saveDraft = async () => {
    setSaveLoading(true);
    try {
      const result = selected.note_id
        ? await doctorApi.updateNote(
            selected.note_id,
            serializeClinicalNote(noteFields),
          )
        : await doctorApi.saveNote(
            selected.id,
            serializeClinicalNote(noteFields),
          );
      setSelected((prev) => ({ ...prev, note_id: result.id, note_status: "draft" }));
      setMessage("Draft saved successfully.");
    } catch (err) {
      setError(err.message || "Failed to save draft.");
    } finally {
      setSaveLoading(false);
    }
  };

  const finalize = async () => {
    if (prescriptionRequired === null || prescriptionRequired === undefined) {
      setError("Please select an explicit prescription decision (Required or Medically Not Required) before finalization.");
      return;
    }
    setFinalizeLoading(true);
    try {
      let noteId = selected.note_id;
      if (!noteId) {
        const saved = await doctorApi.saveNote(
          selected.id,
          serializeClinicalNote(noteFields),
        );
        noteId = saved.id;
      }
      await doctorApi.finalizeNote(selected.id, noteId, {
        prescription_required: prescriptionRequired,
      });
      setSelected((prev) => ({ ...prev, note_id: noteId, note_status: "finalized", status: "completed", prescription_required: prescriptionRequired }));
      setItems((prev) =>
        prev.map((a) => (a.id === selected.id ? { ...a, status: "completed", prescription_required: prescriptionRequired } : a)),
      );
      setMessage("Consultation finalized & status updated to Completed.");
    } catch (err) {
      setError(err.message || "Failed to finalize consultation.");
    } finally {
      setFinalizeLoading(false);
    }
  };

  const amend = async () => {
    try {
      await doctorApi.amendNote(
        selected.note_id,
        serializeClinicalNote(amendmentFields),
        amendmentReason,
      );
      const history = await doctorApi.amendments(selected.note_id);
      setAmendments(history);
      setAmendmentOpen(false);
      setAmendmentReason("");
      setAmendmentFields(emptyClinicalNote());
      setMessage("Amendment recorded.");
    } catch (err) {
      setError(err.message || "Failed to record amendment.");
    }
  };

  const openNote = async (item) => {
    setSelected(item); // Open modal IMMEDIATELY
    setNoteLoading(true);
    setError("");
    setMessage("");
    setAmendmentOpen(false);
    setAmendmentReason("");
    setAmendmentFields(emptyClinicalNote());

    // Restore previously saved decision ONLY if explicitly recorded as boolean (Requirements 1, 2, 3)
    if (typeof item.prescription_required === "boolean") {
      setPrescriptionRequired(item.prescription_required);
    } else {
      setPrescriptionRequired(null);
    }

    try {
      const notes = await doctorApi.notes(item.id);
      const note = Array.isArray(notes) ? notes[0] : null;
      setSelected((prev) => ({
        ...prev,
        ...item,
        note_id: note?.id,
        note_status: note?.status,
      }));
      setNoteFields(parseClinicalNote(note?.content_reference || ""));
      if (typeof item.prescription_required === "boolean") {
        setPrescriptionRequired(item.prescription_required);
      } else if (note && typeof note.prescription_required === "boolean") {
        setPrescriptionRequired(note.prescription_required);
      }
      if (note?.status === "finalized" && note.id) {
        const history = await doctorApi.amendments(note.id).catch(() => []);
        setAmendments(history);
      } else {
        setAmendments([]);
      }
    } catch (err) {
      setError(err.message || "Unable to load clinical notes.");
    } finally {
      setNoteLoading(false);
    }
  };

  const nowMs = new Date().getTime();

  return (
    <div className="p-6 lg:p-10 max-w-7xl mx-auto space-y-6 font-sans text-[#162623]">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 border-b border-[#577877]/15 pb-4">
        <div>
          <p className="text-xs font-semibold uppercase tracking-wider text-[#577877]">
            Clinician Schedule
          </p>
          <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-[#162623]">
            Doctor Appointments
          </h1>
        </div>

        <div className="flex flex-wrap gap-2 text-xs font-semibold">
          {[
            "all",
            "confirmed",
            "in_progress",
            "completed",
            "patient_no_show",
            "doctor_no_show",
            "technical_failure",
            "not_conducted",
            "cancelled",
          ].map(
            (value) => (
              <button
                key={value}
                type="button"
                onClick={() => setFilter(value)}
                className={`px-3 py-1.5 rounded-xl transition cursor-pointer ${
                  filter === value
                    ? "bg-[#25836F] text-white font-bold shadow-xs"
                    : "bg-white border border-[#577877]/25 text-[#577877] hover:text-[#162623]"
                }`}
              >
                {value.replace("_", " ").toUpperCase()}
              </button>
            ),
          )}
        </div>
      </div>
      {error && (
        <div className="p-4 rounded-xl border border-red-200 bg-red-50 text-red-700 text-xs font-medium">
          ⚠️ {error}
        </div>
      )}

      {message && (
        <div className="p-4 rounded-xl border border-teal-200 bg-teal-50 text-[#25836F] text-xs font-medium">
          ✅ {message}
        </div>
      )}

      {visible.length === 0 ? (
        <div className="care-card p-12 text-center text-[#577877]">
          No {filter === "all" ? "" : `${filter.replace("_", " ")} `}{" "}
          appointments found.
        </div>
      ) : (
        <div className="space-y-3">
          {visible.map((item, idx) => {
            const displayRef = item.id
              ? `KC-APT-${item.id.slice(-6).toUpperCase()}`
              : "KC-APT-1001";
            const patientName = item.patient_name || "Patient";
            const visitType = item.type || "Follow-up Consultation";
            const payLabel = formatPaymentLabel(item.payment_status);

            const isWindowExpired = isAppointmentEnded(item, nowMs);
            const statusLabel = formatAppointmentStatusLabel(item.status, {
              isSessionEnded: isWindowExpired,
            });

            return (
              <div
                key={`${item.id}-${idx}`}
                className="care-card p-5 rounded-2xl bg-white border border-[#577877]/15 flex flex-col lg:flex-row lg:items-center justify-between gap-4 text-xs hover:border-[#25836F]/40 transition"
              >
                <div className="space-y-1.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-[#577877] text-[11px]">
                      {displayRef}
                    </span>
                    <h3 className="font-bold text-sm text-[#162623]">
                      {patientName}
                    </h3>
                    <span
                      className={`px-2.5 py-0.5 rounded-full font-bold text-[10px] ${getAppointmentStatusBadgeClasses(item.status, isWindowExpired)}`}
                    >
                      {statusLabel}
                    </span>
                    <span className="px-2.5 py-0.5 rounded-full bg-teal-100 text-teal-800 font-bold uppercase text-[10px]">
                      {payLabel}
                    </span>
                  </div>

                  <p className="text-xs font-semibold text-[#25836F]">
                    {visitType}
                  </p>
                  <p className="text-[#577877]">
                    🗓️ {formatAptDate(item.starts_at)}
                  </p>

                  {isWindowExpired && (
                    <p className="text-amber-800 text-[11px] font-semibold">
                      ⚠️ Permitted joining window has expired for this past
                      appointment.
                    </p>
                  )}
                </div>

                <div className="flex flex-wrap items-center gap-2 shrink-0">
                  {["confirmed", "checked_in", "in_progress"].includes(
                    item.status,
                  ) && (
                    <button
                      type="button"
                      disabled={isWindowExpired}
                      onClick={() => onNavigate("doctor-consultation", item)}
                      className={`px-4 py-2 rounded-xl text-xs font-bold shadow transition cursor-pointer ${
                        !isWindowExpired
                          ? "bg-[#25836F] hover:bg-[#1d6e5d] text-white"
                          : "bg-gray-200 text-gray-500 cursor-not-allowed border border-gray-300"
                      }`}
                      title={
                        isWindowExpired
                          ? "Permitted joining window has expired"
                          : "Enter video consultation"
                      }
                    >
                      {isWindowExpired
                        ? "Joining Window Expired"
                        : "Open Consultation"}
                    </button>
                  )}

                  {["confirmed", "checked_in", "in_progress", "completed"].includes(item.status) && (
                    <button
                      type="button"
                      onClick={() => openNote(item)}
                      className={`px-3.5 py-2 rounded-xl font-semibold text-xs cursor-pointer ${
                        item.status !== "completed"
                          ? "bg-[#25836F] text-white hover:bg-[#1d6e5d] shadow-xs"
                          : "border border-[#577877]/30 bg-white text-[#25836F] hover:bg-[#F0F5F7]"
                      }`}
                    >
                      {item.status !== "completed" ? "Finalize Consultation" : "Clinical Note"}
                    </button>
                  )}

                  {!["completed", "cancelled", "expired"].includes(item.status) && (
                    <button
                      type="button"
                      onClick={() => {
                        setIssueApt(item);
                        setIssueType("technical_failure");
                        setIssueDesc("");
                      }}
                      className="border border-amber-300 bg-amber-50 px-3.5 py-2 rounded-xl font-semibold text-amber-800 hover:bg-amber-100 cursor-pointer text-xs"
                    >
                      Report Issue
                    </button>
                  )}

                  <button
                    type="button"
                    onClick={async () => {
                      setError("");
                      try {
                        const att = await resolutionApi.doctorGetAttendance(item.id);
                        setAttendanceModal(att);
                      } catch (err) {
                        setError(err.message || "Could not load attendance timeline.");
                      }
                    }}
                    className="border border-[#577877]/30 bg-white px-3.5 py-2 rounded-xl font-semibold text-[#577877] hover:bg-[#F0F5F7] cursor-pointer text-xs"
                  >
                    Attendance
                  </button>

                  <button
                    type="button"
                    onClick={() => onNavigate("doctor-patients")}
                    className="border border-[#577877]/30 bg-white px-3.5 py-2 rounded-xl font-semibold text-[#577877] hover:bg-[#F0F5F7] cursor-pointer text-xs"
                  >
                    Patient Record
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* CLINICAL DOCUMENTATION & FINALIZATION MODAL OVERLAY */}
      {selected && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-[#162623]/60 backdrop-blur-xs animate-in fade-in duration-200 overflow-y-auto">
          <div className="w-full max-w-3xl rounded-2xl bg-white border border-[#577877]/20 shadow-2xl my-8 overflow-hidden flex flex-col max-h-[90vh]">
            {/* Modal Header */}
            <div className="flex items-center justify-between px-6 py-4 border-b border-[#577877]/15 bg-[#F0F5F7]/80 shrink-0">
              <div className="flex items-center gap-3">
                <span className="w-10 h-10 rounded-xl bg-white text-[#185A4D] flex items-center justify-center shadow-xs shrink-0">
                  <span className="material-symbols-outlined text-2xl">
                    clinical_notes
                  </span>
                </span>
                <div>
                  <h3 className="text-base font-bold text-[#162623]">
                    Clinical Documentation &amp; Finalization
                  </h3>
                  <p className="text-xs text-[#577877]">
                    {selected.patient_name || "Patient"} &bull; KC-APT-{selected.id.slice(-6).toUpperCase()}
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setSelected(null)}
                className="p-1.5 rounded-lg text-[#577877] hover:bg-white transition cursor-pointer"
              >
                <span className="material-symbols-outlined text-xl">close</span>
              </button>
            </div>

            {/* Modal Content Body */}
            <div className="p-6 space-y-5 overflow-y-auto text-xs sm:text-sm">
              {noteLoading ? (
                <ModalLoader message="Loading existing clinical notes &amp; draft records..." />
              ) : error ? (
                <div className="p-4 rounded-xl bg-rose-50 border border-rose-200 text-rose-800 text-xs font-semibold flex items-center justify-between gap-2">
                  <span>{error}</span>
                  <button
                    type="button"
                    onClick={() => openNote(selected)}
                    className="px-3 py-1 rounded bg-rose-100 hover:bg-rose-200 text-rose-900 font-bold underline cursor-pointer"
                  >
                    Retry
                  </button>
                </div>
              ) : (
                <>
                  <div className="grid gap-4 sm:grid-cols-2">
                    {CLINICAL_NOTE_FIELDS.map(([key, label]) => (
                      <label key={key} className="text-xs font-semibold text-[#162623]">
                        {label}
                        <textarea
                          value={noteFields[key]}
                          onChange={(e) =>
                            setNoteFields({ ...noteFields, [key]: e.target.value })
                          }
                          readOnly={selected.note_status === "finalized"}
                          rows={
                            key === "findings" ||
                            key === "treatmentPlan" ||
                            key === "prescription"
                              ? 4
                              : 3
                          }
                          className={`mt-1.5 w-full rounded-xl border border-[#577877]/25 p-3 text-xs font-normal text-[#162623] focus:border-[#25836F] focus:outline-none ${
                            selected.note_status === "finalized"
                              ? "bg-[#F0F5F7] cursor-not-allowed"
                              : ""
                          }`}
                          placeholder={`Enter ${label.toLowerCase()}...`}
                        />
                      </label>
                    ))}
                  </div>

                  {/* Prescription Requirement Selection (Requirements 4 & 6) */}
                  <div className="p-3.5 rounded-xl bg-[#F0F5F7] border border-[#577877]/20 space-y-2">
                    <span className="text-xs font-bold text-[#162623] block">
                      Explicit Prescription Decision (Required for Consultation Finalization)
                    </span>
                    <div className="flex flex-wrap items-center gap-4 text-xs">
                      <label className="flex items-center gap-2 font-medium cursor-pointer">
                        <input
                          type="radio"
                          name={`rx-req-${selected.id}`}
                          checked={prescriptionRequired === true}
                          onChange={() => setPrescriptionRequired(true)}
                          disabled={selected.note_status === "finalized"}
                        />
                        <span>Prescription Issued / Required</span>
                      </label>
                      <label className="flex items-center gap-2 font-medium cursor-pointer">
                        <input
                          type="radio"
                          name={`rx-req-${selected.id}`}
                          checked={prescriptionRequired === false}
                          onChange={() => setPrescriptionRequired(false)}
                          disabled={selected.note_status === "finalized"}
                        />
                        <span>Prescription Medically Not Required</span>
                      </label>
                    </div>
                  </div>

                  {selected.note_status === "finalized" && (
                    <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs font-semibold text-amber-900">
                      Finalized &amp; Signed Off — Read Only
                    </div>
                  )}

                  {amendmentOpen && selected.note_status === "finalized" && (
                    <div className="rounded-2xl border border-[#25836F]/25 bg-[#F0F5F7] p-4 space-y-4">
                      <div>
                        <h3 className="text-sm font-bold">Record Amendment</h3>
                        <p className="mt-1 text-xs text-[#577877]">
                          The finalized note remains unchanged. Record only the reason and changed information below.
                        </p>
                      </div>
                      <label className="block text-xs font-semibold">
                        Reason
                        <textarea
                          value={amendmentReason}
                          onChange={(e) => setAmendmentReason(e.target.value)}
                          rows={2}
                          className="mt-1.5 w-full rounded-xl border border-[#577877]/25 p-3 text-xs font-normal"
                        />
                      </label>
                      <div className="grid gap-3 sm:grid-cols-2">
                        {CLINICAL_NOTE_FIELDS.map(([key, label]) => (
                          <label key={key} className="text-xs font-semibold">
                            {label}
                            <textarea
                              value={amendmentFields[key]}
                              onChange={(e) =>
                                setAmendmentFields({
                                  ...amendmentFields,
                                  [key]: e.target.value,
                                })
                              }
                              rows={3}
                              className="mt-1.5 w-full rounded-xl border border-[#577877]/25 p-3 text-xs font-normal"
                            />
                          </label>
                        ))}
                      </div>
                      <div className="flex gap-2">
                        <button
                          type="button"
                          disabled={
                            !amendmentReason.trim() ||
                            !Object.values(amendmentFields).some((value) =>
                              value.trim(),
                            )
                          }
                          onClick={amend}
                          className="rounded-xl bg-[#25836F] px-4 py-2 text-xs font-bold text-white disabled:opacity-50"
                        >
                          Save Amendment
                        </button>
                        <button
                          type="button"
                          onClick={() => setAmendmentOpen(false)}
                          className="rounded-xl border border-[#577877]/30 px-4 py-2 text-xs font-semibold"
                        >
                          Cancel
                        </button>
                      </div>
                    </div>
                  )}

                  {amendments.length > 0 && (
                    <div className="space-y-2 pt-2 border-t border-[#577877]/15">
                      <h3 className="font-bold text-xs text-[#162623]">
                        Amendment History
                      </h3>
                      {amendments.map((item) => (
                        <div
                          key={item.id}
                          className="border-t border-[#577877]/10 py-2 text-xs space-y-0.5"
                        >
                          <div className="font-semibold text-[#25836F]">
                            Version {item.version} &bull;{" "}
                            {new Date(item.created_at).toLocaleString()}
                          </div>
                          {(() => {
                            const amendment = parseAmendment(item.content_reference);
                            return (
                              <>
                                {amendment.reason && (
                                  <p>
                                    <span className="font-semibold">Reason:</span>{" "}
                                    {amendment.reason}
                                  </p>
                                )}
                                {Object.entries(amendment.fields).map(
                                  ([label, value]) => (
                                    <p key={label} className="text-[#577877]">
                                      <span className="font-semibold text-[#162623]">
                                        {label}:
                                      </span>{" "}
                                      {value}
                                    </p>
                                  ),
                                )}
                              </>
                            );
                          })()}
                        </div>
                      ))}
                    </div>
                  )}
                </>
              )}
            </div>

            {/* Modal Footer Controls */}
            <div className="flex flex-wrap items-center justify-between px-6 py-4 bg-[#F0F5F7]/70 border-t border-[#577877]/15 shrink-0 gap-2">
              <button
                type="button"
                onClick={() => setSelected(null)}
                className="px-4 py-2 rounded-xl text-xs font-semibold text-[#577877] hover:bg-white border border-[#577877]/25 transition cursor-pointer"
              >
                Close
              </button>

              <div className="flex flex-wrap items-center gap-2">
                {selected.note_status !== "finalized" && (
                  <button
                    type="button"
                    disabled={
                      saveLoading ||
                      finalizeLoading ||
                      !Object.values(noteFields).some((value) => value.trim())
                    }
                    onClick={saveDraft}
                    className="rounded-xl border border-[#577877]/30 bg-white px-4 py-2 text-xs font-semibold text-[#25836F] hover:bg-[#F0F5F7] disabled:opacity-50 cursor-pointer"
                  >
                    <ButtonLoader loading={saveLoading} label="Saving Draft...">Save Draft</ButtonLoader>
                  </button>
                )}

                {selected.note_status !== "finalized" && (
                  <button
                    type="button"
                    disabled={
                      saveLoading ||
                      finalizeLoading ||
                      prescriptionRequired === null ||
                      !Object.values(noteFields).some((value) => value.trim())
                    }
                    onClick={finalize}
                    className="rounded-xl bg-[#25836F] px-4 py-2 text-xs font-bold text-white shadow hover:bg-[#1d6e5d] disabled:opacity-50 cursor-pointer"
                    title={
                      prescriptionRequired === null
                        ? "Please select a prescription decision (Required or Medically Not Required) before finalization."
                        : "Finalize consultation & sign-off clinical summary"
                    }
                  >
                    <ButtonLoader loading={finalizeLoading} label="Finalizing &amp; Signing...">
                      Finalize Consultation &amp; Sign-off
                    </ButtonLoader>
                  </button>
                )}

                {selected.note_id && selected.note_status === "finalized" && !amendmentOpen && (
                  <button
                    type="button"
                    onClick={() => setAmendmentOpen(true)}
                    className="rounded-xl border border-[#577877]/30 bg-white px-4 py-2 text-xs font-semibold text-[#25836F] hover:bg-[#F0F5F7] cursor-pointer"
                  >
                    Record Amendment
                  </button>
                )}
              </div>
            </div>
          </div>
        </div>
      )}

      {issueApt && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4"
          role="dialog"
          aria-modal="true"
        >
          <form
            onSubmit={async (e) => {
              e.preventDefault();
              if (issueDesc.trim().length < 5) {
                setError("Please describe the issue (at least 5 characters).");
                return;
              }
              setIssueSaving(true);
              setError("");
              try {
                await resolutionApi.doctorReportIssue(issueApt.id, {
                  issue_type: issueType,
                  description: issueDesc.trim(),
                });
                setMessage("Consultation issue recorded for review.");
                setIssueApt(null);
                const refreshed = await doctorApi.appointments();
                setItems(Array.isArray(refreshed) ? refreshed : []);
              } catch (err) {
                setError(err.message || "Unable to submit issue.");
              } finally {
                setIssueSaving(false);
              }
            }}
            className="w-full max-w-md rounded-2xl bg-white p-5 shadow-2xl border border-slate-200 space-y-4 text-xs"
          >
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-bold text-[#123C40]">
                Report Technical Issue / Missed Consultation
              </h3>
              <button
                type="button"
                onClick={() => setIssueApt(null)}
                className="text-slate-500 hover:text-slate-800 cursor-pointer"
              >
                Close
              </button>
            </div>
            <div>
              <label className="block font-semibold text-slate-700 mb-1">
                Issue Type
              </label>
              <select
                value={issueType}
                onChange={(e) => setIssueType(e.target.value)}
                className="w-full rounded-xl border border-slate-200 p-2 text-xs"
              >
                <option value="technical_failure">Technical failure</option>
                <option value="patient_no_show">Patient did not join</option>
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
                placeholder="Provide brief non-clinical details..."
                className="w-full rounded-xl border border-slate-200 p-2 text-xs"
                required
              />
            </div>
            <button
              type="submit"
              disabled={issueSaving}
              className="w-full rounded-xl bg-[#25836F] py-2.5 text-xs font-bold text-white hover:bg-[#1d6e5d] disabled:opacity-40 cursor-pointer"
            >
              {issueSaving ? "Submitting..." : "Submit Report"}
            </button>
          </form>
        </div>
      )}

      {attendanceModal && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4"
          role="dialog"
          aria-modal="true"
        >
          <div className="w-full max-w-md rounded-2xl bg-white p-5 shadow-2xl border border-slate-200 space-y-3 text-xs">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-bold text-[#123C40]">
                Authoritative Attendance Timeline
              </h3>
              <button
                type="button"
                onClick={() => setAttendanceModal(null)}
                className="text-slate-500 hover:text-slate-800 cursor-pointer"
              >
                Close
              </button>
            </div>
            <div className="grid grid-cols-2 gap-2">
              <div className="rounded-xl border border-slate-200 p-2.5">
                <div className="font-bold text-[#123C40]">Patient</div>
                <div className="text-slate-600">
                  {attendanceModal.patient_attendance?.attended
                    ? `Attended (${attendanceModal.patient_attendance?.joined_at ? new Date(attendanceModal.patient_attendance.joined_at).toLocaleTimeString() : "checked in"})`
                    : "No join recorded"}
                </div>
              </div>
              <div className="rounded-xl border border-slate-200 p-2.5">
                <div className="font-bold text-[#123C40]">Doctor</div>
                <div className="text-slate-600">
                  {attendanceModal.doctor_attendance?.attended
                    ? `Attended (${attendanceModal.doctor_attendance?.joined_at ? new Date(attendanceModal.doctor_attendance.joined_at).toLocaleTimeString() : "joined"})`
                    : "No join recorded"}
                </div>
              </div>
            </div>
            {Array.isArray(attendanceModal.events) && attendanceModal.events.length > 0 ? (
              <div className="max-h-48 overflow-y-auto space-y-1 border-t border-slate-100 pt-2">
                {attendanceModal.events.map((ev, idx) => (
                  <div key={idx} className="text-[11px] text-slate-600 flex justify-between gap-2">
                    <span>
                      <strong>{ev.actor_role}</strong> · {ev.event_type}
                    </span>
                    <span className="text-slate-400">
                      {ev.created_at ? new Date(ev.created_at).toLocaleTimeString() : ""}
                    </span>
                  </div>
                ))}
              </div>
            ) : (
              <p className="text-slate-500">No session events recorded yet.</p>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
