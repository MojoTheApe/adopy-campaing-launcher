// ACL-3160: моноширинная таблица для Telegram (<pre>), ширина под телефон.
import { escapeHtml as h } from "./telegram.js";

export const NAME_MAX = 10;          // колонка «Менеджер»
export const TABLE_MAX = 34;         // ширина строки под телефон
export const DASH = "–";

const cut = (s, n) => (s.length > n ? s.slice(0, n - 1) + "…" : s);

// Короткие имена: первое слово; при совпадении — первое слово + первая буква второго; иначе полное. Не длиннее NAME_MAX;
// если после обрезки метки всё же совпали — последний знак заменяется номером (1…9), метки остаются разными.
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
  const used = new Map();
  for (const [n, s] of out) used.set(s, [...(used.get(s) || []), n]);
  for (const [s, same] of used) {
    if (same.length < 2) continue;
    same.forEach((n, i) => out.set(n, `${s.slice(0, NAME_MAX - 2)}…${i + 1}`.slice(0, NAME_MAX)));
  }
  return out;
}

// Числа ≥ 10 000 — компактно («12k», «1.2M»), звёздочка сохраняется: колонка не шире 5 знаков.
export function compact(cell) {
  const m = /^(\d+)(\*?)$/.exec(String(cell));
  if (!m) return String(cell);
  const n = Number(m[1]);
  if (n < 10000) return String(cell);
  const v = n < 1e6 ? `${Math.floor(n / 1000)}k` : n < 1e7 ? `${Math.floor(n / 1e5) / 10}M` : `${Math.floor(n / 1e6)}M`;
  return v + m[2];
}

// headers: ["Менеджер", "Камп", …]; rows/total: массивы строк той же длины. Первая колонка — влево, остальные — вправо.
// Возвращает готовый <pre>…</pre>: все строки одной ширины, не шире TABLE_MAX, разметка экранирована.
// Не помещается — сначала зазор между колонками 1 вместо 2, потом короче колонка имён.
export function preTable(headers, rows, total = null) {
  const cells = [headers, ...rows, ...(total ? [total] : [])].map((r) => r.map((c, i) => (i === 0 ? String(c) : compact(c))));
  const numW = headers.map((_, i) => (i === 0 ? 0 : Math.max(...cells.map((r) => r[i].length))));
  const nameW = Math.min(NAME_MAX, Math.max(...cells.map((r) => r[0].length)));
  const numsW = numW.reduce((a, b) => a + b, 0);
  const gaps = headers.length - 1;
  const gap = nameW + numsW + 2 * gaps <= TABLE_MAX ? 2 : 1;
  const nameMax = Math.max(4, Math.min(nameW, TABLE_MAX - numsW - gap * gaps));
  const widths = numW.map((w, i) => (i === 0 ? Math.min(nameMax, Math.max(...cells.map((r) => cut(r[0], nameMax).length))) : w));
  const line = (r) => r.map((c, i) => (i === 0 ? cut(c, nameMax).padEnd(widths[i]) : c.padStart(widths[i]))).join(" ".repeat(gap));
  const width = line(cells[0]).length;
  const rule = "─".repeat(width);
  const out = [line(cells[0]), rule, ...cells.slice(1, 1 + rows.length).map(line)];
  if (total) out.push(rule, line(cells[cells.length - 1]));
  return `<pre>${out.map(h).join("\n")}</pre>`;
}
