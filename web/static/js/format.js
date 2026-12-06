export function fmtTime(seconds) {
  const total = Math.max(0, Math.floor(Number(seconds) || 0));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

export function fmtHms(epoch) {
  const date = new Date(Number(epoch) * 1000);
  if (Number.isNaN(date.getTime())) return "";
  const pad = (n) => String(n).padStart(2, "0");
  return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

export function yearOf(value) {
  const match = /(?<![0-9])(1[89][0-9]{2}|[2-9][0-9]{3})(?![0-9])/.exec(String(value ?? ""));
  return match ? match[1] : "";
}
