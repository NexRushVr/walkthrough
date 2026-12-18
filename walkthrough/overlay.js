"use strict";
const $ = id => document.getElementById(id);
const film = $("film"), ctx = film.getContext("2d");
const seconds = frames => (frames / 60).toFixed(3);
let info, step = 0, f = 0, at, choice, session, review, frameData, photo;
let roles, selected, rows = [], historyRows = [], ready = false, busy = false;
let cursor = null, revision, stale = false;

function element(tag, text, parent) {
  const el = document.createElement(tag);
  el.textContent = text;
  parent.append(el);
  return el;
}
function pressed(el, value) {
  el.setAttribute("aria-pressed", String(value));
}
async function api(route, data = {}) {
  const body = JSON.stringify({...data, baseRevision:revision});
  const res = await fetch(route, {method:"POST", headers:{"Content-Type":"application/json"},
    body, keepalive:route === "save" && body.length < 64000});
  const result = await res.json();
  if (res.status === 409) stale = true;
  if (!res.ok) throw new Error(result.error || "The guide has closed. Start again in the terminal.");
  return result;
}
async function run(action, label = "Loading the frame...") {
  if (busy || stale) return;
  busy = true;
  $("error").hidden = true;
  $("busy").textContent = label;
  $("busy").hidden = false;
  const focus = document.activeElement;
  $("workspace").inert = true;
  try {
    await action();
  } catch (error) {
    $("error").textContent = error.message;
    if (stale) {
      const reload = element("button", "Reload", $("error"));
      reload.onclick = () => location.reload();
    }
    $("error").hidden = false;
    $("frame").value = $("scrub").value = f;
  } finally {
    $("busy").hidden = true;
    $("workspace").inert = stale;
    busy = false;
    if (stale) $("error").querySelector("button").focus();
    else if (focus && focus.isConnected) focus.focus({preventScroll:true});
  }
}
function page(n) {
  step = n;
  document.querySelectorAll("nav li").forEach((li, i) => {
    if (i === step) li.setAttribute("aria-current", "step");
    else li.removeAttribute("aria-current");
  });
  ["sync", "marks", "check"].forEach((id, i) => $(id).hidden = i !== n);
  $("jump").hidden = n !== 2;
  $("workspace").hidden = n === 3;
  $("finished").hidden = n !== 3;
  film.classList.toggle("click", n === 1);
  $("title").textContent = ["Match the movement", "Show us where the joints are", "Does the overlay follow you?"][n] || "";
  $("intro").textContent = [
    "Compare a gesture in the video with the same moment in each replay. Move a few frames either way.",
    "Mark at least 12 points over six or more poses. Skip anything you cannot see clearly.",
    "Scrub through the cut. Check hands and feet, especially where you placed no marks."
  ][n] || "";
  $("legend").textContent = ["Original video / frame", "Cut frame / arrows to step / 1-6 to pick",
    "Gold rings = clicks / mint crosses = replay / red = lost"][n] || "";
  $("scrub").min = $("frame").min = n === 0 && !info.syncError ? info.first : 0;
  $("scrub").max = $("frame").max = (n === 0 ? (info.syncError ? info.total : info.last) : info.count) - 1;
  window.scrollTo(0, 0);
}
function drawPose(canvas, pose, numbered = false) {
  const c = canvas.getContext("2d");
  c.clearRect(0, 0, 360, 270);
  c.fillStyle = "white";
  c.font = "bold 19px Segoe UI";
  if (!pose) {
    c.fillText("Outside the recording", 56, 132);
    return;
  }
  // A fixed room view makes changes in height and reach comparable across peaks.
  const points = pose.map(([x,y,z]) => [180 + 103*(x-info.center[0]), 135 - 103*(y-info.center[1])]);
  for (const [a,b] of info.links) line(c, points[a], points[b], "#a7bdc8", 4);
  points.forEach(([x,y],i) => {
    const role = info.roles[i];
    const color = !pose[i][3] ? "#ff9467" : role.startsWith("left") ? "#80faca" :
        role.startsWith("right") ? "#71c3ff" : "#fff6d4";
    c.beginPath();
    c.arc(x,y,role === "head" ? 11 : 7,0,2*Math.PI);
    c.fillStyle = color;
    c.fill();
    if (numbered) {
      c.strokeStyle = "#0c222e";
      c.lineWidth = 4;
      c.strokeText(i+1,x+8,y-3);
      c.fillText(i+1,x+8,y-3);
    }
  });
}
function line(c,a,b,color,width) {
  c.beginPath();
  c.moveTo(...a);
  c.lineTo(...b);
  c.strokeStyle = color;
  c.lineWidth = width;
  c.stroke();
}
function paint() {
  ctx.drawImage(photo,0,0);
  if (step === 0) {
    document.querySelectorAll("#peaks canvas").forEach((c,i) => drawPose(c, frameData.poses[i]));
    drawPose($("manualPose"), frameData.event);
    return;
  }
  const clicks = rows.filter(row => row[0] === f);
  if (step === 1) drawPose($("rolePose"), frameData.pose, true);
  if (step === 2) {
    const pts = frameData.xy;
    for (const [a,b] of review.links) {
      line(ctx,pts[a],pts[b],"#001728b5",7);
      line(ctx,pts[a],pts[b],"#caf5fb",3);
    }
    const labels = [];
    ctx.font = "bold 20px Segoe UI";
    pts.forEach(([x,y],i) => {
      const visible = x>=0 && x<720 && y>=0 && y<1280;
      $("errors").rows[available().indexOf(roles[i])].cells[1].textContent =
        !frameData.valid[i] ? "Lost" : visible ? "Yes" : "Outside";
      if (!visible) return;
      const color = frameData.valid[i] ? "#70ffdc" : "#ff6148";
      for (const [ink,w] of [["#12222b",9],[color,5]]) {
        line(ctx,[x-13,y],[x+13,y],ink,w);
        line(ctx,[x,y-13],[x,y+13],ink,w);
      }
      if (!$("showNames").checked) return;
      const width = ctx.measureText(roles[i]).width;
      const tx = x+width+24 < 720 ? x+20 : x-width-20;
      let ty = Math.max(26, y-10);
      for (const shift of [-10,30,-40,60,-70,90,-100,120]) {
        if (y+shift < 25 || y+shift > 1270) continue;
        if (labels.some(([a,b,w]) => Math.abs(b-y-shift)<28 && tx<a+w+6 && tx+width>a-6)) continue;
        if (pts.some(([a,b]) => a>=tx-16 && a<=tx+width+16 && Math.abs(b-y-shift+6)<24)) continue;
        ty = y+shift;
        break;
      }
      labels.push([tx,ty,width]);
      if (Math.abs(ty-y)>15) line(ctx,[x,y],[x<tx ? tx : tx+width,ty-7],color,2);
      ctx.strokeStyle = "#102331";
      ctx.lineWidth = 5;
      ctx.strokeText(roles[i],tx,ty);
      ctx.fillStyle = color;
      ctx.fillText(roles[i],tx,ty);
    });
  }
  for (const [,name,x,y] of clicks) {
    ctx.beginPath();
    ctx.arc(x,y,18,0,Math.PI*2);
    for (const [ink,w] of [["#12222b",9],["#ffce64",5]]) {
      ctx.lineWidth = w;
      ctx.strokeStyle = ink;
      ctx.stroke();
    }
    if (step === 1) {
      ctx.font = "bold 24px Segoe UI";
      ctx.fillStyle = "#102331";
      const w = ctx.measureText(name).width+16;
      const left = x+w+22 < 720 ? x+22 : x-w-22;
      ctx.fillRect(left,y-18,w,35);
      ctx.fillStyle = "#ffdb89";
      ctx.fillText(name,left+8,y+8);
    }
  }
  if (cursor && step === 1) {
    const [x,y] = cursor;
    line(ctx,[x-18,y],[x+18,y],"#ffdb89",4);
    line(ctx,[x,y-18],[x,y+18],"#ffdb89",4);
  }
}
async function show(frame, replayAt = at) {
  frame = Math.min(+$("frame").max, Math.max(+$("frame").min, Math.round(frame)));
  const data = await api(["sync","mark","inspect"][step], {frame, at:replayAt, key:review?.key});
  const img = new Image();
  img.src = "data:image/jpeg;base64," + data.image;
  await img.decode();
  frameData = data;
  photo = img;
  f = frame;
  at = replayAt;
  cursor = null;
  $("frame").value = $("scrub").value = f;
  $("stamp").textContent = "F " + f + " / " + seconds(f) + " s";
  if (step === 0) {
    $("track").value = at;
    $("sec").value = seconds(info.origin + at);
    if (choice?.at !== undefined) choose(null);
  } else if (step === 1) {
    selected = available()[0];
    refresh();
  } else {
    ready = data.ready;
    approval();
    for (const b of $("marked").children) pressed(b, +b.textContent === f);
    $("stamp").textContent += rows.some(r=>r[0]===f) ? " / marked" : " / unmarked";
  }
  paint();
}
function go(frame) {
  run(() => show(frame));
}
$("scrub").onchange = $("frame").onchange = e => go(+e.target.value);
$("prev").onclick = () => go(f-1);
$("next").onclick = () => go(f+1);
$("track").onchange = e => run(() => show(f, +e.target.value));
$("sec").onchange = e => run(() => show(f, Math.round(+e.target.value*60)-info.origin));

function choose(value) {
  choice = value;
  [...$("peaks").children].forEach((b,i) => pressed(b, value?.peak === i));
  pressed($("pair"), value?.at !== undefined);
  $("selection").textContent = !value ? (info.syncError ? "Match an event or compare again." : "Choose a replay above.") :
    value.at !== undefined ? "Paired by hand" : "Replay " + (value.peak+1) + " selected";
  $("reviewed").checked = false;
  $("continue").disabled = true;
}
$("pair").onclick = () => choose({frame:f, at});
$("reviewed").onchange = () => $("continue").disabled = !choice || !$("reviewed").checked;
async function sync(data) {
  info = data;
  page(0);
  $("warning").hidden = !info.weak;
  $("warning").textContent = info.syncError ?
    info.syncError + " Try a clearer stretch below or match one event by hand." :
    "Several timings may look right. Check a unique move, like a jump or clap, before you choose.";
  $("from").value = seconds(info.first);
  $("to").value = seconds(info.last);
  $("track").max = info.length-1;
  $("peaks").replaceChildren();
  info.peaks.forEach(({lag,score},i) => {
    const b = element("button","",$("peaks"));
    const c = element("canvas","",b);
    c.width = 360;
    c.height = 270;
    c.className = "pose";
    element("strong","Replay " + (i+1) + " / " + (lag>=0 ? "+" : "") + seconds(lag) + " s",b);
    element("small","Motion score " + score.toFixed(3),b);
    b.onclick = () => choose({peak:i});
  });
  choose(null);
  const mid = Math.floor((info.first+info.last)/2);
  await show(mid, Math.max(0, Math.min(info.length-1, mid+info.nominal)));
}
$("measure").onclick = () => run(async () => {
  const first = Math.round(+$("from").value*60), last = Math.round(+$("to").value*60);
  await sync(await api("measure",{first,last}));
}, "Comparing motion. This can take a few minutes...");
$("continue").onclick = () => run(async () => {
  session = await api("choose",{...choice,reviewed:$("reviewed").checked});
  roles = roles || [...info.roles];
  page(1);
  assignments();
  await show(session.frames[0]);
});
$("backSync").onclick = () => run(() => sync(info));

function available() {
  return info.allowed.filter(name=>roles.includes(name));
}
async function save() {
  $("saved").textContent = "Saving marks...";
  try {
    const saved = await api("save", {id:session.id, frame:f, roles, rows});
    revision = saved.revision;
    $("saved").textContent = "Saved in your private output folder. Reopen the terminal link to resume.";
  } catch (error) {
    $("saved").textContent = "Changes unsaved. ";
    if (!stale) {
      const retry = element("button", "Save", $("saved"));
      retry.onclick = () => run(save, "Saving marks...");
    }
    throw error;
  }
}
function assignments() {
  $("assign").replaceChildren();
  roles.forEach((name,i) => {
    const label = element("label",(i+1) + " / " + info.roles[i],$("assign"));
    const select = element("select","",label);
    info.allowed.forEach(n => select.add(new Option(n,n,false,n===name)));
    select.onchange = () => {
      const other = roles.indexOf(select.value);
      if (other >= 0) roles[other] = name;
      roles[i] = select.value;
      if (other < 0) rows = rows.map(([f,r,x,y])=>[f,r===name ? select.value : r,x,y]);
      historyRows = [];
      selected = roles[i];
      assignments();
      refresh();
      paint();
      run(save, "Saving roles...");
    };
  });
}
function refresh() {
  const names = available();
  $("roles").replaceChildren();
  names.forEach((role,i) => {
    const b = element("button",(i+1) + "  " + role,$("roles"));
    b.classList.toggle("done",rows.some(r=>r[0]===f && r[1]===role));
    pressed(b, role === selected);
    b.onclick = () => { selected = role; refresh(); film.focus({preventScroll:true}); };
  });
  $("undo").disabled = !historyRows.length;
  $("remove").disabled = !rows.some(r=>r[0]===f && r[1]===selected);
  const count = new Set(rows.map(r=>r[0])).size;
  $("progress").textContent = rows.length + " points across " + count + " frames. Minimum 12 points and 6 frames.";
  if (rows.length && rows.every(r => r[1] === "head")) {
    $("progress").textContent += " Only the head is marked. Add hands or feet across the poses to check the rest of the body.";
  }
  $("fit").disabled = rows.length < 12 || count < 6;
  $("frames").replaceChildren();
  for (const n of session.frames) {
    const b = element("button",n + (rows.some(r=>r[0]===n) ? " +" : ""),$("frames"));
    pressed(b, n === f);
    b.onclick = () => go(n);
  }
}
function advance() {
  const names = available();
  selected = names[(names.indexOf(selected)+1) % names.length];
  refresh();
}
function clickPoint(point) {
  if (step !== 1 || busy) return;
  historyRows.push({rows, f, selected});
  rows = rows.filter(r=>r[0]!==f || r[1]!==selected);
  if (point) {
    rows.push([f,selected,...point]);
    advance();
  } else refresh();
  paint();
  run(save, "Saving marks...");
}
film.onclick = e => {
  const box = film.getBoundingClientRect();
  cursor = null;
  clickPoint([(e.clientX-box.left)*720/box.width,(e.clientY-box.top)*1280/box.height]);
};
$("skip").onclick = advance;
$("remove").onclick = () => clickPoint(null);
$("undo").onclick = () => run(async () => {
  const old = historyRows.pop();
  if (f !== old.f) await show(old.f);
  rows = old.rows;
  selected = old.selected;
  refresh();
  paint();
  await save();
});
$("nextPose").onclick = () => go(session.frames.find(n=>n>f) ?? session.frames[0]);
document.addEventListener("keydown", e => {
  if (busy || stale || step === 3 || ["INPUT","SELECT"].includes(e.target.tagName)) return;
  if (step === 1 && e.target === film && (e.key === "Enter" || (e.shiftKey && e.key.startsWith("Arrow")))) {
    e.preventDefault();
    cursor = cursor || [360,640];
    if (e.key === "Enter") clickPoint(cursor);
    else {
      const d = e.ctrlKey ? 1 : 10;
      const i = ["ArrowLeft","ArrowRight"].includes(e.key) ? 0 : 1;
      cursor[i] = Math.min([719,1279][i],Math.max(0,cursor[i]+(["ArrowUp","ArrowLeft"].includes(e.key) ? -d : d)));
      paint();
    }
  } else if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
    e.preventDefault();
    go(f+(e.key === "ArrowRight" ? 1 : -1));
  } else if (step === 1 && /^[1-9]$/.test(e.key) && available()[+e.key-1]) {
    selected = available()[+e.key-1];
    refresh();
  } else if (step === 1 && e.ctrlKey && e.key.toLowerCase() === "z") {
    e.preventDefault();
    $("undo").click();
  }
});

function approval() {
  $("approve").disabled = !ready || review.fit.issues.length > 0 || !$("checked").checked;
}
$("checked").onchange = approval;
$("showNames").onchange = paint;
$("fit").onclick = () => run(async () => {
  review = await api("fit",{id:session.id,rows,roles});
  const model = review.fit;
  page(2);
  ready = false;
  $("checked").checked = false;
  $("issues").replaceChildren();
  for (const text of [...model.issues,review.replace].filter(Boolean)) {
    element("div",text,$("issues")).className = "notice";
  }
  $("stats").replaceChildren();
  for (const [title,n] of [["Typical miss",model.median_px],["Held-out frames",model.held_out_px],
                           ["90% within",model.p90_px],["3D spread",model.spread_ratio]]) {
    const card = element("div",title,$("stats"));
    element("b",n == null ? "No result" : title === "3D spread" ? n.toFixed(2) : n.toFixed(1)+" px",card);
  }
  $("timing").textContent = "Fine timing " + model.correction_seconds.toFixed(4) + " s / " +
    (model.converged ? "Camera search finished" : "Camera search incomplete");
  $("holdout").textContent = "Second fit tested " + model.held_out_points + " clicks on " +
    model.held_out_frames.length + " held-out frames. Minimum 4 clicks, with two joints each checked in two poses.";
  for (const [label, marks] of [["Tested", model.held_out_marks], ["Lost", model.held_out_skipped]]) {
    const grouped = new Map();
    for (const [frame, joint] of marks) {
      if (!grouped.has(frame)) grouped.set(frame, []);
      grouped.get(frame).push(joint);
    }
    for (const [frame, names] of grouped) {
      element("div", label + " on frame " + frame + " / " + names.join(", "), $("holdout"));
    }
  }
  $("errors").replaceChildren();
  for (const name of available()) {
    const n = model.marks.filter((r,i)=>r[1]===name.toLowerCase() && model.errors_px[i]!=null).length;
    const tr = element("tr","",$("errors"));
    element("td",name,tr);
    element("td","",tr);
    element("td",n,tr);
    element("td",n ? model.per_role_px[name].toFixed(1)+" px" : "Unmarked",tr);
  }
  const frames = [...new Set(rows.map(r=>r[0]))].sort((a,b)=>a-b);
  $("marked").replaceChildren();
  for (const n of frames) element("button",n,$("marked")).onclick = () => go(n);
  $("unmarked").disabled = frames.length === info.count;
  approval();
  await show(frames.includes(f) ? f : frames[0]);
}, "Checking the camera on marked and held-out frames...");
$("unmarked").onclick = () => {
  const marked = new Set(rows.map(r=>r[0]));
  let n = (f+15)%info.count;
  while (marked.has(n)) n = (n+1)%info.count;
  go(n);
};
$("edit").onclick = () => run(async () => {
  await api("edit");
  review = null;
  page(1);
  await show(f);
});
$("approve").onclick = () => run(async () => {
  try {
    await api("approve",{key:review.key,checked:$("checked").checked});
  } catch (error) {
    if (error instanceof TypeError) throw new Error("Connection closed. Check the terminal for export progress.");
    throw error;
  }
  page(3);
  $("done").textContent = info.fitOnly ? "Saving the camera and check sheet" : "Rendering your overlay";
}, "Checking that the input files are unchanged...");
run(async () => {
  info = await api("init");
  revision = info.revision;
  if (info.draft) {
    rows = info.draft.rows;
    roles = info.draft.roles;
  }
  if (!info.session) return sync(info);
  session = info.session;
  roles = roles || [...info.roles];
  page(1);
  assignments();
  if (info.draft) $("saved").textContent = "Restored your saved marks. Check alignment again before approving.";
  await show(info.draft?.frame ?? session.frames[0]);
});
