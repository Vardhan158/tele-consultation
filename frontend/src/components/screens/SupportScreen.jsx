import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { portalSupportApi } from "../../lib/api";
import TicketFiles, { FilePicker, useTicketFiles } from "./TicketFiles";

const PORTAL_CONFIG = {
  patient: {
    heading: "A little help goes a long way",
    subtitle:
      "Manage your support tickets, follow conversations with our support team, and track resolutions.",
    searchPlaceholder: 'Try "reschedule" or "join a video visit"',
    categories: [
      { value: "video_connection", label: "Video & audio connection" },
      { value: "appointments", label: "Appointment booking & rescheduling" },
      { value: "billing", label: "Payments & refunds" },
      { value: "records", label: "Medical records access" },
      { value: "insurance", label: "Insurance & reimbursement" },
      { value: "account_access", label: "Account & sign-in" },
      { value: "general", label: "General portal assistance" },
    ],
    quickCards: [
      {
        id: "appointments",
        icon: "calendar_month",
        title: "Appointments",
        desc: "Booking, changes & cancellations",
        targetTab: "appointments",
      },
      {
        id: "video",
        icon: "videocam",
        title: "Video visits",
        desc: "Devices, connection & joining",
        targetTab: "appointments",
      },
      {
        id: "payments",
        icon: "credit_card",
        title: "Payments",
        desc: "Receipts, charges & refunds",
        targetTab: "payments",
      },
    ],
    faqs: [
      {
        id: "faq-1",
        category: "video",
        question: "How do I join my video appointment?",
        answer:
          "Open My appointments and select your visit. The waiting room opens 15 minutes before your scheduled time. Allow camera and microphone access, test your setup, then check in.",
      },
      {
        id: "faq-2",
        category: "appointments",
        question: "Can I reschedule my appointment?",
        answer:
          'Yes. Go to My appointments, select your upcoming visit, and choose "Reschedule". You can pick a new available slot in your doctor\'s clinic timezone.',
      },
      {
        id: "faq-3",
        category: "payments",
        question: "When will I receive my refund?",
        answer:
          "Refunds for cancelled appointments are initiated immediately and typically post to your original payment method within 5–10 business days.",
      },
      {
        id: "faq-4",
        category: "records",
        question: "How do I share a medical record?",
        answer:
          "Upload PDFs or images under Medical records. Your care team can also review and attach records during consultations.",
      },
    ],
    showMedicalAdviceBanner: true,
  },
  doctor: {
    heading: "Doctor Help & Support Center",
    subtitle:
      "Report consultation, schedule, clinical workflow, or payout issues and track support responses.",
    searchPlaceholder: 'Try "WebRTC", "availability slots", or "TDS payout"',
    categories: [
      { value: "technical", label: "Video consultation & WebRTC" },
      { value: "schedule", label: "Schedule & availability slots" },
      { value: "clinical", label: "Clinical notes & e-prescriptions" },
      { value: "billing", label: "Payouts, TDS & fee tiers" },
      { value: "account_access", label: "Account, credentials & MFA" },
      { value: "general", label: "General clinician support" },
    ],
    quickCards: [
      {
        id: "schedule",
        icon: "schedule",
        title: "Schedules & Slots",
        desc: "Manage shifts & availability",
        targetTab: "doctor-availability",
      },
      {
        id: "video",
        icon: "videocam",
        title: "Consultations",
        desc: "Queue, admit & WebRTC checks",
        targetTab: "doctor-appointments",
      },
      {
        id: "payouts",
        icon: "account_balance_wallet",
        title: "Payouts & MFA",
        desc: "Earnings ledger & security",
        targetTab: "doctor-settings",
      },
    ],
    faqs: [
      {
        id: "doc-faq-1",
        category: "video",
        question: "What if a patient cannot connect to the video room?",
        answer:
          "Verify your consultation status in Appointments, retry signaling via Reconnect, and submit an urgent Technical ticket below with the appointment ID if audio/video fails.",
      },
      {
        id: "doc-faq-2",
        category: "schedule",
        question: "How do clinic timezone slots work when adding availability?",
        answer:
          "All availability slots are created in the clinic timezone (Asia/Kolkata IST) and synchronized automatically across Patient and Clinic Admin portals.",
      },
      {
        id: "doc-faq-3",
        category: "payouts",
        question: "Where can I inspect my Section 194J TDS deductions?",
        answer:
          "Open Settings to view your Doctor Earnings & TDS Ledger breakdown, or open a Billing ticket for payout reconciliation queries.",
      },
    ],
    showMedicalAdviceBanner: false,
  },
  clinic_admin: {
    heading: "Clinic Admin Help & Support",
    subtitle:
      "Submit clinic operations, onboarding, billing reconciliation, or platform tickets directly to Support Staff.",
    searchPlaceholder: 'Try "doctor approval", "reconciliation", or "escalation"',
    categories: [
      { value: "account_access", label: "Doctor onboarding & approvals" },
      { value: "schedule", label: "Clinic schedules & blocked dates" },
      { value: "billing", label: "Payments, refunds & reconciliation" },
      { value: "insurance", label: "Insurance claims & providers" },
      { value: "technical", label: "Platform & consultation operations" },
      { value: "general", label: "General clinic administration" },
    ],
    quickCards: [
      {
        id: "doctors",
        icon: "badge",
        title: "Doctor Approvals",
        desc: "Credentials & onboarding status",
        targetTab: "clinic-doctors",
      },
      {
        id: "appointments",
        icon: "calendar_month",
        title: "Clinic Appointments",
        desc: "Reassign, reschedule & SLA queue",
        targetTab: "clinic-appointments",
      },
      {
        id: "payments",
        icon: "payments",
        title: "Payment Oversight",
        desc: "Reconciliation & payout ledgers",
        targetTab: "clinic-payments",
      },
    ],
    faqs: [
      {
        id: "adm-faq-1",
        category: "doctors",
        question: "How are clinic admin tickets handled by Support Staff?",
        answer:
          "Tickets submitted here enter the Support Staff Desk immediately with Clinic Admin attribution so support agents can assign, reply, escalate, and record resolution history.",
      },
      {
        id: "adm-faq-2",
        category: "payments",
        question: "How do I flag a payment reconciliation discrepancy?",
        answer:
          "Create a ticket under Payments, refunds & reconciliation with High priority and include the appointment or transaction reference ID.",
      },
      {
        id: "adm-faq-3",
        category: "appointments",
        question: "Where do I manage Support Staff accounts for the clinic?",
        answer:
          "Use the Support staff tab in your Clinic Admin workspace to provision or deactivate Support Staff agents.",
      },
    ],
    showMedicalAdviceBanner: false,
  },
};

const STATUS_BADGE = {
  new: "bg-sky-50 text-sky-700 border-sky-200",
  open: "bg-[#E8F3F3] text-[#185A4D] border-[#25836F]/25",
  in_progress: "bg-indigo-50 text-indigo-700 border-indigo-200",
  waiting_for_user: "bg-amber-50 text-amber-800 border-amber-200",
  escalated: "bg-purple-50 text-purple-800 border-purple-200",
  resolved: "bg-emerald-50 text-emerald-800 border-emerald-200",
  closed: "bg-slate-100 text-slate-700 border-slate-200",
  reopened: "bg-orange-50 text-orange-800 border-orange-200",
};

const PRIORITY_BADGE = {
  low: "bg-slate-100 text-slate-700 border-slate-200",
  medium: "bg-sky-50 text-sky-700 border-sky-200",
  high: "bg-amber-50 text-amber-800 border-amber-200",
  urgent: "bg-red-50 text-red-700 border-red-200",
};

function formatDateTime(value) {
  if (!value) return "—";
  const dt = new Date(value);
  if (Number.isNaN(dt.getTime())) return String(value);
  return dt.toLocaleString("en-IN", {
    timeZone: "Asia/Kolkata",
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

function formatLabel(value) {
  return String(value || "")
    .replaceAll("_", " ")
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

export default function SupportScreen({
  onNavigate,
  portalRole = "patient",
  user = null,
}) {
  const effectiveRole =
    portalRole === "doctor" || user?.role === "doctor"
      ? "doctor"
      : portalRole === "clinic_admin" || user?.role === "clinic_admin"
        ? "clinic_admin"
        : "patient";
  const cfg = PORTAL_CONFIG[effectiveRole] || PORTAL_CONFIG.patient;
  const draftFiles = useTicketFiles();

  // Knowledge Base State (Checkpoint 15 Dynamic Multilingual API)
  const [faqSearch, setFaqSearch] = useState("");
  const [selectedFaqCategory, setSelectedFaqCategory] = useState(null);
  const [selectedLanguage, setSelectedLanguage] = useState("en");
  const [kbArticles, setKbArticles] = useState([]);
  const [loadingKb, setLoadingKb] = useState(false);
  const [kbFallbackNotice, setKbFallbackNotice] = useState(null);
  const [selectedArticleModal, setSelectedArticleModal] = useState(null);
  const [openFaqIds, setOpenFaqIds] = useState([]);

  const loadKnowledgeBase = useCallback(async () => {
    setLoadingKb(true);
    try {
      const res = await portalSupportApi.searchKnowledgeBase({
        q: faqSearch,
        category: selectedFaqCategory || "",
        language: selectedLanguage,
      });
      setKbArticles(res.items || []);
      setKbFallbackNotice(res.fallback_notice || null);
    } catch {
      setKbArticles([]);
    } finally {
      setLoadingKb(false);
    }
  }, [faqSearch, selectedFaqCategory, selectedLanguage]);

  useEffect(() => {
    loadKnowledgeBase();
  }, [selectedFaqCategory, selectedLanguage, loadKnowledgeBase]);

  const handleArticleFeedback = async (artId, vote) => {
    try {
      const res = await portalSupportApi.submitArticleFeedback(artId, { vote });
      setKbArticles((prev) =>
        prev.map((art) => {
          if (art.id === artId) {
            const tot = res.helpful_count + res.not_helpful_count;
            return {
              ...art,
              helpful_count: res.helpful_count,
              not_helpful_count: res.not_helpful_count,
              helpfulness_pct: tot > 0 ? Math.round((res.helpful_count / tot) * 100) : null,
            };
          }
          return art;
        }),
      );
    } catch {
      // Handled silently
    }
  };

  // My Support Tickets State (real MongoDB data)
  const [tickets, setTickets] = useState([]);
  const [loadingTickets, setLoadingTickets] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [priorityFilter, setPriorityFilter] = useState("");
  const [ticketSearch, setTicketSearch] = useState("");

  // Selected Ticket Details State
  const [selectedTicketId, setSelectedTicketId] = useState(null);
  const [selectedTicket, setSelectedTicket] = useState(null);
  const [loadingDetail, setLoadingDetail] = useState(false);

  // Create Ticket Form / Modal State
  const [showTicketModal, setShowTicketModal] = useState(false);
  const [ticketCategory, setTicketCategory] = useState(
    cfg.categories[0]?.value || "general",
  );
  const [ticketPriority, setTicketPriority] = useState("medium");
  const [ticketSubject, setTicketSubject] = useState("");
  const [ticketAppointmentId, setTicketAppointmentId] = useState("");
  const [ticketDescription, setTicketDescription] = useState("");
  const [creatingTicket, setCreatingTicket] = useState(false);
  const [createError, setCreateError] = useState("");
  const [createNotice, setCreateNotice] = useState("");

  // Related Ticket Suggestion Modal State
  const [relatedTickets, setRelatedTickets] = useState([]);
  const [showRelatedModal, setShowRelatedModal] = useState(false);
  const idempotencyKeyRef = useRef(null);

  // Conversation Reply & Reopen State
  const [replyText, setReplyText] = useState("");
  const [sendingReply, setSendingReply] = useState(false);
  const [replyError, setReplyError] = useState("");
  const [showReopenBox, setShowReopenBox] = useState(false);
  const [reopenReason, setReopenReason] = useState("");
  const [reopening, setReopening] = useState(false);
  const [acceptingResolution, setAcceptingResolution] = useState(false);

  useEffect(() => {
    setTicketCategory(cfg.categories[0]?.value || "general");
    setOpenFaqIds([cfg.faqs[0]?.id].filter(Boolean));
    setSelectedFaqCategory(null);
  }, [effectiveRole]); // eslint-disable-line react-hooks/exhaustive-deps

  const loadTickets = useCallback(
    async ({ selectId = null } = {}) => {
      setLoadingTickets(true);
      setLoadError("");
      try {
        const items = await portalSupportApi.tickets({
          status: statusFilter,
          priority: priorityFilter,
          q: ticketSearch,
        });
        const list = Array.isArray(items) ? items : [];
        setTickets(list);
        const preferredId = selectId || selectedTicketId || list[0]?.id || null;
        if (preferredId) {
          const match = list.find((t) => t.id === preferredId) || list[0] || null;
          setSelectedTicketId(match?.id || null);
          if (match) setSelectedTicket(match);
        } else {
          setSelectedTicketId(null);
          setSelectedTicket(null);
        }
      } catch (err) {
        setLoadError(err.message || "Unable to load support tickets.");
        setTickets([]);
      } finally {
        setLoadingTickets(false);
      }
    },
    [statusFilter, priorityFilter, ticketSearch, selectedTicketId],
  );

  useEffect(() => {
    loadTickets();
  }, [statusFilter, priorityFilter]); // eslint-disable-line react-hooks/exhaustive-deps

  const openTicketDetail = async (ticket) => {
    if (!ticket?.id) return;
    setSelectedTicketId(ticket.id);
    setSelectedTicket(ticket);
    setReplyError("");
    setShowReopenBox(false);
    setLoadingDetail(true);
    try {
      const fresh = await portalSupportApi.ticketDetails(ticket.id);
      if (fresh?.id) {
        setSelectedTicket(fresh);
        setTickets((prev) =>
          prev.map((item) => (item.id === fresh.id ? fresh : item)),
        );
      }
    } catch (err) {
      setReplyError(err.message || "Unable to refresh ticket details.");
    } finally {
      setLoadingDetail(false);
    }
  };

  function closeTicketModal() {
    draftFiles.reset();
    setShowTicketModal(false);
  }

  const handleCreateTicket = async (e, forceCreate = false) => {
    if (e) e.preventDefault();
    setCreateError("");
    setCreateNotice("");
    if (ticketSubject.trim().length < 3) {
      setCreateError("Subject must be at least 3 characters.");
      return;
    }
    if (ticketDescription.trim().length < 5) {
      setCreateError("Please describe your issue in at least 5 characters.");
      return;
    }

    if (!idempotencyKeyRef.current) {
      idempotencyKeyRef.current = `idem-${Date.now()}-${Math.random().toString(36).substring(2, 8)}`;
    }

    if (!forceCreate) {
      try {
        const relatedRes = await portalSupportApi.checkRelatedTickets({
          category: ticketCategory,
          appointment_id: ticketAppointmentId.trim() || undefined,
        });
        if (relatedRes.has_related && relatedRes.related_tickets?.length > 0) {
          setRelatedTickets(relatedRes.related_tickets);
          setShowRelatedModal(true);
          return;
        }
      } catch {
        // Continue to create ticket if check fails
      }
    }

    setCreatingTicket(true);
    try {
      const created = await portalSupportApi.createTicket({
        category: ticketCategory,
        priority: ticketPriority,
        subject: ticketSubject.trim(),
        description: ticketDescription.trim(),
        appointment_id: ticketAppointmentId.trim() || null,
        idempotency_key: idempotencyKeyRef.current,
      });
      idempotencyKeyRef.current = null;
      const failed = await draftFiles.send(created.id);
      setTicketSubject("");
      setTicketDescription("");
      setTicketAppointmentId("");
      setTicketPriority("medium");
      closeTicketModal();
      setShowRelatedModal(false);
      setCreateNotice(
        `Ticket #${created.id} submitted and routed to Support Staff.` +
          (failed ? ` Attachment upload failed. Retry from ticket details. ${failed}` : ""),
      );
      setSelectedTicketId(created.id);
      setSelectedTicket(created);
      await loadTickets({ selectId: created.id });
    } catch (err) {
      setCreateError(err.message || "Unable to submit support ticket.");
    } finally {
      setCreatingTicket(false);
    }
  };

  const handleSendReply = async (e) => {
    e.preventDefault();
    if (!selectedTicket?.id || !replyText.trim()) return;
    setReplyError("");
    setSendingReply(true);
    try {
      const updated = await portalSupportApi.reply(
        selectedTicket.id,
        replyText.trim(),
      );
      setReplyText("");
      setSelectedTicket(updated);
      setTickets((prev) =>
        prev.map((t) => (t.id === updated.id ? updated : t)),
      );
    } catch (err) {
      setReplyError(err.message || "Unable to send reply.");
    } finally {
      setSendingReply(false);
    }
  };

  const handleReopenTicket = async (e) => {
    e.preventDefault();
    if (!selectedTicket?.id || reopenReason.trim().length < 3) {
      setReplyError("Please provide a short reason (at least 3 characters) to reopen.");
      return;
    }
    setReplyError("");
    setReopening(true);
    try {
      const updated = await portalSupportApi.reopen(
        selectedTicket.id,
        reopenReason.trim(),
      );
      setReopenReason("");
      setShowReopenBox(false);
      setSelectedTicket(updated);
      setTickets((prev) =>
        prev.map((t) => (t.id === updated.id ? updated : t)),
      );
    } catch (err) {
      setReplyError(err.message || "Unable to reopen ticket.");
    } finally {
      setReopening(false);
    }
  };

  const handleAcceptResolution = async () => {
    if (!selectedTicket?.id) return;
    setReplyError("");
    setAcceptingResolution(true);
    try {
      const updated = await portalSupportApi.acceptResolution(
        selectedTicket.id,
        "Resolution accepted by ticket requester",
      );
      setSelectedTicket(updated);
      setTickets((prev) =>
        prev.map((t) => (t.id === updated.id ? updated : t)),
      );
    } catch (err) {
      setReplyError(err.message || "Unable to accept resolution.");
    } finally {
      setAcceptingResolution(false);
    }
  };

  const toggleFaq = (id) => {
    setOpenFaqIds((prev) =>
      prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id],
    );
  };

  const filteredFaqs = useMemo(() => {
    return cfg.faqs.filter((faq) => {
      if (selectedFaqCategory && faq.category !== selectedFaqCategory)
        return false;
      if (!faqSearch.trim()) return true;
      const q = faqSearch.toLowerCase();
      return (
        faq.question.toLowerCase().includes(q) ||
        faq.answer.toLowerCase().includes(q)
      );
    });
  }, [cfg.faqs, selectedFaqCategory, faqSearch]);

  const openTicketCount = useMemo(
    () =>
      tickets.filter(
        (t) => !["resolved", "closed"].includes((t.status || "").toLowerCase()),
      ).length,
    [tickets],
  );
  const resolvedTicketCount = useMemo(
    () =>
      tickets.filter((t) =>
        ["resolved", "closed"].includes((t.status || "").toLowerCase()),
      ).length,
    [tickets],
  );

  const selectedStatus = (selectedTicket?.status || "open").toLowerCase();
  const selectedPriority = (selectedTicket?.priority || "medium").toLowerCase();

  return (
    <div className="w-full bg-[#F0F5F7] px-2 sm:px-4 lg:px-6 py-4 lg:py-6">
      <div className="mx-auto max-w-7xl space-y-6">
        {/* Portal Header */}
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
          <div>
            <h1 className="text-2xl sm:text-3xl font-bold text-[#162623] tracking-tight">
              {cfg.heading}
            </h1>
            <p className="mt-1 text-xs sm:text-sm text-[#577877]">
              {cfg.subtitle}
            </p>
          </div>
          <div className="flex items-center gap-2.5 shrink-0">
            <button
              type="button"
              onClick={() => loadTickets()}
              className="px-3.5 py-2.5 rounded-xl bg-white border border-[#577877]/20 text-xs font-semibold text-[#162623] hover:bg-[#E8F3F3] transition cursor-pointer inline-flex items-center gap-1.5"
            >
              <span className="material-symbols-outlined text-base text-[#25836F]">
                refresh
              </span>
              <span>Refresh</span>
            </button>
            <button
              type="button"
              onClick={() => {
                setCreateError("");
                setShowTicketModal(true);
              }}
              className="px-4 py-2.5 rounded-xl bg-[#185A4D] hover:bg-[#25836F] text-white text-xs sm:text-sm font-semibold shadow-sm transition cursor-pointer inline-flex items-center gap-2"
            >
              <span className="material-symbols-outlined text-base">add</span>
              <span>Create Support Ticket</span>
            </button>
          </div>
        </div>

        {createNotice && (
          <div className="rounded-2xl bg-emerald-50 border border-emerald-200 px-4 py-3 flex items-center justify-between gap-3 text-xs text-emerald-900">
            <div className="flex items-center gap-2 font-semibold">
              <span className="material-symbols-outlined text-base text-emerald-700">
                check_circle
              </span>
              <span>{createNotice}</span>
            </div>
            <button
              type="button"
              onClick={() => setCreateNotice("")}
              className="text-emerald-700 hover:text-emerald-900 font-bold cursor-pointer"
            >
              Dismiss
            </button>
          </div>
        )}

        {/* Dedicated Support Ticket Workspace (My Tickets + Ticket Details + Status/Priority + Conversation + Resolution History) */}
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
          {/* Left Column (5 cols): My Support Tickets */}
          <div className="lg:col-span-5 bg-white rounded-2xl border border-[#577877]/15 p-5 shadow-[0_4px_20px_-2px_rgba(22,38,35,0.05)] space-y-4">
            <div className="flex items-center justify-between gap-2">
              <div>
                <h2 className="text-base font-bold text-[#162623]">
                  My Support Tickets
                </h2>
                <p className="text-[11px] text-[#577877]">
                  {openTicketCount} active · {resolvedTicketCount} resolved
                </p>
              </div>
              <span className="px-2.5 py-1 rounded-full bg-[#E8F3F3] text-[#185A4D] text-[11px] font-bold">
                {tickets.length} total
              </span>
            </div>

            {/* Search & Filters */}
            <div className="space-y-2.5">
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  loadTickets();
                }}
                className="relative"
              >
                <span className="material-symbols-outlined text-base text-[#577877] absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none">
                  search
                </span>
                <input
                  type="text"
                  value={ticketSearch}
                  onChange={(e) => setTicketSearch(e.target.value)}
                  placeholder="Search by ticket ID or subject..."
                  className="w-full pl-9 pr-3 py-2 rounded-xl border border-[#577877]/20 text-xs text-[#162623] focus:outline-none focus:border-[#25836F]"
                />
              </form>
              <div className="grid grid-cols-2 gap-2">
                <select
                  aria-label="Filter tickets by status"
                  value={statusFilter}
                  onChange={(e) => setStatusFilter(e.target.value)}
                  className="px-3 py-2 rounded-xl border border-[#577877]/20 text-xs text-[#162623] bg-white focus:outline-none focus:border-[#25836F]"
                >
                  <option value="">All Statuses</option>
                  <option value="open">Open</option>
                  <option value="in_progress">In Progress</option>
                  <option value="waiting_for_user">Waiting For User</option>
                  <option value="escalated">Escalated</option>
                  <option value="resolved">Resolved</option>
                  <option value="closed">Closed</option>
                  <option value="reopened">Reopened</option>
                </select>
                <select
                  aria-label="Filter tickets by priority"
                  value={priorityFilter}
                  onChange={(e) => setPriorityFilter(e.target.value)}
                  className="px-3 py-2 rounded-xl border border-[#577877]/20 text-xs text-[#162623] bg-white focus:outline-none focus:border-[#25836F]"
                >
                  <option value="">All Priorities</option>
                  <option value="urgent">Urgent</option>
                  <option value="high">High</option>
                  <option value="medium">Medium</option>
                  <option value="low">Low</option>
                </select>
              </div>
            </div>

            {loadError && (
              <div className="rounded-xl bg-red-50 border border-red-200 p-3 text-xs text-red-700">
                {loadError}
              </div>
            )}

            {/* Ticket List */}
            {loadingTickets ? (
              <div className="py-10 text-center text-xs text-[#577877]">
                Loading your support tickets…
              </div>
            ) : tickets.length === 0 ? (
              <div className="py-10 px-4 text-center rounded-xl bg-[#F0F5F7]/70 border border-dashed border-[#577877]/25 space-y-2.5">
                <span className="material-symbols-outlined text-3xl text-[#25836F]">
                  support_agent
                </span>
                <p className="text-xs font-bold text-[#162623]">
                  No support tickets found
                </p>
                <p className="text-[11px] text-[#577877]">
                  Create a support ticket anytime and track its status, replies,
                  and resolution history here.
                </p>
                <button
                  type="button"
                  onClick={() => setShowTicketModal(true)}
                  className="mt-1 px-4 py-2 rounded-xl bg-[#185A4D] text-white text-xs font-semibold hover:bg-[#25836F] transition cursor-pointer"
                >
                  Create Support Ticket
                </button>
              </div>
            ) : (
              <div className="space-y-2.5 max-h-[540px] overflow-y-auto pr-1">
                {tickets.map((t) => {
                  const st = (t.status || "open").toLowerCase();
                  const pr = (t.priority || "medium").toLowerCase();
                  const isSelected = selectedTicket?.id === t.id;
                  return (
                    <button
                      key={t.id}
                      type="button"
                      onClick={() => openTicketDetail(t)}
                      className={`w-full text-left p-3.5 rounded-xl border transition cursor-pointer space-y-2 ${
                        isSelected
                          ? "border-[#185A4D] bg-[#E8F3F3]/60 ring-2 ring-[#25836F]/20"
                          : "border-[#577877]/15 bg-white hover:border-[#25836F]/40"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-mono text-[11px] font-bold text-[#185A4D]">
                          {t.id}
                        </span>
                        <div className="flex items-center gap-1.5 flex-wrap justify-end">
                          <span
                            className={`text-[10px] font-bold px-2 py-0.5 rounded-full border uppercase ${
                              PRIORITY_BADGE[pr] || PRIORITY_BADGE.medium
                            }`}
                          >
                            {pr}
                          </span>
                          <span
                            className={`text-[10px] font-bold px-2 py-0.5 rounded-full border uppercase ${
                              STATUS_BADGE[st] || STATUS_BADGE.open
                            }`}
                          >
                            {st.replaceAll("_", " ")}
                          </span>
                        </div>
                      </div>

                      <p className="text-xs sm:text-sm font-bold text-[#162623] line-clamp-1">
                        {t.subject}
                      </p>

                      <div className="flex items-center justify-between text-[11px] text-[#577877]">
                        <span>{formatLabel(t.category)}</span>
                        <span className="inline-flex items-center gap-2">
                          <span className="inline-flex items-center gap-0.5">
                            <span className="material-symbols-outlined text-xs">
                              chat_bubble_outline
                            </span>
                            {t.replies?.length || 0}
                          </span>
                          <span>{formatDateTime(t.updated_at || t.created_at)}</span>
                        </span>
                      </div>
                    </button>
                  );
                })}
              </div>
            )}
          </div>

          {/* Right Column (7 cols): Ticket Details, Status & Priority, Conversation & Replies, Resolution History */}
          <div className="lg:col-span-7 bg-white rounded-2xl border border-[#577877]/15 p-5 sm:p-6 shadow-[0_4px_20px_-2px_rgba(22,38,35,0.05)] space-y-5">
            {!selectedTicket ? (
              <div className="py-16 text-center space-y-3 text-[#577877]">
                <span className="material-symbols-outlined text-4xl text-[#25836F]/70">
                  headset_mic
                </span>
                <div>
                  <p className="text-sm font-bold text-[#162623]">
                    Ticket Details
                  </p>
                  <p className="text-xs mt-1">
                    Select a ticket from My Support Tickets or create a new
                    ticket to view status, priority, conversation replies, and
                    resolution history.
                  </p>
                </div>
              </div>
            ) : (
              <div className="space-y-5">
                {/* Ticket Details Header + Status & Priority */}
                <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-3 pb-4 border-b border-[#577877]/15">
                  <div className="space-y-1.5 min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-xs font-bold text-[#185A4D] bg-[#E8F3F3] px-2.5 py-0.5 rounded-lg">
                        {selectedTicket.id}
                      </span>
                      <span className="text-[11px] font-semibold px-2.5 py-0.5 rounded-full bg-[#F0F5F7] text-[#162623]">
                        {formatLabel(selectedTicket.category)}
                      </span>
                      {selectedTicket.appointment_id && (
                        <span className="text-[11px] font-mono px-2.5 py-0.5 rounded-full bg-slate-100 text-[#577877]">
                          Ref: {selectedTicket.appointment_id}
                        </span>
                      )}
                      {loadingDetail && (
                        <span className="text-[11px] text-[#577877]">
                          Syncing…
                        </span>
                      )}
                    </div>
                    <h2 className="text-lg font-bold text-[#162623]">
                      {selectedTicket.subject}
                    </h2>
                    <p className="text-[11px] text-[#577877]">
                      Submitted {formatDateTime(selectedTicket.created_at)}
                      {selectedTicket.assigned_to_name
                        ? ` · Assigned to ${selectedTicket.assigned_to_name}`
                        : " · Awaiting support agent assignment"}
                    </p>
                  </div>

                  {/* Ticket Status and Priority */}
                  <div className="flex flex-wrap items-center gap-2 shrink-0">
                    <div className="text-right">
                      <span className="block text-[10px] uppercase tracking-wider text-[#577877] font-semibold">
                        Status
                      </span>
                      <span
                        className={`inline-block mt-0.5 text-xs font-bold px-3 py-1 rounded-full border uppercase ${
                          STATUS_BADGE[selectedStatus] || STATUS_BADGE.open
                        }`}
                      >
                        {selectedStatus.replaceAll("_", " ")}
                      </span>
                    </div>
                    <div className="text-right">
                      <span className="block text-[10px] uppercase tracking-wider text-[#577877] font-semibold">
                        Priority
                      </span>
                      <span
                        className={`inline-block mt-0.5 text-xs font-bold px-3 py-1 rounded-full border uppercase ${
                          PRIORITY_BADGE[selectedPriority] ||
                          PRIORITY_BADGE.medium
                        }`}
                      >
                        {selectedPriority}
                      </span>
                    </div>
                    <div className="text-right">
                      <span className="block text-[10px] uppercase tracking-wider text-[#577877] font-semibold">
                        SLA Target
                      </span>
                      <span
                        className={`inline-block mt-0.5 text-xs font-bold px-3 py-1 rounded-full border uppercase ${
                          !selectedTicket.sla || !selectedTicket.sla.is_configured || selectedTicket.sla.status === "not_configured"
                            ? "bg-slate-100 text-slate-600 border-slate-200"
                            : selectedTicket.sla.is_paused
                              ? "bg-purple-100 text-purple-800 border-purple-200"
                              : selectedTicket.sla.status === "breached" || selectedTicket.sla.status === "completed_breached"
                                ? "bg-red-100 text-red-700 border-red-200"
                                : "bg-emerald-100 text-emerald-800 border-emerald-200"
                        }`}
                      >
                        {!selectedTicket.sla || !selectedTicket.sla.is_configured || selectedTicket.sla.status === "not_configured"
                          ? "Not Configured"
                          : selectedTicket.sla.is_paused
                            ? "Paused"
                            : selectedTicket.sla.status.replaceAll("_", " ")}
                      </span>
                    </div>
                  </div>
                </div>

                {/* SLA & Escalation Strip */}
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 text-xs">
                  <div className="rounded-xl bg-[#F0F5F7] px-3.5 py-2.5">
                    <span className="text-[10px] uppercase font-semibold text-[#577877] block">
                      Response SLA Target
                    </span>
                    <span className="font-bold text-[#162623]">
                      {selectedTicket.sla?.hours_target || 12}h (
                      {formatLabel(selectedTicket.sla?.status || "on_track")})
                    </span>
                  </div>
                  <div className="rounded-xl bg-[#F0F5F7] px-3.5 py-2.5">
                    <span className="text-[10px] uppercase font-semibold text-[#577877] block">
                      Assigned Support Agent
                    </span>
                    <span className="font-bold text-[#162623]">
                      {selectedTicket.assigned_to_name || "Unassigned Queue"}
                    </span>
                  </div>
                  <div className="rounded-xl bg-[#F0F5F7] px-3.5 py-2.5">
                    <span className="text-[10px] uppercase font-semibold text-[#577877] block">
                      Escalation Status
                    </span>
                    <span className="font-bold text-[#162623]">
                      {selectedTicket.escalated_to
                        ? `${selectedTicket.escalated_to}${selectedTicket.escalation_status ? ` (${selectedTicket.escalation_status})` : ""}`
                        : "Not escalated"}
                    </span>
                  </div>
                </div>

                {/* Issue Description */}
                <div className="space-y-1.5">
                  <h3 className="text-xs font-bold uppercase tracking-wider text-[#577877]">
                    Ticket Description
                  </h3>
                  <p className="text-xs sm:text-sm text-[#162623] bg-[#F0F5F7]/70 rounded-xl p-4 border border-[#577877]/15 whitespace-pre-wrap leading-relaxed">
                    {selectedTicket.description}
                  </p>
                </div>

                {effectiveRole === "patient" && (
                  <TicketFiles key={selectedTicket.id} id={selectedTicket.id} />
                )}
                {/* Conversation and Replies */}
                <div className="space-y-3 pt-2 border-t border-[#577877]/15">
                  <div className="flex items-center justify-between">
                    <h3 className="text-xs font-bold uppercase tracking-wider text-[#577877] flex items-center gap-1.5">
                      <span className="material-symbols-outlined text-base text-[#25836F]">
                        forum
                      </span>
                      Conversation and Replies
                    </h3>
                    <span className="text-[11px] text-[#577877]">
                      {selectedTicket.replies?.length || 0} messages
                    </span>
                  </div>

                  {!selectedTicket.replies?.length ? (
                    <div className="rounded-xl bg-[#F0F5F7]/60 border border-[#577877]/10 p-4 text-xs text-[#577877]">
                      No replies yet. Add a message below if you have extra
                      details or updates for the support team.
                    </div>
                  ) : (
                    <div className="space-y-2.5 max-h-64 overflow-y-auto pr-1">
                      {selectedTicket.replies.map((reply) => {
                        const isSupport =
                          (reply.author_role || "").toLowerCase() === "support";
                        return (
                          <div
                            key={reply.id}
                            className={`p-3.5 rounded-xl border text-xs space-y-1.5 ${
                              isSupport
                                ? "bg-[#E8F3F3]/80 border-[#25836F]/25 mr-6"
                                : "bg-white border-[#577877]/20 ml-6"
                            }`}
                          >
                            <div className="flex items-center justify-between gap-2">
                              <span className="font-bold text-[#162623]">
                                {isSupport
                                  ? `${reply.author_name || "Support Team"} (Support Staff)`
                                  : `${reply.author_name || "You"}`}
                              </span>
                              <span className="text-[10px] text-[#577877]">
                                {formatDateTime(reply.created_at)}
                              </span>
                            </div>
                            <p className="text-[#162623] whitespace-pre-wrap leading-relaxed">
                              {reply.message}
                            </p>
                          </div>
                        );
                      })}
                    </div>
                  )}

                  {replyError && (
                    <p className="text-xs text-red-700 bg-red-50 border border-red-200 rounded-xl px-3 py-2">
                      {replyError}
                    </p>
                  )}

                  {selectedStatus !== "closed" ? (
                    <form onSubmit={handleSendReply} className="space-y-2">
                      <div className="flex flex-col sm:flex-row gap-2">
                        <input
                          type="text"
                          value={replyText}
                          onChange={(e) => setReplyText(e.target.value)}
                          placeholder="Write a reply to Support Staff..."
                          className="flex-1 px-3.5 py-2.5 rounded-xl border border-[#577877]/25 text-xs text-[#162623] focus:outline-none focus:border-[#25836F]"
                        />
                        <button
                          type="submit"
                          disabled={sendingReply || !replyText.trim()}
                          className="px-4 py-2.5 rounded-xl bg-[#185A4D] hover:bg-[#25836F] text-white text-xs font-semibold disabled:opacity-50 cursor-pointer shrink-0"
                        >
                          {sendingReply ? "Sending…" : "Send Reply"}
                        </button>
                      </div>
                    </form>
                  ) : (
                    <p className="text-xs text-[#577877] italic">
                      This ticket is closed. Reopen it below if the issue
                      recurs.
                    </p>
                  )}

                  {["resolved", "closed"].includes(selectedStatus) && (
                    <div className="pt-1 flex flex-col gap-2">
                      {selectedStatus === "resolved" && !selectedTicket.resolution_accepted && (
                        <div className="rounded-xl bg-emerald-50 border border-emerald-200 p-3 flex items-center justify-between gap-3">
                          <div className="text-xs text-emerald-900">
                            <span className="font-bold block">Support Marked This Issue Resolved</span>
                            If you are satisfied with the resolution, please confirm acceptance.
                          </div>
                          <button
                            type="button"
                            onClick={handleAcceptResolution}
                            disabled={acceptingResolution}
                            className="px-3.5 py-2 rounded-xl bg-emerald-700 hover:bg-emerald-800 text-white text-xs font-semibold shrink-0 cursor-pointer disabled:opacity-50"
                          >
                            {acceptingResolution ? "Accepting…" : "Accept Resolution & Close"}
                          </button>
                        </div>
                      )}
                      {!showReopenBox ? (
                        <button
                          type="button"
                          onClick={() => setShowReopenBox(true)}
                          className="text-xs font-semibold text-amber-800 hover:underline cursor-pointer text-left"
                        >
                          Issue not resolved? Reopen this ticket
                        </button>
                      ) : (
                        <form
                          onSubmit={handleReopenTicket}
                          className="rounded-xl bg-amber-50/70 border border-amber-200 p-3 space-y-2"
                        >
                          <label className="block text-[11px] font-semibold text-amber-900">
                            Reason for reopening ticket
                          </label>
                          <div className="flex flex-col sm:flex-row gap-2">
                            <input
                              type="text"
                              value={reopenReason}
                              onChange={(e) => setReopenReason(e.target.value)}
                              placeholder="Describe why this issue needs further attention..."
                              className="flex-1 px-3 py-2 rounded-xl border border-amber-300 bg-white text-xs text-[#162623] focus:outline-none"
                            />
                            <button
                              type="submit"
                              disabled={reopening}
                              className="px-3.5 py-2 rounded-xl bg-amber-700 text-white text-xs font-semibold hover:bg-amber-800 disabled:opacity-50 cursor-pointer"
                            >
                              {reopening ? "Reopening…" : "Confirm Reopen"}
                            </button>
                            <button
                              type="button"
                              onClick={() => setShowReopenBox(false)}
                              className="px-3 py-2 rounded-xl border border-[#577877]/25 bg-white text-xs font-semibold text-[#162623] cursor-pointer"
                            >
                              Cancel
                            </button>
                          </div>
                        </form>
                      )}
                    </div>
                  )}
                </div>

                {/* Resolution History */}
                <div className="space-y-3 pt-2 border-t border-[#577877]/15">
                  <h3 className="text-xs font-bold uppercase tracking-wider text-[#577877] flex items-center gap-1.5">
                    <span className="material-symbols-outlined text-base text-[#25836F]">
                      history
                    </span>
                    Resolution History
                  </h3>

                  {(selectedTicket.resolution_summary ||
                    selectedTicket.resolved_at ||
                    selectedTicket.escalation_resolution_summary) && (
                    <div className="rounded-xl bg-emerald-50 border border-emerald-200 p-4 space-y-1.5 text-xs">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-bold text-emerald-900 flex items-center gap-1.5">
                          <span className="material-symbols-outlined text-base text-emerald-700">
                            verified
                          </span>
                          Resolution Summary
                        </span>
                        {selectedTicket.resolved_at && (
                          <span className="text-[11px] text-emerald-800">
                            {formatDateTime(selectedTicket.resolved_at)}
                          </span>
                        )}
                      </div>
                      {selectedTicket.resolution_summary && (
                        <p className="text-emerald-900 leading-relaxed">
                          {selectedTicket.resolution_summary}
                        </p>
                      )}
                      {selectedTicket.resolved_by_name && (
                        <p className="text-[11px] text-emerald-800">
                          Resolved by: {selectedTicket.resolved_by_name}
                        </p>
                      )}
                      {selectedTicket.escalation_resolution_summary && (
                        <p className="text-[11px] text-emerald-800 pt-1 border-t border-emerald-200/80">
                          Escalation Team (
                          {selectedTicket.escalation_resolved_team ||
                            selectedTicket.escalated_to}
                          ): {selectedTicket.escalation_resolution_summary}
                        </p>
                      )}
                    </div>
                  )}

                  {!selectedTicket.resolution_history?.length ? (
                    <p className="text-xs text-[#577877] italic">
                      No status or resolution events recorded yet.
                    </p>
                  ) : (
                    <div className="space-y-2 max-h-56 overflow-y-auto pr-1">
                      {selectedTicket.resolution_history.map((entry) => (
                        <div
                          key={entry.id}
                          className="p-3 rounded-xl bg-[#F0F5F7]/70 border border-[#577877]/10 text-xs flex items-start justify-between gap-3"
                        >
                          <div className="space-y-0.5">
                            <p className="font-semibold text-[#162623]">
                              {entry.details}
                            </p>
                            <p className="text-[11px] text-[#577877]">
                              By {entry.actor_name || "Support Team"}
                            </p>
                          </div>
                          <span className="text-[10px] text-[#577877] shrink-0">
                            {formatDateTime(entry.created_at)}
                          </span>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            )}
          </div>
        </div>

        {/* Dark Hero Search Box */}
        <div className="rounded-2xl p-6 sm:p-8 bg-[#182830] text-white space-y-3.5 shadow-md">
          <h2 className="text-xl sm:text-2xl font-bold tracking-tight">
            How can we support you?
          </h2>
          <div className="space-y-1.5 pt-1">
            <label className="text-xs text-white/80 block font-medium">
              Search the help center
            </label>
            <div className="relative">
              <div className="absolute inset-y-0 left-0 pl-4 flex items-center pointer-events-none text-[#577877]">
                <span className="material-symbols-outlined text-lg">
                  search
                </span>
              </div>
              <input
                type="text"
                value={faqSearch}
                onChange={(e) => setFaqSearch(e.target.value)}
                placeholder={cfg.searchPlaceholder}
                className="w-full bg-white text-[#162623] placeholder-[#577877]/70 text-xs sm:text-sm rounded-xl py-3 pl-11 pr-4 focus:outline-none focus:ring-2 focus:ring-[#25836F] transition shadow-sm"
              />
            </div>
          </div>
        </div>

        {/* Portal Quick Navigation Cards */}
        <div className="grid grid-cols-1 md:grid-cols-3 gap-6">
          {cfg.quickCards.map((card) => (
            <div
              key={card.id}
              onClick={() => {
                if (selectedFaqCategory === card.id && onNavigate) {
                  onNavigate(card.targetTab);
                  return;
                }
                setSelectedFaqCategory((prev) =>
                  prev === card.id ? null : card.id,
                );
              }}
              className={`bg-white rounded-2xl border p-6 shadow-[0_4px_20px_-2px_rgba(22,38,35,0.05)] space-y-2 cursor-pointer transition ${
                selectedFaqCategory === card.id
                  ? "border-[#25836F] ring-2 ring-[#25836F]/20"
                  : "border-[#577877]/15 hover:border-[#25836F]/40"
              }`}
            >
              <span className="material-symbols-outlined !text-[#25836F] text-2xl block">
                {card.icon}
              </span>
              <h3 className="text-sm sm:text-base font-bold text-[#162623] pt-1">
                {card.title}
              </h3>
              <p className="text-xs text-[#577877]">{card.desc}</p>
              <div className="pt-2">
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation();
                    if (onNavigate) onNavigate(card.targetTab);
                  }}
                  className="text-xs font-semibold text-[#25836F] hover:underline inline-flex items-center gap-1 cursor-pointer"
                >
                  Open {card.title} →
                </button>
              </div>
            </div>
          ))}
        </div>

        {/* Dynamic Multilingual Knowledge Base + Support Contact Column */}
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
          <div className="lg:col-span-8 bg-white rounded-2xl border border-[#577877]/15 p-6 shadow-[0_4px_20px_-2px_rgba(22,38,35,0.05)] space-y-4">
            <div className="flex flex-col sm:flex-row items-start sm:items-center justify-between gap-3 pb-2 border-b border-[#577877]/10">
              <div>
                <h2 className="text-base sm:text-lg font-bold text-[#162623] flex items-center gap-2">
                  <span className="material-symbols-outlined text-[#25836F]">auto_stories</span>
                  Help Centre & Knowledge Base
                </h2>
                <p className="text-xs text-[#577877] mt-0.5">
                  Browse published guides and verified answers.
                </p>
              </div>

              {/* Language Selector (Checkpoint 15) */}
              <div className="flex items-center gap-1.5 p-1 bg-zinc-100 rounded-xl text-xs font-semibold">
                <button
                  type="button"
                  onClick={() => setSelectedLanguage("en")}
                  className={`px-2.5 py-1 rounded-lg transition cursor-pointer ${
                    selectedLanguage === "en" ? "bg-[#295255] text-white shadow-xs" : "text-zinc-600 hover:text-zinc-900"
                  }`}
                >
                  English
                </button>
                <button
                  type="button"
                  onClick={() => setSelectedLanguage("hi")}
                  className={`px-2.5 py-1 rounded-lg transition cursor-pointer ${
                    selectedLanguage === "hi" ? "bg-[#295255] text-white shadow-xs" : "text-zinc-600 hover:text-zinc-900"
                  }`}
                >
                  हिंदी
                </button>
                <button
                  type="button"
                  onClick={() => setSelectedLanguage("kn")}
                  className={`px-2.5 py-1 rounded-lg transition cursor-pointer ${
                    selectedLanguage === "kn" ? "bg-[#295255] text-white shadow-xs" : "text-zinc-600 hover:text-zinc-900"
                  }`}
                >
                  ಕನ್ನಡ
                </button>
              </div>
            </div>

            {/* Language Fallback Notice */}
            {kbFallbackNotice && (
              <div className="p-3 bg-amber-50 border border-amber-200 rounded-xl text-xs text-amber-900 flex items-center gap-2 font-medium">
                <span className="material-symbols-outlined text-amber-600 text-base">translate</span>
                {kbFallbackNotice}
              </div>
            )}

            {/* Articles List */}
            <div className="divide-y divide-[#577877]/10">
              {loadingKb ? (
                <div className="py-8 text-center text-xs text-[#577877]">
                  Loading help articles…
                </div>
              ) : kbArticles.length === 0 ? (
                <div className="py-8 text-center text-[#577877]">
                  <p className="text-xs">
                    No articles matched &quot;{faqSearch}&quot;.
                  </p>
                </div>
              ) : (
                kbArticles.map((art) => (
                  <div key={art.id} className="py-4 first:pt-2 last:pb-2 space-y-2">
                    <div className="flex items-start justify-between gap-3">
                      <div>
                        <button
                          type="button"
                          onClick={() => setSelectedArticleModal(art)}
                          className="text-xs sm:text-sm font-bold text-[#162623] hover:text-[#25836F] text-left transition cursor-pointer"
                        >
                          {art.title}
                        </button>
                        <p className="text-xs text-[#577877] mt-1 leading-relaxed">
                          {art.short_description || art.content?.substring(0, 140)}...
                        </p>
                      </div>

                      <span className="text-[10px] font-bold px-2 py-0.5 rounded-full bg-zinc-100 text-zinc-600 uppercase shrink-0">
                        {art.category}
                      </span>
                    </div>

                    <div className="flex items-center justify-between text-[11px] text-[#577877] pt-1">
                      <span className="font-medium">
                        {art.helpfulness_pct != null
                          ? `${art.helpfulness_pct}% found helpful`
                          : "No feedback yet"}
                      </span>
                      <div className="flex items-center gap-2">
                        <button
                          type="button"
                          onClick={() => handleArticleFeedback(art.id, "helpful")}
                          className="hover:text-emerald-700 flex items-center gap-1 cursor-pointer"
                        >
                          <span className="material-symbols-outlined text-sm">thumb_up</span>
                          <span>{art.helpful_count || 0}</span>
                        </button>
                        <button
                          type="button"
                          onClick={() => handleArticleFeedback(art.id, "not_helpful")}
                          className="hover:text-red-700 flex items-center gap-1 cursor-pointer"
                        >
                          <span className="material-symbols-outlined text-sm">thumb_down</span>
                          <span>{art.not_helpful_count || 0}</span>
                        </button>
                      </div>
                    </div>
                  </div>
                ))
              )}
            </div>
          </div>

          <div className="lg:col-span-4 space-y-6">
            <div className="bg-white rounded-2xl border border-[#577877]/15 p-6 shadow-[0_4px_20px_-2px_rgba(22,38,35,0.05)] space-y-4">
              <h2 className="text-base font-bold text-[#162623]">
                Talk to our support team
              </h2>

              <div>
                <span className="bg-[#E6F4EA] text-[#137333] text-xs font-medium px-3 py-1 rounded-full inline-block">
                  Support Desk Online
                </span>
              </div>

              <p className="text-xs text-[#577877] leading-relaxed">
                Tickets submitted here appear immediately in our Support Staff
                Portal for assignment, replies, escalation, and resolution.
              </p>

              <button
                type="button"
                onClick={() => {
                  setCreateError("");
                  setShowTicketModal(true);
                }}
                className="w-full bg-[#185A4D] hover:bg-[#25836F] text-white font-medium py-3 rounded-xl flex items-center justify-center gap-2 shadow-sm transition text-xs sm:text-sm cursor-pointer"
              >
                <span className="material-symbols-outlined text-base">
                  chat_bubble
                </span>
                <span>Start a support request</span>
              </button>

              <div className="space-y-1 pt-2">
                <p className="text-xs font-semibold text-[#162623]">
                  support@kaizentrix.example
                </p>
                <p className="text-xs font-semibold text-[#162623]">
                  (415) 555-0100
                </p>
              </div>
            </div>

            {cfg.showMedicalAdviceBanner && (
              <div className="bg-[#FEF3C7]/40 border border-[#FDE68A] rounded-2xl p-4 sm:p-5 flex items-start gap-3 shadow-2xs">
                <span className="material-symbols-outlined !text-[#92400E] text-lg shrink-0 mt-0.5">
                  info
                </span>
                <div>
                  <h3 className="text-xs sm:text-sm font-bold text-[#92400E]">
                    Need medical advice?
                  </h3>
                  <p className="text-xs text-[#92400E]/90 mt-1 leading-relaxed">
                    Contact your care team for clinical questions. In an
                    emergency, call your local emergency number.
                  </p>
                </div>
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Create Support Ticket Modal */}
      {showTicketModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-[#162623]/40 backdrop-blur-xs">
          <div className="bg-white w-full max-w-lg rounded-2xl border border-[#577877]/20 shadow-xl p-6 space-y-4 animate-in fade-in">
            <div className="flex items-center justify-between pb-3 border-b border-[#577877]/15">
              <div className="flex items-center gap-2.5">
                <div className="w-8 h-8 rounded-lg bg-[#E8F3F3] flex items-center justify-center text-[#185A4D]">
                  <span className="material-symbols-outlined text-lg">
                    support_agent
                  </span>
                </div>
                <div>
                  <h3 className="text-base font-bold text-[#162623]">
                    Create Support Ticket
                  </h3>
                  <p className="text-xs text-[#577877]">
                    Routed directly to the Support Staff Desk
                  </p>
                </div>
              </div>
              <button
                type="button"
                disabled={creatingTicket}
                onClick={closeTicketModal}
                className="w-8 h-8 rounded-full flex items-center justify-center text-[#577877] hover:bg-[#F0F5F7] transition cursor-pointer"
              >
                <span className="material-symbols-outlined text-lg">close</span>
              </button>
            </div>

            <form onSubmit={handleCreateTicket} className="space-y-4 max-h-[70vh] overflow-y-auto">
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <label className="text-xs font-semibold text-[#162623] block mb-1">
                    Category
                  </label>
                  <select
                    value={ticketCategory}
                    onChange={(e) => setTicketCategory(e.target.value)}
                    className="w-full px-3.5 py-2.5 rounded-xl border border-[#577877]/25 text-xs sm:text-sm text-[#162623] bg-white focus:outline-none focus:border-[#25836F]"
                  >
                    {cfg.categories.map((cat) => (
                      <option key={cat.value} value={cat.value}>
                        {cat.label}
                      </option>
                    ))}
                  </select>
                </div>

                <div>
                  <label className="text-xs font-semibold text-[#162623] block mb-1">
                    Priority
                  </label>
                  <select
                    value={ticketPriority}
                    onChange={(e) => setTicketPriority(e.target.value)}
                    className="w-full px-3.5 py-2.5 rounded-xl border border-[#577877]/25 text-xs sm:text-sm text-[#162623] bg-white focus:outline-none focus:border-[#25836F]"
                  >
                    <option value="low">Low (24h SLA)</option>
                    <option value="medium">Medium (12h SLA)</option>
                    <option value="high">High (4h SLA)</option>
                    <option value="urgent">Urgent (2h SLA)</option>
                  </select>
                </div>
              </div>

              <div>
                <label className="text-xs font-semibold text-[#162623] block mb-1">
                  Subject
                </label>
                <input
                  type="text"
                  required
                  placeholder="Brief summary of the issue"
                  value={ticketSubject}
                  onChange={(e) => setTicketSubject(e.target.value)}
                  className="w-full px-3.5 py-2.5 rounded-xl border border-[#577877]/25 text-xs sm:text-sm text-[#162623] focus:outline-none focus:border-[#25836F]"
                />
              </div>

              <div>
                <label className="text-xs font-semibold text-[#162623] block mb-1">
                  Related Appointment / Reference ID (optional)
                </label>
                <input
                  type="text"
                  placeholder="e.g. APT-1234 or payment reference"
                  value={ticketAppointmentId}
                  onChange={(e) => setTicketAppointmentId(e.target.value)}
                  className="w-full px-3.5 py-2.5 rounded-xl border border-[#577877]/25 text-xs sm:text-sm text-[#162623] focus:outline-none focus:border-[#25836F]"
                />
              </div>

              <div>
                <label className="text-xs font-semibold text-[#162623] block mb-1">
                  Description
                </label>
                <textarea
                  rows={4}
                  required
                  placeholder="Describe what happened or what assistance you need..."
                  value={ticketDescription}
                  onChange={(e) => setTicketDescription(e.target.value)}
                  className="w-full px-3.5 py-2.5 rounded-xl border border-[#577877]/25 text-xs sm:text-sm text-[#162623] focus:outline-none focus:border-[#25836F] resize-none"
                />
              </div>

              {effectiveRole === "patient" && (
                <FilePicker state={draftFiles} disabled={creatingTicket} />
              )}
              {createError && (
                <p className="text-xs text-red-700 bg-red-50 border border-red-200 rounded-xl px-3 py-2">
                  {createError}
                </p>
              )}

              <div className="flex items-center justify-end gap-3 pt-2 border-t border-[#577877]/15">
                <button
                  type="button"
                  disabled={creatingTicket}
                  onClick={closeTicketModal}
                  className="px-4 py-2 border border-[#577877]/30 rounded-xl text-xs font-semibold text-[#162623] hover:bg-[#F0F5F7] cursor-pointer"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={creatingTicket}
                  className="bg-[#185A4D] hover:bg-[#25836F] text-white px-5 py-2 rounded-xl text-xs font-semibold cursor-pointer disabled:opacity-50"
                >
                  {creatingTicket ? "Submitting…" : "Submit Ticket"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Related Ticket Suggestion Modal (Checkpoint 11) */}
      {showRelatedModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-zinc-900/60 backdrop-blur-xs">
          <div className="w-full max-w-lg bg-white rounded-3xl border border-amber-200 shadow-2xl p-6 space-y-4">
            <div className="flex items-center gap-3">
              <div className="size-10 rounded-xl bg-amber-100 text-amber-800 flex items-center justify-center font-bold">
                <span className="material-symbols-outlined text-2xl">warning</span>
              </div>
              <div>
                <h3 className="text-base font-bold text-zinc-900">Existing Active Ticket Found</h3>
                <p className="text-xs text-amber-800">You have an unresolved support ticket for this issue topic.</p>
              </div>
            </div>

            <div className="p-3 bg-amber-50 rounded-2xl border border-amber-100 space-y-2 max-h-48 overflow-y-auto">
              {relatedTickets.map((rt) => (
                <div key={rt.id} className="p-2.5 bg-white rounded-xl border border-amber-200 text-xs flex justify-between items-center">
                  <div>
                    <span className="font-mono font-bold text-[#1A7D67]">{rt.id}</span>
                    <p className="font-bold text-zinc-800 text-xs mt-0.5">{rt.subject}</p>
                  </div>
                  <span className="text-[10px] font-bold px-2 py-0.5 rounded-full bg-indigo-50 text-indigo-700 uppercase">
                    {rt.status?.replace("_", " ")}
                  </span>
                </div>
              ))}
            </div>

            <p className="text-xs text-zinc-600">
              Would you like to view your existing ticket to continue the conversation, or submit a genuinely separate request?
            </p>

            <div className="flex justify-end gap-3 pt-2 border-t border-zinc-100">
              <button
                type="button"
                onClick={() => {
                  setShowRelatedModal(false);
                  openTicketDetail(relatedTickets[0]);
                }}
                className="px-4 py-2.5 bg-[#1A7D67] hover:bg-[#123D35] text-white text-xs font-bold rounded-xl transition cursor-pointer"
              >
                Continue Existing Ticket
              </button>
              <button
                type="button"
                disabled={creatingTicket}
                onClick={() => {
                  setShowRelatedModal(false);
                  handleCreateTicket(null, true);
                }}
                className="px-4 py-2.5 border border-zinc-300 hover:bg-zinc-50 text-zinc-700 text-xs font-bold rounded-xl transition cursor-pointer"
              >
                Create Separate Request
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Article Detail Reader Modal (Checkpoint 15) */}
      {selectedArticleModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-zinc-900/60 backdrop-blur-xs animate-in fade-in duration-200">
          <div className="w-full max-w-2xl max-h-[85vh] overflow-y-auto bg-white rounded-3xl border border-zinc-200 shadow-2xl p-6 space-y-4">
            <div className="flex items-center justify-between pb-3 border-b border-zinc-100">
              <div className="flex items-center gap-2">
                <span className="text-xs font-bold px-2.5 py-0.5 rounded-full bg-[#EEF6F3] text-[#155f50] uppercase">
                  {selectedArticleModal.category}
                </span>
                <span className="text-xs font-semibold text-zinc-500 uppercase">
                  Lang: {selectedArticleModal.language}
                </span>
              </div>
              <button
                type="button"
                onClick={() => setSelectedArticleModal(null)}
                className="p-1 rounded-lg text-zinc-400 hover:text-zinc-700 cursor-pointer"
              >
                <span className="material-symbols-outlined text-xl">close</span>
              </button>
            </div>

            <h3 className="text-xl font-bold text-zinc-900 leading-snug">
              {selectedArticleModal.title}
            </h3>

            {selectedArticleModal.short_description && (
              <p className="text-xs text-zinc-600 font-medium italic border-l-2 border-[#1A7D67] pl-3 py-1 bg-zinc-50 rounded-r-xl">
                {selectedArticleModal.short_description}
              </p>
            )}

            <div className="text-xs sm:text-sm text-zinc-800 leading-relaxed space-y-3 whitespace-pre-line py-2">
              {selectedArticleModal.content}
            </div>

            {/* Helpful / Not Helpful Feedback */}
            <div className="p-4 bg-zinc-50 rounded-2xl border border-zinc-200 flex flex-col sm:flex-row items-center justify-between gap-3 text-xs">
              <span className="font-semibold text-zinc-700">Was this article helpful?</span>
              <div className="flex items-center gap-3">
                <button
                  type="button"
                  onClick={() => {
                    handleArticleFeedback(selectedArticleModal.id, "helpful");
                    setSelectedArticleModal(null);
                  }}
                  className="px-4 py-2 bg-emerald-50 text-emerald-800 hover:bg-emerald-100 border border-emerald-200 rounded-xl font-bold flex items-center gap-1.5 cursor-pointer transition"
                >
                  <span className="material-symbols-outlined text-base">thumb_up</span>
                  <span>Yes ({selectedArticleModal.helpful_count || 0})</span>
                </button>
                <button
                  type="button"
                  onClick={() => {
                    handleArticleFeedback(selectedArticleModal.id, "not_helpful");
                    setSelectedArticleModal(null);
                  }}
                  className="px-4 py-2 bg-red-50 text-red-800 hover:bg-red-100 border border-red-200 rounded-xl font-bold flex items-center gap-1.5 cursor-pointer transition"
                >
                  <span className="material-symbols-outlined text-base">thumb_down</span>
                  <span>No ({selectedArticleModal.not_helpful_count || 0})</span>
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
