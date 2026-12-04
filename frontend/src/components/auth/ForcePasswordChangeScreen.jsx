import { useMemo, useState } from "react";
import { authApi } from "../../lib/api";

function getPasswordChecks(password, email = "", fullName = "") {
  const pwd = password || "";
  const lowerPwd = pwd.toLowerCase();
  const cleanEmail = (email || "").trim().toLowerCase();
  const localPart = cleanEmail.includes("@") ? cleanEmail.split("@")[0] : "";
  const nameTokens = (fullName || "")
    .trim()
    .toLowerCase()
    .split(/\s+/)
    .filter((t) => t.length >= 4);

  return [
    {
      id: "length",
      label: "At least 8 characters",
      passed: pwd.length >= 8,
    },
    {
      id: "upper",
      label: "At least one uppercase letter (A-Z)",
      passed: /[A-Z]/.test(pwd),
    },
    {
      id: "lower",
      label: "At least one lowercase letter (a-z)",
      passed: /[a-z]/.test(pwd),
    },
    {
      id: "digit",
      label: "At least one number (0-9)",
      passed: /\d/.test(pwd),
    },
    {
      id: "special",
      label: "At least one special character (e.g. !@#$%)",
      passed: /[^A-Za-z0-9]/.test(pwd),
    },
    {
      id: "spaces",
      label: "No spaces",
      passed: pwd.length > 0 && !/\s/.test(pwd),
    },
    {
      id: "identity",
      label: "Does not match your email or name",
      passed:
        pwd.length > 0 &&
        lowerPwd !== cleanEmail &&
        (!localPart || localPart.length < 4 || !lowerPwd.includes(localPart)) &&
        !nameTokens.some((tok) => lowerPwd.includes(tok)),
    },
  ];
}

export default function ForcePasswordChangeScreen({
  user,
  onPasswordChanged,
  onSignOut,
}) {
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [showCurrent, setShowCurrent] = useState(false);
  const [showNew, setShowNew] = useState(false);
  const [showConfirm, setShowConfirm] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  const checks = useMemo(
    () => getPasswordChecks(newPassword, user?.email, user?.full_name),
    [newPassword, user?.email, user?.full_name],
  );
  const allStrong = checks.every((c) => c.passed);

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError("");
    if (!currentPassword) {
      setError("Enter your current temporary password.");
      return;
    }
    if (!allStrong) {
      setError("Please satisfy all password strength requirements.");
      return;
    }
    if (newPassword === currentPassword) {
      setError("New password must be different from your temporary password.");
      return;
    }
    if (newPassword !== confirmPassword) {
      setError("New password and confirmation do not match.");
      return;
    }

    setSubmitting(true);
    try {
      await authApi.changePassword({
        current_password: currentPassword,
        new_password: newPassword,
      });
      await onPasswordChanged();
    } catch (err) {
      setError(err.message || "Unable to update password.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="min-h-screen w-full bg-[#F0F5F7] flex items-center justify-center p-4 sm:p-6 font-sans text-[#162623]">
      <div className="w-full max-w-lg rounded-2xl bg-white border border-[#577877]/15 shadow-[0_8px_30px_rgba(22,38,35,0.08)] p-6 sm:p-8 space-y-6">
        <div className="flex items-start justify-between gap-4 pb-4 border-b border-[#577877]/15">
          <div className="flex items-start gap-3">
            <div className="w-10 h-10 rounded-xl bg-[#E8F3F3] text-[#185A4D] flex items-center justify-center shrink-0">
              <span className="material-symbols-outlined text-xl">
                lock_reset
              </span>
            </div>
            <div>
              <h1 className="text-lg sm:text-xl font-bold text-[#162623]">
                Password Change Required
              </h1>
              <p className="text-xs text-[#577877] mt-0.5">
                Your account ({user?.email}) requires a new personal password on
                first login before accessing your workspace.
              </p>
            </div>
          </div>
          {onSignOut && (
            <button
              type="button"
              onClick={onSignOut}
              className="text-xs font-semibold text-[#577877] hover:text-[#162623] shrink-0 cursor-pointer"
            >
              Sign out
            </button>
          )}
        </div>

        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label
              htmlFor="force-current-password"
              className="block text-xs font-semibold text-[#162623] mb-1"
            >
              Current Temporary Password
            </label>
            <div className="relative">
              <input
                id="force-current-password"
                name="current_password"
                type={showCurrent ? "text" : "password"}
                required
                autoComplete="current-password"
                value={currentPassword}
                onChange={(e) => setCurrentPassword(e.target.value)}
                placeholder="Enter your temporary password"
                className="w-full rounded-xl border border-[#577877]/25 bg-[#F0F5F7] px-3.5 py-2.5 pr-16 text-sm text-[#162623] outline-none focus:border-[#25836F] focus:bg-white"
              />
              <button
                type="button"
                onClick={() => setShowCurrent((v) => !v)}
                aria-label={
                  showCurrent
                    ? "Hide current temporary password"
                    : "Show current temporary password"
                }
                className="absolute right-3 top-1/2 -translate-y-1/2 text-[#577877] hover:text-[#162623] cursor-pointer flex items-center justify-center"
              >
                <span className="material-symbols-outlined text-base">
                  {showCurrent ? "visibility_off" : "visibility"}
                </span>
              </button>
            </div>
          </div>

          <div>
            <label
              htmlFor="force-new-password"
              className="block text-xs font-semibold text-[#162623] mb-1"
            >
              New Password
            </label>
            <div className="relative">
              <input
                id="force-new-password"
                name="new_password"
                type={showNew ? "text" : "password"}
                required
                minLength={8}
                autoComplete="new-password"
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
                placeholder="Choose a strong personal password"
                className="w-full rounded-xl border border-[#577877]/25 bg-[#F0F5F7] px-3.5 py-2.5 pr-10 text-sm text-[#162623] outline-none focus:border-[#25836F] focus:bg-white"
              />
              <button
                type="button"
                onClick={() => setShowNew((v) => !v)}
                aria-label={
                  showNew ? "Hide new password" : "Show new password"
                }
                className="absolute right-3 top-1/2 -translate-y-1/2 text-[#577877] hover:text-[#162623] cursor-pointer flex items-center justify-center"
              >
                <span className="material-symbols-outlined text-base">
                  {showNew ? "visibility_off" : "visibility"}
                </span>
              </button>
            </div>
          </div>

          <div>
            <label
              htmlFor="force-confirm-password"
              className="block text-xs font-semibold text-[#162623] mb-1"
            >
              Confirm New Password
            </label>
            <div className="relative">
              <input
                id="force-confirm-password"
                name="confirm_new_password"
                type={showConfirm ? "text" : "password"}
                required
                minLength={8}
                autoComplete="new-password"
                value={confirmPassword}
                onChange={(e) => setConfirmPassword(e.target.value)}
                placeholder="Re-enter your new password"
                className="w-full rounded-xl border border-[#577877]/25 bg-[#F0F5F7] px-3.5 py-2.5 pr-10 text-sm text-[#162623] outline-none focus:border-[#25836F] focus:bg-white"
              />
              <button
                type="button"
                onClick={() => setShowConfirm((v) => !v)}
                aria-label={
                  showConfirm
                    ? "Hide confirm new password"
                    : "Show confirm new password"
                }
                className="absolute right-3 top-1/2 -translate-y-1/2 text-[#577877] hover:text-[#162623] cursor-pointer flex items-center justify-center"
              >
                <span className="material-symbols-outlined text-base">
                  {showConfirm ? "visibility_off" : "visibility"}
                </span>
              </button>
            </div>
          </div>

          <div className="rounded-xl bg-[#F0F5F7]/80 border border-[#577877]/15 p-3.5 space-y-1.5">
            <p className="text-[11px] font-bold uppercase tracking-wider text-[#577877]">
              Password Requirements
            </p>
            <ul className="grid grid-cols-1 sm:grid-cols-2 gap-1 text-[11px]">
              {checks.map((chk) => (
                <li
                  key={chk.id}
                  className={`flex items-center gap-1.5 ${
                    chk.passed ? "text-emerald-700 font-semibold" : "text-[#577877]"
                  }`}
                >
                  <span className="material-symbols-outlined text-sm">
                    {chk.passed ? "check_circle" : "radio_button_unchecked"}
                  </span>
                  <span>{chk.label}</span>
                </li>
              ))}
            </ul>
          </div>

          {error && (
            <div className="rounded-xl bg-red-50 border border-red-200 px-3.5 py-2.5 text-xs font-medium text-red-700">
              {error}
            </div>
          )}

          <button
            type="submit"
            disabled={submitting}
            className="w-full rounded-xl bg-[#185A4D] hover:bg-[#25836F] text-white py-2.5 text-sm font-semibold transition cursor-pointer disabled:opacity-50"
          >
            {submitting ? "Updating Password…" : "Update Password & Continue"}
          </button>
        </form>
      </div>
    </div>
  );
}
