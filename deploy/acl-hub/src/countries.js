// ACL-3651: the countries of an account: the one of its assignment and those set in ACM (user_links).
// NAMES is the table of the app (src/analysis_agent/country_names.py); tests/test_acl3651_removed_country.py compares them.
import { assignmentNameKey } from "./account_names.js";

export const NAMES = {
  "afghanistan": "AF", "albania": "AL", "algeria": "DZ", "angola": "AO", "argentina": "AR", "armenia": "AM",
  "australia": "AU", "austria": "AT", "azerbaijan": "AZ", "bahrain": "BH", "bangladesh": "BD", "belarus": "BY",
  "belgium": "BE", "bolivia": "BO", "bolivia (plurinational state of)": "BO", "bosnia and herzegovina": "BA",
  "botswana": "BW", "brazil": "BR", "bulgaria": "BG", "cambodia": "KH", "cameroon": "CM", "canada": "CA",
  "chile": "CL", "china": "CN", "colombia": "CO", "costa rica": "CR", "croatia": "HR", "cuba": "CU",
  "czech republic": "CZ", "czechia": "CZ", "denmark": "DK", "dominican republic": "DO", "ecuador": "EC",
  "egypt": "EG", "el salvador": "SV", "ethiopia": "ET", "finland": "FI", "france": "FR", "georgia": "GE",
  "germany": "DE", "ghana": "GH", "greece": "GR", "guatemala": "GT", "honduras": "HN", "hungary": "HU", "india": "IN",
  "indonesia": "ID", "iran": "IR", "iraq": "IQ", "ireland": "IE", "israel": "IL", "italy": "IT", "ivory coast": "CI",
  "cote d'ivoire": "CI", "jamaica": "JM", "japan": "JP", "jordan": "JO", "kazakhstan": "KZ", "kenya": "KE",
  "kuwait": "KW", "kyrgyzstan": "KG", "laos": "LA", "latvia": "LV", "lebanon": "LB", "libya": "LY", "lithuania": "LT",
  "luxembourg": "LU", "malaysia": "MY", "mali": "ML", "mexico": "MX", "moldova": "MD", "morocco": "MA",
  "mozambique": "MZ", "myanmar": "MM", "namibia": "NA", "nepal": "NP", "netherlands": "NL", "new zealand": "NZ",
  "nicaragua": "NI", "nigeria": "NG", "north korea": "KP", "norway": "NO", "oman": "OM", "pakistan": "PK",
  "panama": "PA", "paraguay": "PY", "peru": "PE", "philippines": "PH", "poland": "PL", "portugal": "PT",
  "qatar": "QA", "romania": "RO", "russia": "RU", "russian federation": "RU", "saudi arabia": "SA", "senegal": "SN",
  "serbia": "RS", "singapore": "SG", "slovakia": "SK", "somalia": "SO", "south africa": "ZA", "south korea": "KR",
  "republic of korea": "KR", "spain": "ES", "sri lanka": "LK", "sudan": "SD", "sweden": "SE", "switzerland": "CH",
  "syria": "SY", "syrian arab republic": "SY", "taiwan": "TW", "tajikistan": "TJ", "tanzania": "TZ",
  "united republic of tanzania": "TZ", "thailand": "TH", "tunisia": "TN", "turkey": "TR", "turkmenistan": "TM",
  "ukraine": "UA", "united arab emirates": "AE", "united kingdom": "GB", "united states": "US", "usa": "US",
  "uruguay": "UY", "uzbekistan": "UZ", "venezuela": "VE", "venezuela (bolivarian republic of)": "VE", "vietnam": "VN",
  "viet nam": "VN", "yemen": "YE", "zambia": "ZM", "zimbabwe": "ZW", "uae": "AE", "ksa": "SA",
};
const CODES = new Set(Object.values(NAMES));

// "Mexico", " mexico " and "MX" are one country; an unknown name is compared as it is.
export function countryKey(value) {
  const text = String(value ?? "").trim().replace(/\s+/g, " ").toLowerCase();
  if (Object.hasOwn(NAMES, text)) return NAMES[text];
  return CODES.has(text.toUpperCase()) ? text.toUpperCase() : text;
}

// ACL-3660: a KLD account has two spellings, so one country of it can have a row under each. The later write wins:
// an active row is left out when the other spelling was removed after it.
export function currentLinks(links) {
  const name = (l) => String(l.account_name ?? "").toLowerCase();
  return links.filter((l) => l.removed_at || !links.some((r) => r.removed_at && r.removed_at > l.updated_at
    && name(r) !== name(l) && countryKey(r.value) === countryKey(l.value)));
}

// `links`: the country rows {account_name, value, removed_at, updated_at} of this person and account, under any of its
// names. The country of the assignment is left out when the person took it off after the assignment was made; a later
// assignment brings it back.
export function countriesOf({ country, assigned_at }, links) {
  const off = links.some((l) => l.removed_at && l.removed_at >= assigned_at && countryKey(l.value) === countryKey(country));
  return [...(off ? [] : [country]), ...currentLinks(links).filter((l) => !l.removed_at).map((l) => l.value)];
}

// ACL-3660: the rows of one person for the app (GET /v1/my-settings). A country removal older than the assignment that
// brings the country back is not sent, and `returned` tells the app to place that country again. Other kinds pass as is.
export function linksForPerson(links, assignments) {
  const slot = (name, country) => `${assignmentNameKey(name)}\n${countryKey(country)}`;
  const countries = new Map();                               // account → its country rows
  for (const l of links.filter((r) => r.kind === "country")) {
    const key = assignmentNameKey(l.account_name);
    if (!countries.has(key)) countries.set(key, []);
    countries.get(key).push(l);
  }
  const latest = new Map();                                  // account and country → the latest assignment
  for (const a of assignments) {
    const key = slot(a.account_name, a.country);
    if (!latest.has(key) || latest.get(key).assigned_at < a.assigned_at) latest.set(key, a);
  }
  const current = new Set([...countries.values()].flatMap(currentLinks));
  const old = (l) => l.removed_at < latest.get(slot(l.account_name, l.value))?.assigned_at;
  const removed = links.filter((l) => l.kind === "country" && l.removed_at);
  const stays = new Set(removed.filter((l) => !old(l)).map((l) => slot(l.account_name, l.value)));
  const returned = new Map(removed.filter((l) => !stays.has(slot(l.account_name, l.value))).map((l) => {
    const key = slot(l.account_name, l.value);
    return [key, { account_name: l.account_name, value: latest.get(key).country }];
  }));
  return {
    links: links.filter((l) => l.kind !== "country" || (current.has(l) && !(l.removed_at && old(l)))),
    ...(returned.size ? { returned: [...returned.values()] } : {}),
  };
}
