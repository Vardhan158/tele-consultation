import { useEffect, useMemo, useState } from "react";
import { supportStaffApi } from "../../../lib/api";
import { useToast } from "../../common/Toast";

const EMPTY_CREATE_FORM = {
  full_name: "",
  email: "",
  mobile_number: "",
  password: "",
};

const EMAIL_REGEX = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

function evaluatePasswordStrength(password, email = "", fullName = "") {
  const pwd = password || "";
  const lowerPwd = pwd.toLowerCase();
  const cleanEmail = (email || "").trim().toLowerCase();
  const localPart = cleanEmail.includes("@") ? cleanEmail.split("@")[0] : "";
  const nameTokens = (fullName || "")
    .trim()
    .toLowerCase()
    .split(/\s+/)
    .filter((token) => token.length >= 4);

  const checks = [
    { id: "len", label: "At least 8 characters", ok: pwd.length >= 8 },
    { id: "upper", label: "One uppercase letter (A-Z)", ok: /[A-Z]/.test(pwd) },
    { id: "lower", label: "One lowercase letter (a-z)", ok: /[a-z]/.test(pwd) },
    { id: "digit", label: "One number (0-9)", ok: /\d/.test(pwd) },
    {
      id: "special",
      label: "One special character (!@#$%)",
      ok: /[^A-Za-z0-9]/.test(pwd),
    },
    {
      id: "space",
      label: "No spaces",
      ok: pwd.length > 0 && !/\s/.test(pwd),
    },
    {
      id: "identity",
      label: "Does not contain agent name or email",
      ok:
        pwd.length > 0 &&
        lowerPwd !== cleanEmail &&
        (!localPart || localPart.length < 4 || !lowerPwd.includes(localPart)) &&
        !nameTokens.some((tok) => lowerPwd.includes(tok)),
    },
  ];
  const failed = checks.find((c) => !c.ok);
  return {
    checks,
    valid: checks.every((c) => c.ok),
    error: failed ? `Password requirement not met: ${failed.label}` : "",
  };
}

export default function SupportStaffManagementTab({ currentUser = null }) {
  const { showToast } = useToast();
  const addToast = showToast;
  const [staffList, setStaffList] = useState([]);
  const [loading, setLoading] = useState(true);

  // Create Modal State
  const [showAddModal, setShowAddModal] = useState(false);
  const [addModalKey, setAddModalKey] = useState(0);
  const [submitting, setSubmitting] = useState(false);
  const [formData, setFormData] = useState(EMPTY_CREATE_FORM);
  const [formError, setFormError] = useState("");
  const [showInitialPassword, setShowInitialPassword] = useState(false);

  // Reset Password Modal State
  const [passwordModalUser, setPasswordModalUser] = useState(null);
  const [resetModalKey, setResetModalKey] = useState(0);
  const [newPassword, setNewPassword] = useState("");
  const [resetError, setResetError] = useState("");
  const [showResetPassword, setShowResetPassword] = useState(false);

  const loadStaff = async () => {
    setLoading(true);
    try {
      const data = await supportStaffApi.list();
      setStaffList(data || []);
    } catch (err) {
      addToast(err.message || "Failed to load support staff list", "error");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadStaff();
  }, []);

  // Ensure fields are always initially empty whenever the Create Support Agent modal opens
  useEffect(() => {
    if (showAddModal) {
      setFormData({ ...EMPTY_CREATE_FORM });
      setFormError("");
      setShowInitialPassword(false);
      setAddModalKey((k) => k + 1);
    }
  }, [showAddModal]);

  const openAddModal = () => {
    setFormData({ ...EMPTY_CREATE_FORM });
    setFormError("");
    setShowInitialPassword(false);
    setAddModalKey((k) => k + 1);
    setShowAddModal(true);
  };

  const closeAddModal = () => {
    setShowAddModal(false);
    setFormData({ ...EMPTY_CREATE_FORM });
    setFormError("");
    setShowInitialPassword(false);
  };

  const openResetPasswordModal = (user) => {
    setNewPassword("");
    setResetError("");
    setShowResetPassword(false);
    setResetModalKey((k) => k + 1);
    setPasswordModalUser(user);
  };

  const closeResetPasswordModal = () => {
    setPasswordModalUser(null);
    setNewPassword("");
    setResetError("");
    setShowResetPassword(false);
  };

  const passwordStrength = useMemo(
    () =>
      evaluatePasswordStrength(
        formData.password,
        formData.email,
        formData.full_name,
      ),
    [formData.password, formData.email, formData.full_name],
  );

  const resetStrength = useMemo(
    () =>
      evaluatePasswordStrength(
        newPassword,
        passwordModalUser?.email,
        passwordModalUser?.full_name,
      ),
    [newPassword, passwordModalUser?.email, passwordModalUser?.full_name],
  );

  const handleCreate = async (e) => {
    e.preventDefault();
    setFormError("");

    const fullName = formData.full_name.trim();
    const email = formData.email.trim().toLowerCase();
    const mobile = formData.mobile_number.trim();

    if (fullName.length < 2) {
      setFormError("Full name must be at least 2 characters.");
      return;
    }
    if (!EMAIL_REGEX.test(email)) {
      setFormError("Enter a valid unique email address for the support agent.");
      return;
    }
    if (
      currentUser?.email &&
      email === String(currentUser.email).trim().toLowerCase()
    ) {
      setFormError(
        "Support agent email cannot reuse the administrator's email address.",
      );
      return;
    }
    if (!passwordStrength.valid) {
      setFormError(passwordStrength.error);
      return;
    }

    setSubmitting(true);
    try {
      await supportStaffApi.create({
        full_name: fullName,
        email,
        mobile_number: mobile,
        password: formData.password,
      });
      addToast(
        "Support staff account created! Agent will be prompted to set a new password on first login.",
        "success",
      );
      closeAddModal();
      loadStaff();
    } catch (err) {
      const msg = err.message || "Failed to create support staff account";
      setFormError(msg);
      addToast(msg, "error");
    } finally {
      setSubmitting(false);
    }
  };

  const handleToggleStatus = async (user) => {
    const newActive = !user.active;
    try {
      await supportStaffApi.update(user.id, { active: newActive });
      addToast(
        `Support staff account ${newActive ? "activated" : "deactivated"}`,
        "success",
      );
      loadStaff();
    } catch (err) {
      addToast(err.message || "Failed to update account status", "error");
    }
  };

  const handleResetPassword = async (e) => {
    e.preventDefault();
    setResetError("");
    if (!resetStrength.valid) {
      setResetError(resetStrength.error);
      return;
    }
    try {
      await supportStaffApi.update(passwordModalUser.id, {
        password: newPassword,
      });
      addToast(
        "Password updated. Agent will be required to change it on next login.",
        "success",
      );
      closeResetPasswordModal();
      loadStaff();
    } catch (err) {
      const msg = err.message || "Failed to reset password";
      setResetError(msg);
      addToast(msg, "error");
    }
  };

  const handleDelete = async (userId) => {
    if (
      !window.confirm(
        "Are you sure you want to remove this support staff account?",
      )
    )
      return;
    try {
      await supportStaffApi.delete(userId);
      addToast("Support staff account deleted", "success");
      loadStaff();
    } catch (err) {
      addToast(err.message || "Failed to delete account", "error");
    }
  };

  return (
    <div className="space-y-6">
      {/* Page Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 bg-white p-6 rounded-2xl border border-zinc-200/80 shadow-xs">
        <div>
          <h2 className="text-xl font-bold text-zinc-900 tracking-tight flex items-center gap-2">
            <span className="material-symbols-outlined text-[#1A7D67]">
              support_agent
            </span>
            Support Staff Management
          </h2>
          <p className="text-sm text-zinc-500 mt-1">
            Create and manage support agent credentials to allow platform
            support access for your clinic.
          </p>
        </div>
        <button
          type="button"
          onClick={openAddModal}
          className="inline-flex items-center gap-2 rounded-xl bg-[#1A7D67] px-4 py-2.5 text-sm font-semibold text-white hover:bg-[#156654] transition shadow-xs cursor-pointer shrink-0"
        >
          <span className="material-symbols-outlined text-lg">person_add</span>
          <span>Add Support Staff</span>
        </button>
      </div>

      {/* Staff Table */}
      <div className="bg-white rounded-2xl border border-zinc-200/80 shadow-xs overflow-hidden">
        {loading ? (
          <div className="p-12 text-center text-zinc-500 flex flex-col items-center gap-3">
            <span className="material-symbols-outlined text-3xl animate-spin text-[#1A7D67]">
              progress_activity
            </span>
            <p className="text-sm font-medium">Loading support staff list…</p>
          </div>
        ) : staffList.length === 0 ? (
          <div className="p-12 text-center space-y-3">
            <div className="size-12 rounded-full bg-[#EEF6F3] text-[#1A7D67] flex items-center justify-center mx-auto">
              <span className="material-symbols-outlined text-2xl">
                headset_mic
              </span>
            </div>
            <h3 className="text-base font-bold text-zinc-800">
              No Support Staff Accounts
            </h3>
            <p className="text-sm text-zinc-500 max-w-md mx-auto">
              You haven&apos;t created any support agent accounts yet. Click
              below to add staff access for your clinic.
            </p>
            <button
              type="button"
              onClick={openAddModal}
              className="inline-flex items-center gap-2 rounded-xl bg-[#1A7D67] px-4 py-2 text-xs font-semibold text-white hover:bg-[#156654] transition cursor-pointer"
            >
              <span className="material-symbols-outlined text-base">add</span>
              Create First Support Account
            </button>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="bg-[#F8FAF9] border-b border-zinc-200 text-xs font-semibold text-zinc-500 uppercase tracking-wider">
                <tr>
                  <th className="px-6 py-3.5">Staff Member</th>
                  <th className="px-6 py-3.5">Mobile</th>
                  <th className="px-6 py-3.5">Role</th>
                  <th className="px-6 py-3.5">Status</th>
                  <th className="px-6 py-3.5">Created</th>
                  <th className="px-6 py-3.5 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-100 text-zinc-700">
                {staffList.map((user) => (
                  <tr
                    key={user.id}
                    className="hover:bg-[#F9FBFA] transition-colors"
                  >
                    <td className="px-6 py-4">
                      <div className="flex items-center gap-3">
                        <div className="size-10 rounded-full bg-[#EEF6F3] text-[#1A7D67] font-bold flex items-center justify-center shrink-0">
                          {user.full_name?.charAt(0).toUpperCase() || "S"}
                        </div>
                        <div>
                          <p className="font-semibold text-zinc-900">
                            {user.full_name}
                          </p>
                          <p className="text-xs text-zinc-500">{user.email}</p>
                        </div>
                      </div>
                    </td>
                    <td className="px-6 py-4 text-xs font-medium text-zinc-600">
                      {user.mobile_number || "—"}
                    </td>
                    <td className="px-6 py-4">
                      <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-0.5 text-xs font-semibold text-emerald-700 border border-emerald-200">
                        <span className="material-symbols-outlined text-xs">
                          support_agent
                        </span>
                        Support Agent
                      </span>
                    </td>
                    <td className="px-6 py-4">
                      <div className="flex flex-wrap items-center gap-1.5">
                        {user.active !== false ? (
                          <span className="inline-flex items-center gap-1.5 rounded-full bg-green-100 px-2.5 py-0.5 text-xs font-semibold text-green-800">
                            <span className="size-1.5 rounded-full bg-green-600"></span>
                            Active
                          </span>
                        ) : (
                          <span className="inline-flex items-center gap-1.5 rounded-full bg-zinc-100 px-2.5 py-0.5 text-xs font-semibold text-zinc-600">
                            <span className="size-1.5 rounded-full bg-zinc-400"></span>
                            Inactive
                          </span>
                        )}
                        {user.must_change_password && (
                          <span className="inline-flex items-center gap-1 rounded-full bg-amber-50 px-2 py-0.5 text-[11px] font-semibold text-amber-800 border border-amber-200">
                            First-login password change pending
                          </span>
                        )}
                      </div>
                    </td>
                    <td className="px-6 py-4 text-xs text-zinc-500">
                      {user.created_at
                        ? new Date(user.created_at).toLocaleDateString()
                        : "—"}
                    </td>
                    <td className="px-6 py-4 text-right">
                      <div className="flex items-center justify-end gap-2">
                        <button
                          type="button"
                          onClick={() => handleToggleStatus(user)}
                          title={
                            user.active !== false
                              ? "Deactivate Account"
                              : "Activate Account"
                          }
                          className={`p-1.5 rounded-lg text-xs font-medium transition cursor-pointer ${
                            user.active !== false
                              ? "text-amber-600 hover:bg-amber-50"
                              : "text-green-600 hover:bg-green-50"
                          }`}
                        >
                          <span className="material-symbols-outlined text-lg">
                            {user.active !== false ? "block" : "check_circle"}
                          </span>
                        </button>
                        <button
                          type="button"
                          onClick={() => openResetPasswordModal(user)}
                          title="Reset Password"
                          className="p-1.5 rounded-lg text-zinc-600 hover:bg-zinc-100 transition cursor-pointer"
                        >
                          <span className="material-symbols-outlined text-lg">
                            key
                          </span>
                        </button>
                        <button
                          type="button"
                          onClick={() => handleDelete(user.id)}
                          title="Delete Account"
                          className="p-1.5 rounded-lg text-red-600 hover:bg-red-50 transition cursor-pointer"
                        >
                          <span className="material-symbols-outlined text-lg">
                            delete
                          </span>
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Add Support Staff Modal */}
      {showAddModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-zinc-900/60 backdrop-blur-xs animate-in fade-in duration-200">
          <div className="w-full max-w-md rounded-2xl bg-white p-6 shadow-2xl border border-zinc-200 space-y-5">
            <div className="flex items-center justify-between pb-3 border-b border-zinc-100">
              <div className="flex items-center gap-2.5">
                <span className="material-symbols-outlined text-[#1A7D67] text-2xl">
                  person_add
                </span>
                <h3 className="text-lg font-bold text-zinc-900">
                  Create Support Agent
                </h3>
              </div>
              <button
                type="button"
                onClick={closeAddModal}
                className="p-1 rounded-lg text-zinc-400 hover:bg-zinc-100 cursor-pointer"
              >
                <span className="material-symbols-outlined text-lg">close</span>
              </button>
            </div>

            <form
              key={addModalKey}
              onSubmit={handleCreate}
              autoComplete="off"
              className="space-y-4"
            >
              <div>
                <label
                  htmlFor="support-agent-full-name"
                  className="block text-xs font-semibold text-zinc-700 mb-1"
                >
                  Full Name <span className="text-red-500">*</span>
                </label>
                <input
                  id="support-agent-full-name"
                  name="support_agent_full_name"
                  type="text"
                  required
                  autoComplete="off"
                  data-lpignore="true"
                  data-1p-ignore="true"
                  value={formData.full_name}
                  onChange={(e) =>
                    setFormData((prev) => ({
                      ...prev,
                      full_name: e.target.value,
                    }))
                  }
                  placeholder="e.g. Alex Morgan"
                  className="w-full rounded-xl border border-zinc-300 px-3.5 py-2.5 text-sm text-zinc-900 outline-none focus:border-[#1A7D67] focus:ring-1 focus:ring-[#1A7D67]"
                />
              </div>

              <div>
                <label
                  htmlFor="support-agent-email"
                  className="block text-xs font-semibold text-zinc-700 mb-1"
                >
                  Email Address <span className="text-red-500">*</span>
                </label>
                <input
                  id="support-agent-email"
                  name="support_agent_email"
                  type="email"
                  required
                  autoComplete="off"
                  data-lpignore="true"
                  data-1p-ignore="true"
                  value={formData.email}
                  onChange={(e) =>
                    setFormData((prev) => ({ ...prev, email: e.target.value }))
                  }
                  placeholder="e.g. alex.support@clinic.com"
                  className="w-full rounded-xl border border-zinc-300 px-3.5 py-2.5 text-sm text-zinc-900 outline-none focus:border-[#1A7D67] focus:ring-1 focus:ring-[#1A7D67]"
                />
              </div>

              <div>
                <label
                  htmlFor="support-agent-mobile"
                  className="block text-xs font-semibold text-zinc-700 mb-1"
                >
                  Mobile Number
                </label>
                <input
                  id="support-agent-mobile"
                  name="support_agent_mobile"
                  type="tel"
                  autoComplete="off"
                  data-lpignore="true"
                  data-1p-ignore="true"
                  value={formData.mobile_number}
                  onChange={(e) =>
                    setFormData((prev) => ({
                      ...prev,
                      mobile_number: e.target.value,
                    }))
                  }
                  placeholder="e.g. +1 555-0192"
                  className="w-full rounded-xl border border-zinc-300 px-3.5 py-2.5 text-sm text-zinc-900 outline-none focus:border-[#1A7D67] focus:ring-1 focus:ring-[#1A7D67]"
                />
              </div>

              <div>
                <label
                  htmlFor="support-agent-initial-password"
                  className="block text-xs font-semibold text-zinc-700 mb-1"
                >
                  Initial Password <span className="text-red-500">*</span>
                </label>
                <div className="relative">
                  <input
                    id="support-agent-initial-password"
                    name="support_agent_initial_password"
                    type={showInitialPassword ? "text" : "password"}
                    required
                    minLength={8}
                    autoComplete="new-password"
                    data-lpignore="true"
                    data-1p-ignore="true"
                    value={formData.password}
                    onChange={(e) =>
                      setFormData((prev) => ({
                        ...prev,
                        password: e.target.value,
                      }))
                    }
                    placeholder="Unique temporary password (8+ chars)"
                    className="w-full rounded-xl border border-zinc-300 px-3.5 py-2.5 pr-10 text-sm text-zinc-900 outline-none focus:border-[#1A7D67] focus:ring-1 focus:ring-[#1A7D67]"
                  />
                  <button
                    type="button"
                    onClick={() => setShowInitialPassword((v) => !v)}
                    aria-label={
                      showInitialPassword
                        ? "Hide initial password"
                        : "Show initial password"
                    }
                    className="absolute right-3 top-1/2 -translate-y-1/2 text-zinc-500 hover:text-zinc-800 cursor-pointer flex items-center justify-center"
                  >
                    <span className="material-symbols-outlined text-base">
                      {showInitialPassword ? "visibility_off" : "visibility"}
                    </span>
                  </button>
                </div>

                <div className="mt-2 rounded-xl bg-zinc-50 border border-zinc-200/80 p-2.5 space-y-1">
                  <p className="text-[10px] font-bold uppercase tracking-wider text-zinc-500">
                    Password Strength &amp; First-Login Policy
                  </p>
                  <ul className="grid grid-cols-1 sm:grid-cols-2 gap-1 text-[11px]">
                    {passwordStrength.checks.map((chk) => (
                      <li
                        key={chk.id}
                        className={`flex items-center gap-1 ${
                          chk.ok ? "text-emerald-700 font-medium" : "text-zinc-500"
                        }`}
                      >
                        <span className="material-symbols-outlined text-xs">
                          {chk.ok ? "check_circle" : "radio_button_unchecked"}
                        </span>
                        <span>{chk.label}</span>
                      </li>
                    ))}
                  </ul>
                  <p className="text-[11px] text-amber-800 pt-1">
                    Agent must change this temporary password on first login.
                    Never reuse administrator credentials.
                  </p>
                </div>
              </div>

              {formError && (
                <div className="rounded-xl bg-red-50 border border-red-200 px-3 py-2 text-xs font-medium text-red-700">
                  {formError}
                </div>
              )}

              <div className="pt-3 flex justify-end gap-3 border-t border-zinc-100">
                <button
                  type="button"
                  onClick={closeAddModal}
                  className="rounded-xl border border-zinc-300 px-4 py-2 text-xs font-semibold text-zinc-600 hover:bg-zinc-50 cursor-pointer"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={submitting}
                  className="rounded-xl bg-[#1A7D67] px-5 py-2 text-xs font-semibold text-white hover:bg-[#156654] disabled:opacity-50 cursor-pointer"
                >
                  {submitting ? "Creating…" : "Create Account"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Reset Password Modal */}
      {passwordModalUser && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-zinc-900/60 backdrop-blur-xs animate-in fade-in duration-200">
          <div className="w-full max-w-md rounded-2xl bg-white p-6 shadow-2xl border border-zinc-200 space-y-4">
            <div className="flex items-center justify-between pb-2 border-b border-zinc-100">
              <h3 className="text-base font-bold text-zinc-900">
                Reset Password for {passwordModalUser.full_name}
              </h3>
              <button
                type="button"
                onClick={closeResetPasswordModal}
                className="p-1 rounded-lg text-zinc-400 hover:bg-zinc-100 cursor-pointer"
              >
                <span className="material-symbols-outlined text-lg">close</span>
              </button>
            </div>

            <form
              key={resetModalKey}
              onSubmit={handleResetPassword}
              autoComplete="off"
              className="space-y-4"
            >
              <div>
                <label
                  htmlFor="support-agent-reset-password"
                  className="block text-xs font-semibold text-zinc-700 mb-1"
                >
                  New Temporary Password
                </label>
                <div className="relative">
                  <input
                    id="support-agent-reset-password"
                    name="support_agent_reset_password"
                    type={showResetPassword ? "text" : "password"}
                    required
                    minLength={8}
                    autoComplete="new-password"
                    data-lpignore="true"
                    data-1p-ignore="true"
                    value={newPassword}
                    onChange={(e) => setNewPassword(e.target.value)}
                    placeholder="Enter strong temporary password"
                    className="w-full rounded-xl border border-zinc-300 px-3.5 py-2.5 pr-10 text-sm text-zinc-900 outline-none focus:border-[#1A7D67] focus:ring-1 focus:ring-[#1A7D67]"
                  />
                  <button
                    type="button"
                    onClick={() => setShowResetPassword((v) => !v)}
                    aria-label={
                      showResetPassword
                        ? "Hide new password"
                        : "Show new password"
                    }
                    className="absolute right-3 top-1/2 -translate-y-1/2 text-zinc-500 hover:text-zinc-800 cursor-pointer flex items-center justify-center"
                  >
                    <span className="material-symbols-outlined text-base">
                      {showResetPassword ? "visibility_off" : "visibility"}
                    </span>
                  </button>
                </div>
                <ul className="mt-2 grid grid-cols-1 sm:grid-cols-2 gap-1 text-[11px]">
                  {resetStrength.checks.map((chk) => (
                    <li
                      key={chk.id}
                      className={`flex items-center gap-1 ${
                        chk.ok ? "text-emerald-700 font-medium" : "text-zinc-500"
                      }`}
                    >
                      <span className="material-symbols-outlined text-xs">
                        {chk.ok ? "check_circle" : "radio_button_unchecked"}
                      </span>
                      <span>{chk.label}</span>
                    </li>
                  ))}
                </ul>
              </div>

              {resetError && (
                <div className="rounded-xl bg-red-50 border border-red-200 px-3 py-2 text-xs font-medium text-red-700">
                  {resetError}
                </div>
              )}

              <div className="pt-2 flex justify-end gap-3 border-t border-zinc-100">
                <button
                  type="button"
                  onClick={closeResetPasswordModal}
                  className="rounded-xl border border-zinc-300 px-4 py-2 text-xs font-semibold text-zinc-600 hover:bg-zinc-50 cursor-pointer"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  className="rounded-xl bg-[#1A7D67] px-5 py-2 text-xs font-semibold text-white hover:bg-[#156654] cursor-pointer"
                >
                  Update Password
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
