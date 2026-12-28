const mainNavItems = [
  { id: "dashboard", label: "Dashboard", icon: "grid_view" },
  { id: "find-doctors", label: "Find doctors", icon: "person_search" },
  { id: "appointments", label: "My appointments", icon: "calendar_month" },
  { id: "medical-records", label: "Medical records", icon: "folder" },
  { id: "prescriptions", label: "Prescriptions", icon: "medication" },
  { id: "summaries", label: "Consultation summaries", icon: "description" },
  { id: "follow-up", label: "Follow-up care", icon: "favorite" },
  { id: "my-insurance", label: "My Insurance", icon: "health_and_safety" },
  { id: "payments", label: "Payments", icon: "credit_card" },
  { id: "consent", label: "Consent management", icon: "verified_user" },
];

const roleNavigation = {
  patient: [
    { id: "dashboard", label: "Dashboard", icon: "grid_view" },
    ...mainNavItems.slice(1),
    { id: "support", label: "Help & support", icon: "headset_mic" },
  ],
  doctor: [
    { id: "doctor-dashboard", label: "Dashboard", icon: "grid_view" },
    {
      id: "doctor-appointments",
      label: "Appointments",
      icon: "calendar_month",
    },
    { id: "doctor-patients", label: "Patients", icon: "groups" },
    { id: "doctor-availability", label: "Availability", icon: "schedule" },
    { id: "doctor-settings", label: "Settings", icon: "tune" },
    { id: "doctor-support", label: "Help & support", icon: "headset_mic" },
  ],
  clinic_admin: [
    { id: "clinic-overview", label: "Overview", icon: "dashboard" },
    { id: "clinic-doctors", label: "Doctors", icon: "badge" },
    {
      id: "clinic-services",
      label: "Services & fees",
      icon: "medical_services",
    },
    { id: "clinic-schedules", label: "Schedules", icon: "schedule" },
    {
      id: "clinic-appointments",
      label: "Appointments",
      icon: "calendar_month",
    },
    { id: "clinic-payments", label: "Payments", icon: "payments" },
    {
      id: "clinic-insurance",
      label: "Insurance Management",
      icon: "health_and_safety",
    },
    { id: "clinic-reports", label: "Reports", icon: "analytics" },
    { id: "clinic-audit", label: "Audit logs", icon: "history_edu" },
    {
      id: "clinic-support-staff",
      label: "Support staff",
      icon: "support_agent",
    },
    { id: "clinic-settings", label: "Clinic settings", icon: "settings" },
    { id: "clinic-support", label: "Help & support", icon: "headset_mic" },
  ],
  platform_admin: [
    { id: "clinic-overview", label: "Overview", icon: "dashboard" },
    { id: "clinic-doctors", label: "Doctors", icon: "badge" },
    {
      id: "clinic-services",
      label: "Services & fees",
      icon: "medical_services",
    },
    { id: "clinic-schedules", label: "Schedules", icon: "schedule" },
    {
      id: "clinic-appointments",
      label: "Appointments",
      icon: "calendar_month",
    },
    { id: "clinic-payments", label: "Payments", icon: "payments" },
    {
      id: "clinic-insurance",
      label: "Insurance Management",
      icon: "health_and_safety",
    },
    { id: "clinic-reports", label: "Reports", icon: "analytics" },
    { id: "clinic-audit", label: "Audit logs", icon: "history_edu" },
    {
      id: "clinic-support-staff",
      label: "Support staff",
      icon: "support_agent",
    },
    { id: "clinic-settings", label: "Platform & Refund Settings", icon: "settings" },
    { id: "clinic-support", label: "Help & support", icon: "headset_mic" },
  ],
  secops: [
    { id: "secops-health", label: "System Health", icon: "monitor_heart" },
    {
      id: "secops-security",
      label: "Security Monitoring",
      icon: "shield_lock",
    },
    { id: "secops-audit", label: "Audit Logs", icon: "policy" },
    { id: "secops-incidents", label: "Incident Management", icon: "warning" },
    { id: "secops-providers", label: "Provider Outages", icon: "cloud_sync" },
    {
      id: "secops-backups",
      label: "Backup & Recovery",
      icon: "settings_backup_restore",
    },
    {
      id: "secops-alerts",
      label: "Operational Alerts",
      icon: "notifications_active",
    },
  ],
  support: [
    { id: "support-overview", label: "Live Operations", icon: "grid_view" },
    { id: "support-patients", label: "Patient Support", icon: "groups" },
    { id: "support-doctors", label: "Doctor Roster", icon: "badge" },
    {
      id: "support-appointments",
      label: "Appointments",
      icon: "calendar_month",
    },
    { id: "support-payments", label: "Payments & Refunds", icon: "payments" },
    {
      id: "support-video",
      label: "Video Diagnostics",
      icon: "video_camera_front",
    },
    { id: "support-tickets", label: "Support Desk", icon: "headset_mic" },
  ],
};

const secondaryNavItems = [
  { id: "notifications", label: "Notifications", icon: "notifications" },
  { id: "settings", label: "Settings", icon: "tune" },
];

export default function Sidebar({
  activeTab,
  onSelectTab,
  mobileOpen,
  onCloseMobile,
  patient,
}) {
  const userRole = String(patient?.role || "").toLowerCase();
  const role =
    userRole === "doctor" || userRole === "support" || userRole === "support_supervisor"
      ? userRole === "support_supervisor"
        ? "support"
        : userRole
      : userRole === "secops" || userRole === "security_ops" || userRole === "security_operations"
        ? "secops"
        : userRole === "platform_admin"
          ? "platform_admin"
          : userRole === "clinic_admin" || userRole === "admin"
            ? "clinic_admin"
            : "patient";
  const isDoctor = role === "doctor";
  const isPlatformAdmin = role === "platform_admin";
  const isAdmin = role === "clinic_admin" || role === "platform_admin";
  const navigation = roleNavigation[role] || roleNavigation.patient;

  const sidebarContent = (
    <div
      className="flex flex-col flex-1 overflow-y-auto overflow-x-hidden no-scrollbar px-4 py-5 relative z-10 select-none"
      style={{ scrollbarWidth: "none", msOverflowStyle: "none" }}
    >
      {/* Logo & Brand matching brand palette */}
      <div className="flex items-center justify-between pb-6">
        <div
          className="flex items-center gap-3 cursor-pointer group min-w-0"
          onClick={() =>
            onSelectTab(
              isAdmin
                ? "clinic-overview"
                : role === "secops"
                  ? "secops"
                  : isDoctor
                    ? "doctor-dashboard"
                    : "dashboard",
            )
          }
        >
          <div className="w-10 h-10 rounded-xl bg-[#F0F5F7] flex items-center justify-center text-[#185A4D] shadow-sm shrink-0">
            <svg
              width="24"
              height="28"
              viewBox="0 0 35 42"
              fill="none"
              xmlns="http://www.w3.org/2000/svg"
              className="h-6 w-auto text-[#185A4D]"
              aria-hidden="true"
            >
              <path
                d="M14.451 5.223A7.466 7.466 0 0 1 24.9 15.891q-.3.293-.584.512L13.933 5.802q.22-.285.518-.579M7.093 25.239A7.466 7.466 0 0 0 17.607 35.84a7 7 0 0 0 .518-.574L7.675 24.73a6 6 0 0 0-.582.508"
                fill="currentColor"
              />
              <rect
                width="12.629"
                height="32.626"
                rx="6.315"
                transform="rotate(-45 16.202 6.711)"
                fill="currentColor"
              />
            </svg>
          </div>
          <div className="flex flex-col min-w-0">
            <span className="font-headline-sm text-base text-white tracking-tight font-bold leading-tight truncate">
              Kaizen Care
            </span>
            <span className="text-[10px] text-[#F0F5F7]/80 tracking-widest uppercase font-semibold mt-0.5 truncate">
              {isPlatformAdmin
                ? "Platform Admin"
                : isAdmin
                  ? "Clinic Admin"
                  : role === "secops"
                    ? "SecOps Portal"
                    : isDoctor
                      ? "Doctor Portal"
                      : "Patient Portal"}
            </span>
          </div>
        </div>

        {/* Mobile close */}
        <button
          type="button"
          className="lg:hidden p-1.5 rounded-lg text-white/80 hover:text-white hover:bg-white/10 cursor-pointer shrink-0"
          onClick={onCloseMobile}
          aria-label="Close menu"
        >
          <span className="material-symbols-outlined text-lg">close</span>
        </button>
      </div>

      {/* Main Navigation Links */}
      <nav
        aria-label={`${role.replace("_", " ")} navigation`}
        className="space-y-1"
      >
        {navigation.map((item) => {
          const isActive =
            activeTab === item.id ||
            (item.id === "doctor-support" && activeTab === "support") ||
            (item.id === "clinic-support" && activeTab === "support");
          return (
            <button
              key={item.id}
              type="button"
              aria-current={isActive ? "page" : undefined}
              onClick={() => {
                onSelectTab(item.id);
                if (onCloseMobile) onCloseMobile();
              }}
              className={`w-full flex items-center gap-3 px-3 py-2.5 text-left rounded-xl transition-all text-xs font-medium cursor-pointer ${
                isActive
                  ? "bg-[#F0F5F7] text-[#185A4D] font-bold shadow-xs"
                  : "text-[#F0F5F7]/85 hover:bg-white/10 hover:text-white"
              }`}
            >
              <span
                className={`material-symbols-outlined text-[19px] shrink-0 ${
                  isActive ? "!text-[#185A4D]" : "!text-[#F0F5F7]/80"
                }`}
              >
                {item.icon}
              </span>
              <span className="truncate">{item.label}</span>
            </button>
          );
        })}
      </nav>

      {/* Divider */}
      <div className="my-4 border-t border-white/15" />

      {/* Secondary Navigation */}
      {!isAdmin && role !== "secops" && (
        <nav aria-label="Account navigation" className="space-y-1">
          {secondaryNavItems
            .filter((item) => !(isDoctor && item.id === "settings"))
            .map((item) => {
              const isActive =
                activeTab === item.id ||
                (isDoctor &&
                  item.id === "settings" &&
                  activeTab === "doctor-settings");
              return (
                <button
                  key={item.id}
                  type="button"
                  aria-current={isActive ? "page" : undefined}
                  onClick={() => {
                    onSelectTab(item.id);
                    if (onCloseMobile) onCloseMobile();
                  }}
                  className={`w-full flex items-center justify-between px-3 py-2 text-left rounded-xl transition-all text-xs font-medium cursor-pointer ${
                    isActive
                      ? "bg-[#F0F5F7] text-[#185A4D] font-bold shadow-xs"
                      : "text-[#F0F5F7]/85 hover:bg-white/10 hover:text-white"
                  }`}
                >
                  <div className="flex items-center gap-3">
                    <span
                      className={`material-symbols-outlined text-[19px] shrink-0 ${
                        isActive ? "!text-[#185A4D]" : "!text-[#F0F5F7]/80"
                      }`}
                    >
                      {item.icon}
                    </span>
                    <span>{item.label}</span>
                  </div>
                </button>
              );
            })}
        </nav>
      )}

      {/* Bottom Support section */}
      {!isDoctor && !isAdmin && role !== "secops" && (
        <div className="mt-6 p-4 rounded-2xl bg-white/10 border border-white/15 space-y-2">
          <div className="w-8 h-8 rounded-lg bg-[#F0F5F7] flex items-center justify-center text-[#185A4D] shadow-2xs">
            <span className="material-symbols-outlined !text-[#185A4D] text-lg">
              volunteer_activism
            </span>
          </div>
          <div>
            <p className="text-xs font-bold text-white">
              A little help, anytime.
            </p>
            <p className="text-[11px] text-[#F0F5F7]/80 mt-0.5">
              Our care team is here for you.
            </p>
          </div>
          <button
            type="button"
            onClick={() => {
              onSelectTab("support");
              if (onCloseMobile) onCloseMobile();
            }}
            className="text-xs font-bold text-[#F0F5F7] hover:text-white hover:underline flex items-center gap-1 pt-1 cursor-pointer"
          >
            Contact support →
          </button>
        </div>
      )}
    </div>
  );

  return (
    <>
      {/* Mobile Drawer */}
      {mobileOpen && (
        <div
          className="fixed inset-0 bg-[#162623]/60 backdrop-blur-xs z-50 lg:hidden"
          onClick={onCloseMobile}
        >
          <aside
            className="fixed left-0 top-0 h-full w-72 bg-[#185A4D] text-white border-r border-[#162623]/30 flex flex-col justify-between shadow-xl no-scrollbar"
            style={{ scrollbarWidth: "none", msOverflowStyle: "none" }}
            onClick={(e) => e.stopPropagation()}
          >
            {sidebarContent}
          </aside>
        </div>
      )}

      {/* Desktop Persistent Flex Sidebar */}
      <aside
        className="hidden lg:flex lg:w-72 lg:shrink-0 lg:sticky lg:top-0 lg:h-screen lg:z-30 bg-[#185A4D] text-white border-r border-[#162623]/30 flex-col justify-between shadow-xl no-scrollbar"
        style={{ scrollbarWidth: "none", msOverflowStyle: "none" }}
      >
        {sidebarContent}
      </aside>
    </>
  );
}
