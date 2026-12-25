import test from "node:test";
import assert from "node:assert/strict";
import { validCap,canLaunch,resultStatus } from "../src/components/posts/realAnalysisState.ts";
test("requires explicit finite cap and real readiness",()=>{
  for(const v of ["","0","0.00","-1","1e3","NaN","1000000000","01","0.1234567890123"])assert.equal(validCap(v),false);
  assert.equal(validCap("10.25"),true);
  assert.equal(canLaunch(true,false,false,"10"),true);
  assert.equal(canLaunch(false,false,false,"10"),false);
  assert.equal(canLaunch(true,true,false,"10"),false);
  assert.equal(canLaunch(true,false,true,"10"),false);
});
test("missing, partial and stale results are never described as safe",()=>{
  assert.match(resultStatus("stale",1),/Reanalysis/);
  assert.match(resultStatus("partial",1),/Partial/);
  assert.match(resultStatus("analyzed",0),/No current/);
  assert.match(resultStatus("pending",1),/Awaiting/);
});

import { textSelection } from "../src/components/posts/realAnalysisState.ts";
test("text-only review binds the exact selection and omits the message", () => {
  const row = {id:"a",message:"one",content_version:1,content_type:"text",source_status:"available"};
  assert.deepEqual(textSelection([row,{...row,id:"b"}],["a/1"]),[{comment_id:"a",content_version:1}]);
  for (const change of [{content_version:2},{content_type:"mixed"},{message:" "},{source_status:"removed"}]) {
    assert.deepEqual(textSelection([{...row,...change}],["a/1"]),[]);
  }
  assert.deepEqual(textSelection([row],["a/1","b/1"]),[]);
  assert.deepEqual(textSelection([row],["a/1","a/1"]),[]);
});
