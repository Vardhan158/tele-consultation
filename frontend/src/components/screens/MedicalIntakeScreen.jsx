import { useState, useEffect, useCallback } from "react";
import { patientApi } from "../../lib/api";

export default function MedicalIntakeScreen({ onNavigate }) {
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [existingIntake, setExistingIntake] = useState(null);
  const [error, setError] = useState("");
  const [successMsg, setSuccessMsg] = useState("");

  const [formData, setFormData] = useState({
    reason: "",
    symptoms: "",
    symptom_duration: "",
    medical_history: "",
    allergies: "",
    current_medications: "",
  });

  const [errors, setErrors] = useState({});

  const fetchExistingIntake = useCallback(async () => {
    try {
      setLoading(true);
      setError("");
      const data = await patientApi.getIntake();
      if (Array.isArray(data) && data.length > 0) {
        setExistingIntake(data[0]);
      } else if (data && data.reason) {
        setExistingIntake(data);
      }
    } catch (err) {
      if (err.status !== 404) {
        setError(err.message || "Failed to load medical intake history");
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchExistingIntake();
  }, [fetchExistingIntake]);

  const validate = () => {
    const newErrors = {};
    if (!formData.reason.trim()) {
      newErrors.reason = "Primary reason for visit is required";
    } else if (formData.reason.trim().length < 2) {
      newErrors.reason = "Reason must be at least 2 characters";
    }

    if (!formData.symptoms.trim()) {
      newErrors.symptoms = "Current symptoms description is required";
    } else if (formData.symptoms.trim().length < 2) {
      newErrors.symptoms = "Symptoms description must be at least 2 characters";
    }

    if (!formData.symptom_duration.trim()) {
      newErrors.symptom_duration = "Symptom duration is required";
    }

    setErrors(newErrors);
    return Object.keys(newErrors).length === 0;
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!validate() || submitting) return;

    try {
      setSubmitting(true);
      setError("");

      const idempotencyKey = `intake_${Date.now()}_${Math.random().toString(36).substring(2, 9)}`;
      const payload = {
        reason: formData.reason.trim(),
        symptoms: formData.symptoms.trim(),
        symptom_duration: formData.symptom_duration.trim(),
        medical_history: formData.medical_history.trim() || undefined,
        allergies: formData.allergies.trim() || undefined,
        current_medications: formData.current_medications.trim() || undefined,
        idempotency_key: idempotencyKey,
      };

      const result = await patientApi.submitIntake(payload);
      setExistingIntake(result);
      setSuccessMsg("Your medical intake has been submitted securely!");
    } catch (err) {
      setError(err.message || "Failed to submit medical intake. Please try again.");
    } finally {
      setSubmitting(false);
    }
  };

  if (loading) {
    return (
      <div className="flex h-64 items-center justify-center">
        <div className="flex flex-col items-center space-y-3">
          <div className="h-8 w-8 animate-spin rounded-full border-4 border-[#25836F] border-t-transparent" />
          <p className="text-sm font-medium text-[#577877]">Loading Medical Intake Assessment…</p>
        </div>
      </div>
    );
  }

  return (
    <div className="max-w-4xl mx-auto space-y-6 p-4 sm:p-6 font-sans text-[#162623]">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 border-b border-[#577877]/15 pb-4">
        <div>
          <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-[#162623]">
            Medical Intake Assessment
          </h1>
          <p className="mt-1 text-xs sm:text-sm text-[#577877]">
            Provide confidential clinical details for your upcoming consultation.
          </p>
        </div>

        <div className="flex items-center gap-3">
          {onNavigate && (
            <button
              type="button"
              onClick={() => onNavigate("dashboard")}
              className="px-3 py-1.5 rounded-xl border border-[#577877]/30 text-xs font-semibold text-[#577877] hover:bg-[#F0F5F7] cursor-pointer"
            >
              ← Back to Dashboard
            </button>
          )}
          <div className="flex items-center gap-2 px-3 py-1.5 rounded-full bg-emerald-50 text-emerald-800 border border-emerald-200 text-xs font-semibold shrink-0">
            <span className="material-symbols-outlined text-base text-emerald-600">lock</span>
            <span>HIPAA &amp; DPDP Encrypted</span>
          </div>
        </div>
      </div>

      {error && (
        <div className="p-4 rounded-xl bg-rose-50 border border-rose-200 text-rose-800 text-xs font-semibold flex items-center justify-between">
          <span>⚠️ {error}</span>
          <button
            type="button"
            onClick={fetchExistingIntake}
            className="text-xs font-bold underline hover:text-rose-900 cursor-pointer"
          >
            Retry
          </button>
        </div>
      )}

      {successMsg && (
        <div className="p-4 rounded-xl bg-emerald-50 border border-emerald-200 text-emerald-900 text-xs font-semibold flex items-center justify-between">
          <span>✅ {successMsg}</span>
          <button
            type="button"
            onClick={() => setSuccessMsg("")}
            className="text-xs font-bold text-emerald-800 hover:text-emerald-950 cursor-pointer"
          >
            Dismiss
          </button>
        </div>
      )}

      {/* Render Existing Submitted Intake Summary if Present */}
      {existingIntake ? (
        <div className="care-card p-6 rounded-2xl bg-white border border-[#577877]/15 space-y-5">
          <div className="flex items-center justify-between border-b border-[#577877]/15 pb-3">
            <div>
              <span className="px-3 py-1 rounded-full bg-emerald-100 text-emerald-800 text-[10px] font-bold uppercase tracking-wider">
                Active Medical Intake
              </span>
              <h3 className="text-lg font-bold text-[#162623] mt-2">
                {existingIntake.reason}
              </h3>
            </div>
            <p className="text-xs text-[#577877]">
              Submitted: {new Date(existingIntake.submitted_at || existingIntake.created_at).toLocaleDateString()}
            </p>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-xs">
            <div className="p-3.5 rounded-xl bg-[#F0F5F7] border border-[#577877]/15 space-y-1">
              <p className="font-bold text-[#577877] uppercase text-[10px]">Primary Symptoms</p>
              <p className="font-medium text-[#162623]">{existingIntake.symptoms}</p>
            </div>

            <div className="p-3.5 rounded-xl bg-[#F0F5F7] border border-[#577877]/15 space-y-1">
              <p className="font-bold text-[#577877] uppercase text-[10px]">Symptom Duration</p>
              <p className="font-medium text-[#162623]">{existingIntake.symptom_duration}</p>
            </div>

            <div className="p-3.5 rounded-xl bg-[#F0F5F7] border border-[#577877]/15 space-y-1">
              <p className="font-bold text-[#577877] uppercase text-[10px]">Medical History</p>
              <p className="font-medium text-[#162623]">{existingIntake.medical_history || "None reported"}</p>
            </div>

            <div className="p-3.5 rounded-xl bg-[#F0F5F7] border border-[#577877]/15 space-y-1">
              <p className="font-bold text-[#577877] uppercase text-[10px]">Known Allergies</p>
              <p className="font-medium text-[#162623]">{existingIntake.allergies || "No known allergies"}</p>
            </div>

            <div className="md:col-span-2 p-3.5 rounded-xl bg-[#F0F5F7] border border-[#577877]/15 space-y-1">
              <p className="font-bold text-[#577877] uppercase text-[10px]">Current Medications</p>
              <p className="font-medium text-[#162623]">{existingIntake.current_medications || "None reported"}</p>
            </div>
          </div>

          <div className="pt-2 flex justify-end">
            <button
              type="button"
              onClick={() => setExistingIntake(null)}
              className="px-4 py-2 rounded-xl border border-[#577877]/30 text-[#25836F] hover:bg-[#F0F5F7] text-xs font-bold cursor-pointer transition"
            >
              + Submit Updated Intake Assessment
            </button>
          </div>
        </div>
      ) : (
        /* Medical Intake Submission Form */
        <form onSubmit={handleSubmit} className="care-card p-6 rounded-2xl bg-white border border-[#577877]/15 space-y-5">
          <div className="space-y-1">
            <label htmlFor="reason" className="block text-xs font-bold text-[#162623]">
              Primary Reason for Visit <span className="text-rose-600">*</span>
            </label>
            <input
              id="reason"
              name="reason"
              type="text"
              value={formData.reason}
              onChange={(e) => setFormData({ ...formData, reason: e.target.value })}
              placeholder="e.g. Persistent fever and severe headache"
              className={`w-full px-3.5 py-2.5 rounded-xl border text-xs text-[#162623] focus:outline-none ${
                errors.reason ? "border-rose-500 bg-rose-50/50" : "border-[#577877]/25 focus:border-[#25836F]"
              }`}
            />
            {errors.reason && <p className="text-[11px] font-semibold text-rose-600">{errors.reason}</p>}
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div className="space-y-1">
              <label htmlFor="symptoms" className="block text-xs font-bold text-[#162623]">
                Current Symptoms Details <span className="text-rose-600">*</span>
              </label>
              <textarea
                id="symptoms"
                name="symptoms"
                rows={3}
                value={formData.symptoms}
                onChange={(e) => setFormData({ ...formData, symptoms: e.target.value })}
                placeholder="Describe your symptoms (location, severity, triggers)…"
                className={`w-full px-3.5 py-2.5 rounded-xl border text-xs text-[#162623] focus:outline-none ${
                  errors.symptoms ? "border-rose-500 bg-rose-50/50" : "border-[#577877]/25 focus:border-[#25836F]"
                }`}
              />
              {errors.symptoms && <p className="text-[11px] font-semibold text-rose-600">{errors.symptoms}</p>}
            </div>

            <div className="space-y-1">
              <label htmlFor="symptom_duration" className="block text-xs font-bold text-[#162623]">
                Symptom Duration <span className="text-rose-600">*</span>
              </label>
              <input
                id="symptom_duration"
                name="symptom_duration"
                type="text"
                value={formData.symptom_duration}
                onChange={(e) => setFormData({ ...formData, symptom_duration: e.target.value })}
                placeholder="e.g. 3 days"
                className={`w-full px-3.5 py-2.5 rounded-xl border text-xs text-[#162623] focus:outline-none ${
                  errors.symptom_duration ? "border-rose-500 bg-rose-50/50" : "border-[#577877]/25 focus:border-[#25836F]"
                }`}
              />
              {errors.symptom_duration && (
                <p className="text-[11px] font-semibold text-rose-600">{errors.symptom_duration}</p>
              )}
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-4 pt-2 border-t border-[#577877]/15">
            <div className="space-y-1">
              <label htmlFor="medical_history" className="block text-xs font-bold text-[#162623]">
                Medical History
              </label>
              <input
                id="medical_history"
                name="medical_history"
                type="text"
                value={formData.medical_history}
                onChange={(e) => setFormData({ ...formData, medical_history: e.target.value })}
                placeholder="Pre-existing conditions, past surgeries…"
                className="w-full px-3.5 py-2 rounded-xl border border-[#577877]/25 text-xs text-[#162623] focus:outline-none focus:border-[#25836F]"
              />
            </div>

            <div className="space-y-1">
              <label htmlFor="allergies" className="block text-xs font-bold text-[#162623]">
                Known Allergies
              </label>
              <input
                id="allergies"
                name="allergies"
                type="text"
                value={formData.allergies}
                onChange={(e) => setFormData({ ...formData, allergies: e.target.value })}
                placeholder="Drug or food allergies (e.g. Penicillin)…"
                className="w-full px-3.5 py-2 rounded-xl border border-[#577877]/25 text-xs text-[#162623] focus:outline-none focus:border-[#25836F]"
              />
            </div>

            <div className="space-y-1">
              <label htmlFor="current_medications" className="block text-xs font-bold text-[#162623]">
                Current Medications
              </label>
              <input
                id="current_medications"
                name="current_medications"
                type="text"
                value={formData.current_medications}
                onChange={(e) => setFormData({ ...formData, current_medications: e.target.value })}
                placeholder="Daily prescriptions or supplements…"
                className="w-full px-3.5 py-2 rounded-xl border border-[#577877]/25 text-xs text-[#162623] focus:outline-none focus:border-[#25836F]"
              />
            </div>
          </div>

          <div className="pt-4 flex items-center justify-between border-t border-[#577877]/15">
            <p className="text-[11px] text-[#577877]">
              By submitting, your intake will be shared with your attending doctor.
            </p>

            <button
              type="submit"
              disabled={submitting}
              className="px-6 py-2.5 rounded-xl bg-[#25836F] hover:bg-[#1d6e5d] text-white text-xs font-bold shadow-md cursor-pointer transition disabled:opacity-50"
            >
              {submitting ? "Submitting Assessment…" : "Submit Medical Intake"}
            </button>
          </div>
        </form>
      )}
    </div>
  );
}
