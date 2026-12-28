// ACL-3559: which record stands for a campaign. A publish record (ACM) always beats one collected from Meta;
// of two of a kind the later one (publish time, or the time of the read) wins. Collected records of
// different ad accounts never replace each other: the Hub cannot tell which account a campaign belongs to.
export const isMeta = (x) => `(COALESCE(json_extract(${x}.record, '$.source'), '') = 'meta')`;
// A collected record is ordered by its read time, which the Hub cuts to the time of receipt.
const at = (x) => `CASE WHEN ${isMeta(x)} THEN COALESCE(json_extract(${x}.record, '$.read_at'), ${x}.received_at) `
  + `ELSE ${x}.published_at END`;

export const noBetter = (also = "1") =>
  `NOT EXISTS (SELECT 1 FROM build_records n WHERE n.campaign_id = b.campaign_id AND ${also} AND (`
  + `(${isMeta("b")} AND NOT ${isMeta("n")}) OR (${isMeta("b")} = ${isMeta("n")} AND `
  + `(NOT ${isMeta("b")} OR n.ad_account_id = b.ad_account_id) AND `
  + `(${at("n")} > ${at("b")} OR (${at("n")} = ${at("b")} AND n.rowid > b.rowid)))))`;
