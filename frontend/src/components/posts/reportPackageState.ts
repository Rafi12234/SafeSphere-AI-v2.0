export type Approval = {id:string;active_in_session:boolean;expires_at:string;revoked_at:string|null};
export type Receipt = {id:string;event_type:string;external_reference:string|null;note:string|null;created_at:string};
export type Package = {id:string;package_hash:string;expires_at:string;manifest:{channel:string;recipient_label:string;recipient_verified:boolean;version:number;document_sha256:string;document_bytes:number;report_manifest_hash:string;attachment_manifest_hash:string;attachments:unknown[]};approval:Approval|null;receipts:Receipt[]};
export function canApprove(p:Package,latest:boolean,reviewed:boolean,password:string,consent:boolean,now=Date.now()){
 return latest&&reviewed&&p.manifest.channel==="manual_export"&&Date.parse(p.expires_at)>now&&password.length>0&&consent;
}
export function canExport(p:Package,latest:boolean,reviewed:boolean,now=Date.now()){
 return latest&&reviewed&&p.manifest.channel==="manual_export"&&Date.parse(p.expires_at)>now&&!!p.approval?.active_in_session&&!p.approval.revoked_at&&Date.parse(p.approval.expires_at)>now;
}
export function receiptLabel(event:string){
 return ({export_prepared:"Verified PDF export prepared — not sent",user_reported_submitted:"User-reported submission — not independently verified",user_reported_acknowledged:"User-reported acknowledgment — not independently verified",user_reported_failed:"User-reported failure — not independently verified"} as Record<string,string>)[event]??"Unknown receipt";
}
export function availableReceiptEvents(p:Package){
 if(!p.receipts.some(r=>r.event_type==="export_prepared"))return [];
 return ["user_reported_submitted","user_reported_failed",...(p.receipts.some(r=>r.event_type==="user_reported_submitted")?["user_reported_acknowledged"]:[])];
}
