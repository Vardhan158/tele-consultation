import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { doctorApi } from "../../lib/api";

const PAGE_SIZE = 10;
const DEFAULT_ALLOWED_DURATIONS = [15, 30, 45, 60];
const WEEKDAYS = [
  { idx: 0, label: "Mon", full: "Monday" },
  { idx: 1, label: "Tue", full: "Tuesday" },
  { idx: 2, label: "Wed", full: "Wednesday" },
  { idx: 3, label: "Thu", full: "Thursday" },
  { idx: 4, label: "Fri", full: "Friday" },
  { idx: 5, label: "Sat", full: "Saturday" },
  { idx: 6, label: "Sun", full: "Sunday" },
];

function getShortTzLabel(timeZone) {
  if (!timeZone) return "IST";
  const lower = String(timeZone).toLowerCase();
  if (lower.includes("kolkata") || lower.includes("calcutta") || lower === "ist") {
    return "IST";
  }
  try {
    const parts = new Intl.DateTimeFormat("en-US", {
      timeZone,
      timeZoneName: "short",
    }).formatToParts(new Date());
    return parts.find((p) => p.type === "timeZoneName")?.value || timeZone;
  } catch {
    return timeZone;
  }
}

function getTodayDateString(timeZone = "Asia/Kolkata", offsetDays = 0) {
  const base = new Date(Date.now() + offsetDays * 86400000);
  try {
    const parts = new Intl.DateTimeFormat("en-CA", {
      timeZone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).formatToParts(base);
    const y = parts.find((p) => p.type === "year")?.value;
    const m = parts.find((p) => p.type === "month")?.value;
    const d = parts.find((p) => p.type === "day")?.value;
    if (y && m && d) return `${y}-${m}-${d}`;
  } catch {
    // Fallback to UTC date
  }
  return base.toISOString().slice(0, 10);
}

/**
 * Convert a `YYYY-MM-DDTHH:mm` wall-clock string interpreted in `timeZone`
 * into a UTC Date instance, handling DST offsets via Intl.DateTimeFormat.
 */
function parseClinicLocalInput(value, timeZone = "Asia/Kolkata") {
  if (!value) return new Date(NaN);
  if (/[zZ]|[+-]\d{2}:?\d{2}$/.test(value)) return new Date(value);
  const match = String(value).match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/);
  if (!match) return new Date(NaN);

  const [, yStr, mStr, dStr, hStr, minStr] = match;
  const targetAsUtc = Date.UTC(
    Number(yStr),
    Number(mStr) - 1,
    Number(dStr),
    Number(hStr),
    Number(minStr),
    0,
  );

  try {
    const dtf = new Intl.DateTimeFormat("en-US", {
      timeZone,
      hour12: false,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });

    const computeOffsetMs = (utcMs) => {
      const parts = dtf.formatToParts(new Date(utcMs));
      const get = (type) => Number(parts.find((p) => p.type === type)?.value || 0);
      const hr = get("hour") === 24 ? 0 : get("hour");
      const zonedAsUtc = Date.UTC(
        get("year"),
        get("month") - 1,
        get("day"),
        hr,
        get("minute"),
        get("second"),
      );
      return zonedAsUtc - utcMs;
    };

    const initialOffset = computeOffsetMs(targetAsUtc);
    let candidateUtc = targetAsUtc - initialOffset;
    const refinedOffset = computeOffsetMs(candidateUtc);
    if (refinedOffset !== initialOffset) {
      candidateUtc = targetAsUtc - refinedOffset;
    }
    return new Date(candidateUtc);
  } catch {
    if (
      String(timeZone).toLowerCase().includes("kolkata") ||
      String(timeZone).toLowerCase().includes("calcutta")
    ) {
      return new Date(`${value}:00+05:30`);
    }
    return new Date(value);
  }
}

function formatDateKey(isoString, timeZone) {
  const dt = new Date(isoString);
  if (Number.isNaN(dt.getTime())) return String(isoString);
  try {
    return new Intl.DateTimeFormat("en-CA", {
      timeZone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).format(dt);
  } catch {
    return dt.toISOString().slice(0, 10);
  }
}

function formatDateHeading(isoString, timeZone) {
  const dt = new Date(isoString);
  if (Number.isNaN(dt.getTime())) return String(isoString);
  try {
    return dt.toLocaleDateString("en-US", {
      timeZone,
      weekday: "short",
      month: "short",
      day: "numeric",
      year: "numeric",
    });
  } catch {
    return dt.toDateString();
  }
}

function formatTimeRange(startsAt, endsAt, timeZone) {
  const startObj = new Date(startsAt);
  const endObj = new Date(endsAt);
  if (Number.isNaN(startObj.getTime()) || Number.isNaN(endObj.getTime())) {
    return `${startsAt} – ${endsAt}`;
  }
  try {
    const startStr = startObj.toLocaleTimeString("en-US", {
      timeZone,
      hour: "numeric",
      minute: "2-digit",
    });
    const endStr = endObj.toLocaleTimeString("en-US", {
      timeZone,
      hour: "numeric",
      minute: "2-digit",
    });
    return `${startStr} – ${endStr}`;
  } catch {
    return `${startObj.toLocaleTimeString()} – ${endObj.toLocaleTimeString()}`;
  }
}

function formatConflictReason(reason) {
  switch (reason) {
    case "duplicate_slot":
      return "Duplicate";
    case "overlaps_booked_appointment":
      return "Booked appointment";
    case "overlaps_generated_slot":
      return "Overlaps shift";
    case "overlaps_existing_slot":
    default:
      return "Overlaps existing slot";
  }
}

export default function DoctorAvailabilityScreen() {
  const [items, setItems] = useState([]);
  const [counts, setCounts] = useState({
    all: 0,
    available: 0,
    booked: 0,
    expired: 0,
    blocked: 0,
  });
  const [totalFiltered, setTotalFiltered] = useState(0);
  const [totalPages, setTotalPages] = useState(1);
  const [page, setPage] = useState(1);
  const [filterStatus, setFilterStatus] = useState("available");
  const [timezone, setTimezone] = useState("Asia/Kolkata");
  const [allowedDurations, setAllowedDurations] = useState(
    DEFAULT_ALLOWED_DURATIONS,
  );
  const [defaultDuration, setDefaultDuration] = useState(30);

  const [mode, setMode] = useState("single"); // "single" | "recurring"
  const [form, setForm] = useState({ starts_at: "", ends_at: "" });
  const [recurringForm, setRecurringForm] = useState(() => ({
    start_date: getTodayDateString("Asia/Kolkata", 0),
    end_date: getTodayDateString("Asia/Kolkata", 13),
    days_of_week: [0, 1, 2, 3, 4], // Mon to Fri
    start_time: "09:00",
    end_time: "13:00",
    slot_duration_minutes: 30,
  }));
  const [preview, setPreview] = useState(null);
  const [previewing, setPreviewing] = useState(false);

  const [message, setMessage] = useState("");
  const [errorMsg, setErrorMsg] = useState("");
  const [loadError, setLoadError] = useState("");
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [deletingId, setDeletingId] = useState(null);
  const [lastRecurringSummary, setLastRecurringSummary] = useState(null);

  const submitInFlightRef = useRef(false);
  const deleteInFlightRef = useRef(null);
  const tzInitializedRef = useRef(false);

  const tzShort = useMemo(() => getShortTzLabel(timezone), [timezone]);

  const applyLegacyArrayResponse = useCallback((rawList, activeFilter, targetPage) => {
    const nowMs = Date.now();
    const normalized = rawList.map((item) => {
      const s = new Date(item.starts_at).getTime();
      const e = new Date(item.ends_at).getTime();
      const rawStatus = String(item.status || "available").toLowerCase();
      let status = rawStatus;
      if (!Number.isNaN(e) && e <= nowMs) {
        status = "expired";
      } else if (item.booked || rawStatus === "reserved" || rawStatus === "booked") {
        status = "booked";
      }
      const duration =
        typeof item.duration_minutes === "number"
          ? item.duration_minutes
          : !Number.isNaN(s) && !Number.isNaN(e)
            ? Math.max(0, Math.round((e - s) / 60000))
            : 0;
      return { ...item, status, duration_minutes: duration };
    });

    const nextCounts = {
      all: normalized.length,
      available: normalized.filter((i) => i.status === "available").length,
      booked: normalized.filter((i) => i.status === "booked").length,
      expired: normalized.filter((i) => i.status === "expired").length,
      blocked: normalized.filter((i) => i.status === "blocked").length,
    };

    const filtered = normalized.filter((item) => {
      if (activeFilter === "all") return true;
      return item.status === activeFilter;
    });

    if (activeFilter === "expired") {
      filtered.sort((a, b) => new Date(b.starts_at) - new Date(a.starts_at));
    } else if (activeFilter === "all") {
      filtered.sort((a, b) => {
        const aExp = a.status === "expired";
        const bExp = b.status === "expired";
        if (aExp !== bExp) return aExp ? 1 : -1;
        return aExp
          ? new Date(b.starts_at) - new Date(a.starts_at)
          : new Date(a.starts_at) - new Date(b.starts_at);
      });
    } else {
      filtered.sort((a, b) => new Date(a.starts_at) - new Date(b.starts_at));
    }

    const pages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
    const safePage = Math.min(targetPage, pages);
    const startIdx = (safePage - 1) * PAGE_SIZE;

    setCounts(nextCounts);
    setTotalFiltered(filtered.length);
    setTotalPages(pages);
    setPage(safePage);
    setItems(filtered.slice(startIdx, startIdx + PAGE_SIZE));

    const firstTz = normalized.find((i) => i.timezone)?.timezone;
    if (firstTz) setTimezone(firstTz);
  }, []);

  const load = useCallback(
    async (targetFilter = filterStatus, targetPage = page) => {
      setLoading(true);
      setLoadError("");
      try {
        const data = await doctorApi.availability({
          status: targetFilter,
          page: targetPage,
          page_size: PAGE_SIZE,
          include_meta: true,
        });
        if (Array.isArray(data)) {
          applyLegacyArrayResponse(data, targetFilter, targetPage);
        } else if (data && Array.isArray(data.items)) {
          setItems(data.items);
          setCounts({
            all: Number(data.counts?.all ?? data.total ?? data.items.length),
            available: Number(data.counts?.available ?? 0),
            booked: Number(data.counts?.booked ?? 0),
            expired: Number(data.counts?.expired ?? 0),
            blocked: Number(data.counts?.blocked ?? 0),
          });
          setTotalFiltered(Number(data.total ?? data.items.length));
          setTotalPages(Math.max(1, Number(data.total_pages ?? 1)));
          setPage(Math.max(1, Number(data.page ?? targetPage)));

          if (data.timezone) {
            setTimezone(data.timezone);
            if (!tzInitializedRef.current) {
              tzInitializedRef.current = true;
              setRecurringForm((prev) => ({
                ...prev,
                start_date: getTodayDateString(data.timezone, 0),
                end_date: getTodayDateString(data.timezone, 13),
                slot_duration_minutes:
                  data.default_duration_minutes || prev.slot_duration_minutes,
              }));
            }
          }
          if (
            Array.isArray(data.allowed_durations) &&
            data.allowed_durations.length > 0
          ) {
            setAllowedDurations(data.allowed_durations);
          }
          if (typeof data.default_duration_minutes === "number") {
            setDefaultDuration(data.default_duration_minutes);
          }
        } else {
          setItems([]);
          setTotalFiltered(0);
          setTotalPages(1);
        }
      } catch (err) {
        setLoadError(err?.message || "Failed to load availability slots.");
      } finally {
        setLoading(false);
      }
    },
    [applyLegacyArrayResponse, filterStatus, page],
  );

  useEffect(() => {
    load(filterStatus, page);
  }, [filterStatus, page, load]);

  const handleFilterChange = (nextStatus) => {
    if (nextStatus === filterStatus) return;
    setFilterStatus(nextStatus);
    setPage(1);
  };

  // Single-slot live validation
  const singleValidation = useMemo(() => {
    if (!form.starts_at && !form.ends_at) {
      return { valid: false, error: "", durationMinutes: null };
    }
    if (!form.starts_at || !form.ends_at) {
      return {
        valid: false,
        error: "",
        durationMinutes: null,
      };
    }
    const startDate = parseClinicLocalInput(form.starts_at, timezone);
    const endDate = parseClinicLocalInput(form.ends_at, timezone);
    if (Number.isNaN(startDate.getTime()) || Number.isNaN(endDate.getTime())) {
      return {
        valid: false,
        error: "Enter a valid start and end date/time.",
        durationMinutes: null,
      };
    }
    const diffMs = endDate.getTime() - startDate.getTime();
    if (diffMs <= 0) {
      return {
        valid: false,
        error: "Slot end time must be after slot start time.",
        durationMinutes: null,
      };
    }
    if (startDate.getTime() <= Date.now()) {
      return {
        valid: false,
        error: "Slot start time cannot be in the past.",
        durationMinutes: Math.round(diffMs / 60000),
      };
    }
    if (diffMs % 60000 !== 0) {
      return {
        valid: false,
        error: `Slot duration must be a whole number of minutes (${allowedDurations.join(", ")} min).`,
        durationMinutes: diffMs / 60000,
      };
    }
    const durationMinutes = diffMs / 60000;
    if (!allowedDurations.includes(durationMinutes)) {
      return {
        valid: false,
        error: `Duration must be one of ${allowedDurations.join(", ")} minutes (currently ${durationMinutes} min).`,
        durationMinutes,
      };
    }
    return {
      valid: true,
      error: "",
      durationMinutes,
      startDate,
      endDate,
    };
  }, [form.starts_at, form.ends_at, timezone, allowedDurations]);

  // Recurring-shift live validation
  const recurringValidation = useMemo(() => {
    if (!recurringForm.start_date || !recurringForm.end_date) {
      return { valid: false, error: "Select both start and end dates." };
    }
    const todayStr = getTodayDateString(timezone, 0);
    if (recurringForm.end_date < recurringForm.start_date) {
      return { valid: false, error: "End date must be on or after start date." };
    }
    if (recurringForm.end_date < todayStr) {
      return { valid: false, error: "End date cannot be in the past." };
    }
    const startMs = Date.parse(`${recurringForm.start_date}T00:00:00Z`);
    const endMs = Date.parse(`${recurringForm.end_date}T00:00:00Z`);
    const spanDays = Math.floor((endMs - startMs) / 86400000) + 1;
    if (spanDays > 112) {
      return {
        valid: false,
        error: "Date range cannot exceed 16 weeks (112 days).",
      };
    }
    if (recurringForm.days_of_week.length === 0) {
      return { valid: false, error: "Select at least one day of the week." };
    }
    if (!recurringForm.start_time || !recurringForm.end_time) {
      return { valid: false, error: "Select shift start and end times." };
    }
    if (recurringForm.start_time === recurringForm.end_time) {
      return { valid: false, error: "Shift end time must differ from start time." };
    }
    const [sh, sm] = recurringForm.start_time.split(":").map(Number);
    const [eh, em] = recurringForm.end_time.split(":").map(Number);
    const startMin = sh * 60 + sm;
    const endMin = eh * 60 + em;
    const isOvernight = endMin < startMin;
    const shiftMinutes = isOvernight ? 24 * 60 + endMin - startMin : endMin - startMin;
    if (shiftMinutes < recurringForm.slot_duration_minutes) {
      return {
        valid: false,
        error: `Shift length (${shiftMinutes} min) is shorter than ${recurringForm.slot_duration_minutes} min slot duration.`,
      };
    }
    return { valid: true, error: "", isOvernight, spanDays };
  }, [recurringForm, timezone]);

  const updateRecurringField = (patch) => {
    setPreview(null);
    setLastRecurringSummary(null);
    setMessage("");
    setErrorMsg("");
    setRecurringForm((prev) => ({ ...prev, ...patch }));
  };

  const toggleDay = (dayIdx) => {
    setPreview(null);
    setLastRecurringSummary(null);
    setMessage("");
    setErrorMsg("");
    setRecurringForm((prev) => {
      const exists = prev.days_of_week.includes(dayIdx);
      const nextDays = exists
        ? prev.days_of_week.filter((d) => d !== dayIdx)
        : [...prev.days_of_week, dayIdx].sort((a, b) => a - b);
      return { ...prev, days_of_week: nextDays };
    });
  };

  const submitSingle = async (event) => {
    event.preventDefault();
    if (submitInFlightRef.current) return;
    setMessage("");
    setErrorMsg("");

    if (!singleValidation.valid) {
      setErrorMsg(
        singleValidation.error || "Please enter valid start and end times.",
      );
      return;
    }

    submitInFlightRef.current = true;
    setSubmitting(true);
    try {
      await doctorApi.createAvailability({
        starts_at: singleValidation.startDate.toISOString(),
        ends_at: singleValidation.endDate.toISOString(),
      });
      setForm({ starts_at: "", ends_at: "" });
      setMessage(
        `Availability slot added (${singleValidation.durationMinutes} min, ${tzShort}).`,
      );
      await load(filterStatus, page);
    } catch (err) {
      setErrorMsg(err?.message || "Unable to save availability slot.");
    } finally {
      submitInFlightRef.current = false;
      setSubmitting(false);
    }
  };

  const handlePreviewRecurring = async () => {
    if (previewing || submitting) return;
    setMessage("");
    setErrorMsg("");
    setLastRecurringSummary(null);
    if (!recurringValidation.valid) {
      setErrorMsg(recurringValidation.error);
      return;
    }
    setPreviewing(true);
    try {
      const res = await doctorApi.previewRecurringAvailability({
        start_date: recurringForm.start_date,
        end_date: recurringForm.end_date,
        days_of_week: recurringForm.days_of_week,
        start_time: recurringForm.start_time,
        end_time: recurringForm.end_time,
        slot_duration_minutes: Number(recurringForm.slot_duration_minutes),
      });
      setPreview(res);
    } catch (err) {
      setPreview(null);
      setErrorMsg(err?.message || "Failed to preview recurring shifts.");
    } finally {
      setPreviewing(false);
    }
  };

  const submitRecurring = async (event) => {
    event.preventDefault();
    if (submitInFlightRef.current) return;
    setMessage("");
    setErrorMsg("");
    if (!recurringValidation.valid) {
      setErrorMsg(recurringValidation.error);
      return;
    }
    if (!preview) {
      await handlePreviewRecurring();
      return;
    }
    if ((preview.slots_to_create_count ?? 0) === 0) {
      setErrorMsg("No new non-conflicting slots to create for this schedule.");
      return;
    }

    submitInFlightRef.current = true;
    setSubmitting(true);
    try {
      const res = await doctorApi.createRecurringAvailability({
        start_date: recurringForm.start_date,
        end_date: recurringForm.end_date,
        days_of_week: recurringForm.days_of_week,
        start_time: recurringForm.start_time,
        end_time: recurringForm.end_time,
        slot_duration_minutes: Number(recurringForm.slot_duration_minutes),
      });
      setPreview(null);
      setLastRecurringSummary({
        slots_created: res.slots_created ?? 0,
        conflicting_count: res.conflicting_count ?? res.skipped_count ?? 0,
        skipped_past_count: res.skipped_past_count ?? 0,
        start_date: res.start_date || recurringForm.start_date,
        end_date: res.end_date || recurringForm.end_date,
      });
      setMessage(
        res.message || "Recurring availability slots generated successfully.",
      );
      await load(filterStatus, 1);
      setPage(1);
    } catch (err) {
      setErrorMsg(err?.message || "Failed to generate recurring slots.");
    } finally {
      submitInFlightRef.current = false;
      setSubmitting(false);
    }
  };

  const handleDelete = async (slotId) => {
    if (deleteInFlightRef.current) return;
    setMessage("");
    setErrorMsg("");
    deleteInFlightRef.current = slotId;
    setDeletingId(slotId);
    try {
      await doctorApi.deleteAvailability(slotId);
      setMessage("Availability slot removed.");
      await load(filterStatus, page);
    } catch (err) {
      setErrorMsg(err?.message || "Failed to remove slot.");
    } finally {
      deleteInFlightRef.current = null;
      setDeletingId(null);
    }
  };

  // Group currently visible page slots by doctor-local date
  const groupedSlots = useMemo(() => {
    const groups = [];
    const indexByKey = new Map();
    for (const item of items) {
      const key = formatDateKey(item.starts_at, item.timezone || timezone);
      if (!indexByKey.has(key)) {
        indexByKey.set(key, groups.length);
        groups.push({
          key,
          label: formatDateHeading(item.starts_at, item.timezone || timezone),
          slots: [],
        });
      }
      groups[indexByKey.get(key)].slots.push(item);
    }
    return groups;
  }, [items, timezone]);

  // Group preview slots by date (capped visually so long schedules stay compact)
  const previewByDate = useMemo(() => {
    if (!preview?.slots_to_create) return [];
    const map = new Map();
    for (const s of preview.slots_to_create) {
      const key = formatDateKey(s.starts_at, preview.timezone || timezone);
      if (!map.has(key)) {
        map.set(key, {
          key,
          label: formatDateHeading(s.starts_at, preview.timezone || timezone),
          slots: [],
        });
      }
      map.get(key).slots.push(s);
    }
    return Array.from(map.values());
  }, [preview, timezone]);

  const pageStart = totalFiltered === 0 ? 0 : (page - 1) * PAGE_SIZE + 1;
  const pageEnd = Math.min(page * PAGE_SIZE, totalFiltered);

  const filterChips = [
    { key: "available", label: "Available", count: counts.available },
    { key: "booked", label: "Booked", count: counts.booked },
    { key: "expired", label: "Expired", count: counts.expired },
    { key: "all", label: "All", count: counts.all },
  ];

  return (
    <div className="w-full font-sans text-[#162623]">
      <div className="mx-auto max-w-7xl space-y-5">
        {/* Top Row: Heading aligned horizontally with configured summary */}
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div className="min-w-0">
            <h1 className="text-2xl font-bold tracking-tight text-[#162623] leading-tight">
              Consultation Availability
            </h1>
            <p className="text-xs sm:text-sm text-[#577877] mt-0.5">
              Configure your open consultation hours for real-time patient
              appointment booking.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2 shrink-0">
            <span className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full bg-white border border-[#577877]/15 text-[#577877] text-xs font-semibold">
              <span className="material-symbols-outlined text-sm text-[#185A4D]">
                public
              </span>
              <span>
                {timezone} ({tzShort})
              </span>
            </span>
            <span
              data-testid="configured-slots-badge"
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full bg-[#EEF6F3] text-[#185A4D] text-xs font-bold"
            >
              <span className="material-symbols-outlined text-sm">schedule</span>
              <span>
                {counts.all} Configured Slot{counts.all === 1 ? "" : "s"}
              </span>
            </span>
          </div>
        </div>

        {/* Summary KPI Strip */}
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-3 sm:gap-4">
          {[
            {
              key: "all",
              label: "Total",
              value: counts.all,
              hint: "All non-deleted slots",
              icon: "calendar_view_month",
              accent: "text-[#162623]",
            },
            {
              key: "available",
              label: "Available",
              value: counts.available,
              hint: "Open for booking",
              icon: "event_available",
              accent: "text-emerald-700",
            },
            {
              key: "booked",
              label: "Booked",
              value: counts.booked,
              hint: "Reserved or confirmed",
              icon: "event_seat",
              accent: "text-amber-700",
            },
            {
              key: "expired",
              label: "Expired",
              value: counts.expired,
              hint: "Past historical slots",
              icon: "history",
              accent: "text-rose-700",
            },
          ].map((stat) => (
            <button
              key={stat.key}
              type="button"
              onClick={() => handleFilterChange(stat.key)}
              className={`rounded-2xl bg-white px-4 py-3 border text-left transition cursor-pointer shadow-2xs flex items-center justify-between gap-2 ${
                filterStatus === stat.key
                  ? "border-[#185A4D] ring-1 ring-[#185A4D]/20"
                  : "border-[#577877]/15 hover:border-[#185A4D]/40"
              }`}
            >
              <div className="min-w-0">
                <p className="text-[11px] font-semibold uppercase tracking-wider text-[#577877]">
                  {stat.label}
                </p>
                <p
                  data-testid={`stat-${stat.key}`}
                  className={`text-xl font-bold leading-tight mt-0.5 ${stat.accent}`}
                >
                  {stat.value}
                </p>
                <p className="text-[11px] text-[#577877]/90 truncate">
                  {stat.hint}
                </p>
              </div>
              <div className="w-9 h-9 rounded-xl bg-[#EEF6F3] text-[#185A4D] flex items-center justify-center shrink-0">
                <span className="material-symbols-outlined text-lg">
                  {stat.icon}
                </span>
              </div>
            </button>
          ))}
        </div>

        {/* Add Slot Configuration Card */}
        <section className="rounded-2xl bg-white p-4 sm:p-5 border border-[#577877]/15 shadow-xs space-y-4">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 border-b border-[#577877]/15 pb-3">
            <div className="flex flex-wrap items-center gap-2 min-w-0">
              <h2 className="text-xs sm:text-sm font-bold uppercase tracking-wider text-[#185A4D] flex items-center gap-1.5">
                <span className="material-symbols-outlined text-base">
                  calendar_add_on
                </span>
                <span>Configure Availability Hours</span>
              </h2>
              <span className="text-[11px] text-[#577877] font-medium">
                · Times in {timezone} ({tzShort})
              </span>
            </div>

            <div className="flex items-center gap-1 bg-[#F0F5F7] p-1 rounded-xl text-xs font-semibold shrink-0 self-start sm:self-auto">
              <button
                type="button"
                onClick={() => {
                  setMode("single");
                  setMessage("");
                  setErrorMsg("");
                }}
                className={`px-3 py-1.5 rounded-lg transition cursor-pointer whitespace-nowrap ${
                  mode === "single"
                    ? "bg-[#185A4D] text-white shadow-xs font-bold"
                    : "text-[#577877] hover:text-[#162623]"
                }`}
              >
                Single Slot
              </button>
              <button
                type="button"
                onClick={() => {
                  setMode("recurring");
                  setMessage("");
                  setErrorMsg("");
                }}
                className={`px-3 py-1.5 rounded-lg transition cursor-pointer flex items-center gap-1 whitespace-nowrap ${
                  mode === "recurring"
                    ? "bg-[#185A4D] text-white shadow-xs font-bold"
                    : "text-[#577877] hover:text-[#162623]"
                }`}
              >
                <span className="material-symbols-outlined text-sm">repeat</span>
                <span>Recurring Shift Template</span>
              </button>
            </div>
          </div>

          {mode === "single" ? (
            <form onSubmit={submitSingle} noValidate className="space-y-3">
              <div className="grid grid-cols-1 md:grid-cols-12 gap-3 items-end">
                <div className="md:col-span-4 space-y-1">
                  <label
                    htmlFor="single-starts-at"
                    className="text-xs font-semibold text-[#577877] flex items-center justify-between gap-2"
                  >
                    <span>Start Time</span>
                    <span className="text-[10px] font-bold text-[#185A4D]">
                      {tzShort}
                    </span>
                  </label>
                  <input
                    id="single-starts-at"
                    required
                    type="datetime-local"
                    value={form.starts_at}
                    onChange={(e) => {
                      setMessage("");
                      setErrorMsg("");
                      const nextStart = e.target.value;
                      setForm((prev) => ({ ...prev, starts_at: nextStart }));
                    }}
                    className="w-full rounded-xl border border-[#577877]/25 px-3 py-2 text-xs text-[#162623] bg-[#F9FBFA] focus:bg-white focus:border-[#185A4D] focus:ring-2 focus:ring-[#185A4D]/15 focus:outline-none transition"
                  />
                </div>

                <div className="md:col-span-4 space-y-1">
                  <label
                    htmlFor="single-ends-at"
                    className="text-xs font-semibold text-[#577877] flex items-center justify-between gap-2"
                  >
                    <span>End Time</span>
                    <span className="text-[10px] font-bold text-[#185A4D]">
                      {tzShort}
                    </span>
                  </label>
                  <input
                    id="single-ends-at"
                    required
                    type="datetime-local"
                    value={form.ends_at}
                    onChange={(e) => {
                      setMessage("");
                      setErrorMsg("");
                      setForm((prev) => ({ ...prev, ends_at: e.target.value }));
                    }}
                    className="w-full rounded-xl border border-[#577877]/25 px-3 py-2 text-xs text-[#162623] bg-[#F9FBFA] focus:bg-white focus:border-[#185A4D] focus:ring-2 focus:ring-[#185A4D]/15 focus:outline-none transition"
                  />
                </div>

                <div className="md:col-span-2 space-y-1">
                  <span className="text-xs font-semibold text-[#577877] block">
                    Duration
                  </span>
                  <div
                    data-testid="single-duration-badge"
                    className={`w-full rounded-xl border px-3 py-2 text-xs font-bold flex items-center justify-center whitespace-nowrap ${
                      singleValidation.durationMinutes == null
                        ? "bg-[#F9FBFA] border-[#577877]/20 text-[#577877]"
                        : allowedDurations.includes(
                              singleValidation.durationMinutes,
                            ) && singleValidation.valid
                          ? "bg-[#EEF6F3] border-[#185A4D]/25 text-[#185A4D]"
                          : "bg-rose-50 border-rose-200 text-rose-700"
                    }`}
                  >
                    {singleValidation.durationMinutes != null
                      ? `${singleValidation.durationMinutes} min`
                      : `Default ${defaultDuration}m`}
                  </div>
                </div>

                <div className="md:col-span-2">
                  <button
                    disabled={submitting || !singleValidation.valid}
                    type="submit"
                    className="w-full inline-flex items-center justify-center gap-1.5 px-4 py-2 rounded-xl bg-[#185A4D] hover:bg-[#124B3E] text-white text-xs font-bold shadow-xs transition cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap"
                  >
                    <span className="material-symbols-outlined text-base">
                      add
                    </span>
                    <span>{submitting ? "Saving…" : "Add Slot"}</span>
                  </button>
                </div>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                <span className="text-[#577877]">
                  Allowed durations: {allowedDurations.join(", ")} minutes.
                  Adjacent back-to-back slots are permitted.
                </span>
                {singleValidation.error && (
                  <span
                    role="alert"
                    className="font-semibold text-rose-700 flex items-center gap-1"
                  >
                    <span className="material-symbols-outlined text-sm">
                      warning
                    </span>
                    <span>{singleValidation.error}</span>
                  </span>
                )}
              </div>
            </form>
          ) : (
            <form onSubmit={submitRecurring} noValidate className="space-y-3.5 text-xs">
              {/* Days of Week Selector */}
              <div className="space-y-1.5">
                <label className="font-bold text-[#162623] block">
                  Recurring Days of the Week
                </label>
                <div className="flex flex-wrap gap-1.5">
                  {WEEKDAYS.map((d) => {
                    const selected = recurringForm.days_of_week.includes(d.idx);
                    return (
                      <button
                        key={d.idx}
                        type="button"
                        onClick={() => toggleDay(d.idx)}
                        aria-pressed={selected}
                        title={d.full}
                        className={`px-3 py-1.5 rounded-xl font-semibold border transition cursor-pointer flex items-center gap-1 ${
                          selected
                            ? "bg-[#185A4D] text-white border-[#185A4D] shadow-xs"
                            : "bg-white text-[#577877] border-[#577877]/25 hover:border-[#185A4D]"
                        }`}
                      >
                        {selected && (
                          <span className="material-symbols-outlined text-xs">
                            check
                          </span>
                        )}
                        <span>{d.full}</span>
                      </button>
                    );
                  })}
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3">
                <div className="space-y-1">
                  <label
                    htmlFor="rec-start-date"
                    className="font-bold text-[#162623] block"
                  >
                    Start Date ({tzShort})
                  </label>
                  <input
                    id="rec-start-date"
                    type="date"
                    required
                    value={recurringForm.start_date}
                    onChange={(e) =>
                      updateRecurringField({ start_date: e.target.value })
                    }
                    className="w-full rounded-xl border border-[#577877]/25 px-3 py-2 bg-[#F9FBFA] focus:bg-white text-xs text-[#162623] focus:border-[#185A4D] focus:outline-none"
                  />
                </div>

                <div className="space-y-1">
                  <label
                    htmlFor="rec-end-date"
                    className="font-bold text-[#162623] block"
                  >
                    End Date ({tzShort})
                  </label>
                  <input
                    id="rec-end-date"
                    type="date"
                    required
                    value={recurringForm.end_date}
                    onChange={(e) =>
                      updateRecurringField({ end_date: e.target.value })
                    }
                    className="w-full rounded-xl border border-[#577877]/25 px-3 py-2 bg-[#F9FBFA] focus:bg-white text-xs text-[#162623] focus:border-[#185A4D] focus:outline-none"
                  />
                </div>

                <div className="space-y-1">
                  <label
                    htmlFor="rec-start-time"
                    className="font-bold text-[#162623] block"
                  >
                    Shift Start Time
                  </label>
                  <input
                    id="rec-start-time"
                    type="time"
                    required
                    value={recurringForm.start_time}
                    onChange={(e) =>
                      updateRecurringField({ start_time: e.target.value })
                    }
                    className="w-full rounded-xl border border-[#577877]/25 px-3 py-2 bg-[#F9FBFA] focus:bg-white text-xs text-[#162623] focus:border-[#185A4D] focus:outline-none"
                  />
                </div>

                <div className="space-y-1">
                  <label
                    htmlFor="rec-end-time"
                    className="font-bold text-[#162623] flex items-center justify-between gap-1"
                  >
                    <span>Shift End Time</span>
                    {recurringForm.end_time &&
                      recurringForm.start_time &&
                      recurringForm.end_time < recurringForm.start_time && (
                        <span className="text-emerald-700 font-bold bg-emerald-50 px-1.5 py-0.5 rounded text-[10px]">
                          +1 Day
                        </span>
                      )}
                  </label>
                  <input
                    id="rec-end-time"
                    type="time"
                    required
                    value={recurringForm.end_time}
                    onChange={(e) =>
                      updateRecurringField({ end_time: e.target.value })
                    }
                    className="w-full rounded-xl border border-[#577877]/25 px-3 py-2 bg-[#F9FBFA] focus:bg-white text-xs text-[#162623] focus:border-[#185A4D] focus:outline-none"
                  />
                </div>

                <div className="space-y-1">
                  <label
                    htmlFor="rec-duration"
                    className="font-bold text-[#162623] block"
                  >
                    Consultation Duration
                  </label>
                  <select
                    id="rec-duration"
                    value={recurringForm.slot_duration_minutes}
                    onChange={(e) =>
                      updateRecurringField({
                        slot_duration_minutes: Number(e.target.value),
                      })
                    }
                    className="w-full rounded-xl border border-[#577877]/25 px-3 py-2 bg-[#F9FBFA] focus:bg-white text-xs text-[#162623] focus:border-[#185A4D] focus:outline-none"
                  >
                    {allowedDurations.map((d) => (
                      <option key={d} value={d}>
                        {d} Minutes
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              {!recurringValidation.valid && recurringValidation.error && (
                <p
                  role="alert"
                  className="text-[11px] font-semibold text-rose-700 flex items-center gap-1"
                >
                  <span className="material-symbols-outlined text-sm">
                    warning
                  </span>
                  <span>{recurringValidation.error}</span>
                </p>
              )}

              {/* Action Row */}
              <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                <p className="text-[11px] text-[#577877]">
                  Selected duration:{" "}
                  <strong className="text-[#162623]">
                    {recurringForm.slot_duration_minutes} min
                  </strong>{" "}
                  · Preview checks all existing slots and booked appointments in{" "}
                  <strong className="text-[#162623]">{timezone}</strong>.
                </p>
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    disabled={previewing || submitting || !recurringValidation.valid}
                    onClick={handlePreviewRecurring}
                    className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-[#EEF6F3] hover:bg-[#185A4D]/15 text-[#185A4D] text-xs font-bold transition cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    <span className="material-symbols-outlined text-base">
                      preview
                    </span>
                    <span>
                      {previewing ? "Previewing…" : "Preview Generated Slots"}
                    </span>
                  </button>
                  <button
                    disabled={
                      submitting ||
                      previewing ||
                      !recurringValidation.valid ||
                      (preview !== null &&
                        (preview.slots_to_create_count ?? 0) === 0)
                    }
                    type="submit"
                    className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-[#185A4D] hover:bg-[#124B3E] text-white text-xs font-bold shadow-xs transition cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    <span className="material-symbols-outlined text-base">
                      auto_mode
                    </span>
                    <span>
                      {submitting
                        ? "Creating Slots…"
                        : preview
                          ? `Confirm & Create ${preview.slots_to_create_count} Slot${preview.slots_to_create_count === 1 ? "" : "s"}`
                          : "Preview & Confirm"}
                    </span>
                  </button>
                </div>
              </div>

              {/* Recurring Preview Panel */}
              {preview && (
                <div
                  data-testid="recurring-preview-panel"
                  className="rounded-xl bg-[#F9FBFA] border border-[#185A4D]/20 p-3.5 space-y-3"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <p className="text-xs font-bold text-[#162623] flex items-center gap-1.5">
                      <span className="material-symbols-outlined text-base text-[#185A4D]">
                        fact_check
                      </span>
                      <span>
                        Schedule Preview ({preview.start_date} to{" "}
                        {preview.end_date})
                      </span>
                    </p>
                    <div className="flex flex-wrap items-center gap-2 text-[11px] font-bold">
                      <span className="px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-800 border border-emerald-200/70">
                        {preview.slots_to_create_count} to create
                      </span>
                      {preview.conflicting_count > 0 && (
                        <span className="px-2 py-0.5 rounded-full bg-amber-50 text-amber-800 border border-amber-200/70">
                          {preview.conflicting_count} conflicting (skipped)
                        </span>
                      )}
                      {preview.skipped_past_count > 0 && (
                        <span className="px-2 py-0.5 rounded-full bg-slate-100 text-slate-700 border border-slate-200">
                          {preview.skipped_past_count} past skipped
                        </span>
                      )}
                    </div>
                  </div>

                  {previewByDate.length > 0 && (
                    <div className="max-h-40 overflow-y-auto space-y-2 pr-1">
                      {previewByDate.slice(0, 14).map((group) => (
                        <div key={group.key} className="space-y-1">
                          <p className="text-[11px] font-bold text-[#577877]">
                            {group.label} ({group.slots.length})
                          </p>
                          <div className="flex flex-wrap gap-1.5">
                            {group.slots.map((s) => (
                              <span
                                key={s.starts_at}
                                className="px-2 py-0.5 rounded-lg bg-white border border-[#577877]/20 text-[11px] text-[#162623] font-medium"
                              >
                                {formatTimeRange(
                                  s.starts_at,
                                  s.ends_at,
                                  preview.timezone || timezone,
                                )}
                              </span>
                            ))}
                          </div>
                        </div>
                      ))}
                      {previewByDate.length > 14 && (
                        <p className="text-[11px] text-[#577877] italic">
                          + {previewByDate.length - 14} more day(s) in preview…
                        </p>
                      )}
                    </div>
                  )}

                  {Array.isArray(preview.conflicting_slots) &&
                    preview.conflicting_slots.length > 0 && (
                      <div className="border-t border-[#577877]/15 pt-2 space-y-1">
                        <p className="text-[11px] font-bold text-amber-800">
                          Skipped Conflicts ({preview.conflicting_slots.length}):
                        </p>
                        <div className="flex flex-wrap gap-1.5 max-h-24 overflow-y-auto">
                          {preview.conflicting_slots.slice(0, 20).map((c) => (
                            <span
                              key={`${c.starts_at}-${c.reason}`}
                              className="px-2 py-0.5 rounded-lg bg-amber-50 border border-amber-200/80 text-[11px] text-amber-900"
                            >
                              {formatDateHeading(
                                c.starts_at,
                                preview.timezone || timezone,
                              )}{" "}
                              {formatTimeRange(
                                c.starts_at,
                                c.ends_at,
                                preview.timezone || timezone,
                              )}{" "}
                              · {formatConflictReason(c.reason)}
                            </span>
                          ))}
                          {preview.conflicting_slots.length > 20 && (
                            <span className="text-[11px] text-amber-800">
                              + {preview.conflicting_slots.length - 20} more
                            </span>
                          )}
                        </div>
                      </div>
                    )}
                </div>
              )}

              {/* Last Creation Report */}
              {lastRecurringSummary && (
                <div
                  data-testid="recurring-result-summary"
                  className="rounded-xl bg-emerald-50/70 border border-emerald-200 px-3.5 py-2.5 flex flex-wrap items-center gap-3 text-[11px] font-semibold text-emerald-900"
                >
                  <span>
                    Range: {lastRecurringSummary.start_date} to{" "}
                    {lastRecurringSummary.end_date}
                  </span>
                  <span>Created: {lastRecurringSummary.slots_created}</span>
                  <span>
                    Conflicting / Skipped:{" "}
                    {lastRecurringSummary.conflicting_count}
                  </span>
                  {lastRecurringSummary.skipped_past_count > 0 && (
                    <span>
                      Past Skipped: {lastRecurringSummary.skipped_past_count}
                    </span>
                  )}
                </div>
              )}
            </form>
          )}

          {/* Status Feedback Banners */}
          {message && (
            <div
              role="status"
              className="p-3 rounded-xl bg-emerald-50 border border-emerald-200 text-emerald-800 text-xs font-semibold flex items-center gap-2"
            >
              <span className="material-symbols-outlined text-base text-emerald-600 shrink-0">
                check_circle
              </span>
              <span>{message}</span>
            </div>
          )}

          {errorMsg && (
            <div
              role="alert"
              className="p-3 rounded-xl bg-rose-50 border border-rose-200 text-rose-800 text-xs font-semibold flex items-center gap-2"
            >
              <span className="material-symbols-outlined text-base text-rose-600 shrink-0">
                error
              </span>
              <span>{errorMsg}</span>
            </div>
          )}
        </section>

        {/* Configured Slots List */}
        <section className="space-y-3 pb-4">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 border-b border-[#577877]/15 pb-3">
            <h3 className="text-sm font-bold text-[#162623] flex flex-wrap items-center gap-x-2 gap-y-0.5">
              <span>Configured Slots</span>
              <span className="text-xs text-[#577877] font-normal">
                {totalFiltered > 0
                  ? `Showing ${pageStart}–${pageEnd} of ${totalFiltered} ${filterStatus === "all" ? "total" : filterStatus}`
                  : `0 ${filterStatus === "all" ? "total" : filterStatus}`}
              </span>
            </h3>

            {/* Status Filter Chips */}
            <div className="flex items-center gap-1.5 text-xs font-semibold flex-wrap">
              {filterChips.map((chip) => (
                <button
                  key={chip.key}
                  type="button"
                  onClick={() => handleFilterChange(chip.key)}
                  aria-pressed={filterStatus === chip.key}
                  className={`px-3 py-1 rounded-full transition cursor-pointer inline-flex items-center gap-1.5 ${
                    filterStatus === chip.key
                      ? "bg-[#185A4D] text-white font-bold shadow-xs"
                      : "bg-[#EEF6F3] text-[#185A4D] hover:bg-[#185A4D]/10"
                  }`}
                >
                  <span>{chip.label}</span>
                  <span
                    className={`text-[10px] px-1.5 py-0.2 rounded-full ${
                      filterStatus === chip.key
                        ? "bg-white/20 text-white"
                        : "bg-white text-[#185A4D]"
                    }`}
                  >
                    {chip.count}
                  </span>
                </button>
              ))}
            </div>
          </div>

          {loading ? (
            <div className="rounded-2xl bg-white p-8 text-center text-[#577877] text-xs font-medium space-y-2 border border-[#577877]/15">
              <span className="material-symbols-outlined animate-spin text-2xl text-[#185A4D]">
                sync
              </span>
              <p>Loading schedule availability…</p>
            </div>
          ) : loadError ? (
            <div
              role="alert"
              className="rounded-2xl bg-white p-6 border border-rose-200 flex flex-col sm:flex-row sm:items-center justify-between gap-3"
            >
              <div className="flex items-start gap-2.5 text-xs text-rose-800">
                <span className="material-symbols-outlined text-xl text-rose-600 shrink-0">
                  error
                </span>
                <div>
                  <p className="font-bold">Unable to load availability slots</p>
                  <p className="mt-0.5">{loadError}</p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => load(filterStatus, page)}
                className="px-4 py-2 rounded-xl bg-[#185A4D] hover:bg-[#124B3E] text-white text-xs font-bold transition cursor-pointer shrink-0 self-start sm:self-center"
              >
                Retry
              </button>
            </div>
          ) : items.length === 0 ? (
            <div className="rounded-2xl bg-white p-8 text-center text-[#577877] text-xs font-medium space-y-1.5 border border-[#577877]/15">
              <span className="material-symbols-outlined text-3xl text-[#185A4D]">
                event_busy
              </span>
              <p className="font-bold text-[#162623]">
                {filterStatus === "all"
                  ? "No Availability Slots Configured"
                  : `No ${filterStatus} slots found`}
              </p>
              <p className="text-[#577877]">
                {filterStatus === "all"
                  ? "Add your available consultation hours above so patients can book appointments with you."
                  : `There are currently no slots with status '${filterStatus}'. Try switching filters or add new slots above.`}
              </p>
            </div>
          ) : (
            <div className="space-y-4">
              {groupedSlots.map((group) => (
                <div key={group.key} className="space-y-2">
                  <div className="flex items-center justify-between gap-2 px-1">
                    <h4 className="text-xs font-bold text-[#185A4D] uppercase tracking-wider">
                      {group.label}
                    </h4>
                    <span className="text-[11px] font-semibold text-[#577877]">
                      {group.slots.length} slot
                      {group.slots.length === 1 ? "" : "s"}
                    </span>
                  </div>
                  <div className="grid grid-cols-1 gap-2">
                    {group.slots.map((item) => {
                      const slotTz = item.timezone || timezone;
                      const slotTzShort = getShortTzLabel(slotTz);
                      const normalizedStatus = String(
                        item.status || "available",
                      ).toLowerCase();
                      const isAvailable = normalizedStatus === "available";
                      const isExpired = normalizedStatus === "expired";
                      const isDeleting = deletingId === item.id;
                      const durationMin =
                        typeof item.duration_minutes === "number"
                          ? item.duration_minutes
                          : Math.max(
                              0,
                              Math.round(
                                (new Date(item.ends_at) -
                                  new Date(item.starts_at)) /
                                  60000,
                              ),
                            );

                      return (
                        <div
                          key={item.id}
                          data-testid="availability-slot-card"
                          className="rounded-xl bg-white px-3.5 py-2.5 border border-[#577877]/15 shadow-2xs hover:shadow-xs transition flex flex-col sm:flex-row sm:items-center justify-between gap-2"
                        >
                          <div className="flex items-center gap-3 min-w-0">
                            <div
                              className={`w-8 h-8 rounded-lg flex items-center justify-center shrink-0 ${
                                isAvailable
                                  ? "bg-[#EEF6F3] text-[#185A4D]"
                                  : isExpired
                                    ? "bg-rose-50 text-rose-800"
                                    : "bg-amber-50 text-amber-800"
                              }`}
                            >
                              <span className="material-symbols-outlined text-lg">
                                {isAvailable
                                  ? "event_available"
                                  : isExpired
                                    ? "event_busy"
                                    : "event_seat"}
                              </span>
                            </div>
                            <div className="min-w-0">
                              <p className="text-xs font-bold text-[#162623] truncate">
                                {formatTimeRange(
                                  item.starts_at,
                                  item.ends_at,
                                  slotTz,
                                )}{" "}
                                <span className="font-semibold text-[#577877]">
                                  {slotTzShort}
                                </span>
                              </p>
                              <p className="text-[11px] text-[#577877] truncate">
                                {durationMin} min · {slotTz}
                              </p>
                            </div>
                          </div>

                          <div className="flex items-center justify-between sm:justify-end gap-2.5 border-t sm:border-t-0 pt-2 sm:pt-0 border-[#577877]/10 shrink-0">
                            <span
                              className={`inline-block px-2.5 py-0.5 rounded-full text-[10px] font-bold uppercase tracking-wider ${
                                isAvailable
                                  ? "bg-emerald-50 text-emerald-800 border border-emerald-200/60"
                                  : isExpired
                                    ? "bg-rose-50 text-rose-800 border border-rose-200/60"
                                    : "bg-amber-50 text-amber-800 border border-amber-200/60"
                              }`}
                            >
                              {normalizedStatus.toUpperCase()}
                            </span>

                            {isAvailable && (
                              <button
                                type="button"
                                disabled={isDeleting}
                                onClick={() => handleDelete(item.id)}
                                className="p-1.5 rounded-lg text-[#577877] hover:text-rose-600 hover:bg-rose-50 transition cursor-pointer disabled:opacity-50"
                                title="Delete slot"
                                aria-label="Delete slot"
                              >
                                <span className="material-symbols-outlined text-base">
                                  delete
                                </span>
                              </button>
                            )}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              ))}

              {/* Pagination Controls */}
              {totalPages > 1 && (
                <div
                  data-testid="availability-pagination"
                  className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-[#577877]/10 text-xs"
                >
                  <span className="text-[#577877]">
                    Page <strong className="text-[#162623]">{page}</strong> of{" "}
                    <strong className="text-[#162623]">{totalPages}</strong> (
                    {totalFiltered} slots)
                  </span>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      disabled={page <= 1 || loading}
                      onClick={() => setPage((p) => Math.max(1, p - 1))}
                      className="px-3 py-1.5 rounded-lg bg-white border border-[#577877]/20 text-[#162623] font-semibold hover:bg-[#EEF6F3] transition cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed"
                    >
                      Previous
                    </button>
                    <button
                      type="button"
                      disabled={page >= totalPages || loading}
                      onClick={() =>
                        setPage((p) => Math.min(totalPages, p + 1))
                      }
                      className="px-3 py-1.5 rounded-lg bg-white border border-[#577877]/20 text-[#162623] font-semibold hover:bg-[#EEF6F3] transition cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed"
                    >
                      Next
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
