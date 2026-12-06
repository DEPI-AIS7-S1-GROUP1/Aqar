// Display helpers. Unknown (null/undefined/blank) shows "غير متوفر", never 0 and never blank.

export const UNKNOWN = "غير متوفر";

export function formatValue(val: unknown): string {
  if (val === null || val === undefined || val === "") return UNKNOWN;
  if (Array.isArray(val)) return val.length > 0 ? val.join("، ") : UNKNOWN;
  if (typeof val === "number") return val.toLocaleString("ar-EG");
  return String(val);
}

export function formatEgp(val: number | null | undefined): string {
  if (val === null || val === undefined) return UNKNOWN;
  return `${Math.round(val).toLocaleString("ar-EG")} ج.م`;
}

export function formatPct(val: number | null | undefined): string {
  if (val === null || val === undefined) return UNKNOWN;
  return `${val.toLocaleString("ar-EG")}٪`;
}

export function formatDate(iso: string | null | undefined): string {
  if (!iso) return UNKNOWN;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return UNKNOWN;
  return d.toLocaleDateString("ar-EG", { year: "numeric", month: "long" });
}

export function formatTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleTimeString("ar-EG", { hour: "2-digit", minute: "2-digit" });
}

/** "منذ 5 دقائق" style. `now` is passed in so render stays pure. */
export function relativeTime(iso: string, now: number): string {
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return UNKNOWN;
  const mins = Math.max(0, Math.round((now - t) / 60000));
  if (mins < 1) return "دلوقتي";
  if (mins < 60) return `منذ ${mins.toLocaleString("ar-EG")} دقيقة`;
  const hours = Math.round(mins / 60);
  if (hours < 24) return `منذ ${hours.toLocaleString("ar-EG")} ساعة`;
  const days = Math.round(hours / 24);
  return `منذ ${days.toLocaleString("ar-EG")} يوم`;
}

export const AREAS: { key: string; label: string; short: string }[] = [
  { key: "new_cairo", label: "القاهرة الجديدة (التجمع)", short: "التجمع" },
  { key: "sheikh_zayed", label: "الشيخ زايد", short: "زايد" },
  { key: "october_6", label: "6 أكتوبر", short: "أكتوبر" },
  { key: "new_capital", label: "العاصمة الإدارية", short: "العاصمة" },
  { key: "mostakbal_city", label: "مستقبل سيتي", short: "مستقبل" },
  {
    key: "north_coast_ras_el_hekma",
    label: "الساحل الشمالي - رأس الحكمة",
    short: "الساحل",
  },
  { key: "maadi", label: "المعادي", short: "المعادي" },
];

export function areaLabel(key: string | null | undefined): string {
  if (!key) return UNKNOWN;
  return AREAS.find((a) => a.key === key)?.label ?? key;
}

export const FREQUENCY_LABEL: Record<string, string> = {
  monthly: "شهري",
  quarterly: "ربع سنوي",
};

export const TIMELINE_LABEL: Record<string, string> = {
  "0-3m": "خلال 3 شهور",
  "3-12m": "من 3 لـ 12 شهر",
  "12m+": "أكتر من سنة",
  unknown: UNKNOWN,
};

export const PURPOSE_LABEL: Record<string, string> = {
  live: "سكن",
  invest: "استثمار",
};

export const TRIGGER_LABEL: Record<string, string> = {
  visit_or_reserve: "طلب معاينة أو حجز",
  hot_visit_or_reserve: "طلب معاينة أو حجز",
  repeat_visit: "طلب معاينة أكتر من مرة",
  human_request: "طلب يكلم حد من الفريق",
  sensitive_topic: "موضوع حساس (خصم / عقد)",
  ai_failure: "المساعد محتاج مساعدة",
  off_topic_limit: "رسائل كتير بره الموضوع",
};

const UNIT_TYPE_LABEL: Record<string, string> = {
  apartment: "شقة",
  villa: "فيلا",
  townhouse: "تاون هاوس",
  twinhouse: "توين هاوس",
  duplex: "دوبلكس",
  penthouse: "بنتهاوس",
  chalet: "شاليه",
  studio: "ستوديو",
};

/** Broker list "main interest": "sheikh_zayed, 3 bedrooms" -> "الشيخ زايد، ٣ غرف". */
export function interestLabel(text: string | null | undefined): string {
  if (!text) return UNKNOWN;
  return text
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean)
    .map((part) => {
      if (AREAS.some((a) => a.key === part)) return areaLabel(part);
      if (UNIT_TYPE_LABEL[part]) return UNIT_TYPE_LABEL[part];
      const beds = part.match(/^(\d+) bedrooms?$/);
      if (beds) return `${Number(beds[1]).toLocaleString("ar-EG")} غرف`;
      return part;
    })
    .join("، ");
}

const AFFORDABILITY_REASON: Record<string, string> = {
  fit: "فيه وحدات مناسبة لميزانيته",
  tight: "الوحدات على حد ميزانيته",
  not_fit: "الوحدات أعلى من ميزانيته",
  unknown: "مقدرناش نحسب الوحدات تناسب ميزانيته ولا لأ",
};

const FIXED_REASON: Record<string, string> = {
  "confirmed down payment": "العميل أكد المقدم المتاح",
  "confirmed monthly capacity": "العميل أكد القسط الشهري",
  "confirmed area": "العميل أكد المنطقة",
  "visit or reserve request": "طلب معاينة أو حجز",
  "human request": "طلب يكلم وسيط",
};

function points(raw: string): string {
  const n = Number(raw);
  return `(${n > 0 ? "+" : ""}${n.toLocaleString("ar-EG")})`;
}

/** One API score reason ("confirmed down payment: +10") in Egyptian Arabic. */
export function reasonLabel(reason: string): string {
  const text = reason.trim();
  if (text.startsWith("12m+ timeline")) return "ناوي يشتري بعد أكتر من سنة: التقييم مايوصلش Hot";
  const m = text.match(/^(.+?):\s*([+-]?\d+)$/);
  if (!m) return text; // not a known code: shown as sent
  const [, code, pts] = m;
  if (FIXED_REASON[code]) return `${FIXED_REASON[code]} ${points(pts)}`;
  const timeline = code.match(/^timeline (\S+)$/);
  if (timeline) return `ناوي يشتري ${TIMELINE_LABEL[timeline[1]] ?? timeline[1]} ${points(pts)}`;
  const fit = code.match(/^affordability (\w+)$/);
  if (fit) return `${AFFORDABILITY_REASON[fit[1]] ?? fit[1]} ${points(pts)}`;
  return text;
}

/** The customer's name for broker views; never the phone or the email. */
export function customerLabel(name: string | null | undefined): string {
  return name?.trim() || "عميل بدون اسم";
}
