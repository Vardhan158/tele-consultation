import { useEffect, useMemo, useState } from "react";
import { supportStaffApi } from "../../../lib/api";
import { useToast } from "../../common/Toast";

const EMPTY_CREATE_FORM = {
  full_name: "",
  email: "",
  mobile_number: "",
  password: "",
  role: "support",
  department_ids: [],
  max_active_tickets: "",
};

const AVAILABILITY_STYLES = {
  available: "bg-emerald-50 text-emerald-800 border-emerald-200",
  busy: "bg-amber-50 text-amber-800 border-amber-200",
  away: "bg-sky-50 text-sky-800 border-sky-200",
  offline: "bg-zinc-100 text-zinc-700 border-zinc-200",
};

const EMPTY_DEPARTMENT_FORM = {
  id: null,
  name: "",
  ticket_categories: "",
  modules: ["overview", "tickets", "escalations"],
};

const ROLE_LABELS = {
  support: "Support Agent",
  support_supervisor: "Support Supervisor",
};

const MODULE_LABELS = {
  overview: "Live Operations",
  tickets: "Support Desk",
  escalations: "Escalations",
  accounts: "Account & Access",
  bookings: "Booking Issues",
  patients: "Patient Support",
  doctors: "Doctor Assistance",
  appointments: "Appointments",
  payments: "Payments & Refund Requests",
  video: "Video Diagnostics",
  audit: "Audit History",
  team: "Team Monitoring",
};

function DepartmentPicker({ departments, selected, onChange, idPrefix }) {
  const active = departments.filter((dept) => dept.active !== false);
  return (
    <div className="grid grid-cols-2 gap-1.5">
      {active.map((dept) => (
        <label
          key={dept.id}
          htmlFor={`${idPrefix}-${dept.id}`}
          className={`flex items-center gap-2 rounded-lg border px-2.5 py-1.5 text-xs cursor-pointer ${
            selected.includes(dept.id)
              ? "border-[#1A7D67] bg-[#EEF6F3] text-[#155f50] font-semibold"
              : "border-zinc-200 text-zinc-600"
          }`}
        >
          <input
            id={`${idPrefix}-${dept.id}`}
            type="checkbox"
            checked={selected.includes(dept.id)}
            onChange={(e) =>
              onChange(
                e.target.checked
                  ? [...selected, dept.id]
                  : selected.filter((id) => id !== dept.id),
              )
            }
            className="accent-[#1A7D67]"
          />
          {dept.name}
        </label>
      ))}
    </div>
  );
}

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

  // Departments & access (Checkpoint 7) — all from MongoDB via the clinic-admin API
  const [departments, setDepartments] = useState([]);
  const [departmentsLoading, setDepartmentsLoading] = useState(true);
  const [availableModules, setAvailableModules] = useState([]);
  const [accessModalUser, setAccessModalUser] = useState(null);
  const [accessForm, setAccessForm] = useState({
    role: "support",
    department_ids: [],
    max_active_tickets: "",
  });
  const [accessSaving, setAccessSaving] = useState(false);
  const [departmentForm, setDepartmentForm] = useState(null);
  const [departmentSaving, setDepartmentSaving] = useState(false);

  // Workload & capacity policy (Checkpoint 8) — configured per tenant in MongoDB
  const [workloadSettings, setWorkloadSettings] = useState(null);
  const [policyLoading, setPolicyLoading] = useState(true);
  const [policyForm, setPolicyForm] = useState({
    default_agent_max_active_tickets: "",
    agent_presence_stale_seconds: "300",
  });
  const [savingPolicy, setSavingPolicy] = useState(false);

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

  const loadDepartments = async () => {
    setDepartmentsLoading(true);
    try {
      const data = await supportStaffApi.departments();
      setDepartments(data.items || []);
      setAvailableModules(data.available_modules || []);
    } catch (err) {
      addToast(err.message || "Failed to load support departments", "error");
    } finally {
      setDepartmentsLoading(false);
    }
  };

  const loadWorkloadSettings = async () => {
    try {
      const data = await supportStaffApi.workloadSettings();
      setWorkloadSettings(data);
      setPolicyForm({
        default_agent_max_active_tickets:
          data.default_agent_max_active_tickets === null ||
          data.default_agent_max_active_tickets === undefined
            ? ""
            : String(data.default_agent_max_active_tickets),
        agent_presence_stale_seconds: String(
          data.agent_presence_stale_seconds ?? 300,
        ),
      });
    } catch (err) {
      addToast(err.message || "Failed to load workload policy", "error");
    } finally {
      setPolicyLoading(false);
    }
  };

  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const [staffRes, deptRes, policyRes] = await Promise.allSettled([
          supportStaffApi.list(),
          supportStaffApi.departments(),
          supportStaffApi.workloadSettings(),
        ]);
        if (!active) return;

        if (staffRes.status === "fulfilled") {
          setStaffList(staffRes.value || []);
        } else {
          addToast(
            staffRes.reason?.message || "Failed to load support staff list",
            "error",
          );
        }

        if (deptRes.status === "fulfilled") {
          setDepartments(deptRes.value?.items || []);
          setAvailableModules(deptRes.value?.available_modules || []);
        } else {
          addToast(
            deptRes.reason?.message || "Failed to load support departments",
            "error",
          );
        }

        if (policyRes.status === "fulfilled" && policyRes.value) {
          const data = policyRes.value;
          setWorkloadSettings(data);
          setPolicyForm({
            default_agent_max_active_tickets:
              data.default_agent_max_active_tickets === null ||
              data.default_agent_max_active_tickets === undefined
                ? ""
                : String(data.default_agent_max_active_tickets),
            agent_presence_stale_seconds: String(
              data.agent_presence_stale_seconds ?? 300,
            ),
          });
        } else if (policyRes.status === "rejected") {
          addToast(
            policyRes.reason?.message || "Failed to load workload policy",
            "error",
          );
        }
      } finally {
        if (active) {
          setLoading(false);
          setDepartmentsLoading(false);
          setPolicyLoading(false);
        }
      }
    })();
    return () => {
      active = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const openAccessModal = (user) => {
    setAccessForm({
      role: user.role || "support",
      department_ids: [...(user.department_ids || [])],
      max_active_tickets:
        user.max_active_tickets === null ||
        user.max_active_tickets === undefined
          ? ""
          : String(user.max_active_tickets),
    });
    setAccessModalUser(user);
  };

  const handleSavePolicy = async (e) => {
    e.preventDefault();
    const rawCap = String(policyForm.default_agent_max_active_tickets).trim();
    const rawStale = String(policyForm.agent_presence_stale_seconds).trim();
    const parsedCap = rawCap === "" ? null : Number(rawCap);
    const parsedStale = rawStale === "" ? null : Number(rawStale);
    if (
      parsedCap !== null &&
      (!Number.isInteger(parsedCap) || parsedCap < 0 || parsedCap > 500)
    ) {
      addToast(
        "Default max active tickets must be an integer between 0 and 500 (or blank for none).",
        "warning",
      );
      return;
    }
    if (
      parsedStale !== null &&
      (!Number.isInteger(parsedStale) || parsedStale < 30 || parsedStale > 3600)
    ) {
      addToast(
        "Presence stale timeout must be between 30 and 3600 seconds.",
        "warning",
      );
      return;
    }
    setSavingPolicy(true);
    try {
      await supportStaffApi.updateWorkloadSettings({
        default_agent_max_active_tickets: parsedCap,
        agent_presence_stale_seconds: parsedStale,
      });
      addToast("Support workload policy updated", "success");
      await Promise.all([loadWorkloadSettings(), loadStaff()]);
    } catch (err) {
      addToast(err.message || "Failed to update workload policy", "error");
    } finally {
      setSavingPolicy(false);
    }
  };

  const handleSaveAccess = async (e) => {
    e.preventDefault();
    if (!accessForm.department_ids.length) {
      addToast("Select at least one department", "warning");
      return;
    }
    const rawCap = String(accessForm.max_active_tickets).trim();
    const parsedCap = rawCap === "" ? null : Number(rawCap);
    if (
      parsedCap !== null &&
      (!Number.isInteger(parsedCap) || parsedCap < 0 || parsedCap > 500)
    ) {
      addToast(
        "Max active tickets must be an integer between 0 and 500 (or blank).",
        "warning",
      );
      return;
    }
    if (
      accessForm.role !== accessModalUser.role &&
      !window.confirm(
        `Change ${accessModalUser.full_name}'s role to ${ROLE_LABELS[accessForm.role]}? Their active sessions will be signed out.`,
      )
    )
      return;
    setAccessSaving(true);
    try {
      const result = await supportStaffApi.updateAccess(accessModalUser.id, {
        role: accessForm.role,
        department_ids: accessForm.department_ids,
        max_active_tickets: parsedCap,
      });
      addToast(
        result.status === "unchanged"
          ? "No access or capacity changes to save"
          : `Access & capacity updated${result.sessions_revoked ? " — sessions signed out" : ""}${
              result.unassigned_ticket_ids?.length
                ? `; ${result.unassigned_ticket_ids.length} ticket(s) returned to the queue`
                : ""
            }`,
        "success",
      );
      setAccessModalUser(null);
      await Promise.all([loadStaff(), loadDepartments()]);
    } catch (err) {
      addToast(err.message || "Failed to update access", "error");
    } finally {
      setAccessSaving(false);
    }
  };

  const handleSaveDepartment = async (e) => {
    e.preventDefault();
    const payload = {
      name: departmentForm.name.trim(),
      ticket_categories: departmentForm.ticket_categories
        .split(",")
        .map((c) => c.trim())
        .filter(Boolean),
      modules: departmentForm.modules,
    };
    if (payload.name.length < 2 || !payload.modules.length) {
      addToast("Department name and at least one module are required", "warning");
      return;
    }
    setDepartmentSaving(true);
    try {
      if (departmentForm.id) {
        await supportStaffApi.updateDepartment(departmentForm.id, payload);
        addToast("Department updated", "success");
      } else {
        await supportStaffApi.createDepartment(payload);
        addToast("Department created", "success");
      }
      setDepartmentForm(null);
      loadDepartments();
    } catch (err) {
      addToast(err.message || "Failed to save department", "error");
    } finally {
      setDepartmentSaving(false);
    }
  };

  const handleToggleDepartment = async (dept) => {
    try {
      await supportStaffApi.updateDepartment(dept.id, { active: !dept.active });
      addToast(
        `${dept.name} ${dept.active ? "deactivated" : "activated"}`,
        "success",
      );
      loadDepartments();
    } catch (err) {
      addToast(err.message || "Failed to update department", "error");
    }
  };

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
    if (!formData.department_ids.length) {
      setFormError("Select at least one department for this staff member.");
      return;
    }
    const rawCap = String(formData.max_active_tickets ?? "").trim();
    const parsedCap = rawCap === "" ? null : Number(rawCap);
    if (
      parsedCap !== null &&
      (!Number.isInteger(parsedCap) || parsedCap < 0 || parsedCap > 500)
    ) {
      setFormError(
        "Max active tickets capacity must be a whole number between 0 and 500.",
      );
      return;
    }

    setSubmitting(true);
    try {
      await supportStaffApi.create({
        full_name: fullName,
        email,
        mobile_number: mobile,
        password: formData.password,
        role: formData.role,
        department_ids: formData.department_ids,
        max_active_tickets: parsedCap,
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

      {/* Support Departments (configurable, MongoDB-backed) */}
      <div className="bg-white rounded-2xl border border-zinc-200/80 shadow-xs p-6 space-y-4" data-testid="support-departments">
        <div className="flex items-center justify-between gap-3">
          <div>
            <h3 className="text-base font-bold text-zinc-900 flex items-center gap-2">
              <span className="material-symbols-outlined text-[#1A7D67] text-xl">
                account_tree
              </span>
              Support Departments
            </h3>
            <p className="text-xs text-zinc-500 mt-0.5">
              Tickets are routed by category. Members can only use their
              departments&apos; modules; agents see only tickets assigned to
              them.
            </p>
          </div>
          <button
            type="button"
            onClick={() => setDepartmentForm({ ...EMPTY_DEPARTMENT_FORM })}
            className="inline-flex items-center gap-1.5 rounded-xl border border-[#1A7D67]/30 bg-[#EEF6F3] px-3.5 py-2 text-xs font-semibold text-[#155f50] hover:bg-[#e2f0eb] cursor-pointer"
          >
            <span className="material-symbols-outlined text-base">add</span>
            New Department
          </button>
        </div>
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-3 min-h-[360px]">
          {departmentsLoading && departments.length === 0 ? (
            [0, 1, 2, 3, 4, 5].map((idx) => (
              <div
                key={idx}
                className="rounded-xl border border-zinc-200 bg-zinc-50/70 p-4 min-h-[172px] animate-pulse space-y-2.5"
                aria-hidden="true"
              >
                <div className="h-4 w-32 rounded bg-zinc-200/80" />
                <div className="h-3 w-44 rounded bg-zinc-200/60" />
                <div className="flex flex-wrap gap-1.5 pt-1">
                  <div className="h-4 w-16 rounded bg-zinc-200/60" />
                  <div className="h-4 w-20 rounded bg-zinc-200/60" />
                  <div className="h-4 w-14 rounded bg-zinc-200/60" />
                </div>
                <div className="flex flex-wrap gap-1.5 pt-1">
                  <div className="h-4 w-20 rounded bg-zinc-200/60" />
                  <div className="h-4 w-24 rounded bg-zinc-200/60" />
                </div>
              </div>
            ))
          ) : (
          departments.map((dept) => (
            <div
              key={dept.id}
              className={`rounded-xl border p-4 space-y-2 min-h-[172px] ${
                dept.active === false
                  ? "border-zinc-200 bg-zinc-50 opacity-70"
                  : "border-zinc-200 bg-white"
              }`}
            >
              <div className="flex items-center justify-between">
                <p className="font-bold text-sm text-zinc-900">
                  {dept.name}
                  {dept.active === false && (
                    <span className="ml-2 text-[10px] font-semibold text-zinc-500">
                      Inactive
                    </span>
                  )}
                </p>
                <div className="flex items-center gap-1">
                  <button
                    type="button"
                    title="Edit department"
                    onClick={() =>
                      setDepartmentForm({
                        id: dept.id,
                        name: dept.name,
                        ticket_categories: (dept.ticket_categories || []).join(", "),
                        modules: [...(dept.modules || [])],
                      })
                    }
                    className="p-1 rounded-lg text-zinc-500 hover:bg-zinc-100 cursor-pointer"
                  >
                    <span className="material-symbols-outlined text-base">edit</span>
                  </button>
                  {dept.key !== "general" && (
                    <button
                      type="button"
                      title={dept.active === false ? "Activate" : "Deactivate"}
                      onClick={() => handleToggleDepartment(dept)}
                      className="p-1 rounded-lg text-zinc-500 hover:bg-zinc-100 cursor-pointer"
                    >
                      <span className="material-symbols-outlined text-base">
                        {dept.active === false ? "toggle_off" : "toggle_on"}
                      </span>
                    </button>
                  )}
                </div>
              </div>
              <p className="text-[11px] text-zinc-500">
                {dept.member_count} member{dept.member_count === 1 ? "" : "s"} ·{" "}
                {dept.supervisor_count} supervisor
                {dept.supervisor_count === 1 ? "" : "s"} · {dept.open_ticket_count}{" "}
                open ticket{dept.open_ticket_count === 1 ? "" : "s"}
              </p>
              <div className="flex flex-wrap gap-1">
                {(dept.ticket_categories || []).map((cat) => (
                  <span
                    key={cat}
                    className="text-[10px] px-1.5 py-0.5 rounded bg-zinc-100 text-zinc-600 font-mono"
                  >
                    {cat}
                  </span>
                ))}
              </div>
              <div className="flex flex-wrap gap-1">
                {(dept.modules || []).map((module) => (
                  <span
                    key={module}
                    className="text-[10px] px-1.5 py-0.5 rounded bg-[#EEF6F3] text-[#155f50] font-semibold"
                  >
                    {MODULE_LABELS[module] || module}
                  </span>
                ))}
              </div>
            </div>
          ))
          )}
        </div>
      </div>

      {/* Workload & Capacity Policy (Checkpoint 8 — MongoDB-backed, no hardcoded cap) */}
      <form
        onSubmit={handleSavePolicy}
        data-testid="support-workload-policy"
        className="bg-white rounded-2xl border border-zinc-200/80 shadow-xs p-5 min-h-[104px] flex flex-col lg:flex-row lg:items-end justify-between gap-4"
      >
        {policyLoading ? (
          <div className="w-full flex flex-col lg:flex-row lg:items-center justify-between gap-4 animate-pulse" aria-hidden="true">
            <div className="space-y-2">
              <div className="h-4 w-56 rounded bg-zinc-200/80" />
              <div className="h-3 w-80 rounded bg-zinc-200/60" />
            </div>
            <div className="flex gap-3">
              <div className="h-9 w-40 rounded-xl bg-zinc-100" />
              <div className="h-9 w-40 rounded-xl bg-zinc-100" />
              <div className="h-9 w-24 rounded-xl bg-zinc-200/80" />
            </div>
          </div>
        ) : (
        <>
        <div className="space-y-1">
          <h3 className="text-sm font-bold text-zinc-900 flex items-center gap-2">
            <span className="material-symbols-outlined text-[#1A7D67] text-lg">
              tune
            </span>
            Agent Workload &amp; Presence Policy
          </h3>
          <p className="text-xs text-zinc-500">
            Configure tenant-wide default active-ticket capacity and stale-presence timeout. Per-agent capacity overrides this default.
          </p>
        </div>
        <div className="flex flex-wrap items-end gap-3">
          <div>
            <label
              htmlFor="policy-default-capacity"
              className="block text-[11px] font-semibold text-zinc-600 mb-1"
            >
              Default Max Active Tickets
            </label>
            <input
              id="policy-default-capacity"
              type="number"
              min="0"
              max="500"
              placeholder="Unconfigured"
              value={policyForm.default_agent_max_active_tickets}
              onChange={(e) =>
                setPolicyForm((prev) => ({
                  ...prev,
                  default_agent_max_active_tickets: e.target.value,
                }))
              }
              className="w-40 rounded-xl border border-zinc-300 px-3 py-2 text-xs text-zinc-900 outline-none focus:border-[#1A7D67]"
            />
          </div>
          <div>
            <label
              htmlFor="policy-stale-seconds"
              className="block text-[11px] font-semibold text-zinc-600 mb-1"
            >
              Stale Presence Timeout (sec)
            </label>
            <input
              id="policy-stale-seconds"
              type="number"
              min="30"
              max="3600"
              value={policyForm.agent_presence_stale_seconds}
              onChange={(e) =>
                setPolicyForm((prev) => ({
                  ...prev,
                  agent_presence_stale_seconds: e.target.value,
                }))
              }
              className="w-40 rounded-xl border border-zinc-300 px-3 py-2 text-xs text-zinc-900 outline-none focus:border-[#1A7D67]"
            />
          </div>
          <button
            type="submit"
            disabled={savingPolicy}
            className="rounded-xl bg-[#1A7D67] px-4 py-2 text-xs font-semibold text-white hover:bg-[#156654] disabled:opacity-50 cursor-pointer"
          >
            {savingPolicy ? "Saving…" : "Save Policy"}
          </button>
        </div>
        </>
        )}
      </form>

      {/* Staff Table */}
      <div className="bg-white rounded-2xl border border-zinc-200/80 shadow-xs overflow-hidden min-h-[280px]">
        {loading ? (
          <div className="p-6 space-y-3 animate-pulse" aria-hidden="true">
            <div className="h-8 w-full rounded-lg bg-zinc-100" />
            <div className="h-12 w-full rounded-lg bg-zinc-50" />
            <div className="h-12 w-full rounded-lg bg-zinc-50" />
            <div className="h-12 w-full rounded-lg bg-zinc-50" />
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
                  <th className="px-5 py-3.5">Staff Member</th>
                  <th className="px-4 py-3.5">Role</th>
                  <th className="px-4 py-3.5">Departments</th>
                  <th className="px-4 py-3.5">Availability &amp; Presence</th>
                  <th className="px-4 py-3.5">Workload / Capacity</th>
                  <th className="px-4 py-3.5">Last Activity</th>
                  <th className="px-4 py-3.5">Account</th>
                  <th className="px-5 py-3.5 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-100 text-zinc-700">
                {staffList.map((user) => {
                  const avail = user.availability_status || "available";
                  const cap = user.configured_capacity;
                  const activeTickets = user.active_ticket_count ?? 0;
                  const rem = user.remaining_capacity;
                  return (
                  <tr
                    key={user.id}
                    className="hover:bg-[#F9FBFA] transition-colors"
                  >
                    <td className="px-5 py-4">
                      <div className="flex items-center gap-3">
                        <div className="size-10 rounded-full bg-[#EEF6F3] text-[#1A7D67] font-bold flex items-center justify-center shrink-0">
                          {user.full_name?.charAt(0).toUpperCase() || "S"}
                        </div>
                        <div>
                          <p className="font-semibold text-zinc-900">
                            {user.full_name}
                          </p>
                          <p className="text-xs text-zinc-500">{user.email}</p>
                          {user.mobile_number && (
                            <p className="text-[11px] text-zinc-400">
                              {user.mobile_number}
                            </p>
                          )}
                        </div>
                      </div>
                    </td>
                    <td className="px-4 py-4">
                      <span
                        className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs font-semibold border ${
                          user.role === "support_supervisor"
                            ? "bg-indigo-50 text-indigo-700 border-indigo-200"
                            : "bg-emerald-50 text-emerald-700 border-emerald-200"
                        }`}
                      >
                        <span className="material-symbols-outlined text-xs">
                          {user.role === "support_supervisor"
                            ? "supervisor_account"
                            : "support_agent"}
                        </span>
                        {ROLE_LABELS[user.role] || user.role}
                      </span>
                    </td>
                    <td className="px-4 py-4">
                      <div className="flex flex-wrap gap-1 max-w-[200px]">
                        {(user.departments || []).length === 0 ? (
                          <span className="text-[11px] text-amber-700 font-semibold">
                            No department — no ticket access
                          </span>
                        ) : (
                          user.departments.map((dept) => (
                            <span
                              key={dept.id}
                              className="text-[10px] px-2 py-0.5 rounded-full bg-[#EEF6F3] text-[#155f50] font-semibold"
                            >
                              {dept.name}
                            </span>
                          ))
                        )}
                      </div>
                    </td>
                    <td className="px-4 py-4">
                      <div className="flex flex-col gap-1 items-start">
                        <span
                          className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-semibold ${
                            AVAILABILITY_STYLES[avail] || AVAILABILITY_STYLES.offline
                          }`}
                        >
                          {user.availability_label || avail}
                        </span>
                        <span
                          className={`inline-flex items-center gap-1 text-[11px] font-medium ${
                            user.is_online ? "text-emerald-700" : "text-zinc-500"
                          }`}
                          title={user.presence_reason || undefined}
                        >
                          <span
                            className={`size-1.5 rounded-full ${
                              user.is_online ? "bg-emerald-500" : "bg-zinc-400"
                            }`}
                          ></span>
                          {user.is_online
                            ? `Online (${user.active_session_count || 1})`
                            : `Offline (${user.presence_reason || "disconnected"})`}
                        </span>
                      </div>
                    </td>
                    <td className="px-4 py-4 text-xs">
                      {cap === null || cap === undefined ? (
                        <div>
                          <span className="font-bold text-zinc-900">
                            {activeTickets} active
                          </span>
                          <span className="block text-[11px] text-zinc-500">
                            Cap: Unconfigured
                          </span>
                        </div>
                      ) : (
                        <div>
                          <span
                            className={`font-bold ${
                              user.is_overloaded ? "text-red-700" : "text-zinc-900"
                            }`}
                          >
                            {activeTickets} / {cap}
                          </span>
                          <span className="block text-[11px] text-zinc-500">
                            {rem} remaining
                            {user.max_active_tickets !== null &&
                            user.max_active_tickets !== undefined
                              ? " (custom)"
                              : " (default)"}
                          </span>
                        </div>
                      )}
                    </td>
                    <td className="px-4 py-4 text-xs text-zinc-500">
                      {user.last_activity_at
                        ? new Date(user.last_activity_at).toLocaleString()
                        : "—"}
                    </td>
                    <td className="px-4 py-4">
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
                            Password change pending
                          </span>
                        )}
                      </div>
                    </td>
                    <td className="px-5 py-4 text-right">
                      <div className="flex items-center justify-end gap-1.5">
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
                          onClick={() => openAccessModal(user)}
                          title="Edit role, departments & capacity"
                          className="p-1.5 rounded-lg text-indigo-600 hover:bg-indigo-50 transition cursor-pointer"
                        >
                          <span className="material-symbols-outlined text-lg">
                            admin_panel_settings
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
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Add Support Staff Modal */}
      {showAddModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-zinc-900/60 backdrop-blur-xs animate-in fade-in duration-200">
          <div className="w-full max-w-md max-h-[92vh] overflow-y-auto rounded-2xl bg-white p-6 shadow-2xl border border-zinc-200 space-y-5">
            <div className="flex items-center justify-between pb-3 border-b border-zinc-100">
              <div className="flex items-center gap-2.5">
                <span className="material-symbols-outlined text-[#1A7D67] text-2xl">
                  person_add
                </span>
                <h3 className="text-lg font-bold text-zinc-900">
                  Create Support Staff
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
                  htmlFor="support-staff-role"
                  className="block text-xs font-semibold text-zinc-700 mb-1"
                >
                  Role <span className="text-red-500">*</span>
                </label>
                <select
                  id="support-staff-role"
                  value={formData.role}
                  onChange={(e) =>
                    setFormData((prev) => ({ ...prev, role: e.target.value }))
                  }
                  className="w-full rounded-xl border border-zinc-300 px-3.5 py-2.5 text-sm text-zinc-900 outline-none focus:border-[#1A7D67]"
                >
                  <option value="support">Support Agent</option>
                  <option value="support_supervisor">Support Supervisor</option>
                </select>
                <p className="mt-1 text-[11px] text-zinc-500">
                  Supervisors assign tickets and manage escalations in their
                  departments. Refund approval and clinical records are not
                  included.
                </p>
              </div>

              <div>
                <p className="block text-xs font-semibold text-zinc-700 mb-1">
                  Departments <span className="text-red-500">*</span>
                </p>
                <DepartmentPicker
                  departments={departments}
                  selected={formData.department_ids}
                  idPrefix="create-dept"
                  onChange={(ids) =>
                    setFormData((prev) => ({ ...prev, department_ids: ids }))
                  }
                />
              </div>

              <div>
                <label
                  htmlFor="support-staff-capacity"
                  className="block text-xs font-semibold text-zinc-700 mb-1"
                >
                  Max Active Tickets Capacity (Optional)
                </label>
                <input
                  id="support-staff-capacity"
                  type="number"
                  min="0"
                  max="500"
                  value={formData.max_active_tickets}
                  onChange={(e) =>
                    setFormData((prev) => ({
                      ...prev,
                      max_active_tickets: e.target.value,
                    }))
                  }
                  placeholder={
                    workloadSettings?.default_agent_max_active_tickets !== null &&
                    workloadSettings?.default_agent_max_active_tickets !== undefined
                      ? `Leave blank for tenant default (${workloadSettings.default_agent_max_active_tickets})`
                      : "Leave blank for no capacity cap"
                  }
                  className="w-full rounded-xl border border-zinc-300 px-3.5 py-2.5 text-sm text-zinc-900 outline-none focus:border-[#1A7D67]"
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

      {/* Edit Role & Departments Modal */}
      {accessModalUser && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-zinc-900/60 backdrop-blur-xs animate-in fade-in duration-200">
          <form
            onSubmit={handleSaveAccess}
            className="w-full max-w-md rounded-2xl bg-white p-6 shadow-2xl border border-zinc-200 space-y-4"
          >
            <div className="flex items-center justify-between pb-2 border-b border-zinc-100">
              <h3 className="text-base font-bold text-zinc-900">
                Access &amp; Capacity for {accessModalUser.full_name}
              </h3>
              <button
                type="button"
                onClick={() => setAccessModalUser(null)}
                className="p-1 rounded-lg text-zinc-400 hover:bg-zinc-100 cursor-pointer"
              >
                <span className="material-symbols-outlined text-lg">close</span>
              </button>
            </div>
            <div>
              <label htmlFor="access-role" className="block text-xs font-semibold text-zinc-700 mb-1">
                Role
              </label>
              <select
                id="access-role"
                value={accessForm.role}
                onChange={(e) =>
                  setAccessForm((prev) => ({ ...prev, role: e.target.value }))
                }
                className="w-full rounded-xl border border-zinc-300 px-3.5 py-2.5 text-sm outline-none focus:border-[#1A7D67]"
              >
                <option value="support">Support Agent</option>
                <option value="support_supervisor">Support Supervisor</option>
              </select>
              {accessForm.role !== accessModalUser.role && (
                <p className="mt-1 text-[11px] text-amber-700">
                  Changing the role signs this person out of all sessions.
                </p>
              )}
            </div>
            <div>
              <p className="text-xs font-semibold text-zinc-700 mb-1">Departments</p>
              <DepartmentPicker
                departments={departments}
                selected={accessForm.department_ids}
                idPrefix="access-dept"
                onChange={(ids) =>
                  setAccessForm((prev) => ({ ...prev, department_ids: ids }))
                }
              />
              <p className="mt-1 text-[11px] text-zinc-500">
                Department changes apply immediately to open sessions. Open
                tickets in removed departments return to the queue.
              </p>
            </div>
            <div>
              <label htmlFor="access-max-active-tickets" className="block text-xs font-semibold text-zinc-700 mb-1">
                Max Active Tickets (Capacity Override)
              </label>
              <input
                id="access-max-active-tickets"
                type="number"
                min="0"
                max="500"
                value={accessForm.max_active_tickets}
                onChange={(e) =>
                  setAccessForm((prev) => ({
                    ...prev,
                    max_active_tickets: e.target.value,
                  }))
                }
                placeholder={
                  workloadSettings?.default_agent_max_active_tickets !== null &&
                  workloadSettings?.default_agent_max_active_tickets !== undefined
                    ? `Use tenant default (${workloadSettings.default_agent_max_active_tickets})`
                    : "Unconfigured (blank = no cap)"
                }
                className="w-full rounded-xl border border-zinc-300 px-3.5 py-2.5 text-sm outline-none focus:border-[#1A7D67]"
              />
              <p className="mt-1 text-[11px] text-zinc-500">
                Current active tickets: {accessModalUser.active_ticket_count ?? 0}.
              </p>
            </div>
            <div className="pt-2 flex justify-end gap-3 border-t border-zinc-100">
              <button
                type="button"
                onClick={() => setAccessModalUser(null)}
                className="rounded-xl border border-zinc-300 px-4 py-2 text-xs font-semibold text-zinc-600 hover:bg-zinc-50 cursor-pointer"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={accessSaving}
                className="rounded-xl bg-[#1A7D67] px-5 py-2 text-xs font-semibold text-white hover:bg-[#156654] disabled:opacity-50 cursor-pointer"
              >
                {accessSaving ? "Saving…" : "Save Access"}
              </button>
            </div>
          </form>
        </div>
      )}

      {/* Create / Edit Department Modal */}
      {departmentForm && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-zinc-900/60 backdrop-blur-xs animate-in fade-in duration-200">
          <form
            onSubmit={handleSaveDepartment}
            className="w-full max-w-lg max-h-[92vh] overflow-y-auto rounded-2xl bg-white p-6 shadow-2xl border border-zinc-200 space-y-4"
          >
            <div className="flex items-center justify-between pb-2 border-b border-zinc-100">
              <h3 className="text-base font-bold text-zinc-900">
                {departmentForm.id ? "Edit Department" : "New Department"}
              </h3>
              <button
                type="button"
                onClick={() => setDepartmentForm(null)}
                className="p-1 rounded-lg text-zinc-400 hover:bg-zinc-100 cursor-pointer"
              >
                <span className="material-symbols-outlined text-lg">close</span>
              </button>
            </div>
            <div>
              <label htmlFor="dept-name" className="block text-xs font-semibold text-zinc-700 mb-1">
                Name
              </label>
              <input
                id="dept-name"
                value={departmentForm.name}
                onChange={(e) =>
                  setDepartmentForm((prev) => ({ ...prev, name: e.target.value }))
                }
                className="w-full rounded-xl border border-zinc-300 px-3.5 py-2.5 text-sm outline-none focus:border-[#1A7D67]"
              />
            </div>
            <div>
              <label htmlFor="dept-categories" className="block text-xs font-semibold text-zinc-700 mb-1">
                Routed ticket categories (comma separated)
              </label>
              <input
                id="dept-categories"
                value={departmentForm.ticket_categories}
                onChange={(e) =>
                  setDepartmentForm((prev) => ({
                    ...prev,
                    ticket_categories: e.target.value,
                  }))
                }
                placeholder="e.g. pharmacy, prescription_refill"
                className="w-full rounded-xl border border-zinc-300 px-3.5 py-2.5 text-sm outline-none focus:border-[#1A7D67]"
              />
            </div>
            <div>
              <p className="text-xs font-semibold text-zinc-700 mb-1">
                Support modules members may use
              </p>
              <div className="grid grid-cols-2 gap-1.5">
                {availableModules
                  .filter((module) => module !== "team")
                  .map((module) => (
                    <label
                      key={module}
                      className="flex items-center gap-2 rounded-lg border border-zinc-200 px-2.5 py-1.5 text-xs cursor-pointer"
                    >
                      <input
                        type="checkbox"
                        checked={departmentForm.modules.includes(module)}
                        onChange={(e) =>
                          setDepartmentForm((prev) => ({
                            ...prev,
                            modules: e.target.checked
                              ? [...prev.modules, module]
                              : prev.modules.filter((m) => m !== module),
                          }))
                        }
                        className="accent-[#1A7D67]"
                      />
                      {MODULE_LABELS[module] || module}
                    </label>
                  ))}
              </div>
            </div>
            <div className="pt-2 flex justify-end gap-3 border-t border-zinc-100">
              <button
                type="button"
                onClick={() => setDepartmentForm(null)}
                className="rounded-xl border border-zinc-300 px-4 py-2 text-xs font-semibold text-zinc-600 hover:bg-zinc-50 cursor-pointer"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={departmentSaving}
                className="rounded-xl bg-[#1A7D67] px-5 py-2 text-xs font-semibold text-white hover:bg-[#156654] disabled:opacity-50 cursor-pointer"
              >
                {departmentSaving ? "Saving…" : "Save Department"}
              </button>
            </div>
          </form>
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
