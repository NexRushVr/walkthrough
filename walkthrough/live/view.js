"use strict";
const canvas = document.querySelector("canvas");
const ctx = canvas.getContext("2d", {alpha:true});
let feed;
let last = null, pending = null, scheduled = false, sky, panel, bars;
const sprites = new Map();
let pixels = 0;
function surface(w,h) {
  const tile = document.createElement("canvas");
  tile.width=w; tile.height=h;
  return tile;
}
function disk(ctx,x,y,r,c,ring=false) {
  ctx.beginPath();
  ctx.arc(x,y,r,0,Math.PI*2);
  if (ring) {
    ctx.lineWidth=1.6; ctx.strokeStyle=c; ctx.stroke();
  } else {
    ctx.fillStyle=c; ctx.fill();
  }
}
function sprite(r,c) {
  const a = Math.max(r*3.3,27);
  const x = Math.ceil(a)+1, y = x;
  // Sample at twice the resolution so fractional centres stay sharp.
  const tile = surface(4*x,4*y);
  const ctx = tile.getContext("2d");
  ctx.scale(2,2);
  const g = ctx.createRadialGradient(x,y,0,x,y,a);
  g.addColorStop(0,c+"72"); g.addColorStop(1,c+"00");
  ctx.fillStyle=g; ctx.fillRect(x-a,y-a,2*a,2*a);
  const b = ctx.createRadialGradient(x-.28*r,y-.49*r,0,x,y,r);
  b.addColorStop(0,"#ffffff"); b.addColorStop(.68,c); b.addColorStop(1,c+"ba");
  disk(ctx,x,y,r,b);
  return tile;
}
function sphere(x,y,r,c) {
  const key = c+":"+r;
  let tile = sprites.get(key);
  if (tile) {
    sprites.delete(key);
  } else {
    tile=sprite(r,c);
    pixels+=tile.width**2;
    // Bound the backing stores even when the head radius changes often.
    while (pixels>2*1024*1024 && sprites.size) {
      const oldest=sprites.keys().next().value;
      pixels-=sprites.get(oldest).width**2;
      sprites.delete(oldest);
    }
  }
  sprites.set(key,tile);
  const half = tile.width/4;
  ctx.drawImage(tile,x-half,y-half,2*half,2*half);
}
function draw(ctx,[op,x,y,a,b,c,d,e]) {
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
    case "r": disk(ctx,x,y,a,b,true);break;
    case "d": disk(ctx,x,y,a,b);break;
  }
}
function room(ops) {
  for (let i=0; i<ops.length; i++) {
    const op=ops[i];
    // Scene.hud starts with two full-width bars. Everything up to the
    // status light is static. Keep the bars above the room and below alerts.
    if (op[0]==="b" && op[1]===0 && op[2]===0 && op[3]===760) {
      if (!bars) {
        // Rasterize text in the final orientation so browser font hinting
        // and antialiasing match drawing directly into the rotated panel.
        const tile=surface(panel.w,panel.h);
        const layer=tile.getContext("2d");
        layer.setTransform(...panel.matrix);
        layer.lineCap=layer.lineJoin="round"; layer.textBaseline="middle";
        let end=i;
        while (end<ops.length && ops[end][0]!=="d") draw(layer,ops[end++]);
        // Copy just the two outer strips, including when turned sideways.
        const depth=Math.max(op[4],ops[i+1][4]);
        const w=panel.matrix[0] ? tile.width : depth;
        const h=panel.matrix[0] ? depth : tile.height;
        bars={tile, count:end-i, w, h, x:tile.width-w, y:tile.height-h};
      }
      const {tile,w,h,x,y}=bars;
      ctx.save();
      ctx.resetTransform();
      ctx.drawImage(tile,0,0,w,h,0,0,w,h);
      ctx.drawImage(tile,x,y,w,h,x,y,w,h);
      ctx.restore();
      i+=bars.count-1;
    } else {
      draw(ctx,op);
    }
  }
}
function paint(frame, ops) {
  const h = frame.roomHeight;
  if (!panel || panel.w !== frame.w || panel.h !== frame.h || panel.matrix[0] !== frame.matrix[0]
      || panel.matrix[1] !== frame.matrix[1]) {
    panel = frame;
    bars = null;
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
  room(ops);
  draw(ctx,["b",.5,.5,759,h-1,11,"","#3d5f71"]);
  ctx.restore();
}
function clear() {
  if (last===null) return;
  const frame=panel || JSON.parse(pending)[0];
  last=pending=null;
  paint(frame,[["t",380,frame.roomHeight/2,"OFFLINE",23,"#a8c5d6","center"]]);
}
function receive(event) {
  last=performance.now();
  pending=event.data;
  if (scheduled) return;
  scheduled=true;
  requestAnimationFrame(()=>{
    scheduled=false;
    if (pending!==null) paint(...JSON.parse(pending));
    pending=null;
  });
}
function connect() {
  feed=new EventSource("/frames?heartbeat=1");
  feed.onerror=clear;
  feed.onmessage=receive;
  feed.addEventListener("heartbeat",()=>{
    if (last!==null) last=performance.now();
  });
}
connect();
setInterval(()=>{
  if (last===null || performance.now()-last<2500) return;
  // A quiet scene sends only pulses. Reconnect once for a fresh snapshot.
  clear();
  feed.close();
  connect();
},250);
