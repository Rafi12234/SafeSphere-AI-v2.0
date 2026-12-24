import test from "node:test";
import assert from "node:assert/strict";
import { preparationAction, preparationLabel, canPrepare, analysisTotals, pollingInterval } from "../src/components/posts/preparationAction.ts";
const s=(post_id,status,last_success_at=null)=>({post_id,status,last_success_at});
test("prepares only unprepared or incomplete selected posts first",()=>{
 const states=[s("a","not_imported"),s("b","completed","y"),s("c","running"),s("d","failed"),s("outside","not_imported")];
 assert.deepEqual(preparationAction(["a","b","c","d"],states,true),{postIds:["a","d"],mode:"history",label:"Prepare comments"});
});
test("prepared posts get bounded updates, never an implicit full historical repeat",()=>{
 const states=[s("a","completed","y"),s("b","failed","y"),s("c","retry","y")];
 assert.deepEqual(preparationAction(["a","b","c"],states,true),{postIds:["a","b"],mode:"window",label:"Check for updates"});
 assert.equal(preparationAction(["a","b","c"],states,false),null);
});
test("no unverified or active post can enqueue by default",()=>{
 assert.equal(preparationAction(["a"],[s("a","pending")],true),null);
 assert.equal(preparationAction(["missing"],[],true),null);
 assert.equal(preparationLabel(s("a","completed","y")),"Comments prepared");
 assert.equal(preparationLabel(s("a","running")),"Retrieving comments");
});

test("owned analysis posts never get a preparation action; polling follows active lanes",()=>{
 const run={status:"active",history_status:"awaiting_analysis",budget_approved:true,monitor_enabled:true,
  open_batches:[{lane:"history",page_number:1,member_count:100,pending:2}],fresh_partial:false,
  outcomes:{pending:2,analyzed:4,reused:3,partial:1,failed:1,unavailable:1,stale:5}};
 const owned={...s("a","completed","y"),progress:{analysis:run}};
 assert.equal(canPrepare(owned),false);
 assert.equal(preparationAction(["a"],[owned],true),null);
 assert.equal(preparationLabel(owned),"Processing current historical batch");
 assert.equal(pollingInterval([owned]),3000);
 assert.deepEqual(analysisTotals(run),{successful:7,needsReview:3,waiting:7});
 assert.equal(preparationLabel({...owned,progress:{analysis:{...run,budget_approved:false}}}),"Waiting for budget approval");
 assert.equal(preparationLabel({...owned,progress:{analysis:{...run,status:"paused"}}}),"Analysis paused");
 assert.equal(pollingInterval([s("b","completed","y")]),false);
});
