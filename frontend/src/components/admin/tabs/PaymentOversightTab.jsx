import { useCallback, useEffect, useState } from "react";
import { adminApi } from "../../../lib/api";
import { useToast } from "../../common/Toast";
import ResolutionMetricsBanner from "./ResolutionMetricsBanner";

const ITEMS_PER_PAGE = 5;

export default function PaymentOversightTab() {
  const { showToast } = useToast();
  const [payments, setPayments] = useState([]);
  const [refundRequests, setRefundRequests] = useState([]);
  const [reconciliation, setReconciliation] = useState(null);
  const [loading, setLoading] = useState(true);
  const [filter, setFilter] = useState("all");
  const [timeRange, setTimeRange] = useState("all");
  const [searchQuery, setSearchQuery] = useState("");
  const [currentPage, setCurrentPage] = useState(1);
  const [selectedPayment, setSelectedPayment] = useState(null);
  const [refundModal, setRefundModal] = useState(null);
  const [refundReason, setRefundReason] = useState(
    "Administrative refund / Goodwill",
  );
  const [refunding, setRefunding] = useState(false);

  // Doctor Earnings, TDS & Payout Ledger State
  const [viewMode, setViewMode] = useState("transactions"); // "transactions" | "section_194j"
  const [payoutLedgerData, setPayoutLedgerData] = useState(null);
  const [loadingLedger, setLoadingLedger] = useState(false);
  const [ledgerFy, setLedgerFy] = useState("all");
  const [ledgerDoctor, setLedgerDoctor] = useState("all");
  const [ledgerRange, setLedgerRange] = useState("all");

  const loadPayoutLedger = useCallback(() => {
    setLoadingLedger(true);
    adminApi
      .payoutLedger({
        financial_year: ledgerFy,
        doctor_id: ledgerDoctor,
        time_range: ledgerRange,
      })
      .then((data) => setPayoutLedgerData(data))
      .catch((err) => {
        showToast(
          err.message || "Failed to load doctor earnings & payout ledger.",
          "error",
        );
      })
      .finally(() => setLoadingLedger(false));
  }, [ledgerFy, ledgerDoctor, ledgerRange, showToast]);

  useEffect(() => {
    if (viewMode === "section_194j") {
      loadPayoutLedger();
    }
  }, [viewMode, loadPayoutLedger]);

  const loadPayments = useCallback(() => {
    setLoading(true);
    Promise.all([
      adminApi.payments(filter, timeRange),
      adminApi.paymentReconciliation(timeRange),
      adminApi.refundRequests(),
    ])
      .then(([res, recon, refundRes]) => {
        setPayments(Array.isArray(res) ? res : []);
        setReconciliation(recon);
        setRefundRequests(Array.isArray(refundRes?.items) ? refundRes.items : []);
      })
      .catch((err) => {
        showToast(
          err.message || "Failed to load payment transactions.",
          "error",
        );
      })
      .finally(() => setLoading(false));
  }, [filter, timeRange, showToast]);

  useEffect(() => {
    loadPayments();
  }, [loadPayments]);

  useEffect(() => {
    setCurrentPage(1);
  }, [filter, searchQuery, timeRange]);

  const handleConfirmRefund = async () => {
    if (!refundModal || refunding) return;
    if (refundReason.trim().length < 3) {
      showToast("A refund request reason of at least 3 characters is required.", "warning");
      return;
    }
    setRefunding(true);
    try {
      const targetId =
        typeof refundModal === "object" ? refundModal.id : refundModal;
      const res = await adminApi.refundPayment(targetId, refundReason);
      showToast(
        `Refund request ${res.id} submitted for approval. No provider refund has been issued yet.`,
        "success",
      );
      setRefundModal(null);
      loadPayments();
    } catch (err) {
      showToast(err.message || "Failed to process refund.", "error");
    } finally {
      setRefunding(false);
    }
  };

  const handleExportCSV = () => {
    if (!payments.length) return;
    const escapeCell = (val) => `"${String(val ?? "").replace(/"/g, '""')}"`;
    const csvRows = [
      ["KAIZEN CARE TELEHEALTH - PAYMENT & REVENUE RECONCILIATION LEDGER"],
      ["Time Range", timeRange],
      ["Status Filter", filter],
      ["Captured Payments Total (INR)", `₹${Number(reconciliation?.captured_payments_total ?? 0).toFixed(2)}`],
      ["Refunded Amount (INR)", `₹${Number(reconciliation?.refunded_payments_total ?? 0).toFixed(2)}`],
      ["Net Reported Revenue (INR)", `₹${Number(reconciliation?.net_revenue ?? 0).toFixed(2)}`],
      ["Appointment-Linked Revenue (INR)", `₹${Number(reconciliation?.appointment_linked_revenue ?? ((reconciliation?.completed_consultations_revenue ?? 0) + (reconciliation?.upcoming_or_active_consultations_revenue ?? 0))).toFixed(2)}`],
      ["Completed Visits Revenue (INR)", `₹${Number(reconciliation?.completed_consultations_revenue ?? 0).toFixed(2)}`],
      ["Upcoming / Active Bookings Revenue (INR)", `₹${Number(reconciliation?.upcoming_or_active_consultations_revenue ?? 0).toFixed(2)}`],
      ["Unreconciled Payments Total (INR)", `₹${Number(reconciliation?.unreconciled_payments_total ?? 0).toFixed(2)}`],
      ["--------------------------------------------------"],
      [
        "Payment ID",
        "Appointment ID",
        "Appointment Status",
        "Patient ID",
        "Patient Name",
        "Doctor Name",
        "Amount (INR)",
        "Currency",
        "Status",
        "Reconciliation Category",
        "Provider",
        "Razorpay Order ID",
        "Provider Transaction ID",
        "Created At",
      ],
      ...payments.map((p) => [
        p.id,
        p.appointment_id || "",
        p.appointment_status || "",
        p.patient_id || "",
        p.patient_name,
        p.doctor_name || "",
        Number(p.amount ?? 0).toFixed(2),
        p.currency,
        p.status,
        p.reconciliation_status || "",
        p.provider,
        p.razorpay_order_id || "",
        p.provider_transaction_id || "",
        p.created_at || "",
      ]),
    ];
    const csvString = csvRows.map((row) => row.map(escapeCell).join(",")).join("\n");
    const blob = new Blob(["\uFEFF" + csvString], {
      type: "text/csv;charset=utf-8;",
    });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.setAttribute("href", url);
    link.setAttribute(
      "download",
      `kaizentrix_payments_ledger_${timeRange}_${Date.now()}.csv`,
    );
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
    showToast("Payment ledger exported as CSV successfully.", "success");
  };

  const filteredPayments = payments.filter((p) => {
    if (!searchQuery.trim()) return true;
    const q = searchQuery.toLowerCase();
    const idMatch = (p.id || "").toLowerCase().includes(q);
    const nameMatch = (p.patient_name || "").toLowerCase().includes(q);
    const aptMatch = (p.appointment_id || "").toLowerCase().includes(q);
    const orderMatch = (p.razorpay_order_id || p.provider_transaction_id || "")
      .toLowerCase()
      .includes(q);
    return idMatch || nameMatch || aptMatch || orderMatch;
  });

  const totalPages = Math.ceil(filteredPayments.length / ITEMS_PER_PAGE) || 1;
  const paginatedPayments = filteredPayments.slice(
    (currentPage - 1) * ITEMS_PER_PAGE,
    currentPage * ITEMS_PER_PAGE,
  );

  const clientCapturedFallback = payments
    .filter((p) => ["captured", "success", "paid"].includes(String(p.status).toLowerCase()))
    .reduce((acc, curr) => acc + (curr.amount || 0), 0);
  const netReportedRevenue =
    reconciliation?.net_revenue ?? clientCapturedFallback;
  const grossCapturedRevenue =
    reconciliation?.captured_payments_total ?? clientCapturedFallback;
  const refundedTotal = reconciliation?.refunded_payments_total ?? 0;

  return (
    <div className="space-y-6 font-sans">
      {/* Header */}
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between border-b border-[#577877]/15 pb-4">
        <div>
          <span className="text-xs font-semibold uppercase tracking-wider text-[#577877]">
            Financial &amp; Statutory Compliance Oversight
          </span>
          <h1 className="text-2xl font-bold text-[#162623]">
            {viewMode === "section_194j"
              ? "Doctor Earnings, TDS & Payout Ledger"
              : "Financial Transactions, Razorpay Receipts & Refunds"}
          </h1>
          <p className="text-xs text-[#577877]">
            {viewMode === "section_194j"
              ? "Settlement-ready earnings from completed consultations with verified payments, configured commercial terms, validated TDS rules, and actual payout tracking."
              : "Monitor gateway transactions, view receipts, and submit refund requests for independent approval."}
          </p>
        </div>

        <ResolutionMetricsBanner />

      <div className="flex gap-2">
          {viewMode === "transactions" ? (
            <button
              onClick={handleExportCSV}
              className="rounded-xl border border-[#577877]/30 bg-white px-3.5 py-2 text-xs font-semibold text-[#25836F] hover:bg-[#F0F5F7] flex items-center gap-1.5 cursor-pointer"
            >
              <span className="material-symbols-outlined text-sm">
                download
              </span>
              Export CSV
            </button>
          ) : (
            <button
              onClick={async () => {
                if (!payoutLedgerData?.entries?.length) return;
                try {
                  const blob = await adminApi.exportPayoutLedgerCsv({
                    financial_year: ledgerFy,
                    doctor_id: ledgerDoctor,
                    time_range: ledgerRange,
                  });
                  const url = URL.createObjectURL(blob);
                  const link = document.createElement("a");
                  link.setAttribute("href", url);
                  link.setAttribute(
                    "download",
                    `doctor_earnings_tds_payout_ledger_${payoutLedgerData?.financial_year || "all"}_${Date.now()}.csv`,
                  );
                  document.body.appendChild(link);
                  link.click();
                  document.body.removeChild(link);
                  URL.revokeObjectURL(url);
                  showToast(
                    "Verified Payout & TDS Ledger CSV exported successfully.",
                    "success",
                  );
                } catch (err) {
                  showToast(
                    err.message || "Failed to export payout ledger CSV.",
                    "error",
                  );
                }
              }}
              disabled={!payoutLedgerData?.entries?.length}
              className="btn-primary !px-3.5 !py-2 text-xs font-semibold flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
            >
              <span className="material-symbols-outlined text-sm">
                file_download
              </span>
              Export Payout &amp; TDS CSV
            </button>
          )}
        </div>
      </div>

      {viewMode === "transactions" && refundRequests.length > 0 && (
        <section className="care-card overflow-hidden bg-white rounded-2xl border border-[#577877]/15">
          <div className="border-b border-[#577877]/10 px-5 py-4">
            <h2 className="text-sm font-bold text-[#162623]">Refund request status</h2>
            <p className="mt-1 text-xs text-[#577877]">
              Provider settlement is shown only after verified webhook reconciliation.
            </p>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="bg-[#F8FAFB] text-[#577877]">
                <tr>
                  <th className="px-5 py-3">Request</th>
                  <th className="px-5 py-3">Payment</th>
                  <th className="px-5 py-3">Amount</th>
                  <th className="px-5 py-3">Status</th>
                  <th className="px-5 py-3">Provider reference</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#577877]/10">
                {refundRequests.map((refund) => (
                  <tr key={refund.id}>
                    <td className="px-5 py-3 font-mono">{refund.id}</td>
                    <td className="px-5 py-3 font-mono">{refund.payment_id}</td>
                    <td className="px-5 py-3">
                      ₹{(Number(refund.amount_paise || 0) / 100).toFixed(2)}
                    </td>
                    <td className="px-5 py-3 font-semibold">{refund.status}</td>
                    <td className="px-5 py-3 font-mono">
                      {refund.provider_refund_id || "Not submitted"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* Navigation Sub-Tabs */}
      <div className="flex gap-2 border-b border-[#577877]/15 pb-2">
        <button
          type="button"
          onClick={() => setViewMode("transactions")}
          className={`px-4 py-2 rounded-xl text-xs font-bold transition cursor-pointer flex items-center gap-1.5 ${
            viewMode === "transactions"
              ? "bg-[#25836F] text-white shadow-xs"
              : "bg-white text-[#577877] border border-[#577877]/20 hover:text-[#162623]"
          }`}
        >
          <span className="material-symbols-outlined text-sm">
            receipt_long
          </span>
          <span>Patient Payments ({payments.length})</span>
        </button>

        <button
          type="button"
          onClick={() => setViewMode("section_194j")}
          className={`px-4 py-2 rounded-xl text-xs font-bold transition cursor-pointer flex items-center gap-1.5 ${
            viewMode === "section_194j"
              ? "bg-[#25836F] text-white shadow-xs"
              : "bg-white text-[#577877] border border-[#577877]/20 hover:text-[#162623]"
          }`}
        >
          <span className="material-symbols-outlined text-sm">
            account_balance
          </span>
          <span>Doctor Earnings &amp; TDS Ledger</span>
          <span className="px-1.5 py-0.5 rounded-full bg-emerald-100 text-emerald-800 text-[10px] font-bold">
            {payoutLedgerData?.financial_year
              ? `FY ${payoutLedgerData.financial_year}`
              : "Verified Only"}
          </span>
        </button>
      </div>

      {viewMode === "section_194j" ? (
        <div className="space-y-6">
          {/* Ledger Filters */}
          <div className="care-card p-4 flex flex-wrap items-center justify-between gap-3 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <select
                aria-label="Financial Year"
                value={ledgerFy}
                onChange={(e) => setLedgerFy(e.target.value)}
                className="rounded-lg border border-[#577877]/25 bg-white px-2.5 py-1.5 text-xs font-semibold text-[#162623] outline-none cursor-pointer"
              >
                <option value="all">All Financial Years</option>
                {(payoutLedgerData?.available_financial_years || []).map((fy) => (
                  <option key={fy} value={fy}>
                    FY {fy}
                  </option>
                ))}
              </select>

              <select
                aria-label="Filter by Doctor"
                value={ledgerDoctor}
                onChange={(e) => setLedgerDoctor(e.target.value)}
                className="rounded-lg border border-[#577877]/25 bg-white px-2.5 py-1.5 text-xs font-semibold text-[#162623] outline-none cursor-pointer"
              >
                <option value="all">All Doctors</option>
                {[
                  ...new Map(
                    (payoutLedgerData?.doctor_fy_summaries || []).map((d) => [
                      d.doctor_id,
                      d.doctor_name,
                    ]),
                  ).entries(),
                ].map(([did, dname]) => (
                  <option key={did} value={did}>
                    {dname}
                  </option>
                ))}
              </select>

              <select
                aria-label="Ledger Time Range"
                value={ledgerRange}
                onChange={(e) => setLedgerRange(e.target.value)}
                className="rounded-lg border border-[#577877]/25 bg-white px-2.5 py-1.5 text-xs font-semibold text-[#162623] outline-none cursor-pointer"
              >
                <option value="all">All Time</option>
                <option value="7d">Last 7 Days</option>
                <option value="30d">Last 30 Days</option>
                <option value="90d">Last 90 Days</option>
                <option value="ytd">Year to Date</option>
              </select>
            </div>

            <div className="text-[11px] text-[#577877] flex flex-wrap items-center gap-3">
              <span>
                Section 194J FY Threshold:{" "}
                <strong className="text-[#162623]">
                  ₹{(payoutLedgerData?.tds_threshold_inr ?? 50000).toLocaleString("en-IN")}
                </strong>
              </span>
              <span>
                Clinic TAN:{" "}
                <strong className={payoutLedgerData?.clinic_tan_valid ? "text-emerald-800" : "text-amber-800"}>
                  {payoutLedgerData?.clinic_tan_valid
                    ? payoutLedgerData.clinic_tan_masked
                    : "Not configured"}
                </strong>
              </span>
            </div>
          </div>

          {/* Earnings, Commission, TDS & Payout KPI Cards */}
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-4 text-xs">
            <div className="p-4 rounded-xl bg-white border border-[#577877]/15 shadow-xs space-y-1">
              <span className="text-[#577877] font-medium block">
                Completed Verified Gross
              </span>
              <span className="text-xl font-bold text-[#162623] block">
                ₹
                {(payoutLedgerData?.total_gross_inr || 0).toLocaleString(
                  "en-IN",
                  { minimumFractionDigits: 2 },
                )}
              </span>
              <span className="text-[10px] text-[#577877]">
                {payoutLedgerData?.total_transactions || 0} completed visits · FY{" "}
                {payoutLedgerData?.financial_year || payoutLedgerData?.current_financial_year || "Current"}
              </span>
            </div>

            <div className="p-4 rounded-xl bg-white border border-[#577877]/15 shadow-xs space-y-1">
              <span className="text-[#577877] font-medium block">
                Configured Commission ({payoutLedgerData?.effective_commission_percent ?? 0}%)
              </span>
              <span className="text-xl font-bold text-[#25836F] block">
                ₹
                {(
                  payoutLedgerData?.total_platform_commission_inr || 0
                ).toLocaleString("en-IN", { minimumFractionDigits: 2 })}
              </span>
              <span className="text-[10px] text-[#577877] line-clamp-1" title={payoutLedgerData?.commercial_terms_summary}>
                {payoutLedgerData?.commercial_terms_summary || "From configured commercial terms"}
              </span>
            </div>

            <div className="p-4 rounded-xl bg-amber-50 border border-amber-200 shadow-xs space-y-1">
              <span className="text-amber-800 font-bold block flex items-center gap-1">
                <span className="material-symbols-outlined text-xs">gavel</span>
                Applicable TDS Withheld ({payoutLedgerData?.effective_tds_percent ?? 0}%)
              </span>
              <span className="text-xl font-bold text-amber-900 block">
                ₹
                {(payoutLedgerData?.total_tds_withheld_inr || 0).toLocaleString(
                  "en-IN",
                  { minimumFractionDigits: 2 },
                )}
              </span>
              <span className="text-[10px] text-amber-700">
                Taxable: ₹{(payoutLedgerData?.total_taxable_amount_inr || 0).toLocaleString("en-IN", { minimumFractionDigits: 2 })}
              </span>
            </div>

            <div className="p-4 rounded-xl bg-emerald-50 border border-emerald-200 shadow-xs space-y-1">
              <span className="text-emerald-800 font-bold block">
                Settlement-Ready Net Payable
              </span>
              <span className="text-xl font-bold text-emerald-900 block">
                ₹
                {(payoutLedgerData?.settlement_ready_net_inr ?? payoutLedgerData?.total_net_payable_inr ?? 0).toLocaleString(
                  "en-IN",
                  { minimumFractionDigits: 2 },
                )}
              </span>
              <span className="text-[10px] text-emerald-700">
                Disbursed: ₹{(payoutLedgerData?.disbursed_net_inr || 0).toLocaleString("en-IN", { minimumFractionDigits: 2 })} ({payoutLedgerData?.disbursed_count || 0})
              </span>
            </div>
          </div>

          {/* Pending Consultation Earnings vs Excluded Reconciliation Strip */}
          {(payoutLedgerData?.pending_consultations_count > 0 || payoutLedgerData?.excluded_count > 0) && (
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 text-xs">
              <div className="care-card p-4 bg-sky-50/70 border border-sky-200 space-y-1">
                <div className="flex items-center justify-between">
                  <span className="font-bold text-sky-900">
                    Pending Consultation Earnings ({payoutLedgerData?.pending_consultations_count || 0})
                  </span>
                  <span className="font-bold text-sky-900">
                    ₹{(payoutLedgerData?.pending_net_estimated_inr || 0).toLocaleString("en-IN", { minimumFractionDigits: 2 })}
                  </span>
                </div>
                <p className="text-[11px] text-sky-800">
                  Verified payments for confirmed/checked-in/in-progress consultations not yet completed. Excluded from settlement-ready payouts &amp; TDS until completed.
                </p>
              </div>

              <div className="care-card p-4 bg-amber-50/70 border border-amber-200 space-y-1">
                <div className="flex items-center justify-between">
                  <span className="font-bold text-amber-900">
                    Excluded Records ({payoutLedgerData?.excluded_count || 0})
                  </span>
                  <span className="text-[11px] font-semibold text-amber-800">
                    ₹0.00 credited to doctors
                  </span>
                </div>
                <p className="text-[11px] text-amber-800">
                  Refunded: {payoutLedgerData?.excluded_breakdown?.refunded || 0} • Cancelled/Unfulfilled:{" "}
                  {payoutLedgerData?.excluded_breakdown?.cancelled_or_unfulfilled || 0} • Duplicate:{" "}
                  {payoutLedgerData?.excluded_breakdown?.duplicate_capture || 0} • Unlinked/Orphaned:{" "}
                  {(payoutLedgerData?.excluded_breakdown?.unlinked_payment || 0) +
                    (payoutLedgerData?.excluded_breakdown?.orphaned_payment || 0) +
                    (payoutLedgerData?.excluded_breakdown?.orphaned_ledger_entries || 0)}
                </p>
              </div>
            </div>
          )}

          {/* Per-Doctor FY Threshold & Tax Summary */}
          {payoutLedgerData?.doctor_fy_summaries?.length > 0 && (
            <div className="care-card overflow-hidden">
              <div className="p-3.5 bg-[#F0F5F7] border-b border-[#577877]/15 flex items-center justify-between">
                <h3 className="text-xs font-bold uppercase tracking-wider text-[#162623]">
                  Doctor FY Threshold &amp; PAN Validation Summary
                </h3>
                <span className="text-[11px] text-[#577877]">
                  Threshold: ₹{(payoutLedgerData?.tds_threshold_inr ?? 50000).toLocaleString("en-IN")} / FY
                </span>
              </div>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="bg-[#F9FBFA] border-b border-[#577877]/15 text-[#577877] font-semibold">
                    <tr>
                      <th className="p-3">Doctor</th>
                      <th className="p-3">FY</th>
                      <th className="p-3">PAN Status</th>
                      <th className="p-3">FY Taxable Cumulative</th>
                      <th className="p-3">TDS Withheld</th>
                      <th className="p-3">Settlement-Ready</th>
                      <th className="p-3">Disbursed</th>
                      <th className="p-3">Pending Visits</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#577877]/15">
                    {payoutLedgerData.doctor_fy_summaries.map((d) => (
                      <tr key={`${d.doctor_id}-${d.financial_year}`}>
                        <td className="p-3 font-semibold text-[#162623]">{d.doctor_name}</td>
                        <td className="p-3">{d.financial_year}</td>
                        <td className="p-3">
                          <span className={`px-2 py-0.5 rounded-full text-[10px] font-bold uppercase ${
                            d.pan_status === "verified" || d.pan_status === "valid_format"
                              ? "bg-emerald-100 text-emerald-800"
                              : "bg-amber-100 text-amber-800"
                          }`}>
                            {d.pan_masked ? `${d.pan_masked} (${d.pan_status})` : `PAN ${d.pan_status}`}
                          </span>
                        </td>
                        <td className="p-3">
                          ₹{d.fy_cumulative_taxable_inr.toLocaleString("en-IN", { minimumFractionDigits: 2 })} / ₹{d.tds_threshold_inr.toLocaleString("en-IN")}
                          <span className="block text-[10px] text-[#577877]">
                            {d.threshold_crossed ? "Threshold crossed" : "Below threshold"}
                          </span>
                        </td>
                        <td className="p-3 font-bold text-amber-800">
                          ₹{d.tds_withheld_inr.toFixed(2)}
                        </td>
                        <td className="p-3 font-bold text-emerald-800">
                          ₹{d.settlement_ready_net_inr.toFixed(2)}
                        </td>
                        <td className="p-3 font-semibold text-[#25836F]">
                          ₹{d.disbursed_net_inr.toFixed(2)}
                        </td>
                        <td className="p-3 text-sky-800 font-semibold">
                          ₹{d.pending_net_estimated_inr.toFixed(2)} ({d.pending_consultations_count})
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* Verified Completed Consultations Payout Ledger Table */}
          <div className="care-card overflow-hidden">
            <div className="p-4 bg-[#F0F5F7] border-b border-[#577877]/15 flex items-center justify-between">
              <div className="flex items-center gap-2">
                <span className="material-symbols-outlined text-[#25836F]">
                  description
                </span>
                <h3 className="text-xs font-bold uppercase tracking-wider text-[#162623]">
                  Verified Consultation Earnings &amp; Payout Ledger
                </h3>
              </div>
              <span className="text-[11px] font-semibold text-[#577877]">
                {payoutLedgerData?.entries?.length || 0} Eligible Completed Consultations
              </span>
            </div>

            {loadingLedger ? (
              <div className="flex h-36 items-center justify-center text-[#577877]">
                <span className="material-symbols-outlined animate-spin text-2xl">
                  sync
                </span>
              </div>
            ) : payoutLedgerData?.entries?.length > 0 ? (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="bg-[#F9FBFA] border-b border-[#577877]/15 text-[#577877] font-semibold">
                    <tr>
                      <th className="p-3">Attending Clinician</th>
                      <th className="p-3">Consultation &amp; Payment Ref</th>
                      <th className="p-3">Gross / Commercial Terms</th>
                      <th className="p-3">Taxable / TDS Applied</th>
                      <th className="p-3">Net Payable</th>
                      <th className="p-3">Recon &amp; Tax Status</th>
                      <th className="p-3">Payout Status &amp; Reference</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#577877]/15">
                    {payoutLedgerData.entries.map((entry) => (
                      <tr key={entry.id} className="hover:bg-[#F0F5F7]/50">
                        <td className="p-3 font-semibold text-[#162623]">
                          {entry.doctor_name}
                          <span className="block text-[10px] font-normal text-[#577877]">
                            FY {entry.financial_year}
                          </span>
                        </td>
                        <td className="p-3 font-mono text-[11px] text-[#577877]">
                          <div>Apt: {entry.appointment_id}</div>
                          <div>Pay: {entry.payment_id}</div>
                        </td>
                        <td className="p-3">
                          <div className="font-bold text-[#162623]">
                            ₹{entry.gross_amount_inr.toFixed(2)}
                          </div>
                          <div className="text-[10px] text-[#577877]">
                            Comm: ₹{entry.platform_fee_inr.toFixed(2)} ({entry.platform_fee_rate_percent}%)
                          </div>
                          <div className="text-[10px] text-[#577877]">
                            {entry.commercial_terms_label}
                          </div>
                        </td>
                        <td className="p-3 bg-amber-50/40">
                          <div className="font-bold text-amber-900">
                            ₹{entry.tds_withheld_inr.toFixed(2)} ({entry.tds_rate_percent}%)
                          </div>
                          <div className="text-[10px] text-amber-800">
                            Taxable: ₹{entry.taxable_amount_inr.toFixed(2)} · {entry.tds_section}
                          </div>
                        </td>
                        <td className="p-3 font-bold text-emerald-800">
                          ₹{entry.net_payable_inr.toFixed(2)}
                        </td>
                        <td className="p-3 space-y-1">
                          <span className="inline-block px-2 py-0.5 rounded-full text-[10px] font-bold uppercase bg-emerald-100 text-emerald-800">
                            {String(entry.payment_reconciliation_status).replace(/_/g, " ")}
                          </span>
                          <span
                            title={entry.tds_rule_reason}
                            className={`block w-fit px-2 py-0.5 rounded-full text-[10px] font-bold uppercase ${
                              entry.tds_withheld_inr > 0
                                ? "bg-amber-100 text-amber-800"
                                : "bg-slate-100 text-slate-700"
                            }`}
                          >
                            {String(entry.tax_deduction_status).replace(/_/g, " ")}
                          </span>
                        </td>
                        <td className="p-3 space-y-1">
                          <span className={`inline-block px-2 py-0.5 rounded-full text-[10px] font-bold uppercase ${
                            entry.payout_status === "settled"
                              ? "bg-emerald-100 text-emerald-800"
                              : entry.payout_status === "processing"
                                ? "bg-sky-100 text-sky-800"
                                : "bg-amber-100 text-amber-800"
                          }`}>
                            {String(entry.payout_status).replace(/_/g, " ")}
                          </span>
                          <div className="text-[10px] text-[#577877]">
                            {entry.payout_reference
                              ? `Ref: ${entry.payout_reference}`
                              : "Awaiting payout initiation"}
                          </div>
                          {entry.settled_at && (
                            <div className="text-[10px] text-[#577877]">
                              Settled: {new Date(entry.settled_at).toLocaleDateString("en-IN")}
                            </div>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <div className="p-8 text-center text-xs text-[#577877] space-y-1">
                <span className="material-symbols-outlined text-3xl text-[#577877]/60">
                  account_balance_wallet
                </span>
                <p className="font-semibold text-[#162623]">
                  No verified completed consultation earnings yet.
                </p>
                <p>
                  Only completed consultations with verified, non-refunded primary payments qualify for doctor earnings settlement.
                </p>
              </div>
            )}
          </div>

          {/* Pending Consultations Breakdown Table */}
          {payoutLedgerData?.pending_entries?.length > 0 && (
            <div className="care-card overflow-hidden">
              <div className="p-3.5 bg-sky-50 border-b border-sky-200 flex items-center justify-between">
                <h3 className="text-xs font-bold uppercase tracking-wider text-sky-900">
                  Pending Consultation Earnings (Not Yet Settlement-Ready)
                </h3>
                <span className="text-[11px] font-semibold text-sky-800">
                  ₹{(payoutLedgerData?.pending_net_estimated_inr || 0).toLocaleString("en-IN", { minimumFractionDigits: 2 })} estimated
                </span>
              </div>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="bg-[#F9FBFA] border-b border-[#577877]/15 text-[#577877] font-semibold">
                    <tr>
                      <th className="p-3">Doctor</th>
                      <th className="p-3">Appointment / Payment</th>
                      <th className="p-3">Visit Status</th>
                      <th className="p-3">Gross Collected</th>
                      <th className="p-3">Commission</th>
                      <th className="p-3">Estimated Net (Pre-TDS)</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#577877]/15">
                    {payoutLedgerData.pending_entries.map((p) => (
                      <tr key={p.id}>
                        <td className="p-3 font-semibold text-[#162623]">{p.doctor_name}</td>
                        <td className="p-3 font-mono text-[11px] text-[#577877]">
                          {p.appointment_id} · {p.payment_id}
                        </td>
                        <td className="p-3">
                          <span className="px-2 py-0.5 rounded-full text-[10px] font-bold uppercase bg-sky-100 text-sky-800">
                            {p.appointment_status}
                          </span>
                        </td>
                        <td className="p-3 font-semibold">₹{p.gross_amount_inr.toFixed(2)}</td>
                        <td className="p-3 text-[#577877]">₹{p.platform_fee_inr.toFixed(2)}</td>
                        <td className="p-3 font-bold text-sky-900">₹{p.net_payable_inr.toFixed(2)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* Excluded / Reversed Payments Audit Log */}
          {payoutLedgerData?.excluded_entries?.length > 0 && (
            <div className="care-card overflow-hidden">
              <div className="p-3.5 bg-amber-50 border-b border-amber-200 flex items-center justify-between">
                <h3 className="text-xs font-bold uppercase tracking-wider text-amber-900">
                  Excluded Payments &amp; Ledger Anomalies (₹0.00 Credited to Doctors)
                </h3>
                <span className="text-[11px] font-semibold text-amber-800">
                  {payoutLedgerData.excluded_entries.length} Excluded
                </span>
              </div>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="bg-[#F9FBFA] border-b border-[#577877]/15 text-[#577877] font-semibold">
                    <tr>
                      <th className="p-3">Payment / Ledger Ref</th>
                      <th className="p-3">Doctor</th>
                      <th className="p-3">Category</th>
                      <th className="p-3">Raw Amount</th>
                      <th className="p-3">Exclusion Reason</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#577877]/15">
                    {payoutLedgerData.excluded_entries.map((ex, idx) => (
                      <tr key={`${ex.id}-${idx}`}>
                        <td className="p-3 font-mono text-[11px] text-[#162623]">
                          {ex.payment_id || ex.id}
                          {ex.appointment_id ? ` (Apt: ${ex.appointment_id})` : ""}
                        </td>
                        <td className="p-3 text-[#577877]">{ex.doctor_name}</td>
                        <td className="p-3">
                          <span className="px-2 py-0.5 rounded-full text-[10px] font-bold uppercase bg-amber-100 text-amber-800">
                            {String(ex.payment_reconciliation_status).replace(/_/g, " ")}
                          </span>
                        </td>
                        <td className="p-3 font-semibold text-[#162623]">₹{Number(ex.amount_inr || 0).toFixed(2)}</td>
                        <td className="p-3 text-amber-800">{ex.reason}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>
      ) : (
        <>
          {/* Search & Filter Bar */}
          <div className="space-y-3">
            <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between care-card p-4">
              <div className="flex flex-wrap items-center gap-2">
                {["all", "captured", "refunded", "failed"].map((st) => (
                  <button
                    key={st}
                    onClick={() => setFilter(st)}
                    className={`rounded-lg px-3 py-1.5 text-xs font-semibold capitalize transition ${
                      filter === st
                        ? "bg-[#25836F] text-white"
                        : "bg-[#F0F5F7] text-[#577877]"
                    }`}
                  >
                    {st}
                  </button>
                ))}
                <select
                  aria-label="Payments Time Range"
                  value={timeRange}
                  onChange={(e) => setTimeRange(e.target.value)}
                  className="rounded-lg border border-[#577877]/25 bg-white px-2.5 py-1.5 text-xs font-semibold text-[#162623] outline-none cursor-pointer"
                >
                  <option value="all">All Time</option>
                  <option value="7d">Last 7 Days</option>
                  <option value="30d">Last 30 Days</option>
                  <option value="90d">Last 90 Days</option>
                  <option value="ytd">Year to Date</option>
                </select>
              </div>

              <div className="text-right text-xs space-y-0.5">
                <div>
                  <span className="text-[#577877]">Net Reported Revenue: </span>
                  <span className="font-bold text-lg text-[#25836F]">
                    ₹{netReportedRevenue.toLocaleString("en-IN", { maximumFractionDigits: 2 })}
                  </span>
                </div>
                <div className="text-[11px] text-[#577877]">
                  Appointment-Linked:{" "}
                  <strong className="text-[#162623]">
                    ₹{(reconciliation?.appointment_linked_revenue ?? ((reconciliation?.completed_consultations_revenue ?? 0) + (reconciliation?.upcoming_or_active_consultations_revenue ?? 0))).toLocaleString("en-IN", { maximumFractionDigits: 2 })}
                  </strong>
                  {" "}• Captured: ₹{grossCapturedRevenue.toLocaleString("en-IN", { maximumFractionDigits: 2 })}
                  {refundedTotal > 0 ? ` • Refunded: ₹${refundedTotal.toLocaleString("en-IN", { maximumFractionDigits: 2 })}` : ""}
                  {(reconciliation?.unreconciled_payments_total ?? 0) > 0 && (
                    <span className="text-amber-800 font-semibold">
                      {" "}• Unreconciled: ₹{reconciliation.unreconciled_payments_total.toLocaleString("en-IN", { maximumFractionDigits: 2 })} ({reconciliation.unreconciled_payments_count || 0})
                    </span>
                  )}
                </div>
              </div>
            </div>

            {reconciliation?.unreconciled_items?.length > 0 && (
              <div className="care-card p-4 bg-amber-50/70 border border-amber-200 text-xs space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="font-bold text-amber-900 flex items-center gap-1.5">
                    <span className="material-symbols-outlined text-base text-amber-700">
                      account_balance_wallet
                    </span>
                    <span>
                      Unreconciled Payments Separated from Appointment-Linked Revenue (₹
                      {(reconciliation.unreconciled_payments_total ?? 0).toLocaleString("en-IN", { maximumFractionDigits: 2 })})
                    </span>
                  </div>
                  <span className="text-[11px] text-amber-800">
                    Preserved in ledger without deletion or automatic refund
                  </span>
                </div>
                <div className="space-y-1.5">
                  {reconciliation.unreconciled_items.map((item) => (
                    <div
                      key={item.payment_id}
                      className="rounded-lg bg-white/80 border border-amber-200/80 px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-[11px]"
                    >
                      <div className="space-y-0.5">
                        <div className="font-mono font-bold text-[#162623]">
                          {item.payment_id}{" "}
                          <span className="font-sans font-semibold text-amber-800 uppercase">
                            [{String(item.category || "").replace(/_/g, " ")}]
                          </span>
                        </div>
                        <div className="text-[#577877]">
                          Patient ID: <span className="font-mono">{item.patient_id || "N/A"}</span> • Appointment ID:{" "}
                          <span className="font-mono">{item.appointment_id || "Unlinked"}</span>
                          {item.razorpay_order_id ? ` • Order: ${item.razorpay_order_id}` : ""}
                          {item.provider_transaction_id ? ` • Tx: ${item.provider_transaction_id}` : ""}
                        </div>
                        <div className="text-amber-800">{item.reason}</div>
                      </div>
                      <div className="font-bold text-[#162623]">
                        ₹{Number(item.amount_inr ?? 0).toLocaleString("en-IN", { maximumFractionDigits: 2 })}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            <div className="care-card p-4">
              <div className="relative">
                <span className="material-symbols-outlined absolute left-3 top-2.5 text-[#577877] text-lg">
                  search
                </span>
                <input
                  type="text"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  placeholder="Search by Payment ID, Patient Name, or Razorpay Order ID…"
                  className="w-full rounded-xl border border-[#577877]/25 pl-9 pr-3 py-2 text-xs focus:border-[#25836F] focus:outline-none"
                />
              </div>
            </div>
          </div>

          {/* Receipt Modal */}
          {selectedPayment && (
            <div className="fixed inset-0 z-50 flex items-center justify-center bg-[#162623]/50 backdrop-blur-xs p-4">
              <div className="care-card max-w-md w-full p-6 space-y-4">
                <div className="flex items-center justify-between border-b border-[#577877]/15 pb-3">
                  <h3 className="text-sm font-bold text-[#162623]">
                    Digital Payment Receipt #{selectedPayment.id}
                  </h3>
                  <button
                    onClick={() => setSelectedPayment(null)}
                    className="text-xs font-semibold text-[#577877] hover:underline"
                  >
                    Close ✕
                  </button>
                </div>

                <div className="rounded-xl bg-[#F0F5F7] p-4 text-xs space-y-2">
                  <div>
                    <strong>Patient Name:</strong>{" "}
                    {selectedPayment.patient_name}{" "}
                    {selectedPayment.patient_id ? (
                      <span className="font-mono text-[11px] text-[#577877]">
                        ({selectedPayment.patient_id})
                      </span>
                    ) : null}
                  </div>
                  <div>
                    <strong>Appointment ID:</strong>{" "}
                    <span className="font-mono">
                      {selectedPayment.appointment_id || "None (Unlinked)"}
                    </span>
                    {selectedPayment.appointment_status ? (
                      <span className="text-[#577877]">
                        {" "}({selectedPayment.appointment_status})
                      </span>
                    ) : null}
                  </div>
                  <div>
                    <strong>Reconciliation Status:</strong>{" "}
                    <span className={`font-semibold ${selectedPayment.reconciled === false ? "text-amber-800" : "text-[#25836F]"}`}>
                      {String(selectedPayment.reconciliation_status || selectedPayment.status).replace(/_/g, " ")}
                    </span>
                  </div>
                  <div>
                    <strong>Amount Paid:</strong> ₹{selectedPayment.amount}{" "}
                    {selectedPayment.currency}
                  </div>
                  <div>
                    <strong>Gateway Provider:</strong>{" "}
                    {selectedPayment.provider || "Razorpay"}
                  </div>
                  <div>
                    <strong>Razorpay Order ID:</strong>{" "}
                    <span className="font-mono">
                      {selectedPayment.razorpay_order_id || "N/A"}
                    </span>
                  </div>
                  <div>
                    <strong>Transaction ID:</strong>{" "}
                    <span className="font-mono">
                      {selectedPayment.provider_transaction_id || "N/A"}
                    </span>
                  </div>
                  <div>
                    <strong>Payment Status:</strong>{" "}
                    <span className="font-bold uppercase text-emerald-700">
                      {selectedPayment.status}
                    </span>
                  </div>
                  <div>
                    <strong>Transaction Date:</strong>{" "}
                    {selectedPayment.created_at
                      ? new Date(selectedPayment.created_at).toLocaleString()
                      : "N/A"}
                  </div>
                  {selectedPayment.refund_reason && (
                    <div className="text-amber-800">
                      <strong>Refund Reason:</strong>{" "}
                      {selectedPayment.refund_reason}
                    </div>
                  )}
                </div>

                <div className="text-right">
                  <button
                    onClick={() => setSelectedPayment(null)}
                    className="rounded-xl bg-[#25836F] px-4 py-2 text-xs font-semibold text-white"
                  >
                    Done
                  </button>
                </div>
              </div>
            </div>
          )}

          {/* Refund Confirmation Modal */}
          {refundModal && (
            <div className="fixed inset-0 z-50 flex items-center justify-center bg-[#162623]/60 backdrop-blur-xs p-4">
              <div className="care-card max-w-md w-full p-6 sm:p-7 space-y-5 bg-white rounded-2xl border border-[#577877]/20 shadow-2xl">
                <div className="flex items-center gap-3">
                  <div className="w-10 h-10 rounded-xl bg-amber-100 text-amber-800 flex items-center justify-center shrink-0">
                    <span className="material-symbols-outlined text-xl">
                      undo
                    </span>
                  </div>
                  <div>
                    <h3 className="text-base font-bold text-[#162623]">
                      Submit Refund Request
                    </h3>
                    <p className="text-xs text-[#577877]">
                      A supervisor or Finance approver must review this request.
                    </p>
                  </div>
                </div>

                {/* Refund Item Details Card */}
                <div className="rounded-xl bg-[#F0F5F7] p-3.5 text-xs space-y-2 border border-[#577877]/15">
                  <div className="flex justify-between">
                    <span className="text-[#577877]">Requested amount:</span>
                    <span className="font-bold text-[#162623] text-sm">
                      Server-calculated eligible balance
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-[#577877]">
                      Transaction Reference:
                    </span>
                    <span className="font-mono font-semibold text-[#162623]">
                      {typeof refundModal === "object"
                        ? refundModal.provider_transaction_id || refundModal.id
                        : refundModal}
                    </span>
                  </div>
                  {typeof refundModal === "object" &&
                    refundModal.patient_name && (
                      <div className="flex justify-between">
                        <span className="text-[#577877]">Patient Name:</span>
                        <span className="font-semibold text-[#162623]">
                          {refundModal.patient_name}
                        </span>
                      </div>
                    )}
                </div>

                <div className="p-3.5 rounded-xl bg-amber-50 border border-amber-200 text-amber-900 text-xs font-semibold flex items-start gap-2.5">
                  <span className="material-symbols-outlined text-amber-700 text-base shrink-0 mt-0.5">
                    warning
                  </span>
                  <div className="space-y-0.5">
                    <div className="font-bold">
                      Approval required
                    </div>
                    <div className="font-normal leading-relaxed">
                      Submitting does not execute a refund or cancel an appointment.
                      Provider submission follows independent approval.
                    </div>
                  </div>
                </div>

                <div>
                  <label className="block text-xs font-semibold text-[#162623] mb-1.5">
                    Refund request reason (required)
                  </label>
                  <textarea
                    value={refundReason}
                    onChange={(e) => setRefundReason(e.target.value)}
                    placeholder="Reason for requesting a refund..."
                    className="w-full rounded-xl border border-[#577877]/25 p-3 text-xs h-20 text-[#162623] focus:outline-none focus:border-[#25836F] bg-white"
                  />
                </div>

                <div className="flex justify-end gap-2.5 pt-1">
                  <button
                    type="button"
                    disabled={refunding}
                    onClick={() => setRefundModal(null)}
                    className="btn-secondary !py-2 !px-4 text-xs font-semibold cursor-pointer disabled:opacity-50"
                  >
                    Cancel
                  </button>
                  <button
                    type="button"
                    disabled={refunding || refundReason.trim().length < 3}
                    onClick={handleConfirmRefund}
                    className="rounded-xl bg-[#25836F] text-xs font-bold text-white shadow-xs hover:bg-[#1F705F] px-4 py-2 cursor-pointer disabled:opacity-50 flex items-center gap-1.5"
                  >
                    {refunding ? (
                      <>
                        <span className="material-symbols-outlined animate-spin text-sm">
                          sync
                        </span>
                        <span>Submitting…</span>
                      </>
                    ) : (
                      "Submit Request"
                    )}
                  </button>
                </div>
              </div>
            </div>
          )}

          {/* Payment Table & Empty State */}
          {loading ? (
            <div className="flex h-48 items-center justify-center text-[#577877]">
              <span className="material-symbols-outlined animate-spin text-3xl">
                sync
              </span>
            </div>
          ) : paginatedPayments.length === 0 ? (
            <div className="care-card p-12 text-center text-[#577877] space-y-2">
              <span className="material-symbols-outlined text-4xl text-[#577877]/60">
                payments
              </span>
              <h3 className="text-base font-bold text-[#162623]">
                No Payments Found
              </h3>
              <p className="text-xs max-w-sm mx-auto">
                No transactions match status filter <strong>"{filter}"</strong>{" "}
                or query <strong>"{searchQuery}"</strong>.
              </p>
            </div>
          ) : (
            <div className="space-y-4">
              <div className="care-card overflow-hidden">
                <table className="w-full text-left text-xs">
                  <thead className="bg-[#F0F5F7] border-b border-[#577877]/15 text-[#577877] font-semibold">
                    <tr>
                      <th className="p-3">Payment ID / Date</th>
                      <th className="p-3">Patient</th>
                      <th className="p-3">Razorpay Order ID</th>
                      <th className="p-3">Amount</th>
                      <th className="p-3">Status</th>
                      <th className="p-3 text-right">Actions</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#577877]/15">
                    {paginatedPayments.map((p, idx) => (
                      <tr
                        key={`${p.id || "pay"}-${idx}`}
                        className="hover:bg-[#F0F5F7]/50"
                      >
                        <td className="p-3 font-mono text-[11px] text-[#162623]">
                          <div className="font-bold">{p.id}</div>
                          <div className="text-[#577877] font-sans text-[10px]">
                            {p.created_at
                              ? new Date(p.created_at).toLocaleString()
                              : "N/A"}
                          </div>
                        </td>
                        <td className="p-3 font-semibold text-[#162623]">
                          <div>{p.patient_name}</div>
                          <div className="text-[10px] font-normal text-[#577877] font-mono">
                            {p.appointment_id ? `Apt: ${p.appointment_id}` : "Unlinked Payment"}
                          </div>
                        </td>
                        <td className="p-3 text-[#577877] font-mono text-[10px]">
                          <div>{p.razorpay_order_id || "N/A"}</div>
                          {p.provider_transaction_id && (
                            <div className="text-[9px] text-[#577877]/80">
                              {p.provider_transaction_id}
                            </div>
                          )}
                        </td>
                        <td className="p-3 font-bold text-[#25836F]">
                          ₹{p.amount}
                        </td>
                        <td className="p-3">
                          <div className="flex flex-col items-start gap-1">
                            <span
                              className={`rounded-full px-2.5 py-0.5 text-[10px] font-bold uppercase tracking-wider ${
                                ["captured", "success", "paid"].includes(
                                  String(p.status).toLowerCase(),
                                )
                                  ? "bg-emerald-100 text-emerald-800"
                                  : p.status === "refunded"
                                    ? "bg-amber-100 text-amber-800"
                                    : "bg-red-100 text-red-800"
                              }`}
                            >
                              {p.status}
                            </span>
                            {p.reconciliation_status && p.reconciled === false && (
                              <span className="rounded-full bg-amber-100 text-amber-800 px-2 py-0.5 text-[9px] font-bold uppercase">
                                {String(p.reconciliation_status).replace(/_/g, " ")}
                              </span>
                            )}
                          </div>
                        </td>
                        <td className="p-3 text-right space-x-2">
                          <button
                            onClick={() => setSelectedPayment(p)}
                            className="rounded-lg border border-[#577877]/30 bg-white px-2.5 py-1 text-[11px] font-semibold text-[#25836F] hover:bg-[#F0F5F7]"
                          >
                            Receipt
                          </button>

                          {["captured", "success", "paid"].includes(
                            String(p.status).toLowerCase(),
                          ) && (
                            <button
                              onClick={() => setRefundModal(p)}
                              className="rounded-lg border border-amber-300 bg-white px-2.5 py-1 text-[11px] font-semibold text-amber-800 hover:bg-amber-50 cursor-pointer"
                            >
                              Request Refund
                            </button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              {/* Pagination Controls */}
              {totalPages > 1 && (
                <div className="flex items-center justify-between border-t border-[#577877]/15 pt-4 text-xs">
                  <span className="text-[#577877]">
                    Showing Page {currentPage} of {totalPages} (
                    {filteredPayments.length} payment records)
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
        </>
      )}
    </div>
  );
}
