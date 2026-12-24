import test from "node:test";
import assert from "node:assert/strict";
import { reviewActions,mayReview,severityLabel } from "../src/components/posts/incidentReviewState.ts";
test("review transitions and exact version gates",()=>{
  assert.deepEqual(reviewActions("confirmed"),["resolved","reopened"]);
  assert.equal(mayReview("owner","under_review","confirmed","Reviewed source",2),true);
  assert.equal(mayReview("viewer","under_review","confirmed","Reviewed source",2),false);
  assert.equal(mayReview("admin","candidate","confirmed","Skip triage",2),false);
  assert.equal(mayReview("owner","under_review","confirmed","",2),false);
  assert.equal(mayReview("owner","under_review","confirmed","Reviewed source",0),false);
  assert.equal(severityLabel(4),"critical");
});
