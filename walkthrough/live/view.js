"use strict";
const canvas = document.querySelector("canvas");
const ctx = canvas.getContext("2d", {alpha:true});
const feed = new EventSource("/frames");
let last = 0, sky, panel;
function disk(x,y,r,c,ring=false) {
  ctx.beginPath();
  ctx.arc(x,y,r,0,Math.PI*2);
  if (ring) {
    ctx.lineWidth=1.6; ctx.strokeStyle=c; ctx.stroke();
  } else {
    ctx.fillStyle=c; ctx.fill();
  }
}
function sphere(x,y,r,c) {
  const a = Math.max(r*3.3,27);
  const g = ctx.createRadialGradient(x,y,0,x,y,a);
  g.addColorStop(0,c+"72"); g.addColorStop(1,c+"00");
  ctx.fillStyle=g; ctx.fillRect(x-a,y-a,2*a,2*a);
  const b = ctx.createRadialGradient(x-.28*r,y-.49*r,0,x,y,r);
  b.addColorStop(0,"#ffffff"); b.addColorStop(.68,c); b.addColorStop(1,c+"ba");
  disk(x,y,r,b);
}
function draw([op,x,y,a,b,c,d,e]) {
  switch(op) {
    case "l":
      ctx.beginPath();ctx.moveTo(x,y);ctx.lineTo(a,b);
      ctx.lineWidth=d;ctx.strokeStyle=c;ctx.stroke();break;
    case "t":
      ctx.font="600 "+b+"px 'Segoe UI',sans-serif";
      ctx.fillStyle=c;ctx.textAlign=d;ctx.fillText(a,x,y);break;
    case "b":
      ctx.beginPath();ctx.roundRect(x,y,a,b,c);
      if(d) {ctx.fillStyle=d;ctx.fill();}
      if(e) {ctx.lineWidth=1;ctx.strokeStyle=e;ctx.stroke();}
      break;
    case "s": sphere(x,y,a,b);break;
    case "r": disk(x,y,a,b,true);break;
    case "d": disk(x,y,a,b);break;
  }
}
function paint(frame, ops) {
  const h = frame.roomHeight;
  if (!panel || panel.w !== frame.w || panel.h !== frame.h || panel.matrix[0] !== frame.matrix[0]
      || panel.matrix[1] !== frame.matrix[1]) {
    panel = frame;
    canvas.width = frame.w;
    canvas.height = frame.h;
    canvas.style.width = 'min(' + frame.vw + 'vw,' + frame.vh + 'vh)';
    canvas.style.right = frame.right + 'vw';
    canvas.style.bottom = frame.bottom + 'vh';
    ctx.setTransform(...frame.matrix);
    sky=ctx.createLinearGradient(0,0,0,h);
    sky.addColorStop(0,"#06111df5");sky.addColorStop(.33,"#091828ed");
    sky.addColorStop(.74,"#17394ff2");sky.addColorStop(1,"#091626f8");
  }
  ctx.clearRect(0,0,760,h);
  ctx.save();ctx.beginPath();ctx.roundRect(0,0,760,h,11);ctx.clip();
  ctx.fillStyle=sky;ctx.fillRect(0,0,760,h);
  ctx.lineCap=ctx.lineJoin="round";ctx.textBaseline="middle";
  for (const op of ops) draw(op);
  draw(["b",.5,.5,759,h-1,11,"","#3d5f71"]);
  ctx.restore();
}
function clear() {
  last=0;
  if (panel) paint(panel,[["t",380,panel.roomHeight/2,"OFFLINE",23,"#a8c5d6","center"]]);
}
feed.onerror=clear;
feed.onmessage=event=>{
  last=performance.now();
  paint(...JSON.parse(event.data));
};
setInterval(()=>{if(last && performance.now()-last>850) clear();},250);
