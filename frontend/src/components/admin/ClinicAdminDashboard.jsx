import { Suspense, lazy } from "react";
import { ToastProvider } from "../common/Toast";
import ClinicOverviewTab from "./tabs/ClinicOverviewTab";

const DoctorManagementTab = lazy(() => import("./tabs/DoctorManagementTab"));
const ServiceFeeConfigTab = lazy(() => import("./tabs/ServiceFeeConfigTab"));
const ScheduleManagementTab = lazy(() => import("./tabs/ScheduleManagementTab"));
const AppointmentManagementTab = lazy(() => import("./tabs/AppointmentManagementTab"));
const PaymentOversightTab = lazy(() => import("./tabs/PaymentOversightTab"));
const OperationalReportsTab = lazy(() => import("./tabs/OperationalReportsTab"));
const ClinicSettingsTab = lazy(() => import("./tabs/ClinicSettingsTab"));
const RefundPolicySettingsTab = lazy(() => import("./tabs/RefundPolicySettingsTab"));
const SupportStaffManagementTab = lazy(() => import("./tabs/SupportStaffManagementTab"));
const InsuranceManagementTab = lazy(() => import("./tabs/InsuranceManagementTab"));
const AdminNotificationsTab = lazy(() => import("./tabs/AdminNotificationsTab"));
const AuditLogsTab = lazy(() => import("./tabs/AuditLogsTab"));
const SupportScreen = lazy(() => import("../screens/SupportScreen"));
const SecOpsDashboardScreen = lazy(() => import("../secops/SecOpsDashboardScreen"));

export default function ClinicAdminDashboard({
  activeTab = "overview",
  onSelectTab,
  navParams,
  user,
}) {
  const normalizeTab = (tab) => {
    switch (tab) {
      case "overview":
      case "clinic-overview":
      case "clinic-approvals":
        return "overview";
      case "doctors":
      case "clinic-doctors":
        return "doctors";
      case "services":
      case "clinic-services":
        return "services";
      case "schedules":
      case "clinic-schedules":
        return "schedules";
      case "appointments":
      case "clinic-appointments":
        return "appointments";
      case "payments":
      case "clinic-payments":
        return "payments";
      case "insurance":
      case "clinic-insurance":
      case "insurance-providers":
      case "clinic-insurance-providers":
        return "insurance";
      case "reports":
      case "clinic-reports":
        return "reports";
      case "audit":
      case "clinic-audit":
        return "audit";
      case "support-staff":
      case "clinic-support-staff":
        return "support-staff";
      case "secops":
      case "clinic-secops":
        return "secops";
      case "support":
      case "clinic-support":
        return "support";
      case "notifications":
      case "clinic-notifications":
        return "notifications";
      case "settings":
      case "clinic-settings":
        return "settings";
      default:
        return "overview";
    }
  };

  const current = normalizeTab(activeTab);

  const renderCurrentTab = () => {
    switch (current) {
      case "overview":
        return (
          <ClinicOverviewTab
            onSelectTab={(target) => onSelectTab(`clinic-${target}`)}
          />
        );
      case "doctors":
        return <DoctorManagementTab />;
      case "services":
        return <ServiceFeeConfigTab />;
      case "schedules":
        return <ScheduleManagementTab />;
      case "appointments":
        return <AppointmentManagementTab />;
      case "payments":
        return <PaymentOversightTab />;
      case "insurance":
        return (
          <InsuranceManagementTab
            defaultSubTab={
              activeTab === "insurance-providers" ||
              activeTab === "clinic-insurance-providers"
                ? "providers"
                : "claims"
            }
            initialClaimId={navParams?.claimId}
          />
        );
      case "notifications":
        return <AdminNotificationsTab onNavigate={onSelectTab} />;
      case "reports":
        return <OperationalReportsTab />;
      case "audit":
        return <AuditLogsTab />;
      case "support-staff":
        return <SupportStaffManagementTab currentUser={user} />;
      case "secops":
        return <SecOpsDashboardScreen />;
      case "support":
        return (
          <SupportScreen
            portalRole="clinic_admin"
            user={user}
            onNavigate={onSelectTab}
          />
        );
      case "settings": {
        const isPlatformAdmin =
          String(user?.role || "").toLowerCase() === "platform_admin" ||
          (Array.isArray(user?.roles) && user.roles.includes("platform_admin"));
        return (
          <div className="space-y-6">
            <ClinicSettingsTab />
            <RefundPolicySettingsTab isPlatformAdmin={isPlatformAdmin} />
          </div>
        );
      }
      default:
        return (
          <ClinicOverviewTab
            onSelectTab={(target) => onSelectTab(`clinic-${target}`)}
          />
        );
    }
  };

  return (
    <ToastProvider>
      <div className="space-y-6 font-sans">
        <Suspense fallback={<div className="p-6 text-xs text-[#577877]">Loading section...</div>}>
          {renderCurrentTab()}
        </Suspense>
      </div>
    </ToastProvider>
  );
}
