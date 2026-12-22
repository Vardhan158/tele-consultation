export function getCleanDoctorName(rawName?: string): string {
  if (!rawName) return 'Dr. Specialist';
  let clean = rawName.trim();
  // Iteratively strip leading doctor prefixes (e.g. Dr, Dr., Doctor, Dr.Ananya, DrDr, etc.)
  while (/^(dr\.?|doctor)/i.test(clean)) {
    clean = clean.replace(/^(dr\.?|doctor)+[:.\s]*/gi, '').trim();
  }
  return `Dr. ${clean}`;
}

export function getNameWithoutDr(rawName?: string): string {
  const cleanDoc = getCleanDoctorName(rawName);
  return cleanDoc.replace(/^Dr\.\s*/i, '');
}

export function getDoctorInitials(rawName?: string): string {
  if (!rawName) return 'D';
  let clean = rawName.trim();
  while (/^(dr\.?|doctor)/i.test(clean)) {
    clean = clean.replace(/^(dr\.?|doctor)+[:.\s]*/gi, '').trim();
  }
  const parts = clean.split(/\s+/);
  if (parts.length >= 2) {
    return (parts[0].charAt(0) + parts[1].charAt(0)).toUpperCase();
  }
  return clean.charAt(0) ? clean.charAt(0).toUpperCase() : 'D';
}

export function normalizeLanguage(lang: string): string {
  if (!lang) return '';
  const trimmed = lang.trim();
  return trimmed.charAt(0).toUpperCase() + trimmed.slice(1).toLowerCase();
}
