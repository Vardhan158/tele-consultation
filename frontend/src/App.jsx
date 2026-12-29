import { Suspense, lazy, useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "./context/AuthContext";
import { getWorkspacePathForRole, isAuthorizedRouteForRole } from "./lib/roleRouting";
import LandingScreen from "./components/public/LandingScreen";

const MobileConsultationRoom = lazy(() => import("./components/consultation/MobileConsultationRoom"));
const Layout = lazy(() => import("./components/layout/Layout"));
const AuthScreen = lazy(() => import("./components/auth/AuthScreen"));
const ForcePasswordChangeScreen = lazy(() => import("./components/auth/ForcePasswordChangeScreen"));
const AboutUsScreen = lazy(() => import("./components/public/AboutUsScreen"));
const FaqsScreen = lazy(() => import("./components/public/FaqsScreen"));
const ServicesScreen = lazy(() => import("./components/public/ServicesScreen"));
const ContactScreen = lazy(() => import("./components/public/ContactScreen"));
const DashboardScreen = lazy(() => import("./components/screens/DashboardScreen"));
const FindDoctorsScreen = lazy(() => import("./components/screens/FindDoctorsScreen"));
const AppointmentsScreen = lazy(() => import("./components/screens/AppointmentsScreen"));
const VideoConsultationScreen = lazy(() => import("./components/screens/VideoConsultationScreen"));
const MedicalRecordsScreen = lazy(() => import("./components/screens/MedicalRecordsScreen"));
const PrescriptionsScreen = lazy(() => import("./components/screens/PrescriptionsScreen"));
const ConsultationSummariesScreen = lazy(() => import("./components/screens/ConsultationSummariesScreen"));
const FollowUpCareScreen = lazy(() => import("./components/screens/FollowUpCareScreen"));
const PaymentsScreen = lazy(() => import("./components/screens/PaymentsScreen"));
const NotificationsScreen = lazy(() => import("./components/screens/NotificationsScreen"));
const SettingsScreen = lazy(() => import("./components/screens/SettingsScreen"));
const ProfileScreen = lazy(() => import("./components/screens/ProfileScreen"));
const ConsentScreen = lazy(() => import("./components/screens/ConsentScreen"));
const MedicalIntakeScreen = lazy(() => import("./components/screens/MedicalIntakeScreen"));
const SupportScreen = lazy(() => import("./components/screens/SupportScreen"));
const MyInsuranceScreen = lazy(() => import("./components/screens/MyInsuranceScreen"));
const DoctorDashboardScreen = lazy(() => import("./components/screens/DoctorDashboardScreen"));
const DoctorRegistrationScreen = lazy(() => import("./components/auth/DoctorRegistrationScreen"));
const DoctorVerifyEmailScreen = lazy(() => import("./components/auth/DoctorVerifyEmailScreen"));
const DoctorPendingApprovalScreen = lazy(() => import("./components/auth/DoctorPendingApprovalScreen"));
const DoctorAppointmentsScreen = lazy(() => import("./components/screens/DoctorAppointmentsScreen"));
const DoctorPatientsScreen = lazy(() => import("./components/screens/DoctorPatientsScreen"));
const DoctorAvailabilityScreen = lazy(() => import("./components/screens/DoctorAvailabilityScreen"));
const DoctorSettingsScreen = lazy(() => import("./components/screens/DoctorSettingsScreen"));
const DoctorConsultationScreen = lazy(() => import("./components/screens/DoctorConsultationScreen"));
const DoctorNotificationsScreen = lazy(() => import("./components/screens/DoctorNotificationsScreen"));
const ClinicAdminDashboard = lazy(() => import("./components/admin/ClinicAdminDashboard"));
const SupportDashboardScreen = lazy(() => import("./components/support/SupportDashboardScreen"));
const RefundApprovalDashboard = lazy(() => import("./components/support/RefundApprovalDashboard"));
const SecOpsDashboardScreen = lazy(() => import("./components/secops/SecOpsDashboardScreen"));

const PATH_TO_TAB = {
  "/dashboard": "dashboard",
  "/find-doctors": "find-doctors",
  "/about-us": "about-us",
  "/contact": "contact",
  "/appointments": "appointments",
  "/video-consultation": "video-consultation",
  "/medical-records": "medical-records",
  "/prescriptions": "prescriptions",
  "/consultation-summaries": "summaries",
  "/follow-up": "follow-up",
  "/my-insurance": "my-insurance",
  "/payments": "payments",
  "/notifications": "notifications",
  "/settings": "settings",
  "/profile": "profile",
  "/consent": "consent",
  "/intake": "intake",
  "/medical-intake": "intake",
  "/support": "support",
  "/secops": "secops",
  "/doctor/dashboard": "doctor-dashboard",
  "/doctor/appointments": "doctor-appointments",
  "/doctor/patients": "doctor-patients",
  "/doctor/availability": "doctor-availability",
  "/doctor/settings": "doctor-settings",
  "/doctor/consultation": "doctor-consultation",
  "/doctor/support": "doctor-support",
  "/clinic/overview": "clinic-overview",
  "/clinic/doctors": "clinic-doctors",
  "/clinic/services": "clinic-services",
  "/clinic/schedules": "clinic-schedules",
  "/clinic/appointments": "clinic-appointments",
  "/clinic/payments": "clinic-payments",
  "/clinic/insurance": "clinic-insurance",
  "/clinic/insurance-management": "clinic-insurance",
  "/clinic/insurance-providers": "clinic-insurance",
  "/clinic/reports": "clinic-reports",
  "/clinic/audit": "clinic-audit",
  "/clinic/support-staff": "clinic-support-staff",
  "/clinic/support": "clinic-support",
  "/clinic/settings": "clinic-settings",
  "/clinic/approvals": "clinic-doctors",
};

const TAB_TO_PATH = Object.fromEntries(
  Object.entries(PATH_TO_TAB).map(([path, tab]) => [tab, path]),
);

const PUBLIC_PATHS = {
  "/": "landing",
  "/login": "login",
  "/register": "register",
  "/find-doctors": "find-doctors",
  "/doctor/register": "doctor-register",
  "/doctor/verify-email": "doctor-verify-email",
};

function tabFromLocation() {
  return PATH_TO_TAB[window.location.pathname] || "dashboard";
}

function entryModeFromLocation() {
  return PUBLIC_PATHS[window.location.pathname] || "landing";
}

function AppLoadingFallback() {
  return (
    <div className="flex h-screen items-center justify-center bg-[#F0F5F7]">
      <div className="flex flex-col items-center space-y-4">
        <div className="h-10 w-10 animate-spin rounded-full border-4 border-[#295255] border-t-transparent" />
        <p className="text-sm font-medium text-[#577877]">Loading Kaizen Care...</p>
      </div>
    </div>
  );
}

export default function App() {
  const { pathname } = useLocation();
  if (pathname === "/mobile-consultation") {
    return (
      <Suspense fallback={<AppLoadingFallback />}>
        <MobileConsultationRoom />
      </Suspense>
    );
  }
  return (
    <Suspense fallback={pathname === "/" ? null : <AppLoadingFallback />}>
      <AppContent />
    </Suspense>
  );
}

function AppContent() {
  const navigate = useNavigate();
  const location = useLocation();
  const {
    authenticated,
    checkingAuth,
    user: patient,
    refreshUser,
    updateUser,
    signOut: authSignOut,
  } = useAuth();
  const [activeTab, setActiveTab] = useState(() => tabFromLocation());
  const [navParams, setNavParams] = useState(null);
  const [entryMode, setEntryMode] = useState(() => entryModeFromLocation());
  const [registeredDoctorEmail, setRegisteredDoctorEmail] = useState("");

  const authCheckInFlightRef = useRef(false);
  const lastForbiddenRefreshRef = useRef(0);

  useEffect(() => {
    if (!authenticated || !patient?.role) return undefined;

    // Enforce role-based workspace authorization guard
    const isAllowed = isAuthorizedRouteForRole(patient.role, location.pathname);
    if (!isAllowed) {
      const targetPath = getWorkspacePathForRole(patient.role);
      if (location.pathname !== targetPath) {
        navigate(targetPath, { replace: true });
      }
    }

    const handleUnauthorized = () => {
      if (authCheckInFlightRef.current) return;
      authCheckInFlightRef.current = true;
      refreshUser()
        .then((user) => {
          if (!user?.authenticated) {
            navigate("/login", { replace: true });
          }
        })
        .finally(() => {
          authCheckInFlightRef.current = false;
        });
    };

    const handleForbidden = (event) => {
      const path = String(event?.detail?.path || "");
      if (!path.startsWith("/patient/") || patient?.role !== "patient") return;
      const now = Date.now();
      if (authCheckInFlightRef.current || now - lastForbiddenRefreshRef.current < 10000) {
        return;
      }
      lastForbiddenRefreshRef.current = now;
      authCheckInFlightRef.current = true;
      refreshUser()
        .then((user) => {
          if (!user?.authenticated) {
            navigate("/login", { replace: true });
          } else {
            const target = getWorkspacePathForRole(user.role);
            navigate(target, { replace: true });
          }
        })
        .finally(() => {
          authCheckInFlightRef.current = false;
        });
    };

    window.addEventListener("auth:unauthorized", handleUnauthorized);
    window.addEventListener("auth:forbidden", handleForbidden);
    return () => {
      window.removeEventListener("auth:unauthorized", handleUnauthorized);
      window.removeEventListener("auth:forbidden", handleForbidden);
    };
  }, [authenticated, patient?.role, location.pathname, navigate, refreshUser]);

  if (checkingAuth && location.pathname !== "/") {
    return <AppLoadingFallback />;
  }

  const navigateEntry = (mode) => {
    const path =
      Object.entries(PUBLIC_PATHS).find(([, value]) => value === mode)?.[0] ||
      "/";
    setEntryMode(mode);
    if (location.pathname !== path) navigate(path);
  };

  const handleNavigate = (tab, params = null) => {
    setNavParams(params);
    setActiveTab(tab);
    const path = TAB_TO_PATH[tab];
    if (path && location.pathname !== path) navigate(path);
  };

  const routedTab = PATH_TO_TAB[location.pathname] || activeTab;
  const routedEntryMode =
    PUBLIC_PATHS[location.pathname] ||
    (PATH_TO_TAB[location.pathname] ? "login" : entryMode);

  if (location.pathname === "/contact") return <ContactScreen />;
  if (location.pathname === "/services") return <ServicesScreen />;
  if (location.pathname === "/about" || location.pathname === "/about-us") {
    return <AboutUsScreen />;
  }
  if (location.pathname === "/faqs") return <FaqsScreen />;

  if (!authenticated) {
    if (routedEntryMode === "landing")
      return (
        <LandingScreen
          onSignIn={() => navigateEntry("login")}
          onRegister={() => navigateEntry("register")}
          onDoctorRegister={() => navigateEntry("doctor-register")}
          onFindDoctor={() => navigate("/find-doctors")}
        />
      );
    if (routedEntryMode === "doctor-register")
      return (
        <DoctorRegistrationScreen
          onBack={() => navigateEntry("landing")}
          onSuccess={(email) => {
            setRegisteredDoctorEmail(email);
            navigate("/doctor/verify-email");
          }}
        />
      );
    if (routedEntryMode === "doctor-verify-email")
      return (
        <DoctorVerifyEmailScreen
          initialEmail={registeredDoctorEmail}
          onBack={() => navigate("/doctor/register")}
          onVerified={() => {
            refreshUser().then((res) => {
              if (res?.authenticated && res?.role === "doctor") {
                navigate("/doctor/dashboard", { replace: true });
              }
            });
          }}
        />
      );
    if (routedEntryMode === "find-doctors") {
      return (
        <FindDoctorsScreen
          onNavigate={handleNavigate}
          onRequireAuth={() => navigateEntry("register")}
          authenticated={false}
        />
      );
    }
    return (
      <AuthScreen
        onBack={() => navigateEntry("landing")}
        initialMode={routedEntryMode}
        onAuthenticated={() => {
          refreshUser(true).then((res) => {
            if (!res?.authenticated) {
              navigate("/login", { replace: true });
            } else {
              const target = getWorkspacePathForRole(res.role);
              if (target === "/dashboard") {
                setActiveTab("dashboard");
              }
              navigate(target, { replace: true });
            }
          });
        }}
      />
    );
  }

  const signOut = async () => {
    await authSignOut();
    navigate("/", { replace: true });
  };

  if (patient?.must_change_password) {
    return (
      <ForcePasswordChangeScreen
        user={patient}
        onPasswordChanged={refreshUser}
        onSignOut={signOut}
      />
    );
  }

  const isDoctor = patient?.role === "doctor";

  // Support Agent Dashboard View (Support Staff only; never redirect Patient, Doctor, or Clinic Admin)
  // Support agents and supervisors share the support workspace; the backend
  // decides which departments, modules and actions each role may use.
  if (patient?.role === "support" || patient?.role === "support_supervisor") {
    return <SupportDashboardScreen user={patient} onLogout={signOut} />;
  }
  // Refund approval is a separate finance role; it is never implied by support supervision.
  if (["refund_supervisor", "supervisor", "finance"].includes(patient?.role)) {
    return <RefundApprovalDashboard user={patient} onLogout={signOut} />;
  }

  // Prevent clinician dashboard access until clinic approval is completed
  if (isDoctor && patient?.approval_status !== "approved") {
    return (
      <DoctorPendingApprovalScreen
        patient={patient}
        onRefresh={refreshUser}
        onSignOut={signOut}
      />
    );
  }

  const KNOWN_INTERACTIVE_ROLES = new Set([
    "patient",
    "doctor",
    "clinic_admin",
    "admin",
    "platform_admin",
    "support",
    "support_supervisor",
    "refund_supervisor",
    "supervisor",
    "finance",
    "secops",
    "security_ops",
    "security_operations",
  ]);
  if (!KNOWN_INTERACTIVE_ROLES.has(String(patient?.role || "").toLowerCase())) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-[#F0F5F7] p-6">
        <div className="max-w-md w-full bg-white rounded-2xl border border-[#577877]/20 p-6 shadow-sm space-y-4 text-center">
          <h1 className="text-lg font-bold text-[#162623]">
            Workspace Unavailable
          </h1>
          <p className="text-sm text-[#577877]">
            Your account role (<code className="font-mono">{patient?.role || "unknown"}</code>) has limited scoped access and no interactive workspace enabled.
          </p>
          <button
            type="button"
            onClick={signOut}
            className="px-4 py-2 rounded-xl bg-[#185A4D] text-white text-xs font-semibold cursor-pointer hover:bg-[#144c41]"
          >
            Sign out
          </button>
        </div>
      </div>
    );
  }

  const renderScreen = () => {
    if (
      patient?.role === "secops" ||
      patient?.role === "security_ops" ||
      patient?.role === "security_operations"
    ) {
      return <SecOpsDashboardScreen user={patient} onLogout={signOut} />;
    }
    if (patient?.role === "clinic_admin" || patient?.role === "platform_admin" || patient?.role === "admin") {
      return (
        <ClinicAdminDashboard
          activeTab={routedTab}
          onSelectTab={handleNavigate}
          navParams={navParams}
          user={patient}
        />
      );
    }
    if (isDoctor) {
      switch (routedTab) {
        case "doctor-dashboard":
          return (
            <DoctorDashboardScreen
              user={patient}
              onNavigate={handleNavigate}
            />
          );
        case "notifications":
          return <DoctorNotificationsScreen onNavigate={handleNavigate} />;
        case "doctor-appointments":
          return <DoctorAppointmentsScreen onNavigate={handleNavigate} />;
        case "doctor-patients":
          return <DoctorPatientsScreen />;
        case "doctor-availability":
          return <DoctorAvailabilityScreen />;
        case "doctor-settings":
          return <DoctorSettingsScreen onNavigate={handleNavigate} />;
        case "doctor-support":
        case "support":
          return (
            <SupportScreen
              portalRole="doctor"
              user={patient}
              onNavigate={handleNavigate}
            />
          );
        case "doctor-consultation":
          return (
            <DoctorConsultationScreen
              appointment={navParams}
              onBack={() => handleNavigate("doctor-appointments")}
            />
          );
        default:
          return <DoctorDashboardScreen onNavigate={handleNavigate} />;
      }
    }
    switch (routedTab) {
      case "dashboard":
        return <DashboardScreen onNavigate={handleNavigate} />;
      case "find-doctors":
        return <FindDoctorsScreen onNavigate={handleNavigate} authenticated />;
      case "appointments":
        return (
          <AppointmentsScreen
            onNavigate={handleNavigate}
            navParams={navParams}
          />
        );
      case "video-consultation":
        return <VideoConsultationScreen onNavigate={handleNavigate} />;
      case "medical-records":
        return <MedicalRecordsScreen onNavigate={handleNavigate} />;
      case "prescriptions":
        return <PrescriptionsScreen onNavigate={handleNavigate} />;
      case "summaries":
        return <ConsultationSummariesScreen onNavigate={handleNavigate} />;
      case "follow-up":
        return <FollowUpCareScreen onNavigate={handleNavigate} />;
      case "my-insurance":
        return (
          <MyInsuranceScreen
            onNavigate={handleNavigate}
            patient={patient}
            navParams={navParams}
          />
        );
      case "payments":
        return (
          <PaymentsScreen
            onNavigate={handleNavigate}
            navParams={navParams}
            patient={patient}
          />
        );
      case "notifications":
        return <NotificationsScreen onNavigate={handleNavigate} />;
      case "settings":
        return <SettingsScreen onNavigate={handleNavigate} />;
      case "profile":
        return (
          <ProfileScreen
            onNavigate={handleNavigate}
            onUserUpdate={(updates) => updateUser(updates)}
          />
        );
      case "consent":
        return <ConsentScreen onNavigate={handleNavigate} />;
      case "intake":
      case "medical-intake":
        return <MedicalIntakeScreen onNavigate={handleNavigate} />;
      case "support":
        return (
          <SupportScreen
            portalRole="patient"
            user={patient}
            onNavigate={handleNavigate}
          />
        );
      default:
        return <DashboardScreen onNavigate={handleNavigate} />;
    }
  };

  return (
    <Layout
      activeTab={patient?.role === "clinic_admin" ? routedTab : routedTab}
      onSelectTab={handleNavigate}
      onSignOut={signOut}
      patient={patient}
    >
      {renderScreen()}
    </Layout>
  );
}
