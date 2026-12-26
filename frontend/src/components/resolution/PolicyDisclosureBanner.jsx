import { useEffect, useState } from "react";
import { resolutionApi } from "../../lib/api";

export default function PolicyDisclosureBanner({ compact = false }) {
  const [policy, setPolicy] = useState(null);
  const [error, setError] = useState(false);

  useEffect(() => {
    let active = true;
    resolutionApi
      .getPolicyDisclosure()
      .then((data) => {
        if (active && data) setPolicy(data);
      })
      .catch(() => {
        if (active) setError(true);
      });
    return () => {
      active = false;
    };
  }, []);

  if (error || !policy) return null;

  const isPendingApproval =
    policy.approval_status === "pending_business_legal_approval";

  return (
    <div
      data-testid="policy-disclosure-banner"
      className={`rounded-xl border border-[#25836F]/20 bg-[#F4FAF8] ${
        compact ? "p-3" : "p-4"
      } text-[11px] text-[#123C40] space-y-2`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-bold text-[#123C40]">
          Cancellation &amp; Refund Policy (v{policy.policy_version})
        </span>
        {isPendingApproval && (
          <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[10px] font-semibold text-amber-800 border border-amber-200">
            Pending Business Approval
          </span>
        )}
      </div>
      <div className="space-y-1 text-[#436362]">
        {(policy.windows || []).map((w) => (
          <div key={w.key} className="flex items-start justify-between gap-2">
            <span>{w.label}</span>
            <span className="font-semibold text-[#123C40] shrink-0 text-right">
              {w.consultation_fee_refund_pct}% visit · {w.platform_fee_refund_pct}% fee
            </span>
          </div>
        ))}
      </div>
      <div className="border-t border-[#25836F]/15 pt-1.5 text-[10px] text-[#577877] flex flex-wrap gap-x-3 gap-y-0.5">
        <span>
          Doctor no-show / Tech issue:{" "}
          <strong className="text-[#123C40]">
            {policy.missed_consultation?.doctor_no_show?.consultation_fee_refund_pct ?? 100}% refund or free reschedule
          </strong>
        </span>
        <span>
          Gateway deduction:{" "}
          <strong className="text-[#123C40]">
            {policy.gateway_fee_deduction_enabled ? "Enabled" : "None (₹0)"}
          </strong>
        </span>
        <span>
          Free reschedule limit:{" "}
          <strong className="text-[#123C40]">
            {policy.free_reschedule_limit_per_chain ?? 1} per booking chain
          </strong>
        </span>
      </div>
    </div>
  );
}
