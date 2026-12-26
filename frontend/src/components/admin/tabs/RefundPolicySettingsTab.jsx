import { useCallback, useEffect, useState } from "react";
import { resolutionApi } from "../../../lib/api";
import { useToast } from "../../common/Toast";

const RULE_FIELDS = [
  { key: "patient_cancel_full_refund_min_hours", label: "Full Refund Min Hours Before Start", type: "int" },
  { key: "patient_cancel_partial_refund_min_hours", label: "Partial Refund Min Hours Before Start", type: "int" },
  { key: "patient_cancel_full_consultation_refund_pct", label: "Early Cancel — Consultation Fee Refund (%)", type: "pct" },
  { key: "patient_cancel_full_platform_refund_pct", label: "Early Cancel — Platform Fee Refund (%)", type: "pct" },
  { key: "patient_cancel_partial_consultation_refund_pct", label: "Mid Window — Consultation Fee Refund (%)", type: "pct" },
  { key: "patient_cancel_partial_platform_refund_pct", label: "Mid Window — Platform Fee Refund (%)", type: "pct" },
  { key: "patient_cancel_late_consultation_refund_pct", label: "Late Cancel — Consultation Fee Refund (%)", type: "pct" },
  { key: "patient_cancel_late_platform_refund_pct", label: "Late Cancel — Platform Fee Refund (%)", type: "pct" },
  { key: "doctor_no_show_consultation_refund_pct", label: "Doctor No-Show — Consultation Refund (%)", type: "pct" },
  { key: "doctor_no_show_platform_refund_pct", label: "Doctor No-Show — Platform Fee Refund (%)", type: "pct" },
  { key: "technical_failure_consultation_refund_pct", label: "Technical Failure — Consultation Refund (%)", type: "pct" },
  { key: "technical_failure_platform_refund_pct", label: "Technical Failure — Platform Fee Refund (%)", type: "pct" },
  { key: "patient_no_show_consultation_refund_pct", label: "Patient No-Show — Consultation Refund (%)", type: "pct" },
  { key: "patient_no_show_platform_refund_pct", label: "Patient No-Show — Platform Fee Refund (%)", type: "pct" },
  { key: "free_reschedule_limit_per_chain", label: "Free Reschedule Limit Per Booking Chain", type: "int" },
  { key: "extra_refund_processing_fee_paise", label: "Extra Refund Processing Fee (Paise)", type: "int" },
  { key: "manual_review_threshold_paise", label: "Manual Review Threshold (Paise)", type: "int" },
  { key: "resolution_window_hours", label: "Post-Missed Resolution Window (Hours)", type: "int" },
  { key: "post_end_reconciliation_grace_minutes", label: "Reconciliation Grace Period (Minutes)", type: "int" },
];

export default function RefundPolicySettingsTab({ isPlatformAdmin = false }) {
  const { showToast } = useToast();
  const [policy, setPolicy] = useState(null);
  const [rules, setRules] = useState({});
  const [versions, setVersions] = useState([]);
  const [changeNote, setChangeNote] = useState("");
  const [approvalStatus, setApprovalStatus] = useState(
    "pending_business_legal_approval",
  );
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [active, hist] = await Promise.all([
        resolutionApi.getActivePolicy(),
        resolutionApi.listPolicyVersions(),
      ]);
      setPolicy(active);
      setRules(active?.rules || {});
      setApprovalStatus(active?.approval_status || "pending_business_legal_approval");
      setVersions(Array.isArray(hist) ? hist : []);
    } catch (err) {
      showToast(err.message || "Failed to load refund policy.", "error");
    } finally {
      setLoading(false);
    }
  }, [showToast]);

  useEffect(() => {
    load();
  }, [load]);

  const handleSave = async (e) => {
    e.preventDefault();
    if (!isPlatformAdmin) {
      showToast("Only platform administrators can publish policy versions.", "error");
      return;
    }
    if (changeNote.trim().length < 5) {
      showToast("Please provide a change note (minimum 5 characters).", "warning");
      return;
    }
    setSaving(true);
    try {
      const next = await resolutionApi.publishPolicyVersion({
        rules,
        change_note: changeNote.trim(),
        approval_status: approvalStatus,
      });
      showToast(`Published Cancellation & Refund Policy v${next.version}.`, "success");
      setChangeNote("");
      await load();
    } catch (err) {
      showToast(err.message || "Policy validation failed.", "error");
    } finally {
      setSaving(false);
    }
  };

  if (loading) {
    return (
      <div className="rounded-2xl border border-slate-200 bg-white p-6 text-xs text-slate-500">
        Loading versioned cancellation &amp; refund policy...
      </div>
    );
  }

  return (
    <div className="space-y-5">
      <form
        onSubmit={handleSave}
        className="rounded-2xl border border-slate-200 bg-white p-5 space-y-4"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-sm font-bold text-[#123C40]">
              Cancellation, Rescheduling &amp; Refund Policy — v{policy?.version ?? 1}
            </h3>
            <p className="text-xs text-[#577877]">
              Existing bookings retain their original policy snapshot; edits apply only to future bookings.
            </p>
          </div>
          <span
            className={`rounded-full px-3 py-1 text-[11px] font-semibold border ${
              policy?.approval_status === "approved"
                ? "bg-emerald-50 text-emerald-700 border-emerald-200"
                : "bg-amber-50 text-amber-800 border-amber-200"
            }`}
          >
            {policy?.approval_status === "approved"
              ? "Approved"
              : "Pending Business / Legal Approval"}
          </span>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
          {RULE_FIELDS.map((field) => (
            <label key={field.key} className="block text-xs">
              <span className="font-medium text-slate-700">{field.label}</span>
              <input
                type="number"
                min={0}
                max={field.type === "pct" ? 100 : undefined}
                disabled={!isPlatformAdmin}
                value={rules[field.key] ?? 0}
                onChange={(e) =>
                  setRules((curr) => ({
                    ...curr,
                    [field.key]: parseInt(e.target.value || "0", 10),
                  }))
                }
                className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-1.5 text-xs disabled:bg-slate-50"
              />
            </label>
          ))}
        </div>

        <div className="flex flex-wrap gap-6 pt-1 text-xs">
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              disabled={!isPlatformAdmin}
              checked={Boolean(rules.gateway_fee_deduction_enabled)}
              onChange={(e) =>
                setRules((curr) => ({
                  ...curr,
                  gateway_fee_deduction_enabled: e.target.checked,
                  gateway_fee_deduction_pct: e.target.checked
                    ? curr.gateway_fee_deduction_pct || 0
                    : 0,
                }))
              }
            />
            <span>Enable payment gateway fee deduction (disabled by default)</span>
          </label>
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              disabled={!isPlatformAdmin}
              checked={Boolean(rules.allow_alternate_doctor_reschedule)}
              onChange={(e) =>
                setRules((curr) => ({
                  ...curr,
                  allow_alternate_doctor_reschedule: e.target.checked,
                }))
              }
            />
            <span>Allow alternate-doctor rescheduling with explicit consent</span>
          </label>
        </div>

        {isPlatformAdmin ? (
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 border-t border-slate-100 pt-4">
            <input
              type="text"
              value={changeNote}
              onChange={(e) => setChangeNote(e.target.value)}
              placeholder="Required change note (min 5 chars)..."
              className="sm:col-span-2 rounded-lg border border-slate-200 px-3 py-2 text-xs"
              required
            />
            <select
              value={approvalStatus}
              onChange={(e) => setApprovalStatus(e.target.value)}
              className="rounded-lg border border-slate-200 px-3 py-2 text-xs"
            >
              <option value="pending_business_legal_approval">
                Pending Business/Legal Approval
              </option>
              <option value="approved">Approved</option>
            </select>
            <button
              type="submit"
              disabled={saving}
              className="sm:col-span-3 rounded-xl bg-[#25836F] py-2.5 text-xs font-bold text-white hover:bg-[#1d6e5d] disabled:opacity-40 cursor-pointer"
            >
              {saving ? "Publishing New Version..." : "Publish New Immutable Policy Version"}
            </button>
          </div>
        ) : (
          <p className="rounded-xl bg-slate-50 border border-slate-200 p-3 text-xs text-slate-600">
            Read-only view. Only <strong>Platform Administrators</strong> may publish new policy versions.
          </p>
        )}
      </form>

      {/* Immutable Version History */}
      <div className="rounded-2xl border border-slate-200 bg-white p-5 space-y-3">
        <h4 className="text-xs font-bold uppercase tracking-wide text-[#577877]">
          Version History
        </h4>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="border-b border-slate-200 text-[#577877]">
                <th className="py-2 pr-3">Version</th>
                <th className="py-2 pr-3">Status</th>
                <th className="py-2 pr-3">Effective From</th>
                <th className="py-2 pr-3">Change Note</th>
              </tr>
            </thead>
            <tbody>
              {versions.map((v) => (
                <tr key={v.id || v.version} className="border-b border-slate-100">
                  <td className="py-2 pr-3 font-bold text-[#123C40]">
                    v{v.version} {v.is_active ? "(Active)" : ""}
                  </td>
                  <td className="py-2 pr-3">{v.approval_status}</td>
                  <td className="py-2 pr-3">
                    {v.effective_from
                      ? new Date(v.effective_from).toLocaleString()
                      : "—"}
                  </td>
                  <td className="py-2 pr-3 text-slate-600">{v.change_note}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
