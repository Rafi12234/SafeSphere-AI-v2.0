import {test} from "node:test";
import assert from "node:assert/strict";
import {canApprove,canExport,availableReceiptEvents,receiptLabel} from "../src/components/posts/reportPackageState.ts";
const now=Date.parse("2026-12-12T10:00:00Z");
const p={manifest:{channel:"manual_export"},expires_at:"2026-12-12T11:00:00Z",approval:{active_in_session:true,expires_at:"2026-12-12T10:15:00Z",revoked_at:null},receipts:[]};
test("exact latest reviewed approval and current session required",()=>{
 assert.equal(canApprove(p,true,true,"pw",true,now),true);
 assert.equal(canApprove(p,true,true,"pw",false,now),false);
 assert.equal(canApprove(p,false,true,"pw",true,now),false);
 assert.equal(canApprove(p,true,false,"pw",true,now),false);
 assert.equal(canExport(p,true,true,now),true);
 assert.equal(canExport({...p,approval:{...p.approval,active_in_session:false}},true,true,now),false);
 assert.equal(canExport({...p,approval:{...p.approval,revoked_at:"2026-12-12T10:00:00Z"}},true,true,now),false);
 assert.equal(canExport(p,true,true,now+16*60000),false);
 assert.equal(canExport(p,false,true,now),false);
});
test("manual export never implies submission or acknowledgment",()=>{
 assert.deepEqual(availableReceiptEvents(p),[]);
 const e={...p,receipts:[{event_type:"export_prepared"}]};
 assert.deepEqual(availableReceiptEvents(e),["user_reported_submitted","user_reported_failed"]);
 assert.ok(availableReceiptEvents({...e,receipts:[...e.receipts,{event_type:"user_reported_submitted"}]}).includes("user_reported_acknowledged"));
 assert.match(receiptLabel("export_prepared"),/not sent/);
 assert.match(receiptLabel("user_reported_acknowledged"),/not independently verified/);
});
