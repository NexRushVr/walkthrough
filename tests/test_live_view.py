"""Run the shipped viewer with a deterministic clock and canvas in Node when available."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from walkthrough.live.demo import Demo
from walkthrough.live.feed import Scrub
from walkthrough.live.motion import Motion
from walkthrough.live.scene import Scene, panel


SCRIPT = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const [spec, ops] = JSON.parse(fs.readFileSync(0,"utf8"));
let now=0, timer, feed, pulse, paints=0, gradients=0, headers=0, opens=0;
const frames=[], labels=[];
function canvas() {
  const ctx = new Proxy({
    createRadialGradient() { gradients++; return ctx; },
    createLinearGradient() { return ctx; },
    clearRect() { paints++; },
    fillText(text) {
      labels.push(text);
      if (text==="openhouse tracking") headers++;
    },
  }, {get: (target,name) => target[name] || (()=>{})});
  return {style:{},getContext:()=>ctx};
}
vm.runInNewContext(fs.readFileSync(process.argv[1],"utf8"), {
  document:{querySelector:canvas, createElement:canvas},
  EventSource:class {
    constructor(url) { feed=this; opens++; this.url=url; }
    close() { this.closed=true; }
    addEventListener(name,fn) { assert.equal(name,"heartbeat"); pulse=fn; }
  },
  performance:{now:()=>now},
  requestAnimationFrame(fn) { frames.push(fn); },
  setInterval(fn,ms) { assert.equal(ms,250); timer=fn; }
});
const show = label => feed.onmessage({
  data:JSON.stringify([spec,[...ops,["t",10,10,label,10,"white","left"]]])
});
"""

PAINT = r"""
assert.equal(feed.url,"/frames?heartbeat=1");
show("first"); show("second"); show("third");
assert.equal(frames.length,1);
assert.equal(paints,0);
frames.shift()();
assert.equal(labels.at(-1),"third");
assert.equal(paints,1);
assert.ok(gradients>0 && gradients<=22);
const warm = gradients;
show("again");
frames.shift()();
assert.equal(headers,1);
assert.equal(gradients,warm);
assert.equal(paints,2);

// Idle frames refresh liveness without painting. Allow one missed pulse.
for (now=250; now<=5000; now+=250) {
  if (now%1000===0 && now!==3000) pulse();
  timer();
  assert.equal(paints,2);
}
now=7499; timer();
assert.equal(paints,2);
now=7500; timer();
assert.equal(paints,3);
assert.equal(labels.at(-1),"OFFLINE");
show("return"); frames.shift()();
assert.equal(labels.at(-1),"return");
show("stale"); feed.onerror();
frames.shift()();
assert.equal(labels.at(-1),"OFFLINE");
assert.equal(paints,5);
"""


def run_viewer(check):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is optional for the viewer test")
    motion = Motion()
    motion.push(Scrub({}).state(Demo().packet(0, 0), 0))
    frame = panel("corner", 0), Scene("corner", False).draw(motion.draw(0))
    script = Path(__file__).parents[1] / "walkthrough" / "live" / "view.js"
    subprocess.run([node, "-e", SCRIPT + check, str(script)], input=json.dumps(frame), text=True,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=True, timeout=10)


def test_viewer_latest_frame_sprites_and_watchdog():
    run_viewer(PAINT)


@pytest.mark.parametrize("paint_first", [True, False])
def test_watchdog_reopens_for_unchanged_snapshot(paint_first):
    run_viewer("const paintFirst=" + json.dumps(paint_first) + ";" + r"""
const original=feed;
show("LIVE");
if (paintFirst) frames.shift()();
now=2499; timer();
assert.equal(opens,1);
now=2500; timer();
assert.equal(labels.at(-1),"OFFLINE");
if (!paintFirst) frames.shift()();
assert.equal(labels.at(-1),"OFFLINE");
assert.equal(original.closed,true);
assert.equal(opens,2);
assert.equal(feed.url,original.url);
now+=3000; timer();
assert.equal(opens,2);
// A healthy producer replays exactly the same snapshot on connection.
show("LIVE"); frames.shift()();
for (let i=0; i<10; i++) { now+=1000; pulse(); timer(); }
assert.equal(labels.at(-1),"LIVE");
assert.equal(opens,2);
feed.onerror();
assert.equal(labels.at(-1),"OFFLINE");
now+=1000; pulse(); timer();
assert.equal(labels.at(-1),"OFFLINE");
show("LIVE"); frames.shift()();
assert.equal(labels.at(-1),"LIVE");
""")
