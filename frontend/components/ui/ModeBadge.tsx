import { Mode } from "@/lib/types";

interface ModeBadgeProps {
  mode: Mode;
  className?: string;
}

const MODE_LABELS: Record<Mode, string> = {
  AI_ACTIVE: "الـ AI شغال",
  // The customer asked for a person (or the AI handed over): the broker must act.
  HANDOFF_PENDING: "طلب يكلم وسيط",
  HUMAN_ACTIVE: "الموظف مستلم",
  CLOSED: "مقفولة",
};

export default function ModeBadge({ mode, className = "" }: ModeBadgeProps) {
  const label = MODE_LABELS[mode] || mode;
  const waiting = mode === "HANDOFF_PENDING";

  return (
    <span
      style={waiting ? undefined : { backgroundColor: "#3F3F3A", color: "#E4E1D8" }}
      className={`inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs select-none ${
        waiting ? "bg-warm text-white font-bold" : "font-medium border border-line/30"
      } ${className}`}
    >
      {waiting && <span className="w-2 h-2 rounded-full bg-white pulse-ring" aria-hidden="true" />}
      {label}
    </span>
  );
}
