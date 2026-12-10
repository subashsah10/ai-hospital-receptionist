const IN = { timeZone: "Asia/Kolkata", hour: "numeric", minute: "2-digit" } as const;
const time = new Intl.DateTimeFormat("en-IN", { ...IN, second: "2-digit" });
const day = new Intl.DateTimeFormat("en-IN", { ...IN, weekday: "short", day: "numeric", month: "short" });

export const clock = (iso: string) => time.format(new Date(iso));
export const when = (iso: string) => day.format(new Date(iso));
/** "CHEST_PAIN" -> "Chest pain" */
export const words = (code: string) => {
  const s = code.replaceAll("_", " ").toLowerCase();
  return s.charAt(0).toUpperCase() + s.slice(1);
};
