// ACL-3532: что может лежать в записи о публикации. Двойник клиентского `src/web/build_fields.py`: те же выражения и тот же
// список полей (одинаковость проверяет tests/test_acl3532_build_records.py, общие примеры - test/build-examples.json).
// Хаб ничего не правит: запись, которую чистка изменила бы, и поле вне списка - отказ с именем поля.
const SPACE = String.raw`\t-\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000`;
const STOP = `${SPACE}${String.raw`"<>\u3001\u3002\uff01\uff08\uff09\uff0c\uff1a\uff1b\uff1f\u300a-\u3011\u060c\u061b\u061f`}`;
const ENC = "%(?:25)*";
const SLASH = String.raw`(?:[\\/]|${ENC}(?:2[Ff]|5[Cc]))`;
const BREAK = String.raw`(?:[\\/?#]|${ENC}(?:2[Ff]|5[Cc]|3[Ff]|23))`;
const COLON = `(?::|${ENC}3[Aa])`;
const LABEL = String.raw`(?:[A-Za-z0-9-]|[^\x00-\x7f${STOP}])`;
const LINK = `([Hh][Tt][Tt][Pp][Ss]?${COLON}${SLASH}+|${COLON}${SLASH}{2,})`
  + String.raw`|(?<![A-Za-z0-9])((?:${LABEL}{1,63}\.){1,6}(?:[A-Za-z]|[^\x00-\x7f${STOP}]){2,24})(?::[0-9]{1,5})?(?=${BREAK})`;
const SITE = String.raw`(?:[^\\/?#%${STOP}]+|%(?!(?:25)*(?:2[Ff]|5[Cc]|3[Ff]|23)))*`;
const TAIL = String.raw`[^${STOP}]*[\\/?#=&%][^\x00-\x7f${STOP}]*(?:[!#-;=?-~])*`;
const LOGIN = `^.*(?:@|${ENC}40)`;
const RUN = `[^${STOP}]*`;
const ASK = String.raw`(?:\?|${ENC}3[Ff])`;
const EQUALS = `(?:=|${ENC}3[Dd])`;
const AFTER = ".,;:!?)]}'*_|";
const ZONES = "com net org info biz io co app online site shop store club live pro top link click xyz me ly ai tv cc gg dev page "
  + "website space fun vip trade finance br mx pe cl uk ru ua jp kr tr ae de fr es pl";
const ABSOLUTE = String.raw`^[${SPACE}]*(?:[A-Za-z]${COLON}|[\\/~]|[Ff][Ii][Ll][Ee]${COLON})`;
const LONE = String.raw`[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]`;
export const PATTERNS = { SPACE, STOP, ENC, SLASH, BREAK, COLON, LABEL, LINK, SITE, TAIL, LOGIN, RUN, ASK, EQUALS, AFTER, ZONES, ABSOLUTE, LONE };

const names = (list, kind = "text") => Object.fromEntries(list.split(" ").map((k) => [k, kind]));
const LIST = ["text"];
const PICK = [{ id: "text", name: "text" }];
const SCHEDULE = [{ days: LIST, ...names("start_minute end_minute timezone_type") }];
const FORM = {
  $keys: String.raw`^(?:adset_count|asset|budget|budget_type|bid_strategy|target_cpa|start_time|end_time|schedule|schedule_hand|schedule_on|page_id|pixel_id|name|name_override|ad_count|creative_id|creative_file|copy|(?:adset_[0-9]{1,3}_)?(?:name|pixel|targeting|os|age|language|languages|gender|device|os_min|destination|placements|placements_manual|start_time)|ad_[0-9]{1,3}_(?:adset|text_mode|creative_type|creative_file|creative_file_vertical|copy[2-5]?|t(?:body|head|desc)[1-5]|tname|cta|form_source|form_id|form_template))$`,
  $files: String.raw`^(?:ad_[0-9]{1,3}_)?creative_file(?:_vertical)?$`,
};
// "text" - любое простое значение, "file" - имя файла или место в библиотеке, "domain" - только сайт.
export const FIELDS = {
  ...names("schema_version build_id published_at acm_version app account_name ad_account_id country asset partial source read_at"),
  altered_fields: LIST, omitted_fields: LIST, missing_fields: LIST,
  planned: names("ad_sets ads"),
  campaign: {
    ...names("id name base_name builder_name objective bid_strategy target_cpa"),
    special_ad_categories: LIST,
    budget: names("level type amount currency"),
    sent: {
      ...names("objective status buying_type daily_budget lifetime_budget bid_strategy bid_amount"),
      special_ad_categories: LIST, pacing_type: LIST,
    },
  },
  landing: { domain: "domain", variants: [{ variant: "text", domain: "domain", percent: "text" }] },
  ad_sets: [{
    ...names("id index name destination page_id pixel_id age_min age_max gender os os_min device language start_time end_time time_zone"),
    languages: LIST, interest_groups: [LIST], schedule: SCHEDULE,
    budget: names("type amount"),
    placements: { mode: "text", facebook_positions: LIST, instagram_positions: LIST },
    targeting: {
      geo_locations: { countries: LIST, location_types: LIST },
      age_min: "text", age_max: "text", targeting_automation: { advantage_audience: "text" },
      genders: LIST, locales: LIST, publisher_platforms: LIST, facebook_positions: LIST, instagram_positions: LIST,
      user_os: LIST, device_platforms: LIST,
      flexible_spec: [names("interests behaviors work_positions work_employers education_schools education_majors", PICK)],
    },
    sent: {
      ...names("status optimization_goal billing_event destination_type start_time end_time is_dynamic_creative bid_amount bid_strategy"),
      promoted_object: names("page_id pixel_id custom_event_type"),
      adset_schedule: SCHEDULE,
    },
    ads: [{
      ...names("id creative_id index name kind file_md5 vertical_md5 button form_id reused"),
      ...names("file file_ref vertical_file vertical_ref", "file"),
      primary_texts: LIST, headlines: LIST, descriptions: LIST, text_refs: LIST,
      form_template: names("id name"),
    }],
  }],
  form: { fields: FORM, shown: FORM, hint: "text", hints: LIST, ads: "text" },
};

const at = (source, flags = "") => new RegExp(source, `s${flags}`);
const [SITE_AT, TAIL_AT, RUN_AT, BREAK_AT] = [SITE, TAIL, RUN, BREAK].map((p) => at(p, "y"));
const LOGIN_RE = at(LOGIN);
const ONE_SLASH = at(`^(?:${SLASH})$`);
const FIRST_BREAK = at(BREAK);
const ABSOLUTE_RE = at(ABSOLUTE);
const LONE_RE = at(LONE);
const ZONE_SET = new Set(ZONES.split(" "));
const FORM_KEYS = at(FORM.$keys);
const FORM_FILES = at(FORM.$files);
const read = (re, s, from) => { re.lastIndex = from; const m = re.exec(s); return m ? m[0] : null; };
const lastStart = (source, s, below) => {
  let found = -1;
  for (const m of s.matchAll(at(source, "g"))) if (m.index < below) found = m.index;
  return found;
};

// Тот же текст, где у веб-ссылок остался только сайт.
export function cutLinks(s) {
  const link = at(LINK, "g");
  let out = null;
  let done = 0;
  let runEnd = -1;
  let askAt = -1;
  for (let m = link.exec(s); m; m = link.exec(s)) {
    let begin = link.lastIndex;
    let whole = m[0];
    let host = whole;
    if (m[1]) {
      whole = read(SITE_AT, s, begin);
      begin += whole.length;
      link.lastIndex = begin;
      host = whole.replace(LOGIN_RE, "");
    } else {
      const name = m[2].toLowerCase();
      if (begin >= runEnd) {
        const run = read(RUN_AT, s, begin);
        runEnd = begin + run.length;
        const ask = lastStart(ASK, run, lastStart(EQUALS, run, Infinity));
        askAt = ask < 0 ? -1 : begin + ask;
      }
      if (!(name.startsWith("www.") || ZONE_SET.has(name.slice(name.lastIndexOf(".") + 1)) || askAt >= begin)) continue;
    }
    const rest = read(BREAK_AT, s, begin) === null ? "" : read(TAIL_AT, s, begin);
    let end = rest.length;
    while (end && AFTER.includes(rest[end - 1])) end--;
    const hasPath = end > 0 && !ONE_SLASH.test(rest.slice(0, end));
    if (!hasPath && host === whole) continue;
    out = (out || "") + s.slice(done, m.index) + (m[1] || "") + host + (hasPath ? rest.slice(end) : "");
    done = begin + (hasPath ? rest.length : 0);
    link.lastIndex = done;
  }
  return out === null ? s : out + s.slice(done);
}

const isClean = {
  text: (s) => !LONE_RE.test(s) && cutLinks(s) === s,
  file: (s) => !ABSOLUTE_RE.test(s) && isClean.text(s),
  domain: (s) => !FIRST_BREAK.test(s) && !LOGIN_RE.test(s) && isClean.text(s),
};
const isObject = (v) => !!v && typeof v === "object" && !Array.isArray(v);

// null - запись по правилам; иначе {error, field}: "unknown_field" (поля нет в списке) или "not_clean" (ссылка, путь файла).
export function problem(value, spec = FIELDS, path = "") {
  if (value === null) return null;
  if (Array.isArray(spec) && Array.isArray(value)) {
    for (let i = 0; i < value.length; i++) {
      const bad = problem(value[i], spec[0], `${path}[${i}]`);
      if (bad) return bad;
    }
    return null;
  }
  if (isObject(spec) && isObject(value)) {
    for (const [key, item] of Object.entries(value)) {
      const where = path ? `${path}.${key}` : key;
      const kind = spec.$keys ? (FORM_FILES.test(key) ? "file" : FORM_KEYS.test(key) ? "text" : null)
        : (Object.hasOwn(spec, key) ? spec[key] : null);
      if (!kind) return { error: "unknown_field", field: cutLinks(where).slice(0, 200) };
      const bad = problem(item, kind, where);
      if (bad) return bad;
    }
    return null;
  }
  if (typeof spec === "string" && typeof value !== "object") {
    return typeof value !== "string" || isClean[spec](value) ? null : { error: "not_clean", field: path };
  }
  return { error: "unknown_field", field: path.slice(0, 200) };
}
