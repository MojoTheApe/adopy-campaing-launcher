// Отправка в Telegram владельцу. Секреты: TG_BOT_TOKEN, TG_WEBHOOK_SECRET, TG_ALLOWED_CHATS (id через запятую).
// Без токена или без чатов бот молчит, приём событий от этого не зависит.

export const escapeHtml = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
export const cut = (s, n) => { s = String(s ?? ""); return s.length > n ? s.slice(0, n - 1) + "…" : s; };
export const hubUrl = (env) => (env.HUB_URL || "https://acl-hub.acl-hub.workers.dev").replace(/\/$/, "");
export const runLink = (env, runId) => `${hubUrl(env)}/#run=${encodeURIComponent(runId)}`;
const LIMIT = 4000;   // у Telegram 4096; запас на разметку

export function allowedChats(env) {
  return String(env.TG_ALLOWED_CHATS || "").split(",").map((s) => s.trim()).filter((s) => /^-?\d+$/.test(s));
}

export const botReady = (env) => Boolean(env.TG_BOT_TOKEN) && allowedChats(env).length > 0;

// Делить по строкам: тег или сущность HTML никогда не рвутся посередине (строки собираются целыми).
export function splitMessage(text, limit = LIMIT) {
  const parts = [];
  let cur = "";
  for (const line of String(text).split("\n")) {
    const piece = line.length > limit ? plain(line).slice(0, limit - 1) + "…" : line;
    if (cur && cur.length + 1 + piece.length > limit) { parts.push(cur); cur = piece; } else cur = cur ? `${cur}\n${piece}` : piece;
  }
  if (cur) parts.push(cur);
  return parts;
}

// Текст без разметки: на случай, если Telegram не разобрал HTML.
export function plain(html) {
  return String(html).replace(/<[^>]*>/g, "")
    .replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&amp;/g, "&");
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function call(env, payload, method = "sendMessage") {
  const res = await fetch(`https://api.telegram.org/bot${env.TG_BOT_TOKEN}/${method}`, {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload),
  });
  let info = {};
  try { info = await res.json(); } catch (_) { /* пусто */ }
  return { status: res.status, retryAfter: Number(info?.parameters?.retry_after) || 0, description: info?.description || "" };
}

// Одно сообщение (или несколько частей) одному чату. extra (кнопки) — на последней части.
// Ошибки не бросаются: телеметрия не падает из-за бота.
export async function sendTo(env, chatId, text, extra = {}) {
  if (!env.TG_BOT_TOKEN) return false;
  let allOk = true;
  const parts = splitMessage(text);
  for (const [i, part] of parts.entries()) {
    const base = { chat_id: String(chatId), disable_web_page_preview: true, ...(i === parts.length - 1 ? extra : {}) };
    try {
      let r = await call(env, { ...base, text: part, parse_mode: "HTML" });
      if (r.status === 429 && r.retryAfter && r.retryAfter <= 5) {
        await sleep(r.retryAfter * 1000);
        r = await call(env, { ...base, text: part, parse_mode: "HTML" });
      }
      if (r.status !== 200 && r.status !== 429 && base.reply_markup) {
        // Кнопки могли не понравиться Telegram (BUTTON_URL_INVALID и т. п.): тот же текст без кнопок.
        console.error(`telegram ${r.status}: ${r.description}; resending without buttons`);
        const { reply_markup, ...noButtons } = base;
        r = await call(env, { ...noButtons, text: part, parse_mode: "HTML" });
      }
      if (r.status !== 200 && r.status !== 429) {
        console.error(`telegram ${r.status}: ${r.description}; resending as plain text`);
        const { reply_markup, ...noButtons } = base;
        r = await call(env, { ...noButtons, text: plain(part) });
      }
      if (r.status !== 200) { console.error(`telegram send failed ${r.status}: ${r.description}`); allOk = false; }
    } catch (err) {
      console.error(`telegram send error: ${err?.message || err}`);
      allOk = false;
    }
  }
  return allOk;
}

export async function broadcast(env, text, extra = {}) {
  if (!botReady(env)) return 0;
  let n = 0;
  for (const chat of allowedChats(env)) if (await sendTo(env, chat, text, extra)) n++;
  return n;
}

// Ответ на нажатие кнопки (короткая всплывающая надпись).
export async function answerButton(env, callbackId, text) {
  if (!env.TG_BOT_TOKEN) return;
  try { await call(env, { callback_query_id: callbackId, text: cut(text, 190) }, "answerCallbackQuery"); } catch (_) { /* не важно */ }
}

// Меню команд бота (кнопка слева от поля ввода). ACL-3160: + /mtd и /alltime.
// setMyCommands заменяет всё меню: здесь — каждая команда, которую понимает bot.js (тест паритета).
export const BOT_COMMANDS = [
  { command: "today", description: "Buyers today" },
  { command: "yesterday", description: "Buyers yesterday, with FTD" },
  { command: "mtd", description: "Month to date, with FTD" },
  { command: "alltime", description: "All time, with FTD" },
  { command: "failures", description: "Top failures, last 24 h" },
  { command: "unfinished", description: "Campaigns left half-made in Meta" },
  { command: "tasks", description: "Open task requests" },
  { command: "buyer", description: "One buyer: /buyer <name>" },
  { command: "operator", description: "One operator by buyer, with FTD: /operator <name> [period]" },
  { command: "machine", description: "One machine: /machine <name>" },
  { command: "done", description: "Close a task request: /done <n from /tasks>" },
  { command: "cleared", description: "Hide a campaign from /unfinished: /cleared <n>" },
  { command: "hint", description: "Save a fix for an alert: /hint <id> <what to do>" },
  { command: "mute", description: "Silence an alert: /mute <id> [hours]" },
  { command: "unmute", description: "Turn an alert back on: /unmute <id>" },
  { command: "help", description: "All commands" },
];

// Меню ставит только хаб, который принимает команды (задан webhook): DEV без webhook меню общего бота не трогает.
// Отметка — после ответа 200, иначе повтор в следующем тике; новое меню (другой список) уходит само после выпуска.
const MENU_RETRY_MS = 3600 * 1000;
export async function syncCommands(env, now = Date.now()) {
  if (!env.TG_BOT_TOKEN || !env.TG_WEBHOOK_SECRET) return;
  const want = JSON.stringify(BOT_COMMANDS);
  if ((await env.DB.prepare("SELECT v FROM bot_state WHERE k = 'bot_commands'").first("v")) === want) return;
  // После отказа Telegram — не чаще раза в час (постоянная ошибка не должна сыпать в лог каждые 5 мин).
  const failedAt = Date.parse((await env.DB.prepare("SELECT v FROM bot_state WHERE k = 'bot_commands_failed_at'").first("v")) || "");
  if (Number.isFinite(failedAt) && now - failedAt < MENU_RETRY_MS) return;
  let r;
  try { r = await call(env, { commands: BOT_COMMANDS }, "setMyCommands"); } catch (err) {
    r = { status: 0, description: `network: ${err?.message || err}` };   // сеть — та же часовая пауза, что и отказ
  }
  if (r.status !== 200) {
    console.error(`telegram setMyCommands ${r.status}: ${r.description}`);
    await env.DB.prepare("INSERT INTO bot_state (k, v) VALUES ('bot_commands_failed_at', ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v")
      .bind(new Date(now).toISOString()).run();
    return;
  }
  await env.DB.prepare("INSERT INTO bot_state (k, v) VALUES ('bot_commands', ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v").bind(want).run();
}
