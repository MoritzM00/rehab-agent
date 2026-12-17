/** Small display helpers for the My Rehab side panel. */

const SHORT_MONTHS = [
  "Jan",
  "Feb",
  "Mar",
  "Apr",
  "May",
  "Jun",
  "Jul",
  "Aug",
  "Sep",
  "Oct",
  "Nov",
  "Dec",
] as const;

export function formatShortDate(raw: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(raw.trim());
  if (match) {
    const monthIndex = Number(match[2]) - 1;
    const day = Number(match[3]);
    const month = SHORT_MONTHS[monthIndex];
    if (month && day >= 1 && day <= 31) {
      return `${month} ${day}`;
    }
  }
  const parsed = new Date(raw);
  if (!Number.isNaN(parsed.getTime())) {
    return `${SHORT_MONTHS[parsed.getUTCMonth()]} ${parsed.getUTCDate()}`;
  }
  return raw;
}

export function formatFullDate(raw: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(raw.trim());
  if (match) {
    const year = match[1];
    const monthIndex = Number(match[2]) - 1;
    const day = Number(match[3]);
    const month = SHORT_MONTHS[monthIndex];
    if (month && day >= 1 && day <= 31) {
      return `${month} ${day}, ${year}`;
    }
  }
  const parsed = new Date(raw);
  if (!Number.isNaN(parsed.getTime())) {
    return `${SHORT_MONTHS[parsed.getUTCMonth()]} ${parsed.getUTCDate()}, ${parsed.getUTCFullYear()}`;
  }
  return raw;
}

export function isSafeHttpUrl(url: string | null | undefined): url is string {
  return typeof url === "string" && /^https?:\/\//i.test(url);
}
