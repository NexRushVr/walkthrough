"use strict";
(() => {
  const find = id => document.getElementById(id);
  const play = find('play'), turn = find('turn'), range = find('time');
  const duration = capture.duration, count = duration * capture.fps;
  let seconds = Math.min(110,duration/2), epoch = 0, active = false, rotation = 0, shown = -1;
  let words;
  const offsets = [];
  const fmt = s => Math.floor(s/60)+'m '+String(Math.floor(s%60)).padStart(2,'0')+'s';
  function expand(i) {
    let p=offsets[i];
    const n=words[p++], ops=[];
    for(let j=0;j<n;j++) {
      const [k,...tail] = capture.styles[words[p++]];
      const x=words[p++]/4,y=words[p++]/4;
      if(k==='l') ops.push([k,x,y,words[p++]/4,words[p++]/4,...tail]);
      else ops.push([k,x,y,...tail]);
    }
    return ops;
  }
  function show() {
    const i=Math.min(count-1,Math.floor(seconds*capture.fps));
    if(i!==shown) {
      paint(capture.panels[rotation],expand(i));
      shown=i;
    }
    range.value=String(seconds);
    range.setAttribute('aria-valuetext',fmt(seconds));
    find('elapsed').textContent=fmt(seconds)+' / '+fmt(duration);
  }
  function pause() {
    active=false;
    play.textContent='Play';
  }
  function tick(now) {
    if(!active)return;
    seconds=Math.min(duration,Math.max(0,(now-epoch)/1000));
    show();
    if(seconds>=duration)pause();
    else requestAnimationFrame(tick);
  }
  function seek(s) {
    seconds=Math.max(0,Math.min(duration,s));
    epoch=performance.now()-1000*seconds;
    show();
  }
  function toggle() {
    if(active)return pause();
    if(seconds>=duration)seconds=0;
    active=true;
    play.textContent='Pause';
    epoch=performance.now()-1000*seconds;
    requestAnimationFrame(tick);
  }
  async function load() {
    const bytes=Uint8Array.from(atob(packed),v=>v.charCodeAt(0));
    const gzip=new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
    const array=await new Response(gzip).arrayBuffer();
    words=new Int16Array(array);
    let p=0;
    for(let i=0;i<count;i++) {
      offsets.push(p);
      const n=words[p++];
      for(let j=0;j<n;j++)p+=capture.styles[words[p]][0]==='l'?5:3;
    }
    if(p!==words.length)throw Error('Incomplete recording');
    range.max=String(duration);
    range.oninput=()=>seek(Number(range.value));
    play.onclick=toggle;
    turn.onclick=()=>{
      rotation=1-rotation;
      turn.setAttribute('aria-pressed',String(!!rotation));
      turn.textContent=rotation?'Rotate to 0\u00b0':'Rotate to 90\u00b0';
      shown=-1; show();
    };
    document.querySelectorAll('[data-seek]').forEach(el=>el.onclick=()=>seek(Number(el.dataset.seek)));
    document.querySelectorAll('[data-control]').forEach(el=>el.disabled=false);
    document.addEventListener('visibilitychange',()=>{if(document.hidden)pause()});
    show();
  }
  load().catch(()=>{find('elapsed').textContent='Could not open the replay. Try a current browser.'});
})();
