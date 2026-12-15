import { useCallback, useEffect, useState } from "react";
import { adminApi } from "../../lib/api";

const terminalStatuses = new Set(["Processed", "Rejected", "Failed"]);

function formatAmount(amountPaise) {
  return `₹${(Number(amountPaise || 0) / 100).toFixed(2)}`;
}

function formatDate(value) {
  if (!value) return "Date unavailable";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Date unavailable" : date.toLocaleString();
}

export default function RefundApprovalDashboard({ user, onLogout }) {
  const [refunds, setRefunds] = useState([]);
  const [reasons, setReasons] = useState({});
  const [loading, setLoading] = useState(true);
  const [submittingId, setSubmittingId] = useState("");
  const [message, setMessage] = useState("");

  const loadRefunds = useCallback(async () => {
    setLoading(true);
    try {
      const response = await adminApi.refundRequests();
      setRefunds(Array.isArray(response?.items) ? response.items : []);
      setMessage("");
    } catch (error) {
      setMessage(error.message || "Unable to load refund requests.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadRefunds();
  }, [loadRefunds]);

  const decide = async (refund, decision) => {
    const reason = String(reasons[refund.id] || "").trim();
    if (reason.length < 3) {
      setMessage("Enter a decision reason of at least 3 characters.");
      return;
    }
    setSubmittingId(refund.id);
    setMessage("");
    try {
      const result = await adminApi.decideRefund(refund.id, decision, reason);
      setMessage(
        result.status === "Processing"
          ? "Approval recorded. Refund submission is processing; settlement awaits verified Razorpay webhook confirmation."
          : `Refund request ${result.status.toLowerCase()}.`,
      );
      await loadRefunds();
    } catch (error) {
      setMessage(error.message || "Unable to update refund request.");
      await loadRefunds();
    } finally {
      setSubmittingId("");
    }
  };

  const pendingCount = refunds.filter(
    (refund) => refund.status === "Pending Approval",
  ).length;

  return (
    <main className="min-h-screen bg-[#F0F5F7] p-4 text-[#162623] sm:p-8">
      <div className="mx-auto max-w-6xl space-y-6">
        <header className="flex flex-wrap items-center justify-between gap-4 border-b border-[#577877]/20 pb-5">
          <div>
            <p className="text-xs font-semibold uppercase tracking-wider text-[#577877]">
              Finance and supervisor workspace
            </p>
            <h1 className="mt-1 text-2xl font-bold">Refund authorization</h1>
            <p className="mt-1 text-sm text-[#577877]">
              Review requests independently from the requester. Provider
              settlement is confirmed only by a verified Razorpay webhook.
            </p>
          </div>
          <div className="flex items-center gap-3">
            <span className="text-xs text-[#577877]">
              {user?.full_name || user?.email || "Authorized approver"}
            </span>
            <button
              type="button"
              onClick={onLogout}
              className="rounded-lg border border-[#577877]/30 bg-white px-3 py-2 text-xs font-semibold hover:bg-[#F8FAFB]"
            >
              Sign out
            </button>
          </div>
        </header>

        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[#577877]/15 bg-white p-4">
          <div>
            <p className="text-xs text-[#577877]">Awaiting decision</p>
            <p className="text-2xl font-bold">{pendingCount}</p>
          </div>
          <button
            type="button"
            onClick={loadRefunds}
            disabled={loading}
            className="rounded-lg bg-[#25836F] px-4 py-2 text-xs font-semibold text-white disabled:opacity-50"
          >
            Refresh requests
          </button>
        </div>

        {message && (
          <p
            role="status"
            className="rounded-lg border border-[#577877]/20 bg-white px-4 py-3 text-sm text-[#577877]"
          >
            {message}
          </p>
        )}

        {loading ? (
          <div className="rounded-xl bg-white p-10 text-center text-sm text-[#577877]">
            Loading refund requests…
          </div>
        ) : refunds.length === 0 ? (
          <div className="rounded-xl bg-white p-10 text-center text-sm text-[#577877]">
            No refund requests are recorded for this tenant.
          </div>
        ) : (
          <section aria-label="Refund requests" className="space-y-4">
            {refunds.map((refund) => {
              const isPending = refund.status === "Pending Approval";
              const isSubmitting = submittingId === refund.id;
              return (
                <article
                  key={refund.id}
                  className="space-y-4 rounded-xl border border-[#577877]/15 bg-white p-5 shadow-sm"
                >
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div>
                      <p className="font-mono text-xs text-[#577877]">
                        Request {refund.id}
                      </p>
                      <h2 className="mt-1 text-lg font-bold">
                        {formatAmount(refund.amount_paise)}
                      </h2>
                    </div>
                    <span className="rounded-full bg-[#F0F5F7] px-3 py-1 text-xs font-semibold">
                      {refund.status}
                    </span>
                  </div>

                  <dl className="grid gap-3 text-xs sm:grid-cols-2 lg:grid-cols-4">
                    <div>
                      <dt className="text-[#577877]">Payment</dt>
                      <dd className="mt-1 break-all font-mono">{refund.payment_id}</dd>
                    </div>
                    <div>
                      <dt className="text-[#577877]">Patient</dt>
                      <dd className="mt-1 break-all">{refund.patient_id || "Unavailable"}</dd>
                    </div>
                    <div>
                      <dt className="text-[#577877]">Requested by</dt>
                      <dd className="mt-1 break-all">
                        {refund.requester_id} ({refund.requester_role})
                      </dd>
                    </div>
                    <div>
                      <dt className="text-[#577877]">Submitted</dt>
                      <dd className="mt-1">{formatDate(refund.created_at)}</dd>
                    </div>
                  </dl>

                  <div className="rounded-lg bg-[#F8FAFB] p-3 text-sm">
                    <p className="text-[11px] font-semibold uppercase tracking-wide text-[#577877]">
                      Request reason
                    </p>
                    <p className="mt-1 whitespace-pre-wrap">{refund.reason}</p>
                  </div>

                  {refund.provider_refund_id && (
                    <p className="break-all text-xs text-[#577877]">
                      Razorpay reference: {refund.provider_refund_id}
                    </p>
                  )}

                  {refund.approval_history?.length > 0 && (
                    <div className="space-y-2 border-t border-[#577877]/10 pt-3">
                      <p className="text-[11px] font-semibold uppercase tracking-wide text-[#577877]">
                        Approval and processing history
                      </p>
                      {refund.approval_history.map((entry, index) => (
                        <div
                          key={`${entry.event_id || entry.action}-${index}`}
                          className="rounded-lg bg-[#F8FAFB] px-3 py-2 text-xs"
                        >
                          <p className="font-semibold">
                            {entry.action} · {entry.actor_id} ({entry.actor_role})
                          </p>
                          <p className="mt-0.5 text-[#577877]">
                            {entry.reason} · {formatDate(entry.created_at)}
                          </p>
                        </div>
                      ))}
                    </div>
                  )}

                  {!terminalStatuses.has(refund.status) && !isPending && (
                    <p className="text-xs text-[#577877]">
                      Current provider status: {refund.status}. No settlement is
                      claimed until reconciliation confirms it.
                    </p>
                  )}

                  {isPending && (
                    <div className="space-y-3 border-t border-[#577877]/10 pt-4">
                      <label className="block text-xs font-semibold">
                        Decision reason (required)
                        <textarea
                          value={reasons[refund.id] || ""}
                          onChange={(event) =>
                            setReasons((current) => ({
                              ...current,
                              [refund.id]: event.target.value,
                            }))
                          }
                          maxLength={500}
                          rows={2}
                          className="mt-1 w-full rounded-lg border border-[#577877]/25 p-3 font-normal"
                          placeholder="Record the reason for approval or rejection"
                        />
                      </label>
                      <div className="flex justify-end gap-2">
                        <button
                          type="button"
                          disabled={isSubmitting}
                          onClick={() => decide(refund, "reject")}
                          className="rounded-lg border border-rose-300 px-4 py-2 text-xs font-semibold text-rose-800 disabled:opacity-50"
                        >
                          Reject
                        </button>
                        <button
                          type="button"
                          disabled={isSubmitting}
                          onClick={() => decide(refund, "approve")}
                          className="rounded-lg bg-[#25836F] px-4 py-2 text-xs font-semibold text-white disabled:opacity-50"
                        >
                          {isSubmitting ? "Saving…" : "Approve and submit"}
                        </button>
                      </div>
                    </div>
                  )}
                </article>
              );
            })}
          </section>
        )}
      </div>
    </main>
  );
}
