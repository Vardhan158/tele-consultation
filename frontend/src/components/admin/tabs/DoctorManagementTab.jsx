import { useEffect, useState } from "react";
import { adminApi } from "../../../lib/api";
import { useToast } from "../../common/Toast";

const ITEMS_PER_PAGE = 5;

export default function DoctorManagementTab() {
  const { showToast } = useToast();
  const [doctors, setDoctors] = useState([]);
  const [loading, setLoading] = useState(true);
  const [filter, setFilter] = useState("all");
  const [searchQuery, setSearchQuery] = useState("");
  const [currentPage, setCurrentPage] = useState(1);
  const [actionLoading, setActionLoading] = useState(null);
  const [selectedDoctor, setSelectedDoctor] = useState(null);
  const [reasonModal, setReasonModal] = useState(null);
  const [reasonText, setReasonText] = useState("");
  const [suspendModal, setSuspendModal] = useState(null); // { doctorId: string, doctorName: string }
  const [suspendReason, setSuspendReason] = useState("");
  const [uploadDocType, setUploadDocType] = useState("medical_council_certificate");
  const [doctorAuditLogs, setDoctorAuditLogs] = useState([]);
  const [revokeDocModal, setRevokeDocModal] = useState(null); // { doctorId: string, docId: string, docTitle: string }
  const [revokeReason, setRevokeReason] = useState("");

  useEffect(() => {
    if (selectedDoctor?.id) {
      adminApi
        .getDoctorAuditTimeline(selectedDoctor.id)
        .then((logs) => setDoctorAuditLogs(Array.isArray(logs) ? logs : []))
        .catch(() => setDoctorAuditLogs([]));
    } else {
      setDoctorAuditLogs([]);
    }
  }, [selectedDoctor?.id]);

  const handleApproveDocument = async (doctorId, docId) => {
    setActionLoading(docId);
    try {
      await adminApi.approveDoctorDocument(doctorId, docId, "Credential document reviewed and verified by Clinic Admin");
      showToast("Credential document approved successfully.", "success");
      loadDoctors();
      const updatedLogs = await adminApi.getDoctorAuditTimeline(doctorId).catch(() => []);
      setDoctorAuditLogs(updatedLogs || []);
    } catch (err) {
      showToast(err.message || "Failed to approve credential document.", "error");
    } finally {
      setActionLoading(null);
    }
  };

  const handleRejectDocument = async (doctorId, docId) => {
    setActionLoading(docId);
    try {
      await adminApi.rejectDoctorDocument(doctorId, docId, "Credential document rejected after manual audit");
      showToast("Credential document rejected.", "info");
      loadDoctors();
      const updatedLogs = await adminApi.getDoctorAuditTimeline(doctorId).catch(() => []);
      setDoctorAuditLogs(updatedLogs || []);
    } catch (err) {
      showToast(err.message || "Failed to reject credential document.", "error");
    } finally {
      setActionLoading(null);
    }
  };

  const handleRevokeDocumentApproval = async () => {
    if (!revokeDocModal || !revokeReason.trim()) {
      showToast("Revocation reason is required.", "error");
      return;
    }
    const { doctorId, docId } = revokeDocModal;
    setActionLoading(docId);
    try {
      await adminApi.revokeDoctorDocumentApproval(doctorId, docId, revokeReason.trim());
      showToast("Document approval revoked successfully.", "info");
      setRevokeDocModal(null);
      setRevokeReason("");
      loadDoctors();
      const updatedLogs = await adminApi.getDoctorAuditTimeline(doctorId).catch(() => []);
      setDoctorAuditLogs(updatedLogs || []);
    } catch (err) {
      showToast(err.message || "Failed to revoke document approval.", "error");
    } finally {
      setActionLoading(null);
    }
  };

  const handleResubmitDocument = async (doctorId, docId) => {
    setActionLoading(docId);
    try {
      await adminApi.resubmitDoctorDocument(doctorId, docId);
      showToast("Document resubmitted for review.", "success");
      loadDoctors();
      const updatedLogs = await adminApi.getDoctorAuditTimeline(doctorId).catch(() => []);
      setDoctorAuditLogs(updatedLogs || []);
    } catch (err) {
      showToast(err.message || "Failed to resubmit document for review.", "error");
    } finally {
      setActionLoading(null);
    }
  };

  const loadDoctors = () => {
    setLoading(true);
    adminApi
      .doctors()
      .then((res) => {
        setDoctors(Array.isArray(res) ? res : []);
      })
      .catch((err) => {
        showToast(
          err.message || "Failed to load clinicians directory.",
          "error",
        );
      })
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    loadDoctors();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    setCurrentPage(1);
  }, [filter, searchQuery]);

  const submitApprovalAction = async () => {
    if (!reasonModal) return;
    const { type, doctorId } = reasonModal;
    setActionLoading(doctorId);
    try {
      if (type === "approve") {
        await adminApi.approveDoctor(doctorId, reasonText);
        showToast(
          "Doctor account verified & approved successfully.",
          "success",
        );
      } else {
        await adminApi.rejectDoctor(doctorId, reasonText);
        showToast("Doctor application rejected.", "info");
      }
      setReasonModal(null);
      setReasonText("");
      loadDoctors();
    } catch (err) {
      showToast(err.message || "Action failed.", "error");
    } finally {
      setActionLoading(null);
    }
  };

  const handleOpenSuspendModal = (doc) => {
    setSuspendModal({ doctorId: doc.id, doctorName: doc.full_name });
    setSuspendReason("");
  };

  const submitSuspensionAction = async () => {
    if (!suspendModal) return;
    setActionLoading(suspendModal.doctorId);
    try {
      await adminApi.toggleDoctorStatus(
        suspendModal.doctorId,
        false,
        suspendReason,
      );
      showToast("Clinician access suspended successfully.", "warning");
      setSuspendModal(null);
      setSuspendReason("");
      loadDoctors();
    } catch (err) {
      showToast(err.message || "Failed to suspend doctor.", "error");
    } finally {
      setActionLoading(null);
    }
  };

  const handleReactivateDoctor = async (doc) => {
    setActionLoading(doc.id);
    try {
      await adminApi.toggleDoctorStatus(
        doc.id,
        true,
        "Administrative reactivation",
      );
      showToast("Clinician access reactivated successfully.", "success");
      loadDoctors();
    } catch (err) {
      showToast(err.message || "Failed to reactivate doctor.", "error");
    } finally {
      setActionLoading(null);
    }
  };

  const handleReverifyLicense = async (doctor) => {
    setActionLoading(doctor.id);
    try {
      const res = await adminApi.reverifyDoctorLicense(doctor.id);
      showToast(
        `Registry verification updated for ${doctor.full_name}: ${res.status_label || "Verified Active"}`,
        "success",
      );
      loadDoctors();
      if (selectedDoctor && selectedDoctor.id === doctor.id) {
        setSelectedDoctor((prev) => ({
          ...prev,
          verification_status: res.verification_status,
          verification_details: res.verification_details,
          confidence_score: res.confidence_score,
        }));
      }
    } catch (err) {
      showToast(err.message || "License re-verification failed.", "error");
    } finally {
      setActionLoading(null);
    }
  };

  const filteredDoctors = doctors.filter((doc) => {
    if (filter === "pending" && doc.approval_status !== "pending") return false;
    if (filter === "approved" && doc.approval_status !== "approved")
      return false;
    if (filter === "rejected" && doc.approval_status !== "rejected")
      return false;

    if (searchQuery.trim()) {
      const q = searchQuery.toLowerCase();
      const nameMatch = (doc.full_name || "").toLowerCase().includes(q);
      const specMatch = (doc.specialty || "").toLowerCase().includes(q);
      const regMatch = (doc.registration_number || "")
        .toLowerCase()
        .includes(q);
      const emailMatch = (doc.email || "").toLowerCase().includes(q);
      return nameMatch || specMatch || regMatch || emailMatch;
    }
    return true;
  });

  const totalPages = Math.ceil(filteredDoctors.length / ITEMS_PER_PAGE) || 1;
  const paginatedDoctors = filteredDoctors.slice(
    (currentPage - 1) * ITEMS_PER_PAGE,
    currentPage * ITEMS_PER_PAGE,
  );

  const pendingCount = doctors.filter(
    (d) => d.approval_status === "pending",
  ).length;

  const approvedCount = doctors.filter(
    (d) => d.approval_status === "approved" || d.approved_for_consultation === true,
  ).length;

  return (
    <div className="space-y-6 font-sans">
      {/* Cinematic Animated Banner */}
      <div className="relative min-h-[220px] lg:min-h-[245px] overflow-hidden rounded-2xl bg-gradient-to-r from-[#25836F] via-[#1F6E5E] to-[#185A4D] p-6 sm:p-8 text-white shadow-xl border border-[#185A4D]/30 flex flex-col justify-between">
        {/* Soft Background Illumination Orbs */}
        <div className="absolute -top-24 -left-24 h-64 w-64 rounded-full bg-[#577877]/30 blur-3xl animate-glow pointer-events-none" />
        <div className="absolute -bottom-24 -right-24 h-64 w-64 rounded-full bg-teal-400/20 blur-3xl animate-glow pointer-events-none" />

        {/* Animated Light Waves Overlay */}
        <div
          className="absolute inset-0 overflow-hidden pointer-events-none"
          aria-hidden="true"
        >
          <div className="cinematic-wave cinematic-wave-one" />
          <div className="cinematic-wave cinematic-wave-two" />
        </div>

        {/* Continuous Floating Glass Particles */}
        <div className="cinematic-particle cinematic-particle-one" />
        <div className="cinematic-particle cinematic-particle-two" />
        <div className="cinematic-particle cinematic-particle-three" />
        <div className="cinematic-particle cinematic-particle-four" />
        <div className="cinematic-particle cinematic-particle-five" />
        <div className="cinematic-particle cinematic-particle-six" />

        {/* Main Banner Content */}
        <div className="relative z-10 flex flex-col gap-6 lg:flex-row lg:items-center lg:justify-between">
          <div className="space-y-2 max-w-2xl">
            <div className="inline-flex items-center gap-2 rounded-full bg-white/10 px-3.5 py-1 text-xs font-semibold uppercase tracking-wider text-teal-100 backdrop-blur-md border border-white/15 shadow-inner">
              <span className="h-2 w-2 rounded-full bg-teal-400 animate-pulse"></span>
              Doctor Approvals Workspace
            </div>
            <h1 className="text-2xl font-bold tracking-tight text-white sm:text-3xl lg:text-4xl drop-shadow-sm font-sans">
              Doctor Verification & Credential Management
            </h1>
            <p className="text-xs text-teal-100/90 sm:text-sm leading-relaxed max-w-xl">
              Review clinician credentials, manage approvals, and maintain
              trusted clinical access.
            </p>
          </div>

          {/* Glassmorphism Live KPI Card & Action */}
          <div className="relative z-10 flex flex-col sm:flex-row lg:flex-col items-start sm:items-center lg:items-end gap-3 shrink-0">
            {/* Live KPI Box */}
            <div className="relative flex items-center gap-3 rounded-2xl bg-white/10 p-3.5 backdrop-blur-md border border-white/20 shadow-lg min-w-[200px]">
              <div className="pending-kpi-glow" aria-hidden="true" />
              <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-amber-400/20 text-amber-300 border border-amber-300/30">
                <span className="material-symbols-outlined text-xl">
                  pending_actions
                </span>
              </div>
              <div>
                <div className="text-xl font-extrabold text-white leading-tight">
                  {pendingCount}
                </div>
                <div className="text-[11px] font-semibold text-amber-200/90 uppercase tracking-wider">
                  Pending Approvals
                </div>
              </div>
            </div>

            {/* Review Pending Action Button */}
            <button
              onClick={() => {
                setFilter("pending");
                window.scrollTo({ top: 380, behavior: "smooth" });
              }}
              className="inline-flex items-center justify-center gap-2 rounded-xl bg-white px-5 py-2.5 text-xs font-bold text-[#25836F] shadow-md transition-all hover:bg-[#F0F5F7] hover:shadow-lg hover:-translate-y-0.5 active:translate-y-0 cursor-pointer"
            >
              <span>Review Pending ({pendingCount})</span>
              <span className="material-symbols-outlined text-sm">
                arrow_forward
              </span>
            </button>
          </div>
        </div>
      </div>

      {/* Filter Bar & Controls */}
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between border-b border-[#577877]/15 pb-4">
        <div>
          <h2 className="text-lg font-bold text-[#162623]">
            Clinicians Directory ({filteredDoctors.length})
          </h2>
          <p className="text-xs text-[#577877]">
            Showing {filter === "all" ? "all registered" : filter} clinician
            records.
          </p>
        </div>

        {/* Filter Pills */}
        <div className="flex gap-2 rounded-xl bg-[#F0F5F7] p-1 border border-[#577877]/15">
          <button
            onClick={() => setFilter("all")}
            className={`rounded-lg px-3 py-1.5 text-xs font-semibold transition ${
              filter === "all"
                ? "bg-white text-[#25836F] shadow-sm"
                : "text-[#577877]"
            }`}
          >
            All ({doctors.length})
          </button>
          <button
            onClick={() => setFilter("pending")}
            className={`rounded-lg px-3 py-1.5 text-xs font-semibold transition ${
              filter === "pending"
                ? "bg-white text-amber-700 shadow-sm"
                : "text-[#577877]"
            }`}
          >
            Pending ({pendingCount})
          </button>
          <button
            onClick={() => setFilter("approved")}
            className={`rounded-lg px-3 py-1.5 text-xs font-semibold transition ${
              filter === "approved"
                ? "bg-white text-emerald-700 shadow-sm"
                : "text-[#577877]"
            }`}
          >
            Approved ({approvedCount})
          </button>
        </div>
      </div>

      {/* Searchable Bar */}
      <div className="care-card p-4">
        <div className="relative">
          <span className="material-symbols-outlined absolute left-3 top-2.5 text-[#577877] text-lg">
            search
          </span>
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Search clinicians by name, registration #, specialty, or email…"
            className="w-full rounded-xl border border-[#577877]/25 pl-9 pr-3 py-2 text-xs focus:border-[#25836F] focus:outline-none"
          />
        </div>
      </div>

      {/* Doctor Profile Details Modal */}
      {selectedDoctor && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-[#162623]/50 backdrop-blur-xs p-4">
          <div className="care-card max-w-lg w-full max-h-[90vh] flex flex-col overflow-hidden p-0">
            <div className="flex items-center justify-between border-b border-[#577877]/15 px-6 pt-5 pb-3 shrink-0">
              <h3 className="text-base font-bold text-[#162623]">
                Doctor Credential Profile
              </h3>
              <button
                type="button"
                onClick={() => setSelectedDoctor(null)}
                className="text-xs font-semibold text-[#577877] hover:underline cursor-pointer"
              >
                Close ✕
              </button>
            </div>

            <div className="space-y-3 text-xs px-6 py-4 overflow-y-auto flex-1">
              <div className="flex items-center justify-between">
                <span className="font-bold text-sm text-[#25836F]">
                  {selectedDoctor.full_name}
                </span>
                <span className="rounded-full bg-teal-100 px-2.5 py-0.5 font-bold uppercase text-[#25836F]">
                  {selectedDoctor.approval_status}
                </span>
              </div>

              <div className="rounded-xl bg-[#F0F5F7] p-3 space-y-1.5">
                <div>
                  <strong>Specialty:</strong> {selectedDoctor.specialty}
                </div>
                <div>
                  <strong>Clinic Affiliation:</strong>{" "}
                  {selectedDoctor.clinic_name}
                </div>
                <div>
                  <strong>Professional Registration #:</strong>{" "}
                  {selectedDoctor.registration_number}
                </div>
                <div>
                  <strong>Medical Council:</strong>{" "}
                  {selectedDoctor.medical_council || "N/A"}
                </div>
                <div>
                  <strong>State of Practice:</strong>{" "}
                  {selectedDoctor.state_of_practice ||
                    selectedDoctor.state ||
                    "N/A"}
                </div>
                <div>
                  <strong>Date of Birth:</strong>{" "}
                  {selectedDoctor.date_of_birth || "N/A"}
                </div>
                <div>
                  <strong>Gender:</strong> {selectedDoctor.gender || "N/A"}
                </div>
                <div>
                  <strong>Experience:</strong> {selectedDoctor.experience_years}{" "}
                  Years
                </div>
                <div>
                  <strong>Qualifications:</strong>{" "}
                  {Array.isArray(selectedDoctor.qualifications)
                    ? selectedDoctor.qualifications.join(", ")
                    : selectedDoctor.qualifications}
                </div>
                <div>
                  <strong>Languages:</strong>{" "}
                  {Array.isArray(selectedDoctor.languages)
                    ? selectedDoctor.languages.join(", ")
                    : selectedDoctor.languages}
                </div>
                <div>
                  <strong>Contact Email:</strong>{" "}
                  {selectedDoctor.email || "N/A"}
                </div>
                <div>
                  <strong>Mobile Number:</strong>{" "}
                  {selectedDoctor.mobile_number || "N/A"}
                </div>
                <div>
                  <strong>Email Verification:</strong>{" "}
                  {selectedDoctor.email_verified ? "Verified ✅" : "Pending ⏳"}
                </div>
              </div>

              {/* NMC & State Council Statutory Registry Verification Card */}
              {selectedDoctor.verification_status === "verified_active" ||
              selectedDoctor.verification_details?.status === "VERIFIED_ACTIVE" ? (
                <div className={`rounded-xl p-3.5 space-y-2 border ${
                  selectedDoctor.is_simulated || selectedDoctor.verification_details?.is_simulated !== false
                    ? "border-amber-200 bg-amber-50/80"
                    : "border-emerald-200 bg-emerald-50/70"
                }`}>
                  <div className="flex items-center justify-between">
                    <div className={`flex items-center gap-1.5 font-bold text-xs ${
                      selectedDoctor.is_simulated || selectedDoctor.verification_details?.is_simulated !== false
                        ? "text-amber-950"
                        : "text-emerald-950"
                    }`}>
                      <span className="material-symbols-outlined text-sm">
                        {selectedDoctor.is_simulated || selectedDoctor.verification_details?.is_simulated !== false
                          ? "construction"
                          : "verified_user"}
                      </span>
                      <span>
                        {selectedDoctor.is_simulated || selectedDoctor.verification_details?.is_simulated !== false
                          ? "Simulated Credential Verification (Development Sandbox)"
                          : "Statutory Medical Council Verification (NMC / SMC / ABDM)"}
                      </span>
                    </div>
                    <span className={`rounded-full px-2 py-0.5 text-[10px] font-bold uppercase ${
                      selectedDoctor.is_simulated || selectedDoctor.verification_details?.is_simulated !== false
                        ? "bg-amber-200 text-amber-950"
                        : "bg-emerald-200/80 text-emerald-900"
                    }`}>
                      {selectedDoctor.is_simulated || selectedDoctor.verification_details?.is_simulated !== false
                        ? "SIMULATED VERIFICATION"
                        : "VERIFIED ACTIVE"}
                    </span>
                  </div>
                  <div className={`grid grid-cols-2 gap-2 text-[11px] ${
                    selectedDoctor.is_simulated || selectedDoctor.verification_details?.is_simulated !== false
                      ? "text-amber-950"
                      : "text-emerald-900"
                  }`}>
                    <div>
                      <strong>Registry Council:</strong>{" "}
                      {selectedDoctor.verification_details?.council_name ||
                        selectedDoctor.medical_council ||
                        "State Medical Council"}{" "}
                      ({selectedDoctor.council_code || "SMC"})
                    </div>
                    <div>
                      <strong>Match Confidence:</strong>{" "}
                      {selectedDoctor.confidence_score !== null && selectedDoctor.confidence_score !== undefined
                        ? `${Math.round(selectedDoctor.confidence_score * 100)}% (Fuzzy Identity Match)`
                        : selectedDoctor.verification_details?.confidence_score !== undefined
                          ? `${Math.round(selectedDoctor.verification_details.confidence_score * 100)}% (Fuzzy Identity Match)`
                          : "N/A (Dynamic Score Pending)"}
                    </div>
                    <div>
                      <strong>Verification Receipt:</strong>{" "}
                      <span className="font-mono text-[10px]">
                        {selectedDoctor.verification_details?.verification_receipt_id ||
                          selectedDoctor.verification_details?.verification_id ||
                          "SIMULATED-VERIF-RECEIPT"}
                      </span>
                    </div>
                    <div>
                      <strong>ABDM HPR Status:</strong>{" "}
                      {selectedDoctor.hpr_id
                        ? `${selectedDoctor.hpr_verified ? "Sandbox Linked" : "Unverified Handle"} (${selectedDoctor.hpr_id})`
                        : "Not provided"}
                    </div>
                  </div>
                  <div className="flex items-center justify-between pt-1">
                    <span className={`text-[10px] italic ${
                      selectedDoctor.is_simulated || selectedDoctor.verification_details?.is_simulated !== false
                        ? "text-amber-800"
                        : "text-emerald-700"
                    }`}>
                      {selectedDoctor.is_simulated || selectedDoctor.verification_details?.is_simulated !== false
                        ? "Simulated development verification. Official live NMC/KMC API connection required prior to production launch."
                        : "Verified under India Telemedicine Practice Guidelines (2020) & NMC Act."}
                    </span>
                    <button
                      type="button"
                      disabled={actionLoading === selectedDoctor.id}
                      onClick={() => handleReverifyLicense(selectedDoctor)}
                      className="inline-flex items-center gap-1 rounded bg-emerald-700 px-2 py-1 text-[10px] font-semibold text-white hover:bg-emerald-800 disabled:opacity-50"
                    >
                      <span
                        className={`material-symbols-outlined text-[11px] ${actionLoading === selectedDoctor.id ? "animate-spin" : ""}`}
                      >
                        {actionLoading === selectedDoctor.id
                          ? "sync"
                          : "refresh"}
                      </span>
                      <span>
                        {actionLoading === selectedDoctor.id
                          ? "Checking…"
                          : "Re-check Council Registry"}
                      </span>
                    </button>
                  </div>
                </div>
              ) : (
                <div className="rounded-xl border border-amber-300 bg-amber-50 p-3.5 space-y-2">
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-1.5 font-bold text-amber-950 text-xs">
                      <span className="material-symbols-outlined text-sm text-amber-700">
                        warning
                      </span>
                      <span>
                        Statutory Medical Council Verification: UNVERIFIED
                      </span>
                    </div>
                    <span className="rounded-full bg-amber-200 px-2 py-0.5 text-[10px] font-bold text-amber-900 uppercase">
                      {selectedDoctor.verification_details?.status ||
                        "UNVERIFIED"}
                    </span>
                  </div>
                  <p className="text-[11px] text-amber-900 leading-relaxed">
                    {selectedDoctor.verification_details?.remarks ||
                      `Registration number '${selectedDoctor.registration_number}' was not found in active council records. Manual physical certificate review is required.`}
                  </p>
                  <div className="flex items-center justify-between pt-1">
                    <span className="text-[10px] text-amber-800 font-semibold">
                      Requires Clinic Administrator manual certificate
                      inspection before approval.
                    </span>
                    <button
                      type="button"
                      disabled={actionLoading === selectedDoctor.id}
                      onClick={() => handleReverifyLicense(selectedDoctor)}
                      className="inline-flex items-center gap-1 rounded bg-amber-800 px-2 py-1 text-[10px] font-semibold text-white hover:bg-amber-900 disabled:opacity-50"
                    >
                      <span
                        className={`material-symbols-outlined text-[11px] ${actionLoading === selectedDoctor.id ? "animate-spin" : ""}`}
                      >
                        {actionLoading === selectedDoctor.id
                          ? "sync"
                          : "refresh"}
                      </span>
                      <span>
                        {actionLoading === selectedDoctor.id
                          ? "Checking…"
                          : "Re-check Council Registry"}
                      </span>
                    </button>
                  </div>
                </div>
              )}

              {selectedDoctor.rejection_reason && (
                <div className="rounded-xl border border-red-200 bg-red-50 p-3 text-xs text-red-900">
                  <div className="font-bold text-red-950 flex items-center gap-1.5 mb-1">
                    <span className="material-symbols-outlined text-sm text-red-700">
                      cancel
                    </span>
                    Rejection Reason:
                  </div>
                  <p className="font-mono text-[11px] bg-white p-2 rounded border border-red-200">
                    {selectedDoctor.rejection_reason}
                  </p>
                </div>
              )}

              <div className="border-t border-[#577877]/15 pt-2">
                <div className="font-semibold text-[#162623] mb-2 flex items-center justify-between">
                  <span>Uploaded Verification Documents</span>
                  <span className="text-[11px] text-[#577877] font-normal">
                    {selectedDoctor.documents?.length ||
                      (selectedDoctor.credential_document ? 1 : 0)}{" "}
                    Document(s)
                  </span>
                </div>

                {selectedDoctor?.documents &&
                selectedDoctor.documents.length > 0 ? (
                  <div className="space-y-2">
                    {(selectedDoctor.documents || []).map((doc, dIdx) => (
                      <div
                        key={doc.id || dIdx}
                        className="rounded-xl bg-[#EEF6F3] p-3 text-[11px] text-[#577877] space-y-1.5"
                      >
                        <div className="flex items-center justify-between">
                          <span className="font-bold text-[#162623] text-xs">
                            {doc.document_title || doc.document_type}
                          </span>
                          <span
                            className={`px-2 py-0.5 rounded text-[10px] font-bold uppercase ${
                              doc.status === "approved"
                                ? "bg-emerald-100 text-emerald-800"
                                : doc.status === "rejected"
                                  ? "bg-red-100 text-red-800"
                                  : "bg-amber-100 text-amber-800"
                            }`}
                          >
                            {doc.status}
                          </span>
                        </div>
                        <div>
                          <strong>Filename:</strong> {doc.file_name}{" "}
                          {doc.size_bytes
                            ? `(${Math.round(doc.size_bytes / 1024)} KB)`
                            : ""}
                        </div>
                        <div>
                          <strong>Uploaded:</strong>{" "}
                          {doc.uploaded_at
                            ? new Date(doc.uploaded_at).toLocaleString()
                            : "Unknown"}
                        </div>
                        {(doc.review_notes || doc.rejection_reason || doc.revocation_reason) && (
                          <div className="text-[10px] text-red-900 bg-white p-1.5 rounded border border-red-200">
                            <strong>Review Notes:</strong> {doc.review_notes || doc.rejection_reason || doc.revocation_reason}
                          </div>
                        )}
                        <div className="flex gap-2 pt-1 flex-wrap items-center">
                          <button
                            type="button"
                            onClick={async () => {
                              try {
                                const blob =
                                  await adminApi.downloadDoctorDocument(
                                    selectedDoctor.id,
                                    doc.document_type || doc.id,
                                    true,
                                  );
                                const url = URL.createObjectURL(blob);
                                window.open(url, "_blank");
                              } catch (err) {
                                showToast(
                                  err.message ||
                                    "Document content unavailable.",
                                  "error",
                                );
                              }
                            }}
                            className="rounded-lg bg-[#25836F] px-2.5 py-1 font-semibold text-white cursor-pointer hover:bg-[#1d6e5d]"
                          >
                            Preview
                          </button>
                          <button
                            type="button"
                            onClick={async () => {
                              try {
                                const blob =
                                  await adminApi.downloadDoctorDocument(
                                    selectedDoctor.id,
                                    doc.document_type || doc.id,
                                    false,
                                  );
                                const url = URL.createObjectURL(blob);
                                const link = document.createElement("a");
                                link.href = url;
                                link.download =
                                  doc.file_name || `${doc.document_type}.pdf`;
                                document.body.appendChild(link);
                                link.click();
                                document.body.removeChild(link);
                                URL.revokeObjectURL(url);
                              } catch (err) {
                                showToast(
                                  err.message ||
                                    "Document content unavailable.",
                                  "error",
                                );
                              }
                            }}
                            className="rounded-lg border border-[#25836F]/30 bg-white px-2.5 py-1 font-semibold text-[#25836F] cursor-pointer hover:bg-[#F0F5F7]"
                          >
                            Download
                          </button>

                          {/* 1. Pending Review: Display Approve & Reject buttons */}
                          {(doc.status === "pending_verification" || doc.status === "pending_review") && (
                            <>
                              <button
                                type="button"
                                disabled={actionLoading === (doc.id || doc.document_type)}
                                onClick={() => handleApproveDocument(selectedDoctor.id, doc.id || doc.document_type)}
                                className="rounded-lg bg-emerald-700 px-2.5 py-1 font-semibold text-white cursor-pointer hover:bg-emerald-800 disabled:opacity-50"
                              >
                                Approve
                              </button>
                              <button
                                type="button"
                                disabled={actionLoading === (doc.id || doc.document_type)}
                                onClick={() => handleRejectDocument(selectedDoctor.id, doc.id || doc.document_type)}
                                className="rounded-lg border border-red-300 bg-red-50 px-2.5 py-1 font-semibold text-red-800 cursor-pointer hover:bg-red-100 disabled:opacity-50"
                              >
                                Reject
                              </button>
                            </>
                          )}

                          {/* 2. Approved: Hide Approve, show Revoke Approval button */}
                          {(doc.status === "verified" || doc.status === "approved") && (
                            <button
                              type="button"
                              disabled={actionLoading === (doc.id || doc.document_type)}
                              onClick={() => setRevokeDocModal({ doctorId: selectedDoctor.id, docId: doc.id || doc.document_type, docTitle: doc.document_title || doc.file_name })}
                              className="rounded-lg border border-amber-400 bg-amber-50 px-2.5 py-1 font-semibold text-amber-900 cursor-pointer hover:bg-amber-100 disabled:opacity-50"
                            >
                              Revoke Approval
                            </button>
                          )}

                          {/* 3. Rejected: Allow Resubmit for Review */}
                          {doc.status === "rejected" && (
                            <button
                              type="button"
                              disabled={actionLoading === (doc.id || doc.document_type)}
                              onClick={() => handleResubmitDocument(selectedDoctor.id, doc.id || doc.document_type)}
                              className="rounded-lg border border-teal-300 bg-teal-50 px-2.5 py-1 font-semibold text-teal-800 cursor-pointer hover:bg-teal-100 disabled:opacity-50"
                            >
                              Resubmit for Review
                            </button>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                ) : selectedDoctor.credential_document ? (
                  <div className="rounded-xl bg-[#EEF6F3] p-3 text-[11px] text-[#577877] space-y-2">
                    <div>
                      <strong>Filename:</strong>{" "}
                      {selectedDoctor.credential_document.file_name}
                    </div>
                    <div>
                      <strong>Uploaded:</strong>{" "}
                      {selectedDoctor.credential_document.uploaded_at
                        ? new Date(
                            selectedDoctor.credential_document.uploaded_at,
                          ).toLocaleString()
                        : "Unknown"}
                    </div>
                    <div className="flex gap-2">
                      <button
                        type="button"
                        onClick={async () => {
                          try {
                            const blob =
                              await adminApi.downloadDoctorCredential(
                                selectedDoctor.id,
                                true,
                              );
                            const url = URL.createObjectURL(blob);
                            window.open(url, "_blank");
                          } catch (err) {
                            showToast(
                              err.message ||
                                "Credential content is unavailable. Please re-upload.",
                              "error",
                            );
                          }
                        }}
                        className="rounded-lg bg-[#25836F] px-3 py-1.5 font-semibold text-white cursor-pointer"
                      >
                        Preview
                      </button>
                      <button
                        type="button"
                        onClick={async () => {
                          try {
                            const blob =
                              await adminApi.downloadDoctorCredential(
                                selectedDoctor.id,
                                false,
                              );
                            const url = URL.createObjectURL(blob);
                            const link = document.createElement("a");
                            link.href = url;
                            link.download =
                              selectedDoctor.credential_document?.file_name ||
                              "credential_document.pdf";
                            document.body.appendChild(link);
                            link.click();
                            document.body.removeChild(link);
                            URL.revokeObjectURL(url);
                          } catch (err) {
                            showToast(
                              err.message ||
                                "Credential content is unavailable. Please re-upload.",
                              "error",
                            );
                          }
                        }}
                        className="rounded-lg border border-[#25836F]/30 bg-white px-3 py-1.5 font-semibold text-[#25836F] cursor-pointer"
                      >
                        Download
                      </button>
                    </div>
                  </div>
                ) : (
                  <div className="text-[11px] text-[#577877]">
                    No credential documents uploaded
                  </div>
                )}

                <div className="pt-2 flex flex-wrap items-center gap-2">
                  <select
                    value={uploadDocType}
                    onChange={(e) => setUploadDocType(e.target.value)}
                    aria-label="Credential document type"
                    className="rounded-lg border border-[#577877]/25 bg-white px-2.5 py-1.5 text-[11px] text-[#162623] focus:border-[#25836F] focus:outline-none"
                  >
                    <option value="medical_council_certificate">Medical Council Registration Certificate</option>
                    <option value="qualification_certificate">Medical Qualification Certificate (MBBS)</option>
                    <option value="identity_proof">Government-Issued Identity Proof</option>
                    <option value="specialty_certificate">Specialty / PG Certificate</option>
                    <option value="renewal_proof">Registration Renewal Proof</option>
                    <option value="clinic_authorization">Clinic Authorization Letter</option>
                    <option value="indemnity_insurance">Professional Indemnity Insurance</option>
                  </select>
                  <label className="inline-flex cursor-pointer rounded-lg border border-[#25836F]/30 bg-white px-3 py-1.5 text-[11px] font-semibold text-[#25836F] hover:bg-[#F0F5F7]">
                    Upload credential document
                    <input
                      type="file"
                      accept="application/pdf,image/jpeg,image/png"
                      className="hidden"
                      onChange={async (event) => {
                        const file = event.target.files?.[0];
                        if (!file) return;
                        try {
                          const result = await adminApi.uploadDoctorDocument(selectedDoctor.id, uploadDocType, file);
                          let refreshedDocs = null;
                          try {
                            refreshedDocs = await adminApi.doctorDocuments(selectedDoctor.id);
                          } catch {
                            refreshedDocs = null;
                          }
                          setSelectedDoctor((current) => {
                            if (!current) return current;
                            const fallbackDoc = {
                              id: `${current.id}_${result.document_type || uploadDocType}`,
                              document_type: result.document_type || uploadDocType,
                              document_title: result.document_title || uploadDocType,
                              file_name: result.file_name,
                              uploaded_at: result.uploaded_at,
                              status: "pending_verification",
                            };
                            const existingDocs = Array.isArray(current.documents) ? current.documents : [];
                            const nextDocs = Array.isArray(refreshedDocs)
                              ? refreshedDocs
                              : [
                                  ...existingDocs.filter((d) => d.document_type !== fallbackDoc.document_type),
                                  fallbackDoc,
                                ];
                            return {
                              ...current,
                              documents: nextDocs,
                              credential_document: {
                                file_name: result.file_name,
                                uploaded_at: result.uploaded_at,
                                status: "pending_verification",
                              },
                            };
                          });
                          loadDoctors();
                          showToast("Credential document uploaded for review.", "success");
                        } catch (error) {
                          showToast(error.message || "Credential upload failed.", "error");
                        }
                        event.target.value = "";
                      }}
                    />
                  </label>
                </div>

                <div className="border-t border-[#577877]/15 pt-3 mt-4">
                  <div className="font-semibold text-[#162623] mb-2 flex items-center justify-between">
                    <span className="flex items-center gap-1">
                      <span className="material-symbols-outlined text-sm text-[#25836F]">history</span>
                      Doctor Audit History & Event Timeline
                    </span>
                    <span className="text-[11px] text-[#577877] font-normal">
                      {doctorAuditLogs.length} Event(s)
                    </span>
                  </div>
                  {doctorAuditLogs.length > 0 ? (
                    <div className="space-y-2 max-h-48 overflow-y-auto pr-1">
                      {doctorAuditLogs.map((log, lIdx) => (
                        <div key={log.id || lIdx} className="rounded-lg bg-[#F0F5F7] p-2.5 text-[11px] text-[#577877] space-y-1 border border-[#577877]/10">
                          <div className="flex items-center justify-between font-semibold text-[#162623]">
                            <span className="capitalize">{log.action?.replace(".", " / ") || "Audit Event"}</span>
                            <span className="text-[10px] text-[#577877] font-mono">
                              {log.created_at ? new Date(log.created_at).toLocaleString() : "N/A"}
                            </span>
                          </div>
                          <div>
                            <strong>Actor:</strong> {log.actor_name || log.actor_id || "System"} ({log.actor_role || "admin"})
                          </div>
                          {log.metadata && Object.keys(log.metadata).length > 0 && (
                            <div className="text-[10px] font-mono bg-white p-1.5 rounded border border-[#577877]/15 truncate">
                              {JSON.stringify(log.metadata)}
                            </div>
                          )}
                        </div>
                      ))}
                    </div>
                  ) : (
                    <div className="text-[11px] text-[#577877] italic py-2 rounded-lg bg-[#F0F5F7] px-3 border border-[#577877]/15">
                      Historical review records unavailable
                    </div>
                  )}
                </div>
              </div>
            </div>

            <div className="px-6 py-4 flex items-center justify-between border-t border-[#577877]/15 shrink-0 bg-white">
              {selectedDoctor.approval_status === "pending" ? (
                <div className="flex gap-2">
                  <button
                    type="button"
                    onClick={() => {
                      const docId = selectedDoctor.id;
                      setSelectedDoctor(null);
                      setReasonModal({ type: "approve", doctorId: docId });
                    }}
                    className="rounded-xl bg-emerald-700 px-3.5 py-1.5 text-xs font-semibold text-white shadow hover:bg-emerald-800 cursor-pointer"
                  >
                    Approve Credentials
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      const docId = selectedDoctor.id;
                      setSelectedDoctor(null);
                      setReasonModal({ type: "reject", doctorId: docId });
                    }}
                    className="rounded-xl border border-red-300 bg-white px-3.5 py-1.5 text-xs font-semibold text-red-600 hover:bg-red-50 cursor-pointer"
                  >
                    Reject Application
                  </button>
                </div>
              ) : (
                <span />
              )}
              <button
                type="button"
                onClick={() => setSelectedDoctor(null)}
                className="rounded-xl bg-[#25836F] px-4 py-2 text-xs font-semibold text-white cursor-pointer hover:bg-[#1d6e5d]"
              >
                Done
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Approval / Rejection Reason Modal */}
      {reasonModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-[#162623]/50 backdrop-blur-xs p-4">
          <div className="care-card max-w-md w-full max-h-[90vh] overflow-y-auto p-6 space-y-4">
            <h3 className="text-sm font-bold text-[#162623]">
              {reasonModal.type === "approve"
                ? "Approve Doctor Credentials"
                : "Reject Doctor Application"}
            </h3>
            <p className="text-xs text-[#577877]">
              Optionally provide notes or reasons for this verification
              decision.
            </p>
            <textarea
              value={reasonText}
              onChange={(e) => setReasonText(e.target.value)}
              placeholder="e.g. Verified state medical council registration certificate."
              className="w-full rounded-xl border border-[#577877]/25 p-3 text-xs h-24"
            />
            <div className="flex justify-end gap-2">
              <button
                onClick={() => setReasonModal(null)}
                className="rounded-xl border border-[#577877]/30 px-3 py-2 text-xs font-semibold text-[#577877]"
              >
                Cancel
              </button>
              <button
                onClick={submitApprovalAction}
                className={`rounded-xl px-4 py-2 text-xs font-semibold text-white ${
                  reasonModal.type === "approve"
                    ? "bg-emerald-700 hover:bg-emerald-800"
                    : "bg-red-700 hover:bg-red-800"
                }`}
              >
                Confirm{" "}
                {reasonModal.type === "approve" ? "Approval" : "Rejection"}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Clinician Suspension Consequences & Confirmation Modal */}
      {suspendModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-[#162623]/60 backdrop-blur-xs p-4">
          <div className="care-card max-w-lg w-full max-h-[90vh] overflow-y-auto p-6 space-y-5 border border-amber-200">
            <div className="flex items-center justify-between border-b border-[#577877]/15 pb-3">
              <div className="flex items-center gap-2">
                <span className="material-symbols-outlined text-amber-600 text-xl">
                  warning
                </span>
                <h3 className="text-base font-bold text-[#162623]">
                  Confirm Clinician Access Suspension
                </h3>
              </div>
              <button
                onClick={() => setSuspendModal(null)}
                className="text-xs font-semibold text-[#577877] hover:underline"
              >
                Close ✕
              </button>
            </div>

            <p className="text-xs text-[#162623]">
              You are requesting to suspend{" "}
              <strong>{suspendModal.doctorName}</strong>. Please review the
              operational consequences of this action:
            </p>

            {/* Operational Consequences Box */}
            <div className="rounded-xl bg-amber-50 p-4 border border-amber-200 text-xs text-amber-900 space-y-2">
              <div className="font-bold text-amber-950 flex items-center gap-1.5">
                <span className="material-symbols-outlined text-sm text-amber-700">
                  gavel
                </span>
                Consequences of Suspension:
              </div>
              <ul className="list-disc pl-4 space-y-1 text-[11px] leading-relaxed">
                <li>
                  <strong>Portal Lockout:</strong> The clinician will be
                  immediately revoked from logging into the doctor workspace.
                </li>
                <li>
                  <strong>Hidden Directory Profile:</strong> The clinician's
                  profile and schedule availability will be hidden from patient
                  search.
                </li>
                <li>
                  <strong>Consultation Block:</strong> The clinician will be
                  prevented from joining or conducting video consultations.
                </li>
              </ul>
            </div>

            {/* Reason Input */}
            <div className="space-y-1.5">
              <label className="block text-xs font-bold text-[#162623]">
                Reason for Suspension <span className="text-red-600">*</span>
              </label>
              <textarea
                value={suspendReason}
                onChange={(e) => setSuspendReason(e.target.value)}
                placeholder="e.g. License under administrative review by state medical council."
                className="w-full rounded-xl border border-[#577877]/25 p-3 text-xs h-24 focus:border-amber-600 focus:outline-none"
              />
            </div>

            {/* Actions */}
            <div className="flex items-center justify-end gap-2 pt-2 border-t border-[#577877]/15">
              <button
                onClick={() => setSuspendModal(null)}
                className="rounded-xl border border-[#577877]/30 px-4 py-2 text-xs font-semibold text-[#577877] hover:bg-[#F0F5F7]"
              >
                Cancel
              </button>
              <button
                onClick={submitSuspensionAction}
                disabled={
                  !suspendReason.trim() ||
                  actionLoading === suspendModal.doctorId
                }
                className="rounded-xl bg-amber-800 px-5 py-2 text-xs font-bold text-white shadow hover:bg-amber-900 disabled:opacity-40"
              >
                {actionLoading === suspendModal.doctorId
                  ? "Suspending…"
                  : "Confirm & Suspend Access"}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Doctor Cards & Meaningful Empty State */}
      {loading ? (
        <div className="flex h-48 items-center justify-center text-[#577877]">
          <span className="material-symbols-outlined animate-spin text-3xl">
            sync
          </span>
        </div>
      ) : paginatedDoctors.length === 0 ? (
        <div className="care-card p-12 text-center text-[#577877] space-y-2">
          <span className="material-symbols-outlined text-4xl text-[#577877]/60">
            badge
          </span>
          <h3 className="text-base font-bold text-[#162623]">
            No Clinicians Found
          </h3>
          <p className="text-xs max-w-sm mx-auto">
            No doctors match your filter <strong>"{filter}"</strong> or query{" "}
            <strong>"{searchQuery}"</strong>.
          </p>
        </div>
      ) : (
        <div className="space-y-4">
          <div className="grid gap-4">
            {paginatedDoctors.map((doc, idx) => (
              <div
                key={`${doc.id || doc.user_id || "doc"}-${idx}`}
                data-testid={`admin-row-${doc.id}`}
                className="care-card p-5 transition hover:border-[#25836F]/40"
              >
                <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
                  <div className="space-y-1">
                    <div className="flex items-center gap-2">
                      <h3 className="text-base font-bold text-[#162623]">
                        {doc.full_name}
                      </h3>
                      <span
                        className={`rounded-full px-2.5 py-0.5 text-[10px] font-bold uppercase tracking-wider ${
                          doc.approval_status === "approved"
                            ? "bg-emerald-100 text-emerald-800"
                            : doc.approval_status === "rejected"
                              ? "bg-red-100 text-red-800"
                              : "bg-amber-100 text-amber-800 animate-pulse"
                        }`}
                      >
                        {doc.approval_status}
                      </span>
                      {doc.active ? (
                        <span className="rounded-full bg-teal-100 px-2.5 py-0.5 text-[10px] font-bold text-[#25836F]">
                          Active
                        </span>
                      ) : (
                        <span className="rounded-full bg-red-100 px-2.5 py-0.5 text-[10px] font-bold text-red-800">
                          Suspended / Inactive
                        </span>
                      )}
                    </div>

                    <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-[#577877]">
                      <div>
                        <strong>Specialty:</strong> {doc.specialty}
                      </div>
                      <div>
                        <strong>Reg #:</strong> {doc.registration_number}
                      </div>
                      <div>
                        <strong>Council:</strong> {doc.medical_council || "N/A"}
                      </div>
                      <div>
                        <strong>State:</strong>{" "}
                        {doc.state_of_practice || doc.state || "N/A"}
                      </div>
                      {doc.date_of_birth && (
                        <div>
                          <strong>DOB:</strong> {doc.date_of_birth}
                        </div>
                      )}
                      {doc.gender && (
                        <div>
                          <strong>Gender:</strong> {doc.gender}
                        </div>
                      )}
                      <div>
                        <strong>Clinic:</strong> {doc.clinic_name}
                      </div>
                    </div>

                    {/* Statutory Verification Status Badge & ABDM ID */}
                    <div className="mt-2 flex flex-wrap items-center gap-2">
                      {doc.verification_status === "verified_active" ||
                      doc.verification_details?.status === "VERIFIED_ACTIVE" ? (
                        <div className={`inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1 text-[11px] font-semibold border ${
                          doc.is_simulated || doc.verification_details?.is_simulated !== false
                            ? "bg-amber-50 text-amber-900 border-amber-300"
                            : "bg-emerald-50 text-emerald-800 border-emerald-200"
                        }`}>
                          <span className={`material-symbols-outlined text-xs ${
                            doc.is_simulated || doc.verification_details?.is_simulated !== false
                              ? "text-amber-600"
                              : "text-emerald-600"
                          }`}>
                            {doc.is_simulated || doc.verification_details?.is_simulated !== false
                              ? "construction"
                              : "verified"}
                          </span>
                          <span>
                            {doc.is_simulated || doc.verification_details?.is_simulated !== false
                              ? "Simulated Verification"
                              : "Officially Verified Active"}{" "}
                            (NMC / {doc.council_code || "SMC"})
                            {doc.confidence_score !== null && doc.confidence_score !== undefined
                              ? ` — ${Math.round(doc.confidence_score * 100)}% match`
                              : doc.verification_details?.confidence_score !== undefined
                                ? ` — ${Math.round(doc.verification_details.confidence_score * 100)}% match`
                                : ""}
                          </span>
                        </div>
                      ) : (
                        <div className="inline-flex items-center gap-1.5 rounded-lg bg-amber-50 px-2.5 py-1 text-[11px] font-semibold text-amber-900 border border-amber-300">
                          <span className="material-symbols-outlined text-xs text-amber-600">
                            warning
                          </span>
                          <span>
                            NMC: Unverified in Registry (Manual Review)
                          </span>
                        </div>
                      )}
                      {doc.hpr_id && (
                        <div className="inline-flex items-center gap-1 rounded-lg bg-teal-50 px-2 py-0.5 text-[11px] font-medium text-teal-800 border border-teal-200">
                          <span className="material-symbols-outlined text-xs text-teal-600">
                            badge
                          </span>
                          <span>
                            ABDM ({doc.hpr_verified ? "Sandbox Linked" : "Unverified Handle"}): {doc.hpr_id}
                          </span>
                        </div>
                      )}
                      <button
                        type="button"
                        disabled={actionLoading === doc.id}
                        onClick={() => handleReverifyLicense(doc)}
                        className="inline-flex items-center gap-1 rounded-lg border border-[#25836F]/30 bg-white px-2 py-0.5 text-[11px] font-semibold text-[#25836F] hover:bg-[#F0F5F7] transition disabled:opacity-50"
                        title="Re-verify credentials against State Medical Council & National Medical Commission registers"
                      >
                        <span
                          className={`material-symbols-outlined text-xs ${actionLoading === doc.id ? "animate-spin" : ""}`}
                        >
                          {actionLoading === doc.id ? "sync" : "refresh"}
                        </span>
                        <span>
                          {actionLoading === doc.id
                            ? "Verifying…"
                            : "Re-verify"}
                        </span>
                      </button>
                    </div>
                  </div>

                  <div className="flex items-center gap-2 pt-2 lg:pt-0">
                    <button
                      onClick={() => setSelectedDoctor(doc)}
                      className="rounded-xl border border-[#577877]/30 bg-[#F0F5F7] px-3 py-2 text-xs font-semibold text-[#25836F] hover:bg-white"
                    >
                      View Credentials
                    </button>

                    {doc.approval_status === "pending" && (
                      <>
                        <button
                          data-testid={`approve-${doc.id}`}
                          onClick={() =>
                            setReasonModal({
                              type: "approve",
                              doctorId: doc.id,
                            })
                          }
                          disabled={actionLoading === doc.id}
                          className="rounded-xl bg-emerald-700 px-3.5 py-2 text-xs font-semibold text-white shadow hover:bg-emerald-800 disabled:opacity-50"
                        >
                          Approve
                        </button>
                        <button
                          data-testid={`reject-${doc.id}`}
                          onClick={() =>
                            setReasonModal({ type: "reject", doctorId: doc.id })
                          }
                          disabled={actionLoading === doc.id}
                          className="rounded-xl border border-red-300 bg-white px-3 py-2 text-xs font-semibold text-red-600 hover:bg-red-50 disabled:opacity-50"
                        >
                          Reject
                        </button>
                      </>
                    )}

                    {doc.approval_status === "approved" && (
                      <>
                        {doc.active ? (
                          <button
                            onClick={() => handleOpenSuspendModal(doc)}
                            disabled={actionLoading === doc.id}
                            className="rounded-xl border border-amber-300 bg-amber-50 px-3.5 py-2 text-xs font-semibold text-amber-900 shadow transition hover:bg-amber-100 disabled:opacity-50"
                          >
                            Suspend Access
                          </button>
                        ) : (
                          <button
                            onClick={() => handleReactivateDoctor(doc)}
                            disabled={actionLoading === doc.id}
                            className="rounded-xl bg-[#25836F] px-3.5 py-2 text-xs font-semibold text-white shadow transition hover:bg-[#1d6e5d] disabled:opacity-50"
                          >
                            Reactivate Access
                          </button>
                        )}
                      </>
                    )}
                  </div>
                </div>
              </div>
            ))}
          </div>

          {/* Pagination Controls */}
          {totalPages > 1 && (
            <div className="flex items-center justify-between border-t border-[#577877]/15 pt-4 text-xs">
              <span className="text-[#577877]">
                Showing Page {currentPage} of {totalPages} (
                {filteredDoctors.length} clinicians total)
              </span>
              <div className="flex gap-2">
                <button
                  disabled={currentPage === 1}
                  onClick={() => setCurrentPage((p) => Math.max(1, p - 1))}
                  className="rounded-lg border border-[#577877]/25 px-3 py-1.5 font-semibold text-[#25836F] hover:bg-[#F0F5F7] disabled:opacity-40"
                >
                  Previous
                </button>
                <button
                  disabled={currentPage === totalPages}
                  onClick={() =>
                    setCurrentPage((p) => Math.min(totalPages, p + 1))
                  }
                  className="rounded-lg border border-[#577877]/25 px-3 py-1.5 font-semibold text-[#25836F] hover:bg-[#F0F5F7] disabled:opacity-40"
                >
                  Next
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      {/* Revoke Document Approval Modal */}
      {revokeDocModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-[#162623]/50 backdrop-blur-xs p-4">
          <div className="care-card max-w-md w-full p-6 space-y-4">
            <div className="flex items-center justify-between">
              <h3 className="font-bold text-[#162623] text-sm flex items-center gap-1.5 text-amber-900">
                <span className="material-symbols-outlined text-amber-700 text-lg">gavel</span>
                Revoke Document Approval
              </h3>
              <button
                type="button"
                onClick={() => setRevokeDocModal(null)}
                className="text-xs font-semibold text-[#577877] hover:underline cursor-pointer"
              >
                Cancel ✕
              </button>
            </div>
            <p className="text-xs text-[#577877]">
              Are you sure you want to revoke approval for <strong>{revokeDocModal.docTitle}</strong>? Please provide a mandatory administrative revocation reason.
            </p>
            <textarea
              value={revokeReason}
              onChange={(e) => setRevokeReason(e.target.value)}
              placeholder="Enter mandatory administrative revocation reason…"
              rows={3}
              className="w-full rounded-xl border border-[#577877]/25 p-2.5 text-xs text-[#162623] focus:border-amber-700 focus:outline-none"
            />
            <div className="flex items-center justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setRevokeDocModal(null)}
                className="rounded-xl border border-[#577877]/25 px-3.5 py-1.5 text-xs font-semibold text-[#577877] hover:bg-[#F0F5F7]"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={!revokeReason.trim() || actionLoading === revokeDocModal.docId}
                onClick={handleRevokeDocumentApproval}
                className="rounded-xl bg-amber-800 px-3.5 py-1.5 text-xs font-semibold text-white shadow hover:bg-amber-900 disabled:opacity-50 cursor-pointer"
              >
                {actionLoading === revokeDocModal.docId ? "Revoking…" : "Confirm Revocation"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
