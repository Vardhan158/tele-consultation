import { useEffect, useState } from "react";
import { resolutionApi } from "../../../lib/api";
import { formatCurrencyAmount } from "../../../lib/formatters";
import { useToast } from "../../common/Toast";

export default function ResolutionMetricsBanner() {
  const { showToast } = useToast();
  const [metrics, setMetrics] = useState(null);
  const [reconciling, setReconciling] = useState(false);

  const load = () => {
    resolutionApi
      .getAdminMetrics()
      .then((res) => setMetrics(res))
      .catch(() => {});
  };

  useEffect(() => {
    load();
  }, []);

  const handleReconcile = async () => {
    setReconciling(true);
    try {
      const res = await resolutionApi.reconcileMissed(false);
      showToast(
        `Reconciled ${res.updated} missed consultation(s) (${res.checked} checked).`,
        "success",
      );
      load();
    } catch (err) {
      showToast(err.message || "Reconciliation failed.", "error");
    } finally {
      setReconciling(false);
    }
  };

  if (!metrics) return null;

  const ac = metrics.appointment_counts || {};
  const rm = metrics.refund_metrics || {};
  const adj = metrics.payout_adjustments || {};

  const cards = [
    { label: "Patient No-Shows", value: ac.patient_no_show ?? 0 },
    { label: "Doctor No-Shows", value: ac.doctor_no_show ?? 0 },
    { label: "Tech Failures", value: ac.technical_failure ?? 0 },
    { label: "Not Conducted", value: ac.not_conducted ?? 0 },
    { label: "Pending Refunds", value: formatCurrencyAmount(rm.pending_refund_liability_paise || 0) },
    { label: "Processed Refunds", value: formatCurrencyAmount(rm.processed_refund_paise || 0) },
    { label: "Platform Retained Fees", value: formatCurrencyAmount(rm.retained_fees_paise || 0) },
    { label: "Payout Adjustments", value: `${adj.count ?? 0} (${formatCurrencyAmount(adj.total_amount_paise || 0)})` },
  ];

  return (
    <div
      data-testid="resolution-metrics-banner"
      className="rounded-2xl border border-[#25836F]/20 bg-[#F4FAF8] p-4 space-y-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h4 className="text-xs font-bold text-[#123C40]">
            Missed Consultation &amp; Refund Liability (Live DB)
          </h4>
          <p className="text-[11px] text-[#577877]">
            Policy v{metrics.policy_version} · Bucket: {rm.retained_fee_bucket || "platform_retained_fees"}
            {rm.failed_refund_count > 0 ? ` · ${rm.failed_refund_count} Failed Refund(s)` : ""}
          </p>
        </div>
        <button
          type="button"
          disabled={reconciling}
          onClick={handleReconcile}
          className="rounded-lg bg-[#25836F] px-3 py-1.5 text-[11px] font-semibold text-white hover:bg-[#1d6e5d] disabled:opacity-40 cursor-pointer"
        >
          {reconciling ? "Reconciling..." : "Reconcile Missed"}
        </button>
      </div>
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
        {cards.map((c) => (
          <div
            key={c.label}
            className="rounded-xl bg-white border border-slate-200/80 px-3 py-2"
          >
            <div className="text-[10px] font-medium text-[#577877]">{c.label}</div>
            <div className="text-sm font-bold text-[#123C40]">{c.value}</div>
          </div>
        ))}
      </div>
    </div>
  );
}
