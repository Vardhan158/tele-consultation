import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { authApi, patientApi } from "./lib/api";
import MobileConsultationRoom from "./components/consultation/MobileConsultationRoom";
import Layout from "./components/layout/Layout";
import AuthScreen from "./components/auth/AuthScreen";
import ForcePasswordChangeScreen from "./components/auth/ForcePasswordChangeScreen";
import LandingScreen from "./components/public/LandingScreen";
import AboutUsScreen from "./components/public/AboutUsScreen";
import FaqsScreen from "./components/public/FaqsScreen";
import ServicesScreen from "./components/public/ServicesScreen";
import ContactScreen from "./components/public/ContactScreen";
import DashboardScreen from "./components/screens/DashboardScreen";
import FindDoctorsScreen from "./components/screens/FindDoctorsScreen";
import AppointmentsScreen from "./components/screens/AppointmentsScreen";
import VideoConsultationScreen from "./components/screens/VideoConsultationScreen";
import MedicalRecordsScreen from "./components/screens/MedicalRecordsScreen";
import PrescriptionsScreen from "./components/screens/PrescriptionsScreen";
import ConsultationSummariesScreen from "./components/screens/ConsultationSummariesScreen";
import FollowUpCareScreen from "./components/screens/FollowUpCareScreen";
import PaymentsScreen from "./components/screens/PaymentsScreen";
import NotificationsScreen from "./components/screens/NotificationsScreen";
import SettingsScreen from "./components/screens/SettingsScreen";
import ProfileScreen from "./components/screens/ProfileScreen";
import ConsentScreen from "./components/screens/ConsentScreen";
import SupportScreen from "./components/screens/SupportScreen";
import MyInsuranceScreen from "./components/screens/MyInsuranceScreen";
import DoctorDashboardScreen from "./components/screens/DoctorDashboardScreen";
import DoctorRegistrationScreen from "./components/auth/DoctorRegistrationScreen";
import DoctorVerifyEmailScreen from "./components/auth/DoctorVerifyEmailScreen";
import DoctorPendingApprovalScreen from "./components/auth/DoctorPendingApprovalScreen";
import DoctorAppointmentsScreen from "./components/screens/DoctorAppointmentsScreen";
import DoctorPatientsScreen from "./components/screens/DoctorPatientsScreen";
import DoctorAvailabilityScreen from "./components/screens/DoctorAvailabilityScreen";
import DoctorSettingsScreen from "./components/screens/DoctorSettingsScreen";
import DoctorConsultationScreen from "./components/screens/DoctorConsultationScreen";
import DoctorNotificationsScreen from "./components/screens/DoctorNotificationsScreen";
import ClinicAdminDashboard from "./components/admin/ClinicAdminDashboard";
import SupportDashboardScreen from "./components/support/SupportDashboardScreen";
import RefundApprovalDashboard from "./components/support/RefundApprovalDashboard";
import SecOpsDashboardScreen from "./components/secops/SecOpsDashboardScreen";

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
  "/clinic/secops": "clinic-secops",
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

export default function App() {
  const { pathname } = useLocation();
  if (pathname === "/mobile-consultation") return <MobileConsultationRoom />;
  return (
    <Suspense fallback={null}>
      <AppContent />
    </Suspense>
  );
}

function AppContent() {
  const navigate = useNavigate();
  const location = useLocation();
  const [activeTab, setActiveTab] = useState(() => tabFromLocation());
  const [navParams, setNavParams] = useState(null);
  const [authenticated, setAuthenticated] = useState(false);
  const [checkingAuth, setCheckingAuth] = useState(true);
  const [entryMode, setEntryMode] = useState(() => entryModeFromLocation());
  const [patient, setPatient] = useState(null);
  const [registeredDoctorEmail, setRegisteredDoctorEmail] = useState("");

  const authCheckInFlightRef = useRef(false);
  const lastForbiddenRefreshRef = useRef(0);

  const refreshUser = useCallback(async () => {
    try {
      const controller = new AbortController();
      const timeoutId = setTimeout(() => controller.abort(), 10000);
      const result = await authApi
        .me({ signal: controller.signal })
        .finally(() => clearTimeout(timeoutId));
      if (result?.authenticated) {
        setAuthenticated(true);
        let userState = { ...result };
        if (result.role === "patient") {
          try {
            const profile = await patientApi.getProfile();
            if (profile) {
              userState = {
                ...userState,
                ...profile,
                avatar_url: profile.avatar_url || result.avatar_url,
                full_name: profile.full_name || result.full_name,
              };
            }
          } catch {
            // fallback to authApi.me result
          }
        }
        setPatient(userState);
        return userState;
      } else {
        setAuthenticated(false);
        setPatient(null);
        return null;
      }
    } catch {
      setAuthenticated(false);
      setPatient(null);
      return null;
    } finally {
      setCheckingAuth(false);
    }
  }, []);

  useEffect(() => {
    refreshUser();
  }, [refreshUser]);

  useEffect(() => {
    if (!authenticated) return undefined;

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
      // Re-sync session role once if a patient endpoint rejects with 403
      // (e.g. session cookie switched to a non-patient account in another tab).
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
          } else if (user.role === "clinic_admin" || user.role === "platform_admin" || user.role === "admin") {
            navigate("/clinic/overview", { replace: true });
          } else if (user.role === "doctor") {
            navigate("/doctor/dashboard", { replace: true });
          } else if (
            user.role === "support" ||
            user.role === "support_supervisor"
          ) {
            navigate("/support", { replace: true });
          } else if (user.role === "secops" || user.role === "security_ops") {
            navigate("/secops", { replace: true });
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
  }, [authenticated, patient?.role, navigate, refreshUser]);

  if (checkingAuth) {
    return (
      <div className="flex h-screen items-center justify-center bg-[#F0F5F7]">
        <div className="flex flex-col items-center space-y-4">
          <div className="h-10 w-10 animate-spin rounded-full border-4 border-[#295255] border-t-transparent" />
          <p className="text-sm font-medium text-[#577877]">Loading Kaizen Care...</p>
        </div>
      </div>
    );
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
          refreshUser().then((res) => {
            if (!res?.authenticated) {
              setAuthenticated(false);
              setPatient(null);
              navigate("/login", { replace: true });
            } else if (res.role === "clinic_admin" || res.role === "platform_admin" || res.role === "admin") {
              navigate("/clinic/overview", { replace: true });
            } else if (
              res.role === "support" ||
              res.role === "support_supervisor"
            ) {
              navigate("/support", { replace: true });
            } else if (res.role === "secops" || res.role === "security_ops") {
              navigate("/secops", { replace: true });
            } else if (res.role === "doctor") {
              navigate("/doctor/dashboard", { replace: true });
            } else {
              setActiveTab("dashboard");
              navigate("/dashboard", { replace: true });
            }
          });
        }}
      />
    );
  }

  const signOut = async () => {
    await authApi.logout().catch(() => {});
    setAuthenticated(false);
    setPatient(null);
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

  const renderScreen = () => {
    if (
      patient?.role === "secops" ||
      patient?.role === "security_ops" ||
      routedTab === "secops"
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
            onUserUpdate={(updates) =>
              setPatient((prev) => (prev ? { ...prev, ...updates } : prev))
            }
          />
        );
      case "consent":
        return <ConsentScreen onNavigate={handleNavigate} />;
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
