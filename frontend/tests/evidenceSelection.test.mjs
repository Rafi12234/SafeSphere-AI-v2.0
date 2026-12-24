import test from "node:test";
import assert from "node:assert/strict";
import {selectable,toggleChoice,canOpenCase} from "../src/components/posts/evidenceSelection.ts";
test("exact current evidence, bounded selection and reviewer gate",()=>{
 const a={comment_id:"a",content_version:2,result_id:"r",status:"current"};
 assert.equal(selectable(a),true);assert.equal(selectable({...a,status:"stale"}),false);
 assert.equal(selectable({...a,result_id:undefined}),false);
 assert.equal(toggleChoice([a],a).length,0);assert.equal(toggleChoice([a],{...a,comment_id:"b"},1).length,1);
 assert.equal(canOpenCase("owner","confirmed",1,"case"),true);
 assert.equal(canOpenCase("viewer","confirmed",1,"case"),false);
 assert.equal(canOpenCase("owner","candidate",1,"case"),false);
});
