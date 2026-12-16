/**
 * Enterprise Animated Loading System for Kaizen Care.
 * Provides CSS shimmer skeletons, button spinners, modal loaders, and full-page initializers.
 * Aligns with Kaizen Care Teal (#25836F / #185A4D) design system and prevents layout shift.
 */

import BrandLogo from "./BrandLogo";

/** Base Shimmer Box Element */
export function Shimmer({ className = "h-4 w-full rounded-md" }) {
  return (
    <div
      className={`relative overflow-hidden bg-[#E5EEF1] dark:bg-slate-700/60 animate-pulse motion-reduce:animate-none ${className}`}
    >
      <div className="absolute inset-0 -translate-x-full bg-gradient-to-r from-transparent via-white/40 dark:via-white/10 to-transparent animate-[shimmer_1.8s_infinite]" />
    </div>
  );
}

/** Full Page Initializing Application Loader */
export function PageLoader({ message = "Initializing Kaizen Care..." }) {
  return (
    <div className="fixed inset-0 z-50 flex flex-col items-center justify-center bg-[#185A4D] text-white p-6 font-sans select-none">
      <div className="relative mb-6">
        <BrandLogo showText={false} iconClassName="w-16 h-16 text-[#A3E2D4] animate-bounce" />
        <div className="absolute -inset-4 rounded-full border-2 border-[#A3E2D4]/20 border-t-[#A3E2D4] animate-spin" />
      </div>
      <div className="flex flex-col items-center space-y-2">
        <span className="text-xl font-bold tracking-tight text-white">{message}</span>
        <span className="text-xs font-semibold tracking-widest uppercase text-[#F0F5F7]/70">
          Personal Telehealth Platform
        </span>
      </div>
    </div>
  );
}

/** Dashboard Metric / Stat Widget Loader */
export function SkeletonWidget({ count = 4 }) {
  return (
    <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-5">
      {Array.from({ length: count }).map((_, idx) => (
        <div key={idx} className="rounded-2xl bg-white border border-[#577877]/20 p-6 space-y-4 shadow-2xs">
          <div className="flex items-center justify-between">
            <Shimmer className="w-12 h-12 rounded-xl" />
            <Shimmer className="w-16 h-5 rounded-full" />
          </div>
          <div className="space-y-2">
            <Shimmer className="h-8 w-20 rounded-lg" />
            <Shimmer className="h-4 w-32 rounded-md" />
            <Shimmer className="h-3 w-24 rounded-md" />
          </div>
        </div>
      ))}
    </div>
  );
}

/** Card Grid / Item Loader */
export function SkeletonCard({ count = 3, columns = 3 }) {
  const colClass =
    columns === 1
      ? "grid-cols-1"
      : columns === 2
      ? "grid-cols-1 md:grid-cols-2"
      : "grid-cols-1 md:grid-cols-2 lg:grid-cols-3";

  return (
    <div className={`grid ${colClass} gap-5`}>
      {Array.from({ length: count }).map((_, idx) => (
        <div key={idx} className="rounded-2xl bg-white border border-[#577877]/20 p-6 space-y-4 shadow-2xs">
          <div className="flex items-center gap-3">
            <Shimmer className="w-10 h-10 rounded-full shrink-0" />
            <div className="space-y-1.5 flex-1 min-w-0">
              <Shimmer className="h-4 w-3/4 rounded-md" />
              <Shimmer className="h-3 w-1/2 rounded-md" />
            </div>
          </div>
          <div className="space-y-2 pt-2 border-t border-[#577877]/10">
            <Shimmer className="h-3.5 w-full rounded-md" />
            <Shimmer className="h-3.5 w-5/6 rounded-md" />
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <Shimmer className="h-8 w-20 rounded-xl" />
            <Shimmer className="h-8 w-24 rounded-xl" />
          </div>
        </div>
      ))}
    </div>
  );
}

/** Table Rows & Columns Loader */
export function SkeletonTable({ rows = 5, cols = 4 }) {
  return (
    <div className="rounded-2xl bg-white border border-[#577877]/20 overflow-hidden shadow-2xs">
      <div className="bg-[#F0F5F7]/80 px-6 py-4 border-b border-[#577877]/15 flex items-center justify-between">
        <Shimmer className="h-5 w-40 rounded-md" />
        <Shimmer className="h-8 w-28 rounded-xl" />
      </div>
      <div className="divide-y divide-[#577877]/10">
        {Array.from({ length: rows }).map((_, rIdx) => (
          <div key={rIdx} className="px-6 py-4 flex items-center justify-between gap-4">
            {Array.from({ length: cols }).map((_, cIdx) => (
              <Shimmer
                key={cIdx}
                className={`h-4 rounded-md ${
                  cIdx === 0 ? "w-1/3" : cIdx === 1 ? "w-1/4" : cIdx === 2 ? "w-1/6" : "w-16"
                }`}
              />
            ))}
          </div>
        ))}
      </div>
    </div>
  );
}

/** Profile Header & Form Loader */
export function SkeletonProfile() {
  return (
    <div className="space-y-6">
      <div className="rounded-2xl bg-white border border-[#577877]/20 p-6 sm:p-8 flex flex-col sm:flex-row items-center gap-6 shadow-2xs">
        <Shimmer className="w-24 h-24 rounded-full shrink-0" />
        <div className="space-y-2 flex-1 text-center sm:text-left min-w-0">
          <Shimmer className="h-6 w-48 mx-auto sm:mx-0 rounded-md" />
          <Shimmer className="h-4 w-36 mx-auto sm:mx-0 rounded-md" />
          <Shimmer className="h-3.5 w-64 mx-auto sm:mx-0 rounded-md" />
        </div>
      </div>
      <div className="rounded-2xl bg-white border border-[#577877]/20 p-6 sm:p-8 space-y-4 shadow-2xs">
        <Shimmer className="h-5 w-32 rounded-md" />
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
          {Array.from({ length: 4 }).map((_, idx) => (
            <div key={idx} className="space-y-1.5">
              <Shimmer className="h-3 w-20 rounded-md" />
              <Shimmer className="h-10 w-full rounded-xl" />
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

/** Vertical List / Documents Loader */
export function SkeletonList({ count = 4 }) {
  return (
    <div className="space-y-3">
      {Array.from({ length: count }).map((_, idx) => (
        <div key={idx} className="rounded-2xl bg-white border border-[#577877]/20 p-4 flex items-center justify-between gap-4 shadow-2xs">
          <div className="flex items-center gap-3 flex-1 min-w-0">
            <Shimmer className="w-10 h-10 rounded-xl shrink-0" />
            <div className="space-y-1.5 flex-1 min-w-0">
              <Shimmer className="h-4 w-1/2 rounded-md" />
              <Shimmer className="h-3 w-1/3 rounded-md" />
            </div>
          </div>
          <Shimmer className="w-20 h-8 rounded-xl shrink-0" />
        </div>
      ))}
    </div>
  );
}

/** Button Spinner / Loader Indicator */
export function ButtonLoader({ loading = false, children, label = "Processing..." }) {
  if (loading) {
    return (
      <span className="inline-flex items-center gap-2">
        <span className="w-4 h-4 border-2 border-current border-t-transparent rounded-full animate-spin shrink-0" />
        <span>{label}</span>
      </span>
    );
  }
  return children;
}

/** Modal Content Loader Overlay */
export function ModalLoader({ message = "Loading details..." }) {
  return (
    <div className="p-8 text-center space-y-3 bg-[#F0F5F7]/50 rounded-2xl">
      <div className="w-8 h-8 border-3 border-[#25836F]/20 border-t-[#25836F] rounded-full animate-spin mx-auto" />
      <p className="text-xs font-bold text-[#162623]">{message}</p>
    </div>
  );
}
