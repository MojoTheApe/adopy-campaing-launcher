// ACL-3559: which record stands for a campaign. A publish record (ACM) always beats one collected from Meta;
// of two of a kind the later one (publish time, or the time the Hub received the read) wins.
export const isMeta = (x) => `(COALESCE(json_extract(${x}.record, '$.source'), '') = 'meta')`;
// Collected records are ordered by the Hub's own time of receipt, not by the client's clock.
const at = (x) => `CASE WHEN ${isMeta(x)} THEN ${x}.received_at ELSE ${x}.published_at END`;

export const noBetter = (also = "1") =>
  `NOT EXISTS (SELECT 1 FROM build_records n WHERE n.campaign_id = b.campaign_id AND ${also} AND (`
  + `(${isMeta("b")} AND NOT ${isMeta("n")}) OR (${isMeta("b")} = ${isMeta("n")} AND `
  + `(${at("n")} > ${at("b")} OR (${at("n")} = ${at("b")} AND n.rowid > b.rowid)))))`;
