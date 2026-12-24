export function validCap(value: string) {
  return /^(0|[1-9][0-9]{0,8})(\.[0-9]{1,12})?$/.test(value) && Number(value)>0;
}
export function canLaunch(ready: boolean, active: boolean, preparing: boolean, cap: string) {
  return ready && !active && !preparing && validCap(cap);
}
export function resultStatus(outcome: string, resultCount: number) {
  if (outcome==="stale") return "Reanalysis needed — source or context changed";
  if (outcome==="unavailable") return "Source unavailable";
  if (outcome==="failed") return "Analysis failed";
  if (outcome==="partial") return "Partial assessment — review required";
  if (outcome==="pending") return "Awaiting complete analysis";
  if (!resultCount) return "No current assessment available";
  return "Current assessment";
}
