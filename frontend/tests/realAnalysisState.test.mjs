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
