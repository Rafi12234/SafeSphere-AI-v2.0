export function validCap(value: string) {
  return /^(0|[1-9][0-9]{0,8})(\.[0-9]{1,12})?$/.test(value) && Number(value)>0;
}
export function canLaunch(ready: boolean, active: boolean, preparing: boolean, cap: string) {
  return ready && !active && !preparing && validCap(cap);
}
export function resultStatus(outcome: string, resultCount: number) {
  if (outcome==="excluded") return "Outside the reviewed selection";
  if (outcome==="stale") return "Reanalysis needed — source or context changed";
  if (outcome==="unavailable") return "Source unavailable";
  if (outcome==="failed") return "Analysis failed";
  if (outcome==="partial") return "Partial assessment — review required";
  if (outcome==="pending") return "Awaiting complete analysis";
  if (!resultCount) return "No current assessment available";
  return "Current assessment";
}

export type SavedText = {
  id: string;
  message: string | null;
  content_version: number;
  content_type: string;
  source_status: string;
};

export function textSelection(rows: SavedText[], keys: string[]) {
  if (keys.length > 20 || new Set(keys).size !== keys.length) return [];
  const selected = rows.filter(row => row.content_type === "text" && row.source_status === "available" &&
    row.message?.trim() && keys.includes(row.id + "/" + row.content_version));
  // Never replace an edited comment with a version the owner hasn't seen.
  if (selected.length !== keys.length) return [];
  return selected.map(row => ({ comment_id: row.id, content_version: row.content_version }));
}
