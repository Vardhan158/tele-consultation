import { useCallback, useEffect, useRef, useState } from "react";
import { portalSupportApi, supportDashboardApi } from "../../lib/api";

const MODULE_CATEGORY_MAP = {
  appointments: { category: "appointment", label: "Appointment / Booking Issue" },
  video_consultation: { category: "technical", label: "Video or Audio Connectivity Issue" },
  payments: { category: "billing", label: "Payment, Refund or Invoice Issue" },
  insurance: { category: "insurance", label: "Insurance Claim or Reimbursement Issue" },
  doctor_payouts: { category: "billing", label: "Doctor Earnings or Payout Issue" },
  medical_records: { category: "clinical", label: "Prescription or Clinical Record Issue" },
  account: { category: "account_access", label: "Account or Login Issue" },
  general: { category: "general", label: "General Support Request" },
};

export default function ReportIssueModal({
  isOpen,
  onClose,
  sourceModule = "general",
  sourceScreen = "UnknownScreen",
  contextData = {},
  portalRole = "patient",
  onTicketCreated = null,
}) {
  const [category, setCategory] = useState("general");
  const [priority, setPriority] = useState("medium");
  const [subject, setSubject] = useState("");
  const [description, setDescription] = useState("");
  const [includeDiagnostics, setIncludeDiagnostics] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState("");
  const [createdTicket, setCreatedTicket] = useState(null);

  // Contextual Knowledge Base Recommendations & Related Ticket Checking
  const [relatedTickets, setRelatedTickets] = useState([]);
  const [showRelatedBanner, setShowRelatedBanner] = useState(false);
  const [checkingRelated, setCheckingRelated] = useState(false);
  const [suggestedArticles, setSuggestedArticles] = useState([]);
  const [readingArticle, setReadingArticle] = useState(null);

  // Stable idempotency key across retries and double-clicks
  const idempotencyKeyRef = useRef(null);

  const loadRecommendations = useCallback(async (cat) => {
    try {
      const recs = await portalSupportApi.getArticleRecommendations({
        category: cat,
        source_module: sourceModule,
        language: "en",
      });
      setSuggestedArticles(Array.isArray(recs) ? recs : []);
    } catch {
      setSuggestedArticles([]);
    }
  }, [sourceModule]);

  const checkRelated = useCallback(async (cat) => {
    setCheckingRelated(true);
    try {
      const params = {
        category: cat,
        appointment_id: contextData.appointment_id || undefined,
        payment_id: contextData.payment_id || undefined,
      };
      const apiFn = portalRole === "clinic_admin" || portalRole === "support"
        ? supportDashboardApi.checkRelatedTickets
        : portalSupportApi.checkRelatedTickets;

      const res = await apiFn(params);
      if (res.has_related && res.related_tickets?.length > 0) {
        setRelatedTickets(res.related_tickets);
        setShowRelatedBanner(true);
      }
    } catch {
      // Handled silently
    } finally {
      setCheckingRelated(false);
    }
  }, [contextData.appointment_id, contextData.payment_id, portalRole]);

  useEffect(() => {
    if (isOpen) {
      const mapped = MODULE_CATEGORY_MAP[sourceModule] || MODULE_CATEGORY_MAP.general;
      setCategory(mapped.category);
      setPriority(mapped.category === "technical" || mapped.category === "billing" ? "high" : "medium");

      let initialSubject = `${mapped.label} (${sourceScreen})`;
      if (contextData.appointment_id) initialSubject = `Issue with Appointment #${contextData.appointment_id}`;
      else if (contextData.payment_id) initialSubject = `Payment enquiry for Transaction #${contextData.payment_id}`;
      else if (contextData.insurance_claim_id) initialSubject = `Insurance claim status enquiry #${contextData.insurance_claim_id}`;
      else if (sourceModule === "video_consultation") initialSubject = "Video call connection error or audio lag";

      setSubject(initialSubject);
      setDescription("");
      setSubmitError("");
      setCreatedTicket(null);
      setShowRelatedBanner(false);

      idempotencyKeyRef.current = `idem-${Date.now()}-${Math.random().toString(36).substring(2, 8)}`;

      if (contextData.appointment_id || contextData.payment_id || mapped.category) {
        checkRelated(mapped.category);
        loadRecommendations(mapped.category);
      }
    }
  }, [isOpen, sourceModule, sourceScreen, contextData, checkRelated, loadRecommendations]);

  const handleSubmit = async (e, forceCreate = false) => {
    if (e) e.preventDefault();
    setSubmitError("");

    if (subject.trim().length < 3) {
      setSubmitError("Subject must be at least 3 characters.");
      return;
    }
    if (description.trim().length < 5) {
      setSubmitError("Please describe the issue in at least 5 characters.");
      return;
    }

    if (showRelatedBanner && !forceCreate) {
      return;
    }

    setSubmitting(true);
    try {
      const payload = {
        category,
        priority,
        subject: subject.trim(),
        description: description.trim(),
        appointment_id: contextData.appointment_id || null,
        payment_id: contextData.payment_id || null,
        idempotency_key: idempotencyKeyRef.current,
        requester_role: portalRole.toUpperCase(),
        context_metadata: {
          source_module: sourceModule,
          source_screen: sourceScreen,
          appointment_id: contextData.appointment_id || null,
          session_id: contextData.session_id || null,
          payment_id: contextData.payment_id || null,
          refund_id: contextData.refund_id || null,
          invoice_id: contextData.invoice_id || null,
          insurance_claim_id: contextData.insurance_claim_id || null,
          payout_reference: contextData.payout_reference || null,
          include_diagnostics: includeDiagnostics && sourceModule === "video_consultation",
        },
      };

      const createFn = portalRole === "clinic_admin" || portalRole === "support"
        ? supportDashboardApi.createTicket
        : portalSupportApi.createTicket;

      const created = await createFn(payload);
      setCreatedTicket(created);
      if (onTicketCreated) onTicketCreated(created);
    } catch (err) {
      setSubmitError(err.message || "Failed to submit support request. Please try again.");
    } finally {
      setSubmitting(false);
    }
  };

  if (!isOpen) return null;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-zinc-900/60 backdrop-blur-xs animate-in fade-in duration-200">
      <div className="w-full max-w-lg overflow-hidden rounded-3xl bg-white shadow-2xl border border-zinc-200 animate-in zoom-in-95 duration-200">
        {/* Header */}
        <div className="bg-[#295255] text-white p-5 flex items-center justify-between">
          <div className="flex items-center gap-3">
            <div className="size-10 rounded-xl bg-teal-500/20 border border-teal-400/30 text-teal-200 flex items-center justify-center font-bold shadow-xs">
              <span className="material-symbols-outlined text-2xl">report_problem</span>
            </div>
            <div>
              <h3 className="text-base font-bold text-white leading-tight">Report an Issue</h3>
              <p className="text-xs text-teal-200/80 mt-0.5 font-medium">
                Contextually linked to {sourceModule.replace("_", " ")} ({sourceScreen})
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close modal"
            className="p-1.5 rounded-lg text-white/70 hover:text-white hover:bg-white/10 transition cursor-pointer"
          >
            <span className="material-symbols-outlined text-lg">close</span>
          </button>
        </div>

        {/* Body */}
        {createdTicket ? (
          <div className="p-6 text-center space-y-4 text-xs">
            <div className="size-12 rounded-2xl bg-emerald-100 text-emerald-800 flex items-center justify-center mx-auto font-bold">
              <span className="material-symbols-outlined text-3xl">check_circle</span>
            </div>
            <div>
              <h4 className="text-base font-bold text-zinc-900">Support Request Submitted</h4>
              <p className="text-xs text-zinc-500 mt-1">
                Your ticket <strong className="font-mono text-[#1A7D67]">#{createdTicket.id}</strong> was routed to the{" "}
                <strong>{createdTicket.department_name || "Support"} Department</strong>.
              </p>
            </div>

            <div className="p-3.5 bg-zinc-50 rounded-2xl border border-zinc-200 space-y-1 text-left text-xs">
              <div className="flex justify-between text-zinc-600">
                <span>Priority:</span>
                <strong className="uppercase font-bold text-amber-700">{createdTicket.priority}</strong>
              </div>
              <div className="flex justify-between text-zinc-600">
                <span>Response SLA Target:</span>
                <strong className="font-bold text-zinc-900">{createdTicket.sla?.hours_target ? `${createdTicket.sla.hours_target}h` : "Standard"}</strong>
              </div>
            </div>

            <div className="flex justify-center gap-3 pt-2">
              <button
                type="button"
                onClick={onClose}
                className="px-5 py-2.5 bg-[#295255] hover:bg-[#1f3f41] text-white rounded-xl font-bold transition cursor-pointer"
              >
                Done
              </button>
            </div>
          </div>
        ) : (
          <form onSubmit={handleSubmit} className="p-5 sm:p-6 space-y-4 text-xs">
            {/* Context Summary Cards */}
            <div className="grid grid-cols-2 gap-2 text-[11px]">
              <div className="p-2.5 bg-zinc-50 rounded-xl border border-zinc-200">
                <span className="text-zinc-400 font-bold block uppercase tracking-wider text-[9px]">Linked Module</span>
                <span className="font-bold text-zinc-800 capitalize">{sourceModule.replace("_", " ")}</span>
              </div>
              <div className="p-2.5 bg-zinc-50 rounded-xl border border-zinc-200">
                <span className="text-zinc-400 font-bold block uppercase tracking-wider text-[9px]">Linked Reference</span>
                <span className="font-mono font-bold text-[#1A7D67]">
                  {contextData.appointment_id || contextData.payment_id || contextData.insurance_claim_id || contextData.session_id || "None"}
                </span>
              </div>
            </div>

            {/* Related Ticket Suggestion Warning */}
            {showRelatedBanner && relatedTickets.length > 0 && (
              <div className="p-3.5 bg-amber-50 rounded-2xl border border-amber-200 text-amber-900 space-y-2">
                <div className="flex items-center gap-2 font-bold text-xs">
                  <span className="material-symbols-outlined text-amber-600 text-base">warning</span>
                  Existing Unresolved Request Found
                </div>
                <p className="text-[11px] leading-snug">
                  You already have an open support request regarding this topic:{" "}
                  <strong className="font-mono text-[#1A7D67]">#{relatedTickets[0].id}</strong> ({relatedTickets[0].subject}).
                </p>
                <div className="flex justify-end gap-2 pt-1">
                  <button
                    type="button"
                    onClick={(e) => handleSubmit(e, true)}
                    className="px-3 py-1 bg-amber-700 hover:bg-amber-800 text-white rounded-lg text-[11px] font-bold cursor-pointer transition"
                  >
                    Submit Separate Ticket
                  </button>
                </div>
              </div>
            )}

            {/* Contextual Knowledge Base Recommendations (Checkpoint 15) */}
            {suggestedArticles.length > 0 && !readingArticle && (
              <div className="p-3 bg-teal-50/70 rounded-2xl border border-teal-200/60 space-y-1.5 text-xs">
                <div className="flex items-center justify-between text-[11px] font-bold text-[#295255]">
                  <span className="flex items-center gap-1.5">
                    <span className="material-symbols-outlined text-teal-600 text-sm">auto_stories</span>
                    Suggested Instant Solutions
                  </span>
                  <span className="text-[10px] font-normal text-teal-700">Read or continue ticket below</span>
                </div>
                <div className="space-y-1">
                  {suggestedArticles.slice(0, 2).map((art) => (
                    <button
                      key={art.id}
                      type="button"
                      onClick={() => setReadingArticle(art)}
                      className="w-full text-left font-semibold text-teal-900 hover:underline flex items-center justify-between gap-2 p-1.5 rounded-lg hover:bg-teal-100/50 transition cursor-pointer"
                    >
                      <span className="truncate">{art.title}</span>
                      <span className="material-symbols-outlined text-xs text-teal-600 shrink-0">arrow_forward</span>
                    </button>
                  ))}
                </div>
              </div>
            )}

            {/* In-Modal Article Reader View */}
            {readingArticle ? (
              <div className="p-4 bg-zinc-50 rounded-2xl border border-zinc-200 space-y-3 text-xs">
                <div className="flex items-center justify-between pb-2 border-b border-zinc-200">
                  <h4 className="font-bold text-zinc-900 text-sm">{readingArticle.title}</h4>
                  <button
                    type="button"
                    onClick={() => setReadingArticle(null)}
                    className="text-xs font-semibold text-zinc-500 hover:text-zinc-800 cursor-pointer"
                  >
                    Back to form
                  </button>
                </div>
                <p className="text-zinc-700 text-xs leading-relaxed whitespace-pre-line">{readingArticle.content}</p>
                <div className="flex justify-end gap-2 pt-2 border-t border-zinc-200">
                  <button
                    type="button"
                    onClick={onClose}
                    className="px-3.5 py-1.5 bg-emerald-700 hover:bg-emerald-800 text-white rounded-xl text-xs font-bold transition cursor-pointer"
                  >
                    This Solved My Issue
                  </button>
                  <button
                    type="button"
                    onClick={() => setReadingArticle(null)}
                    className="px-3.5 py-1.5 border border-zinc-300 hover:bg-zinc-100 text-zinc-700 rounded-xl text-xs font-bold transition cursor-pointer"
                  >
                    Continue Creating Ticket
                  </button>
                </div>
              </div>
            ) : (
              <>

            {/* Category & Priority Selectors */}
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="block text-xs font-bold text-zinc-700 mb-1">Issue Category</label>
                <select
                  value={category}
                  onChange={(e) => setCategory(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl border border-zinc-300 text-xs text-zinc-800 outline-none focus:border-[#295255]"
                >
                  <option value="billing">Billing & Financial</option>
                  <option value="technical">Technical & Video</option>
                  <option value="appointment">Appointment & Schedule</option>
                  <option value="insurance">Insurance Reimbursement</option>
                  <option value="clinical">Clinical & Prescription</option>
                  <option value="account_access">Account Access</option>
                  <option value="general">General Support</option>
                </select>
              </div>
              <div>
                <label className="block text-xs font-bold text-zinc-700 mb-1">Urgency Level</label>
                <select
                  value={priority}
                  onChange={(e) => setPriority(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl border border-zinc-300 text-xs text-zinc-800 outline-none focus:border-[#295255]"
                >
                  <option value="low">Low (General enquiry)</option>
                  <option value="medium">Medium (Standard issue)</option>
                  <option value="high">High (Needs fast resolution)</option>
                  <option value="urgent">Urgent (Immediate attention)</option>
                </select>
              </div>
            </div>

            {/* Subject */}
            <div>
              <label className="block text-xs font-bold text-zinc-700 mb-1">
                Subject <span className="text-red-500">*</span>
              </label>
              <input
                type="text"
                required
                value={subject}
                onChange={(e) => setSubject(e.target.value)}
                placeholder="Brief summary of the problem..."
                className="w-full px-3.5 py-2 rounded-xl border border-zinc-300 text-xs text-zinc-800 outline-none focus:border-[#295255]"
              />
            </div>

            {/* Description */}
            <div>
              <label className="block text-xs font-bold text-zinc-700 mb-1">
                Description <span className="text-red-500">*</span>
              </label>
              <textarea
                rows={3}
                required
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                placeholder="Provide specific details about what happened or what help you need..."
                className="w-full px-3.5 py-2 rounded-xl border border-zinc-300 text-xs text-zinc-800 outline-none focus:border-[#295255] resize-none"
              />
            </div>

            {/* Technical Diagnostics Option for Video Consultation */}
            {sourceModule === "video_consultation" && (
              <label className="flex items-center gap-2 p-2.5 bg-zinc-50 rounded-xl border border-zinc-200 cursor-pointer">
                <input
                  type="checkbox"
                  checked={includeDiagnostics}
                  onChange={(e) => setIncludeDiagnostics(e.target.checked)}
                  className="rounded text-[#295255] focus:ring-[#295255]"
                />
                <span className="text-[11px] text-zinc-700 font-medium">
                  Attach recent WebRTC video/audio telemetry diagnostics for faster troubleshooting
                </span>
              </label>
            )}

            {submitError && (
              <p className="text-xs text-red-700 bg-red-50 border border-red-200 rounded-xl p-2.5">
                {submitError}
              </p>
            )}

            {/* Footer Buttons */}
            <div className="flex justify-end gap-3 pt-3 border-t border-zinc-100">
              <button
                type="button"
                disabled={submitting}
                onClick={onClose}
                className="px-4 py-2.5 font-semibold text-zinc-700 border border-zinc-300 rounded-xl hover:bg-zinc-50 transition cursor-pointer disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={submitting || checkingRelated}
                className="px-5 py-2.5 font-bold text-white bg-[#295255] hover:bg-[#1f3f41] rounded-xl transition cursor-pointer disabled:opacity-50 shadow-sm"
              >
                {submitting ? "Submitting Request…" : "Submit Support Ticket"}
              </button>
            </div>
            </>
            )}
          </form>
        )}
      </div>
    </div>
  );
}
