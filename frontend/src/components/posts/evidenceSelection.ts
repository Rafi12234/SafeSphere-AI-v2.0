export type EvidenceChoice={comment_id:string;content_version:number;result_id:string};
export function selectable(e:{comment_id?:string;content_version?:number;result_id?:string;status:string}):e is EvidenceChoice&{status:string}{
 return e.status==="current"&&!!e.comment_id&&!!e.result_id&&Number.isSafeInteger(e.content_version)&&Number(e.content_version)>0;
}
export function toggleChoice(items:EvidenceChoice[],choice:EvidenceChoice,max=25){
 const exists=items.some(x=>x.comment_id===choice.comment_id);
 return exists?items.filter(x=>x.comment_id!==choice.comment_id):items.length<max?[...items,choice]:items;
}
export function canOpenCase(role:string|undefined,state:string,count:number,title:string){
 return (role==="owner"||role==="admin")&&["under_review","confirmed","needs_context","reopened"].includes(state)&&count>=1&&count<=25&&!!title.trim()&&title.length<=160;
}
