export function sanitizeApiUrl(rawUrl) {
  if (!rawUrl) return "";
  let url = String(rawUrl).trim();
  if (url.includes("=")) {
    const parts = url.split("=");
    url = parts[parts.length - 1].trim();
  }
  return url.replace(/\/+$/, "");
}

export const API_BASE_URL =
  sanitizeApiUrl(import.meta.env.VITE_API_BASE_URL) ||
  sanitizeApiUrl(import.meta.env.VITE_API_URL) ||
  "http://localhost:8000";

export function resolveAvatarUrl(rawUrl) {
  if (!rawUrl) return "";
  const url = String(rawUrl).trim();
  if (!url) return "";
  // Skip disabled Cloudinary cloud URLs so browsers do not issue guaranteed 401 requests.
  if (/^https?:\/\/res\.cloudinary\.com\/dujdjt4l7\//i.test(url)) return "";
  if (url.startsWith("/")) return `${API_BASE_URL}${url}`;
  return url;
}

const inFlightGetRequests = new Map();
const inFlightConsultationJoins = new Map();
const staticApiCache = new Map();
let cacheEpoch = 0;
const DEFAULT_REQUEST_TIMEOUT_MS = 15000;
const TRANSIENT_RETRY_STATUSES = new Set([502, 503, 504]);

export function clearClientApiCache() {
  cacheEpoch += 1;
  inFlightGetRequests.clear();
  inFlightConsultationJoins.clear();
  staticApiCache.clear();
}

function dedupeConsultationJoin(key, fetcher) {
  if (inFlightConsultationJoins.has(key)) {
    return inFlightConsultationJoins.get(key);
  }
  const startEpoch = cacheEpoch;
  const promise = Promise.resolve()
    .then(fetcher)
    .finally(() => {
      if (inFlightConsultationJoins.get(key) === promise) {
        inFlightConsultationJoins.delete(key);
      }
    });
  if (startEpoch === cacheEpoch) {
    inFlightConsultationJoins.set(key, promise);
  }
  return promise;
}

export function invalidateClientCachePrefix(prefix) {
  for (const key of staticApiCache.keys()) {
    if (key.startsWith(prefix)) {
      staticApiCache.delete(key);
    }
  }
}

export async function cachedGet(path, ttlMs = 60000, options = {}) {
  const normalizedPath = path.startsWith("/") ? path : `/${path}`;
  const cached = staticApiCache.get(normalizedPath);
  if (cached && cached.expiresAt > Date.now()) {
    return cached.value;
  }
  const startEpoch = cacheEpoch;
  const value = await apiRequest(normalizedPath, options);
  if (startEpoch === cacheEpoch) {
    staticApiCache.set(normalizedPath, {
      expiresAt: Date.now() + ttlMs,
      value,
    });
  }
  return value;
}

async function fetchWithTimeout(url, fetchOptions, timeoutMs, externalSignal) {
  const controller = new AbortController();
  let timedOut = false;
  let onExternalAbort = null;
  if (externalSignal) {
    if (externalSignal.aborted) {
      controller.abort(externalSignal.reason);
    } else {
      onExternalAbort = () => controller.abort(externalSignal.reason);
      externalSignal.addEventListener("abort", onExternalAbort, { once: true });
    }
  }
  const timeoutId = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);
  try {
    return await fetch(url, { ...fetchOptions, signal: controller.signal });
  } catch (err) {
    if (timedOut) {
      const timeoutErr = new Error("Request timed out. Please try again.");
      timeoutErr.name = "TimeoutError";
      timeoutErr.status = 408;
      throw timeoutErr;
    }
    throw err;
  } finally {
    clearTimeout(timeoutId);
    if (externalSignal && onExternalAbort) {
      externalSignal.removeEventListener("abort", onExternalAbort);
    }
  }
}

export async function apiRequest(path, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  const isGet = method === "GET" && !options.body;
  const normalizedPath = path.startsWith("/") ? path : `/${path}`;

  if (isGet && !options.signal && inFlightGetRequests.has(normalizedPath)) {
    return inFlightGetRequests.get(normalizedPath);
  }

  const requestPromise = (async () => {
    const headers =
      options.body instanceof FormData
        ? { ...(options.headers || {}) }
        : { "Content-Type": "application/json", ...(options.headers || {}) };
    const url = `${API_BASE_URL}${normalizedPath}`;
    const timeoutMs = options.timeoutMs || DEFAULT_REQUEST_TIMEOUT_MS;
    const maxAttempts = isGet && !options.noRetry ? 2 : 1;

    let response;
    let lastError;
    for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
      try {
        response = await fetchWithTimeout(
          url,
          {
            ...options,
            credentials: "include",
            headers,
          },
          timeoutMs,
          options.signal,
        );
        if (
          isGet &&
          attempt + 1 < maxAttempts &&
          TRANSIENT_RETRY_STATUSES.has(response.status)
        ) {
          await new Promise((r) => setTimeout(r, 300 * 2 ** attempt));
          continue;
        }
        break;
      } catch (err) {
        lastError = err;
        const isCallerAbort = Boolean(options.signal?.aborted);
        const isRetryableNetwork =
          isGet &&
          !isCallerAbort &&
          attempt + 1 < maxAttempts &&
          (err?.name === "TypeError" || err?.name === "TimeoutError");
        if (isRetryableNetwork) {
          await new Promise((r) => setTimeout(r, 300 * 2 ** attempt));
          continue;
        }
        throw err;
      }
    }
    if (!response) throw lastError || new Error("Network request failed");

    const contentType = (
      response.headers.get("content-type") || ""
    ).toLowerCase();
    if (contentType.includes("text/html")) {
      throw new Error(
        `API returned HTML instead of JSON from ${url}. Check VITE_API_BASE_URL (currently "${API_BASE_URL}") and verify that your FastAPI backend service is running and accessible.`,
      );
    }

  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    const raw = detail.detail ?? detail.message ?? detail.error;
    const message = Array.isArray(raw)
      ? raw
          .map((item) => {
            const location = Array.isArray(item.loc)
              ? item.loc.filter((part) => part !== "body").join(".")
              : "";
            return location
              ? `${location}: ${item.msg || "Invalid value"}`
              : item.msg || "Invalid value";
          })
          .join(" ")
      : typeof raw === "object" && raw !== null
        ? raw.message || JSON.stringify(raw)
        : raw;
    const err = new Error(message || `Request failed (${response.status})`);
    err.status = response.status;
    err.path = normalizedPath;
    const isPublicAuthPath =
      /^\/auth\/(login|register|verify-email|resend-verification|recovery|reset-password|logout|me)(\/|$)/.test(
        normalizedPath,
      );
    if (typeof window !== "undefined") {
      if (response.status === 401 && !isPublicAuthPath) {
        window.dispatchEvent(
          new CustomEvent("auth:unauthorized", {
            detail: { path: normalizedPath, status: 401 },
          }),
        );
      } else if (response.status === 403 && !isPublicAuthPath) {
        window.dispatchEvent(
          new CustomEvent("auth:forbidden", {
            detail: { path: normalizedPath, status: 403 },
          }),
        );
      }
    }
    throw err;
  }
  if (response.status === 204) return null;
  if (
    !contentType.includes("application/json") &&
    !contentType.includes("+json")
  ) {
    throw new Error(
      `API returned an unexpected response (HTTP ${response.status}, ${contentType || "unknown content type"}) for ${response.url || url}. Check VITE_API_BASE_URL and that the FastAPI backend is running; the request may be reaching the frontend HTML server instead.`,
    );
  }
  try {
    return await response.json();
  } catch {
    throw new Error(
      `API returned invalid JSON (HTTP ${response.status}) for ${response.url || url}.`,
    );
  }
  })();

  if (isGet && !options.signal) {
    inFlightGetRequests.set(normalizedPath, requestPromise);
    requestPromise.finally(() => {
      if (inFlightGetRequests.get(normalizedPath) === requestPromise) {
        inFlightGetRequests.delete(normalizedPath);
      }
    });
  }

  return requestPromise;
}

export const patientApi = {
  bookingOptions: () => cachedGet("/api/v1/patient/booking-options", 120000),
  profile: () => cachedGet("/patient/profile", 15000),
  getProfile: () => cachedGet("/patient/profile", 15000),
  downloadPrescription: async (id) => {
    const response = await fetch(
      `${API_BASE_URL}/patient/clinical-outputs/prescriptions/${id}/download`,
      { credentials: "include" },
    );
    if (!response.ok) throw new Error("Unable to download this prescription.");
    return response.blob();
  },
  getEmergencyCard: () => apiRequest("/patient/emergency-card"),
  getHealthTimeline: () => apiRequest("/patient/health-timeline"),
  getGranularConsents: () => apiRequest("/patient/consents/granular-ledger"),
  createGranularConsent: (payload) =>
    apiRequest("/patient/consents/granular-ledger", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  revokeGranularConsent: (id, payload) =>
    apiRequest(`/patient/consents/granular-ledger/${id}/revoke`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updateProfile: async (profile) => {
    const res = await apiRequest("/patient/profile", {
      method: "PATCH",
      body: JSON.stringify(profile),
    });
    invalidateClientCachePrefix("/patient/profile");
    return res;
  },
  uploadPhoto: async (file) => {
    const formData = new FormData();
    formData.append("file", file);
    const res = await apiRequest("/patient/profile/photo", {
      method: "POST",
      body: formData,
    });
    invalidateClientCachePrefix("/patient/profile");
    return res;
  },
  getIntake: () => apiRequest("/patient/intake"),
  submitIntake: async (intake) => {
    const res = await apiRequest("/patient/intake", {
      method: "POST",
      body: JSON.stringify(intake),
    });
    invalidateClientCachePrefix("/patient/profile");
    return res;
  },
  consents: () => apiRequest("/patient/consents"),
  consentDocuments: () => apiRequest("/patient/consents/documents"),
  consentHistory: () => apiRequest("/patient/consents/history"),
  grantConsent: (consent) =>
    apiRequest("/patient/consents", {
      method: "POST",
      body: JSON.stringify(consent),
    }),
  withdrawConsent: (id) =>
    apiRequest(`/patient/consents/${id}/withdraw`, { method: "POST" }),
  doctors: (specialty, language) =>
    cachedGet(
      `/api/v1/patient/doctors?${new URLSearchParams({ ...(specialty ? { specialty } : {}), ...(language ? { language } : {}) })}`,
      60000,
    ),
  availabilitySummary: () =>
    cachedGet("/api/v1/patient/doctors/availability-summary", 30000),
  availability: (doctorId) =>
    apiRequest(`/patient/doctors/${doctorId}/availability`),
  doctorAvailability: (doctorId) =>
    apiRequest(`/patient/doctors/${doctorId}/availability`),
  pricing: (doctorId, appointmentType) =>
    apiRequest(
      `/api/v1/patient/doctors/${doctorId}/pricing?${new URLSearchParams({ appointment_type: appointmentType })}`,
    ),
  createProfile: (profile) =>
    apiRequest("/patient/profile", {
      method: "POST",
      body: JSON.stringify(profile),
    }),
  bookAppointment: (appointment) =>
    apiRequest("/patient/appointments", {
      method: "POST",
      headers: { "Idempotency-Key": crypto.randomUUID() },
      body: JSON.stringify(appointment),
    }),
  createOrder: (payload) =>
    apiRequest("/patient/payments/create-order", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  verifyPayment: (payload) =>
    apiRequest("/patient/payments/verify", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  appointments: () => apiRequest("/patient/appointments"),
  cancelAppointment: (id, payload = {}) =>
    apiRequest(`/patient/appointments/${id}/cancel`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  rescheduleAppointment: (id, payload) =>
    apiRequest(`/patient/appointments/${id}/reschedule`, {
      method: "POST",
      body: JSON.stringify(
        typeof payload === "object" ? payload : { starts_at: payload },
      ),
    }),
  getFamilyMembers: () => apiRequest("/patient/family-members"),
  createFamilyMember: (payload) =>
    apiRequest("/patient/family-members", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  deleteFamilyMember: (memberId) =>
    apiRequest(`/patient/family-members/${memberId}`, {
      method: "DELETE",
    }),
  getFollowUpThread: (appointmentId) =>
    apiRequest(`/patient/appointments/${appointmentId}/follow-up`),
  sendFollowUpMessage: (appointmentId, message) =>
    apiRequest(`/patient/appointments/${appointmentId}/follow-up`, {
      method: "POST",
      body: JSON.stringify({ message }),
    }),
  requestUrgentCare: (payload) =>
    apiRequest("/patient/urgent-care/request", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getUrgentCareStatus: () => apiRequest("/patient/urgent-care/status"),
  cancelUrgentCare: (ticketId) =>
    apiRequest(`/patient/urgent-care/${ticketId}/cancel`, { method: "POST" }),
  // Phase 4 (F-10): 3D Pain & Symptom Visualizer
  getPainMap: (appointmentId) =>
    apiRequest(`/patient/appointments/${appointmentId}/pain-map`),
  savePainMap: (appointmentId, payload) =>
    apiRequest(`/patient/appointments/${appointmentId}/pain-map`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  // Phase 4 (F-11): Collaborative In-Call Teleconsent
  getActiveTeleconsent: (appointmentId) =>
    apiRequest(`/patient/consultations/${appointmentId}/teleconsent/active`),
  signTeleconsent: (appointmentId, payload) =>
    apiRequest(`/patient/consultations/${appointmentId}/teleconsent/sign`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
};

export const doctorApi = {
  verifyLicensePrecheck: (payload) =>
    apiRequest("/doctor/verify-license-precheck", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  medicalCouncils: () => cachedGet("/doctor/medical-councils", 120000),
  register: (payload) => {
    const hasFile = Object.values(payload || {}).some((v) => v instanceof File);
    if (hasFile) {
      const form = new FormData();
      Object.entries(payload).forEach(([key, value]) => {
        if (value instanceof File) form.append(key, value);
        else if (Array.isArray(value)) form.append(key, value.join(","));
        else if (value !== undefined && value !== null)
          form.append(key, String(value));
      });
      return apiRequest("/doctor/register", { method: "POST", body: form });
    }
    return apiRequest("/doctor/register", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  documents: (doctorId) => apiRequest(`/doctor/${doctorId}/documents`),
  downloadDocument: async (doctorId, documentType, inline = false) => {
    const response = await fetch(
      `${API_BASE_URL}/doctor/${doctorId}/documents/${documentType}/download${inline ? "?inline=true" : ""}`,
      { credentials: "include" },
    );
    if (!response.ok) {
      const errJson = await response.json().catch(() => ({}));
      throw new Error(errJson.detail || "Document content is unavailable.");
    }
    return response.blob();
  },
  uploadDocument: (doctorId, documentType, file) => {
    const form = new FormData();
    form.append("file", file);
    return apiRequest(`/doctor/${doctorId}/documents/${documentType}`, {
      method: "POST",
      body: form,
    });
  },
  dashboard: () => apiRequest("/doctor/dashboard"),
  notifications: () => apiRequest("/doctor/notifications"),
  markNotificationRead: (id) =>
    apiRequest(`/doctor/notifications/${id}/read`, { method: "POST" }),
  markAllNotificationsRead: () =>
    apiRequest("/doctor/notifications/read-all", { method: "POST" }),
  appointments: () => apiRequest("/doctor/appointments"),
  availability: (params) => {
    if (!params) return apiRequest("/doctor/availability");
    const qs = new URLSearchParams();
    if (params.status) qs.set("status", params.status);
    if (params.page != null) qs.set("page", String(params.page));
    if (params.page_size != null) qs.set("page_size", String(params.page_size));
    if (params.include_meta != null)
      qs.set("include_meta", String(Boolean(params.include_meta)));
    const query = qs.toString();
    return apiRequest(
      query ? `/doctor/availability?${query}` : "/doctor/availability",
    );
  },
  createAvailability: (slot) =>
    apiRequest("/doctor/availability", {
      method: "POST",
      body: JSON.stringify(slot),
    }),
  deleteAvailability: (slotId) =>
    apiRequest(`/doctor/availability/${slotId}`, {
      method: "DELETE",
    }),
  previewRecurringAvailability: (payload) =>
    apiRequest("/doctor/availability/recurring/preview", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  createRecurringAvailability: (payload) =>
    apiRequest("/doctor/availability/recurring", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  payouts: () => apiRequest("/doctor/payouts"),
  saveNote: (appointmentId, content_reference) =>
    apiRequest(`/doctor/appointments/${appointmentId}/notes`, {
      method: "POST",
      body: JSON.stringify({ content_reference }),
    }),
  notes: (appointmentId) =>
    apiRequest(`/doctor/appointments/${appointmentId}/notes`),
  updateNote: (noteId, content_reference) =>
    apiRequest(`/doctor/notes/${noteId}`, {
      method: "PATCH",
      body: JSON.stringify({ content_reference }),
    }),
  patients: () => apiRequest("/doctor/patients"),
  patientDetail: (patientId) => apiRequest(`/doctor/patients/${patientId}`),
  finalizeNote: (appointmentId, noteId, payload = {}) =>
    apiRequest(
      `/doctor/appointments/${appointmentId}/notes/${noteId}/finalize`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    ),
  joinConsultation: (appointmentId) =>
    dedupeConsultationJoin(`doctor:${appointmentId}`, () =>
      apiRequest(`/doctor/consultations/${appointmentId}/join`, {
        method: "POST",
      }),
    ),
  amendments: (noteId) => apiRequest(`/doctor/notes/${noteId}/amendments`),
  amendNote: (noteId, content_reference, reason = "") =>
    apiRequest(`/doctor/notes/${noteId}/amend`, {
      method: "POST",
      body: JSON.stringify({ content_reference, reason }),
    }),
  enrollMfa: () => apiRequest("/doctor/mfa/enroll", { method: "POST" }),
  cancelMfaEnrollment: () =>
    apiRequest("/doctor/mfa/enroll/cancel", { method: "POST" }),
  verifyMfa: (code) =>
    apiRequest("/doctor/mfa/verify", {
      method: "POST",
      body: JSON.stringify({ code }),
    }),
  publishPrescription: (payload) =>
    apiRequest("/clinician/clinical-outputs/prescriptions", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  checkDrugSafety: (payload) =>
    apiRequest("/clinician/clinical-outputs/check-drug-safety", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getFollowUpThread: (appointmentId) =>
    apiRequest(`/doctor/appointments/${appointmentId}/follow-up`),
  sendFollowUpMessage: (appointmentId, message) =>
    apiRequest(`/doctor/appointments/${appointmentId}/follow-up`, {
      method: "POST",
      body: JSON.stringify({ message }),
    }),
  toggleUrgentCareDuty: (active) =>
    apiRequest("/doctor/urgent-care/toggle", {
      method: "POST",
      body: JSON.stringify({ active }),
    }),
  getUrgentCareQueue: () => apiRequest("/doctor/urgent-care/queue"),
  claimUrgentCareTicket: (ticketId) =>
    apiRequest(`/doctor/urgent-care/${ticketId}/claim`, { method: "POST" }),
  getPerformanceTier: () => apiRequest("/doctor/payouts/performance-tier"),
  inviteBoardSpecialist: (appointmentId, payload) =>
    apiRequest(`/doctor/consultations/${appointmentId}/invite-specialist`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getBoardMembers: (appointmentId) =>
    apiRequest(`/doctor/consultations/${appointmentId}/board-members`),
  addBoardNote: (appointmentId, payload) =>
    apiRequest(`/doctor/consultations/${appointmentId}/board-notes`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getBoardNotes: (appointmentId) =>
    apiRequest(`/doctor/consultations/${appointmentId}/board-notes`),
  // Phase 4 (F-10 & F-11): 3D Pain Map & Teleconsent
  getPainMap: (appointmentId) =>
    apiRequest(`/doctor/consultations/${appointmentId}/pain-map`),
  annotatePainMap: (appointmentId, payload) =>
    apiRequest(`/doctor/consultations/${appointmentId}/pain-map`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  requestTeleconsent: (appointmentId, payload) =>
    apiRequest(`/doctor/consultations/${appointmentId}/teleconsent/request`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getTeleconsentStatus: (appointmentId) =>
    apiRequest(`/doctor/consultations/${appointmentId}/teleconsent/status`),
};

export const authApi = {
  register: (payload) =>
    apiRequest("/auth/register", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  verifyEmail: (email, code) =>
    apiRequest("/auth/verify-email", {
      method: "POST",
      body: JSON.stringify({ email, code }),
    }),
  resendVerification: (email) =>
    apiRequest("/auth/resend-verification", {
      method: "POST",
      body: JSON.stringify({ email }),
    }),
  login: async (payload) => {
    clearClientApiCache();
    return apiRequest("/auth/login", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  logout: async () => {
    clearClientApiCache();
    return apiRequest("/auth/logout", { method: "POST" });
  },
  me: (options) => apiRequest("/auth/me", options),
  requestRecovery: (email) =>
    apiRequest("/auth/recovery", {
      method: "POST",
      body: JSON.stringify({ email }),
    }),
  resetPassword: (payload) =>
    apiRequest("/auth/recovery/reset", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  changePassword: (payload) =>
    apiRequest("/auth/change-password", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
};

export const settingsApi = {
  get: () => apiRequest("/patient/settings"),
  update: (payload) =>
    apiRequest("/patient/settings", {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  changePassword: (payload) =>
    apiRequest("/patient/settings/password", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  sessions: () => apiRequest("/patient/settings/sessions"),
  revokeSession: (id) =>
    apiRequest(`/patient/settings/sessions/${id}/revoke`, { method: "POST" }),
  requestExport: () =>
    apiRequest("/patient/settings/export", { method: "POST" }),
  requestDeletion: () =>
    apiRequest("/patient/settings/deletion-request", { method: "POST" }),
};

export const paymentApi = {
  list: () => apiRequest("/patient/payments"),
  getReceipt: (id) => apiRequest(`/patient/payments/${id}`),
  downloadReceipt: async (id) => {
    const response = await fetch(
      `${API_BASE_URL}/patient/payments/${id}/download`,
      {
        credentials: "include",
      },
    );
    if (!response.ok) throw new Error("Unable to download payment receipt.");
    return response.blob();
  },
  initiate: (appointmentId) =>
    apiRequest("/patient/payments/initiate", {
      method: "POST",
      headers: { "Idempotency-Key": crypto.randomUUID() },
      body: JSON.stringify({ appointment_id: appointmentId }),
    }),
  verify: (
    paymentId,
    providerTransactionId,
    razorpayOrderId = null,
    razorpaySignature = null,
  ) =>
    apiRequest(`/patient/payments/${paymentId}/verify`, {
      method: "POST",
      body: JSON.stringify({
        provider_transaction_id: providerTransactionId,
        ...(razorpayOrderId ? { razorpay_order_id: razorpayOrderId } : {}),
        ...(razorpaySignature ? { razorpay_signature: razorpaySignature } : {}),
      }),
    }),
  refund: (paymentId) =>
    apiRequest(`/patient/payments/${paymentId}/refund`, {
      method: "POST",
      headers: { "Idempotency-Key": crypto.randomUUID() },
    }),
};

export const notificationApi = {
  list: () => apiRequest("/patient/notifications"),
  unreadCount: () => apiRequest("/patient/notifications/unread-count"),
  markRead: (id) =>
    apiRequest(`/patient/notifications/${id}/read`, { method: "POST" }),
  markAllRead: () =>
    apiRequest("/patient/notifications/read-all", { method: "POST" }),
  retry: (id) =>
    apiRequest(`/patient/notifications/${id}/retry`, { method: "POST" }),
};

export const adminNotificationApi = {
  list: (params) => {
    const q = new URLSearchParams();
    if (params?.unread_only) q.append("unread_only", "true");
    if (params?.limit) q.append("limit", params.limit);
    const qs = q.toString() ? `?${q.toString()}` : "";
    return apiRequest(`/clinic-admin/notifications${qs}`);
  },
  unreadCount: () => apiRequest("/clinic-admin/notifications/unread-count"),
  markRead: (id) =>
    apiRequest(`/clinic-admin/notifications/${id}/read`, { method: "POST" }),
  markAllRead: () =>
    apiRequest("/clinic-admin/notifications/read-all", { method: "POST" }),
  retry: (id) =>
    apiRequest(`/clinic-admin/notifications/${id}/retry`, { method: "POST" }),
  getConfig: () => apiRequest("/clinic-admin/notifications/config"),
  updateConfig: (data) =>
    apiRequest("/clinic-admin/notifications/config", {
      method: "PUT",
      body: JSON.stringify(data),
    }),
  checkExpiringPolicies: () =>
    apiRequest("/clinic-admin/notifications/check-expiring-policies", {
      method: "POST",
    }),
  checkPendingClaims: () =>
    apiRequest("/clinic-admin/notifications/check-pending-claims", {
      method: "POST",
    }),
};

export const consultationApi = {
  config: () => apiRequest("/patient/consultations/config"),
  join: (id) =>
    dedupeConsultationJoin(`patient:${id}`, () =>
      apiRequest(`/patient/consultations/${id}/join`, { method: "POST" }),
    ),
  status: (id) => apiRequest(`/patient/consultations/${id}/status`),
  connected: (id) =>
    apiRequest(`/patient/consultations/${id}/connected`, { method: "POST" }),
  disconnected: (id) =>
    apiRequest(`/patient/consultations/${id}/disconnected`, { method: "POST" }),
  complete: (id) =>
    apiRequest(`/patient/consultations/${id}/complete`, { method: "POST" }),
  // Reports only what the browser actually observed (permission outcome or
  // RTCPeerConnection.connectionState). Server records time and source.
  reportDiagnostic: (appointmentId, payload) =>
    apiRequest(
      `/patient/consultations/${encodeURIComponent(appointmentId)}/client-diagnostics`,
      { method: "POST", body: JSON.stringify(payload) },
    ),
};

export const recordsApi = {
  list: () => apiRequest("/patient/documents"),
  upload: (file, category) => {
    const body = new FormData();
    body.append("file", file);
    body.append("category", category);
    return apiRequest("/patient/documents", {
      method: "POST",
      headers: {},
      body,
    });
  },
  access: (id) => apiRequest(`/patient/documents/${id}/access`),
  remove: (id) => apiRequest(`/patient/documents/${id}`, { method: "DELETE" }),
  download: async (id) => {
    const headers = {};
    const response = await fetch(
      `${API_BASE_URL}/patient/documents/${id}/download`,
      { credentials: "include", headers },
    );
    if (!response.ok) throw new Error("Unable to download this record.");
    return response.blob();
  },
};

export const clinicalApi = {
  summaries: () => apiRequest("/patient/clinical-outputs/summaries"),
  downloadSummary: async (id) => {
    const response = await fetch(
      `${API_BASE_URL}/patient/clinical-outputs/summaries/${id}/download`,
      { credentials: "include" },
    );
    if (!response.ok)
      throw new Error("Unable to download this consultation summary.");
    return response.blob();
  },
  prescriptions: () => apiRequest("/patient/clinical-outputs/prescriptions"),
  downloadPrescription: async (id) => {
    const response = await fetch(
      `${API_BASE_URL}/patient/clinical-outputs/prescriptions/${id}/download`,
      { credentials: "include" },
    );
    if (!response.ok) throw new Error("Unable to download this prescription.");
    return response.blob();
  },
  getGenericSubstitutes: (prescriptionId) =>
    apiRequest(
      `/patient/clinical-outputs/prescriptions/${prescriptionId}/generic-substitutes`,
    ),
  orderPharmacy: (prescriptionId, payload) =>
    apiRequest(
      `/patient/clinical-outputs/prescriptions/${prescriptionId}/order-pharmacy`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    ),
  pharmacyOrders: () => apiRequest("/patient/clinical-outputs/pharmacy-orders"),
  verifySignature: (prescriptionId) =>
    apiRequest(
      `/patient/clinical-outputs/prescriptions/${prescriptionId}/verify-signature`,
    ),
  checkDrugSafety: (payload) =>
    apiRequest("/clinician/clinical-outputs/check-drug-safety", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
};

export const abdmApi = {
  generateOtp: (payload) =>
    apiRequest("/patient/abdm/abha/generate-otp", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  verifyOtp: (payload) =>
    apiRequest("/patient/abdm/abha/verify-otp", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  profile: () => apiRequest("/patient/abdm/abha/profile"),
  unlink: () =>
    apiRequest("/patient/abdm/abha/unlink", {
      method: "DELETE",
    }),
  consents: () => apiRequest("/patient/abdm/consents"),
  revokeConsent: (consentId) =>
    apiRequest(`/patient/abdm/consents/${consentId}/revoke`, {
      method: "POST",
    }),
};

export const supportApi = {
  followUp: () => apiRequest("/patient/follow-up"),
  updateFollowUpStatus: (planId, status) =>
    apiRequest(`/patient/follow-up/${planId}`, {
      method: "PATCH",
      body: JSON.stringify({ status }),
    }),
  bpReadings: () => apiRequest("/patient/vitals/blood-pressure"),
  saveBpReading: (payload) =>
    apiRequest("/patient/vitals/blood-pressure", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  tickets: () => apiRequest("/patient/support/tickets"),
  createTicket: (payload) =>
    apiRequest("/patient/support/tickets", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
};

export const portalSupportApi = {
  tickets: (...args) => {
    if (args.length > 0 && typeof args[0] === "string") {
      const [status = "", priority = "", q = ""] = args;
      const urlParams = new URLSearchParams();
      if (status) urlParams.set("status", status);
      if (priority) urlParams.set("priority", priority);
      if (q) urlParams.set("q", q);
      const qs = urlParams.toString();
      return apiRequest(`/api/v1/support-access/tickets${qs ? `?${qs}` : ""}`);
    }
    const params = args[0] || {};
    const urlParams = new URLSearchParams();
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== "") {
        urlParams.append(k, String(v));
      }
    });
    const qs = urlParams.toString();
    return apiRequest(`/api/v1/support-access/tickets${qs ? `?${qs}` : ""}`);
  },
  checkRelatedTickets: (params = {}) => {
    const urlParams = new URLSearchParams();
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== "") {
        urlParams.append(k, String(v));
      }
    });
    const qs = urlParams.toString();
    return apiRequest(`/api/v1/support-access/tickets/check-related${qs ? `?${qs}` : ""}`);
  },
  searchKnowledgeBase: (params = {}) => {
    const urlParams = new URLSearchParams();
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== "") {
        urlParams.append(k, String(v));
      }
    });
    const qs = urlParams.toString();
    return cachedGet(
      `/api/v1/support-access/knowledge-base/articles${qs ? `?${qs}` : ""}`,
      60000,
    );
  },
  getKnowledgeBaseArticle: (id) =>
    cachedGet(`/api/v1/support-access/knowledge-base/articles/${id}`, 60000),
  submitArticleFeedback: (id, payload) =>
    apiRequest(`/api/v1/support-access/knowledge-base/articles/${id}/feedback`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getArticleRecommendations: (payload) =>
    apiRequest("/api/v1/support-access/knowledge-base/recommendations", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getPublicDisruptions: (params = {}) => {
    const urlParams = new URLSearchParams();
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== "") urlParams.append(k, String(v));
    });
    const qs = urlParams.toString();
    return cachedGet(
      `/api/v1/support-access/public-disruptions${qs ? `?${qs}` : ""}`,
      30000,
    );
  },
  createTicket: (payload) =>
    apiRequest("/api/v1/support-access/tickets", {
      method: "POST",
      body: JSON.stringify(payload),
      headers: payload?.idempotency_key ? { "Idempotency-Key": payload.idempotency_key } : {},
    }),
  ticketDetails: (id) =>
    apiRequest(`/api/v1/support-access/tickets/${encodeURIComponent(id)}`),
  reply: (id, message) =>
    apiRequest(
      `/api/v1/support-access/tickets/${encodeURIComponent(id)}/replies`,
      {
        method: "POST",
        body: JSON.stringify({ message }),
      },
    ),
  reopen: (id, reason) =>
    apiRequest(
      `/api/v1/support-access/tickets/${encodeURIComponent(id)}/reopen`,
      {
        method: "POST",
        body: JSON.stringify({ reason }),
      },
    ),
  acceptResolution: (id, note = "") =>
    apiRequest(
      `/api/v1/support-access/tickets/${encodeURIComponent(id)}/accept-resolution`,
      {
        method: "POST",
        body: JSON.stringify({ note }),
      },
    ),
};

export const contactApi = {
  createInquiry: (payload) =>
    apiRequest("/contact/inquiries", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
};

export const portalConfigApi = {
  get: () => cachedGet("/config/patient-portal", 60000),
};

export const adminApi = {
  overview: (range = "all") =>
    apiRequest(`/admin/overview?${new URLSearchParams({ time_range: range })}`),
  doctors: () => apiRequest("/admin/doctors"),
  pendingDoctors: () => apiRequest("/doctor/pending"),
  approveDoctor: (id, notes = "") =>
    apiRequest(`/doctor/${id}/approve`, {
      method: "POST",
      body: JSON.stringify({ notes }),
    }),
  rejectDoctor: (id, reason = "") =>
    apiRequest(`/doctor/${id}/reject`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
  reverifyDoctorLicense: (id) =>
    apiRequest(`/admin/doctors/${id}/reverify-license`, {
      method: "POST",
    }),
  approveDoctorDocument: (doctorId, documentId, notes = "Credential document reviewed and verified") =>
    apiRequest(`/admin/doctors/${doctorId}/documents/${documentId}/approve`, {
      method: "POST",
      body: JSON.stringify({ notes }),
    }),
  rejectDoctorDocument: (doctorId, documentId, notes = "Credential document rejected") =>
    apiRequest(`/admin/doctors/${doctorId}/documents/${documentId}/reject`, {
      method: "POST",
      body: JSON.stringify({ notes }),
    }),
  revokeDoctorDocumentApproval: (doctorId, documentId, notes = "Approval revoked after administrative review") =>
    apiRequest(`/admin/doctors/${doctorId}/documents/${documentId}/revoke`, {
      method: "POST",
      body: JSON.stringify({ notes }),
    }),
  resubmitDoctorDocument: (doctorId, documentId) =>
    apiRequest(`/admin/doctors/${doctorId}/documents/${documentId}/resubmit`, {
      method: "POST",
    }),
  getDoctorAuditTimeline: (doctorId) =>
    apiRequest(`/admin/doctors/${doctorId}/audit-timeline`),
  downloadDoctorCredential: async (id, inline = false) => {
    const response = await fetch(
      `${API_BASE_URL}/doctor/${id}/credentials${inline ? "?inline=true" : ""}`,
      { credentials: "include" },
    );
    if (!response.ok) {
      const errJson = await response.json().catch(() => ({}));
      throw new Error(
        errJson.detail || "Credential document content is unavailable.",
      );
    }
    return response.blob();
  },
  uploadDoctorCredential: (id, file) => {
    const form = new FormData();
    form.append("credential_document", file);
    return apiRequest(`/doctor/${id}/credentials`, {
      method: "POST",
      body: form,
    });
  },
  doctorDocuments: (id) => apiRequest(`/doctor/${id}/documents`),
  downloadDoctorDocument: async (id, documentType, inline = false) => {
    const response = await fetch(
      `${API_BASE_URL}/doctor/${id}/documents/${documentType}/download${inline ? "?inline=true" : ""}`,
      { credentials: "include" },
    );
    if (!response.ok) {
      const errJson = await response.json().catch(() => ({}));
      throw new Error(errJson.detail || "Document content is unavailable.");
    }
    return response.blob();
  },
  uploadDoctorDocument: (id, documentType, file) => {
    const form = new FormData();
    form.append("file", file);
    return apiRequest(`/doctor/${id}/documents/${documentType}`, {
      method: "POST",
      body: form,
    });
  },
  toggleDoctorStatus: (id, active, reason = "") =>
    apiRequest(`/admin/doctors/${id}/status`, {
      method: "PATCH",
      body: JSON.stringify({ active, reason }),
    }),
  services: () => apiRequest("/admin/services"),
  saveService: (payload) =>
    apiRequest("/admin/services", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  deleteService: (id) =>
    apiRequest(`/admin/services/${id}`, {
      method: "DELETE",
    }),
  schedules: (doctorId = null) =>
    apiRequest(`/admin/schedules${doctorId ? `?doctor_id=${doctorId}` : ""}`),
  blockDate: (payload) =>
    apiRequest("/admin/schedules/block-date", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  unblockDate: (date) =>
    apiRequest(`/admin/schedules/block-date/${encodeURIComponent(date)}`, {
      method: "DELETE",
    }),
  addShift: (payload) =>
    apiRequest("/admin/schedules/shifts", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  deleteSlot: (slotId) =>
    apiRequest(`/admin/schedules/slots/${slotId}`, {
      method: "DELETE",
    }),
  appointments: (status = "all", q = "", range = "all") => {
    const params = new URLSearchParams({
      status_filter: status,
      time_range: range,
    });
    if (q) params.append("q", q);
    return apiRequest(`/admin/appointments?${params}`);
  },
  cancelAppointment: (id, reason = "Administrative cancellation") =>
    apiRequest(`/admin/appointments/${id}/cancel`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
  reassignAppointment: (id, payload) =>
    apiRequest(`/admin/appointments/${id}/reassign`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  payoutLedger: (params = {}) => {
    const qs = new URLSearchParams();
    if (params.financial_year && params.financial_year !== "all") {
      qs.set("financial_year", params.financial_year);
    }
    if (params.doctor_id && params.doctor_id !== "all") {
      qs.set("doctor_id", params.doctor_id);
    }
    if (params.time_range && params.time_range !== "all") {
      qs.set("time_range", params.time_range);
    }
    const query = qs.toString();
    return apiRequest(`/admin/payout-ledger${query ? `?${query}` : ""}`);
  },
  exportPayoutLedgerCsv: async (params = {}) => {
    const qs = new URLSearchParams();
    if (params.financial_year && params.financial_year !== "all") {
      qs.set("financial_year", params.financial_year);
    }
    if (params.doctor_id && params.doctor_id !== "all") {
      qs.set("doctor_id", params.doctor_id);
    }
    if (params.time_range && params.time_range !== "all") {
      qs.set("time_range", params.time_range);
    }
    const query = qs.toString();
    const response = await fetch(
      `${API_BASE_URL}/admin/payout-ledger/export${query ? `?${query}` : ""}`,
      { credentials: "include" },
    );
    if (!response.ok) {
      throw new Error(`Failed to export payout ledger CSV (${response.status})`);
    }
    return response.blob();
  },
  payments: (status = "all", range = "all") =>
    apiRequest(
      `/admin/payments?${new URLSearchParams({ status_filter: status, time_range: range })}`,
    ),
  paymentReconciliation: (range = "all") =>
    apiRequest(
      `/admin/payments/reconciliation?${new URLSearchParams({ time_range: range })}`,
    ),
  refundPayment: (id, reason, amountPaise = null) =>
    apiRequest(`/admin/payments/${id}/refund`, {
      method: "POST",
      headers: { "Idempotency-Key": crypto.randomUUID() },
      body: JSON.stringify({ reason, amount_paise: amountPaise }),
    }),
  refundRequests: () =>
    apiRequest("/api/v1/support-dashboard/refunds"),
  decideRefund: (id, decision, reason) =>
    apiRequest(`/api/v1/support-dashboard/refunds/${id}/decision`, {
      method: "POST",
      body: JSON.stringify({ decision, reason }),
    }),
  reports: (range = "30d") =>
    apiRequest(`/admin/reports?${new URLSearchParams({ time_range: range })}`),
  settings: () => apiRequest("/admin/settings"),
  updateSettings: (payload) =>
    apiRequest("/admin/settings", {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  auditLogs: (params = {}) => {
    const qs = new URLSearchParams(params).toString();
    return apiRequest(`/admin/audit-logs${qs ? `?${qs}` : ""}`);
  },
  getSlaMonitor: () => apiRequest("/admin/sla/monitor"),
  reassignSlaTicket: (payload) =>
    apiRequest("/admin/sla/reassign-ticket", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  nudgeSlaDoctor: (payload) =>
    apiRequest("/admin/sla/nudge-doctor", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getDoctorTiers: () => apiRequest("/admin/payouts/doctor-tiers"),
};

export const supportStaffApi = {
  list: () => apiRequest("/clinic-admin/support-staff"),
  create: (payload) =>
    apiRequest("/clinic-admin/support-staff", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  update: (id, payload) =>
    apiRequest(`/clinic-admin/support-staff/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  updateAccess: (id, payload) =>
    apiRequest(`/clinic-admin/support-staff/${id}/access`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  delete: (id) =>
    apiRequest(`/clinic-admin/support-staff/${id}`, {
      method: "DELETE",
    }),
  departments: () => apiRequest("/clinic-admin/support-departments"),
  createDepartment: (payload) =>
    apiRequest("/clinic-admin/support-departments", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updateDepartment: (id, payload) =>
    apiRequest(`/clinic-admin/support-departments/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  workloadSettings: () => apiRequest("/clinic-admin/support-workload-settings"),
  updateWorkloadSettings: (payload) =>
    apiRequest("/clinic-admin/support-workload-settings", {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
};

export const insuranceApi = {
  listProviders: (params = {}) => {
    const query = new URLSearchParams();
    if (params.search) query.set("search", params.search);
    if (params.status && params.status !== "all")
      query.set("status", params.status);
    if (params.provider_type && params.provider_type !== "all")
      query.set("provider_type", params.provider_type);
    if (params.page) query.set("page", params.page);
    if (params.limit) query.set("limit", params.limit);
    const qs = query.toString();
    return apiRequest(`/clinic-admin/insurance/providers${qs ? `?${qs}` : ""}`);
  },
  getProvider: (id) => apiRequest(`/clinic-admin/insurance/providers/${id}`),
  createProvider: (payload) =>
    apiRequest("/clinic-admin/insurance/providers", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updateProvider: (id, payload) =>
    apiRequest(`/clinic-admin/insurance/providers/${id}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  toggleStatus: (id, status) =>
    apiRequest(`/clinic-admin/insurance/providers/${id}/status`, {
      method: "PATCH",
      body: JSON.stringify({ status }),
    }),
  // Patient Portal Insurance methods (Checkpoint 2 & 3)
  getPatientPolicies: () => apiRequest("/patient/insurance/policies"),
  getPatientPolicy: (policyId) =>
    apiRequest(`/patient/insurance/policies/${policyId}`),
  getActiveProviders: () => apiRequest("/patient/insurance/providers"),
  registerPolicy: (formData) =>
    apiRequest("/patient/insurance/policies", {
      method: "POST",
      body: formData,
    }),
  updatePolicy: (policyId, formData) =>
    apiRequest(`/patient/insurance/policies/${policyId}`, {
      method: "PUT",
      body: formData,
    }),
  togglePolicyStatus: (policyId, status) =>
    apiRequest(`/patient/insurance/policies/${policyId}/status`, {
      method: "PATCH",
      body: JSON.stringify({ status }),
    }),
  downloadDocument: async (docId, fileName) => {
    const res = await fetch(
      `${API_BASE_URL}/patient/insurance/documents/${docId}/download`,
      {
        credentials: "include",
      },
    );
    if (!res.ok) {
      const errJson = await res.json().catch(() => ({}));
      throw new Error(errJson.detail || "Failed to download document");
    }
    const blob = await res.blob();
    const url = window.URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = fileName || "document";
    document.body.appendChild(link);
    link.click();
    window.URL.revokeObjectURL(url);
    document.body.removeChild(link);
  },
  fetchDocumentPreviewBlob: async (docId) => {
    const res = await fetch(
      `${API_BASE_URL}/patient/insurance/documents/${docId}/preview`,
      {
        credentials: "include",
      },
    );
    if (!res.ok) {
      const errJson = await res.json().catch(() => ({}));
      throw new Error(errJson.detail || "Failed to preview document");
    }
    const blob = await res.blob();
    const objectUrl = window.URL.createObjectURL(blob);
    return {
      objectUrl,
      contentType:
        res.headers.get("content-type") || "application/octet-stream",
    };
  },
  // Post-Consultation Insurance Claim (Checkpoint 4 & 5)
  preflightValidateClaim: (payload) =>
    apiRequest("/patient/insurance/claims/preflight-validate", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  checkClaimEligibility: (appointmentId) =>
    apiRequest(
      `/patient/insurance/appointments/${appointmentId}/claim-eligibility`,
    ),
  initiateClaim: (appointmentId, payload) =>
    apiRequest(
      `/patient/insurance/appointments/${appointmentId}/claim-initiate`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    ),
  getClaimDossier: (appointmentId, policyId = null) => {
    const qs = policyId ? `?policy_id=${encodeURIComponent(policyId)}` : "";
    return apiRequest(
      `/patient/insurance/appointments/${appointmentId}/claim-dossier${qs}`,
    );
  },
  uploadSupportingDocument: (appointmentId, formData) =>
    apiRequest(
      `/patient/insurance/appointments/${appointmentId}/claim-documents`,
      {
        method: "POST",
        body: formData,
      },
    ),
  deleteDocument: (docId) =>
    apiRequest(`/patient/insurance/documents/${docId}`, {
      method: "DELETE",
    }),
  downloadClaimInvoice: async (appointmentId, fileName) => {
    const res = await fetch(
      `${API_BASE_URL}/patient/insurance/appointments/${appointmentId}/invoice/download`,
      {
        credentials: "include",
      },
    );
    if (!res.ok) {
      const errJson = await res.json().catch(() => ({}));
      throw new Error(
        errJson.detail || "Failed to download consultation invoice",
      );
    }
    const blob = await res.blob();
    const url = window.URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = fileName || `Invoice-${appointmentId}.pdf`;
    document.body.appendChild(link);
    link.click();
    window.URL.revokeObjectURL(url);
    document.body.removeChild(link);
  },
  fetchInvoicePreviewBlob: async (appointmentId) => {
    const res = await fetch(
      `${API_BASE_URL}/patient/insurance/appointments/${appointmentId}/invoice/preview`,
      {
        credentials: "include",
      },
    );
    if (!res.ok) {
      const errJson = await res.json().catch(() => ({}));
      throw new Error(errJson.detail || "Failed to preview invoice");
    }
    const blob = await res.blob();
    const objectUrl = window.URL.createObjectURL(blob);
    return {
      objectUrl,
      contentType: res.headers.get("content-type") || "application/pdf",
    };
  },
  downloadClaimReceipt: async (appointmentId, fileName) => {
    const res = await fetch(
      `${API_BASE_URL}/patient/insurance/appointments/${appointmentId}/receipt/download`,
      {
        credentials: "include",
      },
    );
    if (!res.ok) {
      const errJson = await res.json().catch(() => ({}));
      throw new Error(errJson.detail || "Failed to download payment receipt");
    }
    const blob = await res.blob();
    const url = window.URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = fileName || `Receipt-${appointmentId}.pdf`;
    document.body.appendChild(link);
    link.click();
    window.URL.revokeObjectURL(url);
    document.body.removeChild(link);
  },
  fetchReceiptPreviewBlob: async (appointmentId) => {
    const res = await fetch(
      `${API_BASE_URL}/patient/insurance/appointments/${appointmentId}/receipt/preview`,
      {
        credentials: "include",
      },
    );
    if (!res.ok) {
      const errJson = await res.json().catch(() => ({}));
      throw new Error(errJson.detail || "Failed to preview payment receipt");
    }
    const blob = await res.blob();
    const objectUrl = window.URL.createObjectURL(blob);
    return {
      objectUrl,
      contentType: res.headers.get("content-type") || "application/pdf",
    };
  },
  fetchClinicalDocBlob: async (downloadUrl) => {
    const fullUrl = downloadUrl.startsWith("http")
      ? downloadUrl
      : `${API_BASE_URL}${downloadUrl.replace(/^\/api/, "")}`;
    const res = await fetch(fullUrl, { credentials: "include" });
    if (!res.ok) {
      const errJson = await res.json().catch(() => ({}));
      throw new Error(errJson.detail || "Failed to preview clinical document");
    }
    const blob = await res.blob();
    const objectUrl = window.URL.createObjectURL(blob);
    return {
      objectUrl,
      contentType: res.headers.get("content-type") || "text/plain",
    };
  },
  // Checkpoint 6: Insurance Data Sharing Consent methods
  getClaimConsent: (appointmentId, policyId = null) => {
    const qs = policyId ? `?policy_id=${encodeURIComponent(policyId)}` : "";
    return apiRequest(
      `/patient/insurance/appointments/${appointmentId}/claim-consent${qs}`,
    );
  },
  grantClaimConsent: (appointmentId, payload) =>
    apiRequest(
      `/patient/insurance/appointments/${appointmentId}/claim-consent`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    ),
  withdrawClaimConsent: (appointmentId) =>
    apiRequest(
      `/patient/insurance/appointments/${appointmentId}/claim-consent/withdraw`,
      {
        method: "POST",
      },
    ),
  getClaimConsentDocument: () =>
    apiRequest("/patient/insurance/claim-consent/document"),
  // Checkpoint 7: Patient Insurance Claim Submission & Details
  submitClaim: (appointmentId, payload) =>
    apiRequest(
      `/patient/insurance/appointments/${appointmentId}/claim-submit`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    ),
  getPatientClaims: () => apiRequest("/patient/insurance/claims"),
  getPatientClaimDetail: (claimId) =>
    apiRequest(`/patient/insurance/claims/${claimId}`),
  resubmitPatientClaim: (claimId, payload) =>
    apiRequest(`/patient/insurance/claims/${claimId}/resubmit`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  // Checkpoint 8: Clinic Admin Insurance Claim Verification & Audit
  listClinicAdminClaims: (params = {}) => {
    const qs = new URLSearchParams();
    if (params.search) qs.append("search", params.search);
    if (params.status && params.status !== "all")
      qs.append("status", params.status);
    if (params.provider_id && params.provider_id !== "all")
      qs.append("provider_id", params.provider_id);
    if (params.page) qs.append("page", params.page);
    if (params.limit) qs.append("limit", params.limit);
    const q = qs.toString();
    return apiRequest(`/clinic-admin/insurance/claims${q ? `?${q}` : ""}`);
  },
  getClinicAdminClaimDetail: (claimId) =>
    apiRequest(`/clinic-admin/insurance/claims/${claimId}`),
  verifyClinicAdminClaim: (claimId, payload) =>
    apiRequest(`/clinic-admin/insurance/claims/${claimId}/verify`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  fetchClinicAdminClaimDocPreviewBlob: async (claimId, docId, previewUrl = null) => {
    const rawPath = previewUrl
      ? (previewUrl.startsWith("/api/v1") ? previewUrl : previewUrl.replace(/^\/api(?=\/)/, ""))
      : `/clinic-admin/insurance/claims/${encodeURIComponent(claimId)}/documents/${encodeURIComponent(docId)}/preview`;
    const fullUrl = rawPath.startsWith("http") ? rawPath : `${API_BASE_URL}${rawPath}`;
    const res = await fetch(fullUrl, { credentials: "include" });
    if (!res.ok) {
      const errJson = await res.json().catch(() => ({}));
      throw new Error(errJson.detail || "Failed to load supporting document preview");
    }
    const contentType = res.headers.get("content-type") || "application/octet-stream";
    const blob = await res.blob();
    const objectUrl = window.URL.createObjectURL(blob);
    let textContent = null;
    if (contentType.includes("text/plain")) {
      textContent = await blob.text();
    }
    return { objectUrl, contentType, textContent };
  },
  downloadClinicAdminClaimDoc: async (claimId, docId, fileName = null, downloadUrl = null) => {
    const rawPath = downloadUrl
      ? (downloadUrl.startsWith("/api/v1") ? downloadUrl : downloadUrl.replace(/^\/api(?=\/)/, ""))
      : `/clinic-admin/insurance/claims/${encodeURIComponent(claimId)}/documents/${encodeURIComponent(docId)}/download`;
    const fullUrl = rawPath.startsWith("http") ? rawPath : `${API_BASE_URL}${rawPath}`;
    const res = await fetch(fullUrl, { credentials: "include" });
    if (!res.ok) {
      const errJson = await res.json().catch(() => ({}));
      throw new Error(errJson.detail || "Failed to download supporting document");
    }
    const blob = await res.blob();
    const url = window.URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = fileName || `claim-document-${docId}`;
    document.body.appendChild(link);
    link.click();
    window.URL.revokeObjectURL(url);
    document.body.removeChild(link);
  },
  // Checkpoint 9: Insurer Submission & Claim Status Tracking
  getClaimDocumentPackage: (claimId) =>
    apiRequest(`/clinic-admin/insurance/claims/${claimId}/document-package`),
  submitClaimToInsurer: (claimId, payload) =>
    apiRequest(`/clinic-admin/insurance/claims/${claimId}/submit-to-insurer`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updateInsurerClaimStatus: (claimId, payload) =>
    apiRequest(`/clinic-admin/insurance/claims/${claimId}/insurer-status`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  uploadPatientAdditionalDoc: (claimId, formData) =>
    apiRequest(`/patient/insurance/claims/${claimId}/additional-documents`, {
      method: "POST",
      body: formData,
    }),
  submitPatientAdditionalDocs: (claimId, payload) =>
    apiRequest(`/patient/insurance/claims/${claimId}/submit-additional-docs`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  // Checkpoint 10: Patient Reimbursement Tracking
  uploadReimbursementEvidence: (claimId, formData) =>
    apiRequest(
      `/clinic-admin/insurance/claims/${encodeURIComponent(claimId)}/reimbursement-evidence`,
      {
        method: "POST",
        body: formData,
      },
    ),
  reuploadReimbursementEvidence: (claimId, transactionId, formData) =>
    apiRequest(
      `/clinic-admin/insurance/claims/${encodeURIComponent(claimId)}/reimbursements/${encodeURIComponent(transactionId)}/reupload-evidence`,
      {
        method: "POST",
        body: formData,
      },
    ),
  recordClaimReimbursement: (claimId, payload) =>
    apiRequest(`/clinic-admin/insurance/claims/${claimId}/reimbursements`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getClaimReimbursements: (claimId) =>
    apiRequest(`/clinic-admin/insurance/claims/${claimId}/reimbursements`),
  getPatientClaimReimbursements: (claimId) =>
    apiRequest(`/patient/insurance/claims/${claimId}/reimbursements`),
  fetchPatientReimbursementEvidenceBlob: async (
    claimId,
    evidenceId,
    previewUrl = null,
  ) => {
    const rawPath = previewUrl
      ? previewUrl.startsWith("/api/v1")
        ? previewUrl
        : previewUrl.replace(/^\/api(?=\/)/, "")
      : `/patient/insurance/claims/${encodeURIComponent(claimId)}/reimbursement-evidence/${encodeURIComponent(evidenceId)}/preview`;
    const fullUrl = rawPath.startsWith("http")
      ? rawPath
      : `${API_BASE_URL}${rawPath}`;
    const res = await fetch(fullUrl, { credentials: "include" });
    if (!res.ok) {
      const errJson = await res.json().catch(() => ({}));
      throw new Error(
        errJson.detail ||
          `Failed to load settlement evidence preview (${res.status})`,
      );
    }
    const rawType = (
      res.headers.get("content-type") || "application/octet-stream"
    ).toLowerCase();
    if (rawType.includes("text/html")) {
      throw new Error(
        "Unexpected HTML response when loading settlement evidence preview.",
      );
    }
    const contentType = rawType === "image/jpg" ? "image/jpeg" : rawType;
    const blob = await res.blob();
    const objectUrl = window.URL.createObjectURL(blob);
    return { objectUrl, contentType };
  },
  downloadPatientReimbursementEvidence: async (
    claimId,
    evidenceId,
    fileName = null,
    downloadUrl = null,
  ) => {
    const rawPath = downloadUrl
      ? downloadUrl.startsWith("/api/v1")
        ? downloadUrl
        : downloadUrl.replace(/^\/api(?=\/)/, "")
      : `/patient/insurance/claims/${encodeURIComponent(claimId)}/reimbursement-evidence/${encodeURIComponent(evidenceId)}/download`;
    const fullUrl = rawPath.startsWith("http")
      ? rawPath
      : `${API_BASE_URL}${rawPath}`;
    const res = await fetch(fullUrl, { credentials: "include" });
    if (!res.ok) {
      const errJson = await res.json().catch(() => ({}));
      throw new Error(
        errJson.detail ||
          `Failed to download settlement evidence (${res.status})`,
      );
    }
    const contentType = (res.headers.get("content-type") || "").toLowerCase();
    if (contentType.includes("text/html")) {
      throw new Error(
        "Unexpected HTML response when downloading settlement evidence.",
      );
    }
    const disposition = res.headers.get("content-disposition") || "";
    const match = disposition.match(/filename\*?=(?:UTF-8''|")?([^";\r\n"]+)/i);
    const resolvedName =
      fileName ||
      (match ? decodeURIComponent(match[1].trim()) : null) ||
      `reimbursement-evidence-${evidenceId}.pdf`;
    const blob = await res.blob();
    const url = window.URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = resolvedName;
    document.body.appendChild(link);
    link.click();
    window.URL.revokeObjectURL(url);
    document.body.removeChild(link);
  },
  fetchReimbursementEvidenceBlob: async (claimId, evidenceId, previewUrl = null) => {
    const rawPath = previewUrl
      ? (previewUrl.startsWith("/api/v1") ? previewUrl : previewUrl.replace(/^\/api(?=\/)/, ""))
      : `/clinic-admin/insurance/claims/${encodeURIComponent(claimId)}/reimbursement-evidence/${encodeURIComponent(evidenceId)}/preview`;
    const fullUrl = rawPath.startsWith("http") ? rawPath : `${API_BASE_URL}${rawPath}`;
    const res = await fetch(fullUrl, { credentials: "include" });
    if (!res.ok) {
      const errJson = await res.json().catch(() => ({}));
      throw new Error(
        errJson.detail ||
          `Failed to load settlement evidence preview (${res.status})`,
      );
    }
    const rawType = (
      res.headers.get("content-type") || "application/pdf"
    ).toLowerCase();
    if (rawType.includes("text/html")) {
      throw new Error(
        "Unexpected HTML response when loading settlement evidence preview.",
      );
    }
    const contentType = rawType === "image/jpg" ? "image/jpeg" : rawType;
    const blob = await res.blob();
    const objectUrl = window.URL.createObjectURL(blob);
    let textContent = null;
    if (contentType.includes("text/plain")) {
      textContent = await blob.text();
    }
    return { objectUrl, contentType, textContent };
  },
  downloadReimbursementEvidence: async (claimId, evidenceId, fileName = null, downloadUrl = null) => {
    const rawPath = downloadUrl
      ? (downloadUrl.startsWith("/api/v1") ? downloadUrl : downloadUrl.replace(/^\/api(?=\/)/, ""))
      : `/clinic-admin/insurance/claims/${encodeURIComponent(claimId)}/reimbursement-evidence/${encodeURIComponent(evidenceId)}/download`;
    const fullUrl = rawPath.startsWith("http") ? rawPath : `${API_BASE_URL}${rawPath}`;
    const res = await fetch(fullUrl, { credentials: "include" });
    if (!res.ok) {
      const errJson = await res.json().catch(() => ({}));
      throw new Error(
        errJson.detail ||
          `Failed to download settlement evidence (${res.status})`,
      );
    }
    const contentType = (res.headers.get("content-type") || "").toLowerCase();
    if (contentType.includes("text/html")) {
      throw new Error(
        "Unexpected HTML response when downloading settlement evidence.",
      );
    }
    const disposition = res.headers.get("content-disposition") || "";
    const match = disposition.match(/filename\*?=(?:UTF-8''|")?([^";\r\n"]+)/i);
    const resolvedName =
      fileName ||
      (match ? decodeURIComponent(match[1].trim()) : null) ||
      `reimbursement-evidence-${evidenceId}.pdf`;
    const blob = await res.blob();
    const url = window.URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = resolvedName;
    document.body.appendChild(link);
    link.click();
    window.URL.revokeObjectURL(url);
    document.body.removeChild(link);
  },
};

export const supportDashboardApi = {
  overview: () => apiRequest("/api/v1/support-dashboard/overview"),
  agents: (departmentId = "") =>
    apiRequest(
      `/api/v1/support-dashboard/agents${departmentId ? `?department_id=${encodeURIComponent(departmentId)}` : ""}`,
    ),
  // Effective role, departments, modules and capabilities (MongoDB, per session).
  access: () => apiRequest("/api/v1/support-dashboard/access"),
  team: () => apiRequest("/api/v1/support-dashboard/team"),
  updateAvailability: (availabilityStatus, reason = null) =>
    apiRequest("/api/v1/support-dashboard/availability", {
      method: "PATCH",
      body: JSON.stringify({
        availability_status: availabilityStatus,
        ...(reason ? { reason } : {}),
      }),
    }),
  heartbeat: () =>
    apiRequest("/api/v1/support-dashboard/presence/heartbeat", {
      method: "POST",
    }),
  disconnect: () =>
    apiRequest("/api/v1/support-dashboard/presence/disconnect", {
      method: "POST",
    }),
  recommendedAgents: (ticketId) =>
    apiRequest(
      `/api/v1/support-dashboard/tickets/${encodeURIComponent(ticketId)}/recommended-agents`,
    ),
  agentRecommendations: (departmentId = "") =>
    apiRequest(
      `/api/v1/support-dashboard/agents/recommendations${departmentId ? `?department_id=${encodeURIComponent(departmentId)}` : ""}`,
    ),
  accountDiagnostics: (query) =>
    apiRequest(
      `/api/v1/support-dashboard/account-diagnostics?query=${encodeURIComponent(query)}`,
    ),
  accountAction: (userId, action, ticketId = null, note = null) =>
    apiRequest("/api/v1/support-dashboard/account-action", {
      method: "POST",
      body: JSON.stringify({
        user_id: userId,
        action,
        ticket_id: ticketId,
        note,
      }),
    }),
  bookingDiagnostics: (query) =>
    apiRequest(
      `/api/v1/support-dashboard/booking-diagnostics?query=${encodeURIComponent(query)}`,
    ),
  bookingAction: (
    appointmentId,
    action,
    reason,
    startsAt = null,
    ticketId = null,
  ) =>
    apiRequest("/api/v1/support-dashboard/booking-action", {
      method: "POST",
      body: JSON.stringify({
        appointment_id: appointmentId,
        action,
        reason,
        starts_at: startsAt,
        ticket_id: ticketId,
      }),
    }),
  patients: (search = "", offset = 0, limit = 25) =>
    apiRequest(
      `/api/v1/support-dashboard/patients?search=${encodeURIComponent(search)}&offset=${offset}&limit=${limit}`,
    ),
  patientDetail: (id) => apiRequest(`/api/v1/support-dashboard/patients/${id}`),
  doctors: (search = "", status = "", offset = 0, limit = 25) =>
    apiRequest(
      `/api/v1/support-dashboard/doctors?search=${encodeURIComponent(search)}&status=${encodeURIComponent(status)}&offset=${offset}&limit=${limit}`,
    ),
  doctorDetail: (id) => apiRequest(`/api/v1/support-dashboard/doctors/${id}`),
  appointments: (search = "", status = "", date = "", offset = 0, limit = 25) =>
    apiRequest(
      `/api/v1/support-dashboard/appointments?search=${encodeURIComponent(search)}&status=${encodeURIComponent(status)}&date=${encodeURIComponent(date)}&offset=${offset}&limit=${limit}`,
    ),
  appointmentAction: (
    id,
    action,
    reason,
    startsAt = null,
    ticketId = null,
    slotId = null,
  ) =>
    apiRequest(`/api/v1/support-dashboard/appointments/${id}/action`, {
      method: "POST",
      body: JSON.stringify({
        action,
        reason,
        ...(startsAt ? { starts_at: startsAt } : {}),
        ...(slotId ? { slot_id: slotId } : {}),
        ticket_id: ticketId,
      }),
    }),
  payments: (search = "", status = "", offset = 0, limit = 25) =>
    apiRequest(
      `/api/v1/support-dashboard/payments?search=${encodeURIComponent(search)}&status=${encodeURIComponent(status)}&offset=${offset}&limit=${limit}`,
    ),
  refundRequests: () => apiRequest("/api/v1/support-dashboard/refunds"),
  refundPayment: (id, reason, amountPaise = null) =>
    apiRequest(`/api/v1/support-dashboard/payments/${id}/refund`, {
      method: "POST",
      headers: { "Idempotency-Key": crypto.randomUUID() },
      body: JSON.stringify({ reason, amount_paise: amountPaise }),
    }),
  decideRefund: (id, decision, reason) =>
    apiRequest(`/api/v1/support-dashboard/refunds/${id}/decision`, {
      method: "POST",
      body: JSON.stringify({ decision, reason }),
    }),
  videoSessions: (status = "") =>
    apiRequest(
      `/api/v1/support-dashboard/video-sessions?status=${encodeURIComponent(status)}`,
    ),
  videoDiagnostics: (query) =>
    apiRequest(
      `/api/v1/support-dashboard/video-diagnostics?query=${encodeURIComponent(query)}`,
    ),
  videoAction: (sessionId, action, ticketId = null, note = null) =>
    apiRequest("/api/v1/support-dashboard/video-action", {
      method: "POST",
      body: JSON.stringify({
        session_id: sessionId,
        action,
        ticket_id: ticketId,
        note,
      }),
    }),
  endVideoSession: (id) =>
    apiRequest(`/api/v1/support-dashboard/video-sessions/${id}/end`, {
      method: "POST",
    }),
  tickets: (
    statusOrParams = "",
    priority = "",
    category = "",
    offset = 0,
    limit = 25,
    departmentId = "",
  ) => {
    if (typeof statusOrParams === "object" && statusOrParams !== null) {
      const urlParams = new URLSearchParams();
      Object.entries(statusOrParams).forEach(([k, v]) => {
        if (v !== undefined && v !== null && v !== "") {
          urlParams.append(k, String(v));
        }
      });
      const qs = urlParams.toString();
      return apiRequest(`/api/v1/support-dashboard/tickets${qs ? `?${qs}` : ""}`);
    }
    return apiRequest(
      `/api/v1/support-dashboard/tickets?status=${encodeURIComponent(statusOrParams)}&priority=${encodeURIComponent(priority)}&category=${encodeURIComponent(category)}&department_id=${encodeURIComponent(departmentId)}&offset=${offset}&limit=${limit}`,
    );
  },
  checkRelatedTickets: (params = {}) => {
    const urlParams = new URLSearchParams();
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== "") {
        urlParams.append(k, String(v));
      }
    });
    const qs = urlParams.toString();
    return apiRequest(`/api/v1/support-dashboard/tickets/check-related${qs ? `?${qs}` : ""}`);
  },
  createTicket: (payload) =>
    apiRequest("/api/v1/support-dashboard/tickets", {
      method: "POST",
      body: JSON.stringify(payload),
      headers: payload?.idempotency_key ? { "Idempotency-Key": payload.idempotency_key } : {},
    }),
  updateTicket: (id, payload) =>
    apiRequest(`/api/v1/support-dashboard/tickets/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  replyTicket: (id, message, requestUserInfo = false) =>
    apiRequest(`/api/v1/support-dashboard/tickets/${id}/replies`, {
      method: "POST",
      body: JSON.stringify({
        message,
        request_user_info: requestUserInfo,
      }),
    }),
  ticketDetails: (id) => apiRequest(`/api/v1/support-dashboard/tickets/${id}`),
  escalations: (
    status = "",
    team = "",
    priority = "",
    ticketId = "",
    offset = 0,
    limit = 25,
  ) =>
    apiRequest(
      `/api/v1/support-dashboard/escalations?status=${encodeURIComponent(status)}&destination_team=${encodeURIComponent(team)}&priority=${encodeURIComponent(priority)}&ticket_id=${encodeURIComponent(ticketId)}&offset=${offset}&limit=${limit}`,
    ),
  createEscalation: (payload) =>
    apiRequest("/api/v1/support-dashboard/escalations", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updateEscalation: (id, payload) =>
    apiRequest(`/api/v1/support-dashboard/escalations/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  auditHistory: (
    startDate = "",
    endDate = "",
    actorId = "",
    ticketId = "",
    action = "",
    resource = "",
    resultFilter = "",
    offset = 0,
    limit = 50,
  ) =>
    apiRequest(
      `/api/v1/support-dashboard/audit-history?start_date=${encodeURIComponent(startDate)}&end_date=${encodeURIComponent(endDate)}&actor_id=${encodeURIComponent(actorId)}&ticket_id=${encodeURIComponent(ticketId)}&action=${encodeURIComponent(action)}&resource=${encodeURIComponent(resource)}&result_filter=${encodeURIComponent(resultFilter)}&offset=${offset}&limit=${limit}`,
    ),
  auditExport: (
    startDate = "",
    endDate = "",
    actorId = "",
    ticketId = "",
    action = "",
    resource = "",
    resultFilter = "",
  ) =>
    apiRequest(
      `/api/v1/support-dashboard/audit-export?start_date=${encodeURIComponent(startDate)}&end_date=${encodeURIComponent(endDate)}&actor_id=${encodeURIComponent(actorId)}&ticket_id=${encodeURIComponent(ticketId)}&action=${encodeURIComponent(action)}&resource=${encodeURIComponent(resource)}&result_filter=${encodeURIComponent(resultFilter)}`,
      {
        method: "POST",
      },
    ),
  slaConfig: () => apiRequest("/api/v1/support-dashboard/sla-config"),
  updateSlaConfig: (payload) =>
    apiRequest("/api/v1/support-dashboard/sla-config", {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  getServiceHealth: () => apiRequest("/api/v1/support-dashboard/service-health"),
  getOutageRules: () => apiRequest("/api/v1/support-dashboard/outage-rules"),
  updateOutageRules: (payload) =>
    apiRequest("/api/v1/support-dashboard/outage-rules", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  uploadAttachment: (ticketId, file) => {
    const formData = new FormData();
    formData.append("file", file);
    return apiRequest(
      `/api/v1/support-dashboard/tickets/${ticketId}/attachments`,
      {
        method: "POST",
        body: formData,
      },
    );
  },
  kbListArticles: (params = {}) => {
    const urlParams = new URLSearchParams();
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== "") {
        urlParams.append(k, String(v));
      }
    });
    const qs = urlParams.toString();
    return apiRequest(`/api/v1/support-dashboard/knowledge-base/articles${qs ? `?${qs}` : ""}`);
  },
  kbCreateArticle: (payload) =>
    apiRequest("/api/v1/support-dashboard/knowledge-base/articles", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  kbPublishArticle: (id) =>
    apiRequest(`/api/v1/support-dashboard/knowledge-base/articles/${id}/publish`, {
      method: "POST",
    }),
  kbUnpublishArticle: (id) =>
    apiRequest(`/api/v1/support-dashboard/knowledge-base/articles/${id}/unpublish`, {
      method: "POST",
    }),
  kbAnalytics: () => apiRequest("/api/v1/support-dashboard/knowledge-base/analytics"),
};

export const secopsDashboardApi = {
  healthOverview: () => apiRequest("/api/v1/secops-dashboard/health-overview"),
  triggerHealthCheck: () =>
    apiRequest("/api/v1/secops-dashboard/health/check", { method: "POST" }),
  securityEvents: (
    severity = "",
    search = "",
    eventType = "",
    status = "",
    startDate = "",
    endDate = "",
    offset = 0,
    limit = 25,
  ) =>
    apiRequest(
      `/api/v1/secops-dashboard/security/events?severity=${encodeURIComponent(severity)}&search=${encodeURIComponent(search)}&event_type=${encodeURIComponent(eventType)}&status=${encodeURIComponent(status)}&start_date=${encodeURIComponent(startDate)}&end_date=${encodeURIComponent(endDate)}&offset=${offset}&limit=${limit}`,
    ),
  updateSecurityEvent: (id, payload) =>
    apiRequest(`/api/v1/secops-dashboard/security/events/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  executeSecurityAction: (payload) =>
    apiRequest("/api/v1/secops-dashboard/security/action", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  auditLogs: (
    startDate = "",
    endDate = "",
    actorId = "",
    action = "",
    resource = "",
    resultFilter = "",
    correlationId = "",
    offset = 0,
    limit = 50,
  ) =>
    apiRequest(
      `/api/v1/secops-dashboard/audit-logs?start_date=${encodeURIComponent(startDate)}&end_date=${encodeURIComponent(endDate)}&actor_id=${encodeURIComponent(actorId)}&action=${encodeURIComponent(action)}&resource=${encodeURIComponent(resource)}&result_filter=${encodeURIComponent(resultFilter)}&correlation_id=${encodeURIComponent(correlationId)}&offset=${offset}&limit=${limit}`,
    ),
  exportAuditLogs: () =>
    apiRequest("/api/v1/secops-dashboard/audit/export", { method: "POST" }),
  incidents: (
    status = "",
    severity = "",
    category = "",
    offset = 0,
    limit = 25,
  ) =>
    apiRequest(
      `/api/v1/secops-dashboard/incidents?status=${encodeURIComponent(status)}&severity=${encodeURIComponent(severity)}&category=${encodeURIComponent(category)}&offset=${offset}&limit=${limit}`,
    ),
  createIncident: (payload) =>
    apiRequest("/api/v1/secops-dashboard/incidents", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updateIncident: (id, payload) =>
    apiRequest(`/api/v1/secops-dashboard/incidents/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  providers: () => apiRequest("/api/v1/secops-dashboard/providers"),
  probeProvider: (providerKey) =>
    apiRequest(`/api/v1/secops-dashboard/providers/${providerKey}/check`, {
      method: "POST",
    }),
  recordProviderMaintenance: (payload) =>
    apiRequest("/api/v1/secops-dashboard/providers/maintenance", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  backups: () => apiRequest("/api/v1/secops-dashboard/backups"),
  triggerBackup: () =>
    apiRequest("/api/v1/secops-dashboard/backups/trigger", { method: "POST" }),
  verifyBackupArtifact: (id) =>
    apiRequest(`/api/v1/secops-dashboard/backups/${id}/verify`, {
      method: "POST",
    }),
  createRecoveryRequest: (payload) =>
    apiRequest("/api/v1/secops-dashboard/backups/recovery-requests", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updateRecoveryRequest: (id, payload) =>
    apiRequest(`/api/v1/secops-dashboard/backups/recovery-requests/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  alerts: (status = "", severity = "", offset = 0, limit = 25) =>
    apiRequest(
      `/api/v1/secops-dashboard/alerts?status=${encodeURIComponent(status)}&severity=${encodeURIComponent(severity)}&offset=${offset}&limit=${limit}`,
    ),
  acknowledgeAlert: (alertId) =>
    apiRequest(`/api/v1/secops-dashboard/alerts/${alertId}/acknowledge`, {
      method: "POST",
    }),
  updateAlertAction: (alertId, payload) =>
    apiRequest(`/api/v1/secops-dashboard/alerts/${alertId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  alertRules: () => apiRequest("/api/v1/secops-dashboard/alerts/rules"),
  updateAlertRules: (payload) =>
    apiRequest("/api/v1/secops-dashboard/alerts/rules", {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
};

export const resolutionApi = {
  getPolicyDisclosure: () =>
    cachedGet("/api/v1/resolution/policy/disclosure", 60000),
  getActivePolicy: () => apiRequest("/api/v1/resolution/policy"),
  listPolicyVersions: () => apiRequest("/api/v1/resolution/policy/versions"),
  publishPolicyVersion: (payload) =>
    apiRequest("/api/v1/resolution/policy", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getAppointmentResolution: (appointmentId) =>
    apiRequest(`/api/v1/resolution/appointments/${appointmentId}`),
  getRefundQuote: (appointmentId, payload = {}) =>
    apiRequest(`/api/v1/resolution/appointments/${appointmentId}/refund-quote`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  requestRefund: (appointmentId, payload, idempotencyKey = null) =>
    apiRequest(`/api/v1/resolution/appointments/${appointmentId}/refund-request`, {
      method: "POST",
      headers: idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {},
      body: JSON.stringify(payload),
    }),
  listAlternateDoctors: (appointmentId) =>
    apiRequest(`/api/v1/resolution/appointments/${appointmentId}/alternate-doctors`),
  rescheduleWithTransfer: (appointmentId, payload, idempotencyKey = null) =>
    apiRequest(`/api/v1/resolution/appointments/${appointmentId}/reschedule`, {
      method: "POST",
      headers: idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {},
      body: JSON.stringify(payload),
    }),
  patientReportIssue: (appointmentId, payload) =>
    apiRequest(`/api/v1/resolution/appointments/${appointmentId}/report-issue`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getRefundAcknowledgement: (refundId) =>
    apiRequest(`/api/v1/resolution/refunds/${refundId}/acknowledgement`),
  downloadRefundAcknowledgementUrl: (refundId) =>
    `${API_BASE_URL}/api/v1/resolution/refunds/${refundId}/acknowledgement/download`,
  doctorGetAttendance: (appointmentId) =>
    apiRequest(`/doctor/appointments/${appointmentId}/attendance`),
  doctorReportIssue: (appointmentId, payload) =>
    apiRequest(`/doctor/appointments/${appointmentId}/report-issue`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  supportListResolutions: (status = "") =>
    apiRequest(`/support/resolutions${status ? `?status=${encodeURIComponent(status)}` : ""}`),
  supportRecommend: (resolutionId, payload) =>
    apiRequest(`/support/resolutions/${resolutionId}/recommend`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  retryFailedRefund: (refundId, reason = "Safe retry of failed refund") =>
    apiRequest(`/api/v1/resolution/refunds/${refundId}/retry`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
  reconcileMissed: (dryRun = false) =>
    apiRequest(`/api/v1/resolution/reconcile-missed?dry_run=${dryRun ? "true" : "false"}`, {
      method: "POST",
    }),
  getAdminMetrics: () => apiRequest("/api/v1/admin/resolution-metrics"),
};

export function loadRazorpayScript() {
  return new Promise((resolve) => {
    if (typeof window !== "undefined" && window.Razorpay) {
      resolve(true);
      return;
    }
    const script = document.createElement("script");
    script.src = "https://checkout.razorpay.com/v1/checkout.js";
    script.async = true;
    script.onload = () => resolve(true);
    script.onerror = () => resolve(false);
    document.body.appendChild(script);
  });
}
