"use strict";
const main = document.querySelector("main");
const bar = document.querySelector("progress");
const title = document.querySelector("h1");
const detail = document.querySelector("div");
let previous;

function show(result) {
  const key = JSON.stringify(result);
  if (previous === key) return;
  previous = key;
  main.dataset.kind = result.kind;
  bar.hidden = result.kind !== "running";
  bar.value = 20 - (result.remaining || 0);
  title.textContent = bar.hidden ? result.title : result.title + "  " + result.remaining + " s";
  detail.replaceChildren(...result.lines.map(line => {
    const p = document.createElement("p");
    p.textContent = line;
    return p;
  }));
}

async function refresh() {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 1500);
  try {
    const reply = await fetch("/check", {cache:"no-store", signal:controller.signal});
    if (!reply.ok) throw Error();
    show(await reply.json());
  } catch {
    show({kind:"unknown", title:"Offline", lines:["Start the live overlay in Walkthrough."]});
  } finally {
    clearTimeout(timer);
    setTimeout(refresh, 500);
  }
}
refresh();
