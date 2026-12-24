const transitions: Record<string,string[]> = {
  candidate:["triage","under_review","needs_context","dismissed"],
  triage:["under_review","needs_context","dismissed"],
  under_review:["confirmed","dismissed","needs_context"],
  needs_context:["under_review","dismissed"],
  confirmed:["resolved","reopened"],dismissed:["reopened"],resolved:["reopened"],
  reopened:["under_review","needs_context","dismissed"]
};
export function reviewActions(state:string){return transitions[state]??[];}
export function mayReview(role:string|undefined,state:string,next:string,reason:string,version:number){
  return (role==="owner"||role==="admin")&&reviewActions(state).includes(next)&&reason.trim().length>0&&reason.trim().length<=1000&&Number.isSafeInteger(version)&&version>0;
}
export function severityLabel(rank:number|null){return ["none","low","medium","high","critical"][rank??-1]??"unknown";}
