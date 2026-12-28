/**
 * Centralized role-to-workspace mapping and route authorization guards.
 * Prevents unauthorized cross-role route access and ensures fail-closed behavior.
 */

export function getWorkspacePathForRole(role) {
  const r = String(role || "").trim().toLowerCase();
  switch (r) {
    case "platform_admin":
    case "clinic_admin":
    case "admin":
      return "/clinic/overview";
    case "doctor":
      return "/doctor/dashboard";
    case "support":
    case "support_supervisor":
      return "/support";
    case "secops":
    case "security_ops":
    case "security_operations":
      return "/secops";
    case "refund_supervisor":
    case "supervisor":
    case "finance":
      return "/refund-approval";
    case "platform_support":
      return "/restricted";
    case "patient":
      return "/dashboard";
    default:
      return "/login";
  }
}

export function isAuthorizedRouteForRole(role, pathname) {
  const r = String(role || "").trim().toLowerCase();
  const path = String(pathname || "").toLowerCase();

  if (!r) return false;

  if (r === "platform_admin" || r === "clinic_admin" || r === "admin") {
    if (path === "/clinic/secops" || path.startsWith("/clinic/secops/")) {
      return false;
    }
    if (
      path.startsWith("/clinic/") ||
      path === "/clinic" ||
      path === "/about-us" ||
      path === "/contact" ||
      path === "/find-doctors"
    ) {
      return true;
    }
    return false;
  }

  if (r === "doctor") {
    if (
      path.startsWith("/doctor/") ||
      path === "/doctor" ||
      path === "/about-us" ||
      path === "/contact" ||
      path === "/find-doctors"
    ) {
      return true;
    }
    return false;
  }

  if (r === "support" || r === "support_supervisor") {
    return path.startsWith("/support");
  }

  if (r === "secops" || r === "security_ops" || r === "security_operations") {
    return path.startsWith("/secops");
  }

  if (r === "refund_supervisor" || r === "supervisor" || r === "finance") {
    return path.startsWith("/refund-approval");
  }

  if (r === "platform_support") {
    return path === "/restricted";
  }

  if (r === "patient") {
    if (
      path.startsWith("/doctor/") ||
      path.startsWith("/clinic/") ||
      path.startsWith("/secops") ||
      path.startsWith("/refund-approval")
    ) {
      return false;
    }
    return true;
  }

  return false;
}
