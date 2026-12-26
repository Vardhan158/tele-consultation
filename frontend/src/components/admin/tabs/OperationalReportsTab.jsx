import { useCallback, useEffect, useState } from "react";
import { adminApi } from "../../../lib/api";
import { useToast } from "../../common/Toast";

export default function OperationalReportsTab() {
  const { showToast } = useToast();
  const [reports, setReports] = useState(null);
  const [loading, setLoading] = useState(true);
  const [timeRange, setTimeRange] = useState("30d");

  const loadReports = useCallback(() => {
    setLoading(true);
    adminApi
      .reports(timeRange)
      .then((res) => setReports(res))
      .catch((err) => {
        showToast(
          err.message || "Failed to load operational reports.",
          "error",
        );
      })
      .finally(() => setLoading(false));
  }, [timeRange, showToast]);

  useEffect(() => {
    loadReports();
  }, [loadReports]);

  const handleExportCSV = () => {
    if (!reports) return;
    const summaryData = reports?.summary ?? {};
    const specialtyRows = reports?.by_specialty ?? [];
    const monthlyRows = reports?.monthly_revenue ?? [];
    const timeRangeLabel =
      timeRange === "7d"
        ? "Last 7 Days"
        : timeRange === "90d"
          ? "Last 90 Days"
          : timeRange === "ytd"
            ? "Year to Date"
            : timeRange === "all"
              ? "All Time"
              : "Last 30 Days";

    const periodStart = reports?.date_range?.start_at
      ? new Date(reports.date_range.start_at).toLocaleString("en-IN")
      : "Inception";
    const periodEnd = reports?.date_range?.end_at
      ? new Date(reports.date_range.end_at).toLocaleString("en-IN")
      : new Date().toLocaleString("en-IN");

    const recon = reports?.reconciliation ?? {};
    const csvRows = [
      ["KAIZEN CARE TELEHEALTH - OPERATIONAL ANALYTICS REPORT"],
      ["Time Range", timeRangeLabel],
      ["Period Start", periodStart],
      ["Period End", periodEnd],
      ["Generated At", new Date().toLocaleString("en-IN")],
      ["--------------------------------------------------"],
      ["METRIC SUMMARY", "VALUE"],
      ["Total Consultations", summaryData.total_consultations ?? 0],
      ["Completed Consultations", summaryData.completed_consultations ?? 0],
      ["Confirmed Consultations", summaryData.confirmed_consultations ?? 0],
      ["Checked-In Consultations", summaryData.checked_in_consultations ?? 0],
      ["Cancelled Consultations", summaryData.cancelled_consultations ?? 0],
      ["No-Show Consultations", summaryData.no_show_consultations ?? 0],
      ["Gross Captured Revenue (INR)", `₹${Number(summaryData.gross_revenue ?? 0).toFixed(2)}`],
      ["Refunded Amount (INR)", `₹${Number(summaryData.refunded_amount ?? 0).toFixed(2)}`],
      ["Net Revenue (INR)", `₹${Number(summaryData.net_revenue ?? 0).toFixed(2)}`],
      ["Appointment-Linked Revenue (INR)", `₹${Number(recon.appointment_linked_revenue ?? ((recon.completed_consultations_revenue ?? 0) + (recon.upcoming_or_active_consultations_revenue ?? 0))).toFixed(2)}`],
      ["Completed Visits Revenue (INR)", `₹${Number(recon.completed_consultations_revenue ?? 0).toFixed(2)}`],
      ["Upcoming / Active Paid Bookings Revenue (INR)", `₹${Number(recon.upcoming_or_active_consultations_revenue ?? 0).toFixed(2)}`],
      ["Unreconciled Payments Total (INR)", `₹${Number(recon.unreconciled_payments_total ?? 0).toFixed(2)}`],
      ["Cancelled / Unfulfilled Unrefunded Revenue (INR)", `₹${Number(recon.cancelled_or_unfulfilled_unrefunded_revenue ?? 0).toFixed(2)}`],
      ["Unlinked / Orphaned Payments Revenue (INR)", `₹${Number(recon.unlinked_or_orphaned_payments_revenue ?? 0).toFixed(2)}`],
      ["Duplicate Capture Excess Revenue (INR)", `₹${Number(recon.duplicate_capture_excess_revenue ?? 0).toFixed(2)}`],
      ["Doctor Utilization Rate", summaryData.doctor_utilization_rate ?? "0.0%"],
      ["Completion Rate", summaryData.completion_rate ?? "0.0%"],
      ["Completion Rate Definition", summaryData.completion_rate_definition ?? "completed_consultations / total_consultations"],
      ["Cancellation Rate", summaryData.cancellation_rate ?? "0.0%"],
      ["No-Show Rate", summaryData.no_show_rate ?? "0.0%"],
      ["Average Consultation Duration", summaryData.avg_consultation_duration ?? "N/A"],
      ["Patient Satisfaction", summaryData.patient_satisfaction ?? "No ratings yet"],
      ["Patient Ratings Count", summaryData.patient_ratings_count ?? 0],
      ["--------------------------------------------------"],
      ["SPECIALTY BREAKDOWN", "VISITS COUNT", "NET REVENUE (INR)"],
      ...(specialtyRows.length > 0
        ? specialtyRows.map((s) => [
            s.specialty,
            s.count,
            `₹${Number(s.revenue || 0).toFixed(2)}`,
          ])
        : [["No records found for selected period", "0", "₹0.00"]]),
      ["--------------------------------------------------"],
      ["MONTHLY REVENUE TREND", "CONSULTATIONS", "NET REVENUE (INR)"],
      ...(monthlyRows.length > 0
        ? monthlyRows.map((m) => [
            m.month,
            m.consultations,
            `₹${Number(m.revenue || 0).toFixed(2)}`,
          ])
        : [["No records found for selected period", "0", "₹0.00"]]),
    ];

    const escapeCell = (val) => `"${String(val ?? "").replace(/"/g, '""')}"`;
    const csvString = csvRows.map((row) => row.map(escapeCell).join(",")).join("\n");
    const blob = new Blob(["\uFEFF" + csvString], {
      type: "text/csv;charset=utf-8;",
    });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.setAttribute("href", url);
    link.setAttribute(
      "download",
      `KaizenCare_Operational_Analytics_${timeRange}_${Date.now()}.csv`,
    );
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
    showToast("Operational report exported as CSV successfully.", "success");
  };

  if (loading) {
    return (
      <div className="flex h-64 items-center justify-center text-[#577877]">
        <span className="material-symbols-outlined animate-spin text-3xl">
          sync
        </span>
      </div>
    );
  }

  const summary = reports?.summary ?? {};
  const reconciliation = reports?.reconciliation ?? {};
  const bySpecialty = reports?.by_specialty ?? [];
  const monthlyRevenue = reports?.monthly_revenue ?? [];
  const maxSpecialtyCount = Math.max(
    ...bySpecialty.map((item) => Number(item.count) || 0),
    0,
  );
  const satisfactionValue = summary.patient_satisfaction ?? "No ratings yet";
  const isNoRatings = satisfactionValue === "No ratings yet";

  return (
    <div className="space-y-6 font-sans">
      {/* Header */}
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between border-b border-[#577877]/15 pb-4">
        <div>
          <span className="text-xs font-semibold uppercase tracking-wider text-[#577877]">
            Operational Reports & Analytics
          </span>
          <h1 className="text-2xl font-bold text-[#162623]">
            Clinic Performance, Doctor Utilization & Revenue Analytics
          </h1>
          <p className="text-xs text-[#577877]">
            Track doctor utilization rates, no-show percentages, specialty
            trends, and export compliance reports.
          </p>
        </div>

        {/* Range Selector & Export */}
        <div className="flex flex-wrap items-center gap-2">
          <div className="flex rounded-xl bg-[#F0F5F7] p-1 border border-[#577877]/15">
            {[
              ["7d", "7 Days"],
              ["30d", "30 Days"],
              ["90d", "90 Days"],
              ["ytd", "Year to Date"],
              ["all", "All Time"],
            ].map(([val, label]) => (
              <button
                key={val}
                onClick={() => setTimeRange(val)}
                className={`rounded-lg px-2.5 py-1 text-xs font-semibold transition cursor-pointer ${
                  timeRange === val
                    ? "bg-[#25836F] text-white"
                    : "text-[#577877]"
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          <button
            onClick={handleExportCSV}
            className="rounded-xl bg-[#25836F] px-3.5 py-2 text-xs font-semibold text-white shadow transition hover:bg-[#1d6e5d] flex items-center gap-1.5 cursor-pointer"
          >
            <span className="material-symbols-outlined text-sm">download</span>
            Export CSV
          </button>
        </div>
      </div>

      {/* Summary Operational Metrics */}
      <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-6">
        <div className="care-card p-4 text-center">
          <div className="text-2xl font-bold text-[#25836F]">
            {summary.total_consultations ?? "—"}
          </div>
          <div className="text-xs text-[#577877]">Total Consultations</div>
        </div>
        <div className="care-card p-4 text-center">
          <div className="text-2xl font-bold text-teal-600">
            {summary.doctor_utilization_rate ?? "—"}
          </div>
          <div className="text-xs text-[#577877]">Doctor Utilization</div>
        </div>
        <div className="care-card p-4 text-center">
          <div className="text-2xl font-bold text-emerald-600">
            {summary.completion_rate ?? "—"}
          </div>
          <div className="text-xs text-[#577877]">Completion Rate</div>
        </div>
        <div className="care-card p-4 text-center">
          <div className="text-2xl font-bold text-red-600">
            {summary.cancellation_rate ?? "—"}
          </div>
          <div className="text-xs text-[#577877]">Cancellation Rate</div>
        </div>
        <div className="care-card p-4 text-center">
          <div className="text-2xl font-bold text-amber-600">
            {summary.no_show_rate ?? "—"}
          </div>
          <div className="text-xs text-[#577877]">No-Show Rate</div>
        </div>
        <div className="care-card p-4 text-center flex flex-col justify-center">
          <div
            className={`font-bold ${
              isNoRatings
                ? "text-sm leading-tight py-1.5 text-[#577877]"
                : "text-2xl text-[#162623]"
            }`}
          >
            {satisfactionValue}
          </div>
          <div className="text-xs text-[#577877]">Patient Satisfaction</div>
        </div>
      </div>

      {/* Breakdown Grid */}
      <div className="grid gap-6 md:grid-cols-2 items-start">
        {/* By Specialty */}
        <div className="care-card p-6 space-y-4">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-bold text-[#162623]">
              Consultations &amp; Revenue by Specialty
            </h2>
            <span className="text-xs font-bold text-[#25836F]">
              Net Revenue: ₹
              {(summary.net_revenue ?? 0).toLocaleString("en-IN", {
                maximumFractionDigits: 2,
              })}
            </span>
          </div>
          {(reconciliation.appointment_linked_revenue > 0 ||
            reconciliation.unreconciled_payments_total > 0 ||
            reconciliation.upcoming_or_active_consultations_revenue > 0 ||
            reconciliation.outside_selected_period_captured_revenue > 0 ||
            reconciliation.refunded_payments_total > 0) && (
            <div className="rounded-xl bg-[#F0F5F7] px-3 py-2 text-[11px] text-[#577877] flex flex-wrap gap-x-4 gap-y-1">
              <span>
                Appointment-Linked:{" "}
                <strong className="text-[#162623]">
                  ₹{(reconciliation.appointment_linked_revenue ?? ((reconciliation.completed_consultations_revenue ?? 0) + (reconciliation.upcoming_or_active_consultations_revenue ?? 0))).toLocaleString("en-IN", { maximumFractionDigits: 2 })}
                </strong>
              </span>
              <span>
                Completed Visits: <strong>₹{(reconciliation.completed_consultations_revenue ?? 0).toLocaleString("en-IN", { maximumFractionDigits: 2 })}</strong>
              </span>
              {reconciliation.upcoming_or_active_consultations_revenue > 0 && (
                <span>
                  Upcoming/Active Paid: <strong>₹{reconciliation.upcoming_or_active_consultations_revenue.toLocaleString("en-IN", { maximumFractionDigits: 2 })}</strong>
                </span>
              )}
              {reconciliation.unreconciled_payments_total > 0 && (
                <span className="text-amber-800 font-semibold">
                  Unreconciled Payments: <strong>₹{reconciliation.unreconciled_payments_total.toLocaleString("en-IN", { maximumFractionDigits: 2 })}</strong>
                  {reconciliation.unlinked_or_orphaned_payments_revenue > 0 ? ` (Unlinked/Orphaned: ₹${reconciliation.unlinked_or_orphaned_payments_revenue.toLocaleString("en-IN", { maximumFractionDigits: 2 })})` : ""}
                  {reconciliation.duplicate_capture_excess_revenue > 0 ? ` (Duplicate: ₹${reconciliation.duplicate_capture_excess_revenue.toLocaleString("en-IN", { maximumFractionDigits: 2 })})` : ""}
                  {reconciliation.cancelled_or_unfulfilled_unrefunded_revenue > 0 ? ` (Cancelled Unrefunded: ₹${reconciliation.cancelled_or_unfulfilled_unrefunded_revenue.toLocaleString("en-IN", { maximumFractionDigits: 2 })})` : ""}
                </span>
              )}
              {reconciliation.refunded_payments_total > 0 && (
                <span>
                  Refunded: <strong>₹{reconciliation.refunded_payments_total.toLocaleString("en-IN", { maximumFractionDigits: 2 })}</strong>
                </span>
              )}
              {reconciliation.outside_selected_period_captured_revenue > 0 && (
                <span>
                  Outside Period: <strong>₹{reconciliation.outside_selected_period_captured_revenue.toLocaleString("en-IN", { maximumFractionDigits: 2 })}</strong>
                </span>
              )}
            </div>
          )}
          <div className="space-y-3">
            {bySpecialty.length === 0 ? (
              <div className="rounded-xl border border-dashed border-[#577877]/20 bg-[#F0F5F7] p-5 text-center text-xs font-semibold text-[#577877]">
                No data available for selected period.
              </div>
            ) : (
              bySpecialty.map((item) => (
                <div key={item.specialty} className="space-y-1 text-xs">
                  <div className="flex justify-between font-semibold text-[#162623]">
                    <span>{item.specialty}</span>
                    <span>
                      {item.count} {item.count === 1 ? "visit" : "visits"} • ₹
                      {item.revenue.toLocaleString("en-IN", {
                        maximumFractionDigits: 2,
                      })}
                    </span>
                  </div>
                  <div className="h-2 w-full rounded-full bg-[#F0F5F7]">
                    <div
                      className="h-2 rounded-full bg-[#25836F]"
                      style={{
                        width: `${maxSpecialtyCount ? (Number(item.count || 0) / maxSpecialtyCount) * 100 : 0}%`,
                      }}
                    ></div>
                  </div>
                </div>
              ))
            )}
          </div>
        </div>

        {/* Monthly Revenue */}
        <div className="care-card p-6 space-y-4">
          <h2 className="text-sm font-bold text-[#162623]">
            Monthly Revenue Growth Trend
          </h2>
          <div className="space-y-3">
            {monthlyRevenue.length === 0 ? (
              <div className="rounded-xl border border-dashed border-[#577877]/20 bg-[#F0F5F7] p-5 text-center text-xs font-semibold text-[#577877]">
                No data available for selected period.
              </div>
            ) : (
              monthlyRevenue.map((m) => (
                <div
                  key={m.month}
                  className="flex items-center justify-between text-xs p-2.5 rounded-xl bg-[#F0F5F7]"
                >
                  <span className="font-bold text-[#162623]">{m.month}</span>
                  <span className="text-[#577877]">
                    {m.consultations} consultations
                  </span>
                  <span className="font-bold text-[#25836F]">
                    ₹
                    {m.revenue.toLocaleString("en-IN", {
                      maximumFractionDigits: 2,
                    })}
                  </span>
                </div>
              ))
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
