import {test} from "node:test";
import assert from "node:assert/strict";
import {usd,validCap,validPeriod} from "../src/app/billing/billingState.ts";
test("exact decimals are not converted into JS floats",()=>{
 assert.equal(usd("0.000000000012"),"$0.000000000012");
 assert.equal(usd("-123456789.1200"),"−$123,456,789.12");
 assert.equal(usd(null),"Unavailable");
 assert.equal(usd("0"),"$0.00");
});
test("bounded cap and UTC dates",()=>{
 assert.equal(validCap("999999999.000000000001"),true);
 for(const x of ["1000000000","-1","1e2","0.0000000000001"])assert.equal(validCap(x),false);
 assert.equal(validPeriod("2026-01-01","2027-01-01"),true);
 assert.equal(validPeriod("2026-01-01","2028-01-01"),false);
 assert.equal(validPeriod("2026-01-01","2026-01-01"),false);
});
