import assert from "node:assert/strict";
import {tick} from "./worker.mjs";
const runs = [];
for (let minute = 0; minute < 1440; minute++) {
  await tick(minute * 60000, {EDITOR_TOKEN:"editor", SCOUT_TOKEN:"scout"}, async (url, opts) => {
    const {inputs, ref} = JSON.parse(opts.body);
    assert.equal(ref, "main");
    assert.equal(inputs.timer_slot, String(minute));
    assert.equal(inputs.target, url.includes("science-channel") ? "review" : "monitor");
    runs.push({minute, target:inputs.target}); return {ok:true};
  });
}
assert.equal(runs.length,64);
for (let i=1;i<runs.length;i++) {
  assert.notEqual(runs[i].target,runs[i-1].target);
  assert.equal(runs[i].minute-runs[i-1].minute, i%2 ? 23 : 22);
}
let attempts=0;
await tick(25*60000,{EDITOR_TOKEN:"test"},async()=>({ok:++attempts===2,status:503}));
assert.equal(attempts,2);
