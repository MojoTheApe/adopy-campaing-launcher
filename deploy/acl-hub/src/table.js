// ACL-3160: моноширинная таблица для Telegram (<pre>), ширина под телефон.
import { escapeHtml as h } from "./telegram.js";

export const NAME_MAX = 10;          // колонка «Менеджер»
export const TABLE_MAX = 34;         // ширина строки под телефон
export const DASH = "–";

const cut = (s, n) => (s.length > n ? s.slice(0, n - 1) + "…" : s);

// Короткие имена: первое слово; при совпадении — первое слово + первая буква второго; иначе полное. Не длиннее NAME_MAX.
export function shortNames(names) {
  const first = (n) => String(n).trim().split(/\s+/)[0] || String(n);
  const withInitial = (n) => { const w = String(n).trim().split(/\s+/); return w.length > 1 ? `${w[0]} ${w[1][0]}` : w[0]; };
  const count = (f) => names.reduce((m, n) => m.set(f(n), (m.get(f(n)) || 0) + 1), new Map());
  const byFirst = count(first);
  const byInitial = count(withInitial);
  const out = new Map();
  for (const n of names) {
    let s = first(n);
    if (byFirst.get(s) > 1) s = byInitial.get(withInitial(n)) > 1 ? String(n).trim() : withInitial(n);
    out.set(n, cut(s, NAME_MAX));
  }
  return out;
}

// headers: ["Менеджер", "Камп", …]; rows/total: массивы строк той же длины. Первая колонка — влево, остальные — вправо.
// Возвращает готовый <pre>…</pre>: все строки одной ширины, разметка экранирована.
export function preTable(headers, rows, total = null) {
  const all = [headers, ...rows, ...(total ? [total] : [])].map((r) => r.map((c, i) => (i === 0 ? cut(String(c), NAME_MAX) : String(c))));
  const widths = headers.map((_, i) => Math.max(...all.map((r) => r[i].length)));
  const line = (r) => r.map((c, i) => (i === 0 ? c.padEnd(widths[i]) : c.padStart(widths[i]))).join("  ");
  const width = line(all[0]).length;
  const rule = "─".repeat(width);
  const out = [line(all[0]), rule, ...all.slice(1, 1 + rows.length).map(line)];
  if (total) out.push(rule, line(all[all.length - 1]));
  return `<pre>${out.map(h).join("\n")}</pre>`;
}
