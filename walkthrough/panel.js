import * as THREE from './vendor/three.module.min.js';

const V = (x, y, z) => new THREE.Vector3(x, y, z);
const color = (hex) => new THREE.Color(hex);
const clamp = THREE.MathUtils.clamp;
const lerp = THREE.MathUtils.lerp;
const smooth = THREE.MathUtils.smoothstep;
const floorColor = '#142841';
const navy = '#0c1421';
const cyan = color('#86f3f4');
const mint = color('#53d9ad');
const cream = color('#f1e3c8');
const orange = color('#f5a64b');
const hot = color('#ee731d');
const white = color('#e7fffa');
const up = V(0, 1, 0);
const TRACES = 28;
const LOSS_LINGER = .30;
const RECOVERY = .14;

class Strokes {
  constructor(capacity, scene, size, {order = 0, additive = true, depth = true} = {}) {
    this.capacity = capacity;
    this.count = 0;
    this.geometry = new THREE.InstancedBufferGeometry();
    this.geometry.setAttribute('position', new THREE.Float32BufferAttribute(
      [0, -1, 0, 1, -1, 0, 0, 1, 0, 1, 1, 0], 3));
    this.geometry.setIndex([0, 1, 2, 2, 1, 3]);
    const attribute = (name, n) => {
      const a = new THREE.InstancedBufferAttribute(new Float32Array(capacity * n), n);
      a.setUsage(THREE.DynamicDrawUsage);
      this.geometry.setAttribute(name, a);
      return a;
    };
    this.a = attribute('aStart', 3);
    this.b = attribute('aEnd', 3);
    this.tint = attribute('aTint', 3);
    this.style = attribute('aStyle', 4);
    this.material = new THREE.ShaderMaterial({
      transparent: true,
      blending: additive ? THREE.AdditiveBlending : THREE.NormalBlending,
      depthWrite: false,
      depthTest: depth,
      uniforms: {size: {value: size}, clock: {value: 0}},
      vertexShader: /* glsl */
        `
        uniform vec2 size;
        attribute vec3 aStart;
        attribute vec3 aEnd;
        attribute vec3 aTint;
        attribute vec4 aStyle;
        varying vec4 style;
        varying vec3 tint;
        varying vec2 coord;
        void main() {
          vec4 a = projectionMatrix * modelViewMatrix * vec4(aStart, 1.);
          vec4 b = projectionMatrix * modelViewMatrix * vec4(aEnd, 1.);
          float an = a.z + a.w, bn = b.z + b.w;
          if (an < 0. && bn < 0.) {
            gl_Position = vec4(2., 2., 2., 1.);
            return;
          }
          if (an < 0.) a = mix(a, b, an / (an - bn));
          if (bn < 0.) b = mix(b, a, bn / (bn - an));
          vec2 delta = (b.xy / b.w - a.xy / a.w) * size;
          vec2 dir = delta / max(length(delta), .0001);
          vec2 normal = vec2(-dir.y, dir.x);
          vec4 p = mix(a, b, position.x);
          p.xy += (normal * position.y + .36 * dir * (2. * position.x - 1.))
                * aStyle.x * 2. / size * p.w;
          gl_Position = p;
          tint = aTint;
          style = aStyle;
          coord = position.xy;
        }
        `,
      fragmentShader: /* glsl */
        `
        uniform float clock;
        varying vec4 style;
        varying vec3 tint;
        varying vec2 coord;
        void main() {
          float d = abs(coord.y);
          float profile = mix(1. - smoothstep(.49, 1., d), exp(-3.8 * d * d) * (1. - smoothstep(.7, 1., d)), style.z);
          if (style.w >= 0.) {
            float packet = (fract(coord.x - clock * .97 + style.w) - .49) * 15.;
            profile *= .55 + .55 * coord.x + .76 * exp(-packet * packet);
          }
          gl_FragColor = vec4(tint, profile * style.y);
          #include <colorspace_fragment>
        }
        `,
    });
    const mesh = new THREE.Mesh(this.geometry, this.material);
    mesh.frustumCulled = false;
    mesh.renderOrder = order;
    scene.add(mesh);
  }

  add(a, b, tint, opacity, radius, soft = 0, phase = -1) {
    if (this.count >= this.capacity) throw new Error('Stroke capacity exceeded.');
    const i = this.count++;
    this.a.setXYZ(i, a.x, a.y, a.z);
    this.b.setXYZ(i, b.x, b.y, b.z);
    this.tint.setXYZ(i, tint.r, tint.g, tint.b);
    this.style.setXYZW(i, radius, opacity, soft, phase);
  }

  commit(time = 0) {
    this.geometry.instanceCount = this.count;
    for (const a of [this.a, this.b, this.tint, this.style]) a.needsUpdate = true;
    this.material.uniforms.clock.value = time;
    this.count = 0;
  }
}

function sample(track, frame, out) {
  const left = Math.floor(frame);
  const right = Math.min(left + 1, track.last);
  out.fromArray(track.p, left * 3);
  if (right !== left) {
    const mix = frame - left, j = right * 3;
    out.set(lerp(out.x, track.p[j], mix), lerp(out.y, track.p[j + 1], mix),
      lerp(out.z, track.p[j + 2], mix));
  }
  return out;
}

function setupTracks(data) {
  for (const track of data.tracks) {
    track.p = Float32Array.from(track.p);
    track.last = data.frames - 1;
    track.current = V();
    track.light = 0;
    track.shade = color('#ffffff');
    track.changed = new Int32Array(data.frames);
    let lastChange = -data.frames;
    for (let i = 0; i < data.frames; i++) {
      if ((track.flags[i] === '0') !== (i === 0 || track.flags[i - 1] === '0')) lastChange = i;
      track.changed[i] = lastChange;
    }
  }
}

function floorBounds(data) {
  const lo = V(Infinity, data.floor, Infinity);
  const hi = V(-Infinity, data.floor + 1.9, -Infinity);
  for (const base of data.stations) {
    const [x, y, z] = base.position;
    lo.x = Math.min(lo.x, x); hi.x = Math.max(hi.x, x);
    lo.z = Math.min(lo.z, z); hi.z = Math.max(hi.z, z);
    hi.y = Math.max(hi.y, y);
  }
  for (const track of data.tracks) {
    for (let i = 0; i < track.p.length; i += 3) {
      lo.x = Math.min(lo.x, track.p[i]); hi.x = Math.max(hi.x, track.p[i]);
      lo.z = Math.min(lo.z, track.p[i + 2]); hi.z = Math.max(hi.z, track.p[i + 2]);
    }
  }
  for (const axis of ['x', 'z']) {
    lo[axis] = Math.floor((lo[axis] - .30) * 2) / 2;
    hi[axis] = Math.ceil((hi[axis] + .30) * 2) / 2;
  }
  hi.y += .23;
  return {lo, hi};
}

function buildFloor(scene, size, scale, {lo, hi}) {
  const sizeX = hi.x - lo.x, sizeZ = hi.z - lo.z;
  const geometry = new THREE.PlaneGeometry(sizeX, sizeZ);
  geometry.rotateX(-Math.PI / 2);
  const material = new THREE.ShaderMaterial({
    side: THREE.DoubleSide,
    uniforms: {
      floorTint: {value: color(floorColor)},
      stageTint: {value: color(navy)},
      fineTint: {value: color('#254962')},
      majorTint: {value: color('#3b617a')},
      localTint: {value: color('#1b3c49')},
      pool: {value: new THREE.Vector2()},
    },
    vertexShader: /* glsl */ `
      varying vec2 world;
      varying float depth;
      void main() {
        world = (modelMatrix * vec4(position, 1.)).xz;
        vec4 view = modelViewMatrix * vec4(position, 1.);
        depth = -view.z;
        gl_Position = projectionMatrix * view;
      }
    `,
    fragmentShader: /* glsl */ `
      uniform vec3 floorTint, stageTint, fineTint, majorTint, localTint;
      uniform vec2 pool;
      varying vec2 world;
      varying float depth;
      float grid(vec2 p, float weight) {
        vec2 nearest = abs(fract(p + .5) - .5);
        vec2 span = fwidth(p);
        vec2 line = (1. - smoothstep(span * .35, span * weight, nearest))
                    * (1. - smoothstep(vec2(.17), vec2(.5), span));
        return max(line.x, line.y);
      }
      void main() {
        float spot = exp(-dot(world - pool, world - pool) * .75);
        vec3 tint = mix(floorTint, localTint, .51 * spot);
        tint = mix(tint, fineTint, grid(world * 2., 1.95) * .68);
        tint = mix(tint, majorTint, grid(world, 2.7) * .79);
        tint = mix(tint, stageTint, .78 * smoothstep(2., 8., depth));
        gl_FragColor = vec4(tint, 1.);
        #include <colorspace_fragment>
      }
    `,
  });
  const floor = new THREE.Mesh(geometry, material);
  floor.position.set((lo.x + hi.x) / 2, lo.y - .009, (lo.z + hi.z) / 2);
  scene.add(floor);

  const edges = new Strokes(12 + 4 * Math.ceil((hi.y - lo.y) / .25), scene, size, {additive: false});
  const corner = [[lo.x, lo.z], [hi.x, lo.z], [hi.x, hi.z], [lo.x, hi.z]];
  const rail = color('#5582a0');
  const wall = color('#46617c');
  for (const [i, [x, z]] of corner.entries()) {
    const [u, v] = corner[(i + 1) % 4];
    edges.add(V(x, lo.y, z), V(u, lo.y, v), rail, .74, 2.3 * scale);
    edges.add(V(x, hi.y, z), V(u, hi.y, v), wall, .44, 1.8 * scale);
    edges.add(V(x, lo.y, z), V(x, hi.y, z), wall, .61, 1.8 * scale);
    for (let y = lo.y; y < hi.y; y += .25) {
      const dx = Math.sign(u - x) * .045, dz = Math.sign(v - z) * .045;
      edges.add(V(x, y, z), V(x + dx, y, z + dz), rail, .56, 1.7 * scale);
    }
  }
  edges.commit();
  return material.uniforms.pool.value;
}

function buildStation(scene, base) {
  const object = new THREE.Group();
  const [w, x, y, z] = base.orientation;
  object.quaternion.set(x, y, z, w).normalize();
  object.position.fromArray(base.position);
  scene.add(object);
  const casing = new THREE.Mesh(new THREE.BoxGeometry(.158, .148, .104),
    new THREE.MeshPhongMaterial({color: '#f1e3c8', shininess: 30}));
  object.add(casing);
  const face = new THREE.Mesh(new THREE.BoxGeometry(.131, .119, .012),
    new THREE.MeshBasicMaterial({color: '#202c36'}));
  face.position.z = -.059;
  object.add(face);
  const aperture = new THREE.Mesh(new THREE.CircleGeometry(.033, 24),
    new THREE.MeshBasicMaterial({color: '#d3d7b9', side: THREE.DoubleSide}));
  aperture.position.z = -.066;
  object.add(aperture);
  const led = new THREE.Mesh(new THREE.CircleGeometry(.011, 16),
    new THREE.MeshBasicMaterial({color: '#91f1d0', side: THREE.DoubleSide}));
  led.position.set(.048, .043, -.066);
  object.add(led);

  const positions = [], distances = [];
  const length = 1.36;
  for (let i = 0; i <= 26; i++) {
    const a = i / 26 * Math.PI * 2;
    positions.push(0, 0, -.072, Math.cos(a) * length * .88, Math.sin(a) * length * .55, -length);
    distances.push(0, 1);
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
  geometry.setAttribute('distanceAlong', new THREE.Float32BufferAttribute(distances, 1));
  const indices = [];
  for (let i = 0; i < 26; i++) indices.push(i * 2, i * 2 + 1, i * 2 + 3);
  geometry.setIndex(indices);
  const fan = new THREE.Mesh(geometry, new THREE.ShaderMaterial({
    side: THREE.DoubleSide,
    transparent: true,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
    vertexShader: /* glsl */ `
      attribute float distanceAlong;
      varying float distanceToBase;
      void main() {
        distanceToBase = distanceAlong;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.);
      }
    `,
    fragmentShader: /* glsl */ `
      varying float distanceToBase;
      void main() {
        float feather = pow(1. - distanceToBase, 2.3) * smoothstep(0., .22, distanceToBase);
        gl_FragColor = vec4(.60, .53, .34, .135 * feather);
        #include <colorspace_fragment>
      }
    `,
  }));
  fan.renderOrder = 1;
  object.add(fan);
  return {
    label: base.label,
    position: object.position,
    rayStart: V(0, 0, -.073).applyQuaternion(object.quaternion).add(object.position),
    forward: V(0, 0, -1).applyQuaternion(object.quaternion),
  };
}

function paintTexture(w, h, draw) {
  const surface = document.createElement('canvas');
  surface.width = Math.ceil(w);
  surface.height = Math.ceil(h);
  const ctx = surface.getContext('2d');
  draw?.(ctx, surface.width, surface.height);
  const texture = new THREE.CanvasTexture(surface);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.generateMipmaps = false;
  texture.minFilter = THREE.LinearFilter;
  return {texture, ctx, w: surface.width, h: surface.height};
}

function overlayItem(scene, image, order) {
  const item = new THREE.Sprite(new THREE.SpriteMaterial({
    map: image.texture, transparent: true, depthTest: false, depthWrite: false,
    toneMapped: false,
  }));
  item.scale.set(image.w, image.h, 1);
  item.renderOrder = order;
  scene.add(item);
  return item;
}

function buildHud(ui, width, height, scale, size, data, stations) {
  const m = 102 * scale;
  const pad = 37 * scale;
  const type = (n) => n * scale + 'px';
  const stationW = (stations.some(s => s.label.startsWith('Station')) ? 276 : 202) * scale, stationH = 67 * scale;
  const staticImage = paintTexture(width, height, (ctx) => {
    const shade = ctx.createLinearGradient(0, 0, 0, height);
    shade.addColorStop(0, '#0c1421');
    shade.addColorStop(.16, '#0c142100');
    shade.addColorStop(.80, '#0c142100');
    shade.addColorStop(1, '#0c1421');
    ctx.fillStyle = shade;
    ctx.fillRect(0, 0, width, height);
    const vignette = ctx.createRadialGradient(width / 2, height * .50, height * .37,
      width / 2, height * .50, Math.hypot(width, height) * .55);
    vignette.addColorStop(0, '#0c142100');
    vignette.addColorStop(1, '#060b1388');
    ctx.fillStyle = vignette;
    ctx.fillRect(0, 0, width, height);

    ctx.strokeStyle = '#345168';
    ctx.lineWidth = 2 * scale;
    ctx.strokeRect(pad, pad, width - pad * 2, height - pad * 2);
    ctx.strokeStyle = '#6da6b0';
    ctx.lineWidth = 3 * scale;
    for (const sx of [-1, 1]) {
      for (const sy of [-1, 1]) {
        const x = sx < 0 ? pad : width - pad, y = sy < 0 ? pad : height - pad;
        ctx.beginPath();
        ctx.moveTo(x, y - sy * 35 * scale);
        ctx.lineTo(x, y);
        ctx.lineTo(x - sx * 35 * scale, y);
        ctx.stroke();
      }
    }

    ctx.fillStyle = '#53d9ad';
    ctx.fillRect(m, 116 * scale, 6 * scale, 59 * scale);
    ctx.fillStyle = '#e6f5f5';
    ctx.font = '600 ' + type(62) + ' "Segoe UI", sans-serif';
    ctx.fillText('openhouse tracking, replayed', m + 24 * scale, 160 * scale);

    const bottom = height - 93 * scale;
    ctx.fillStyle = '#507785';
    ctx.fillRect(m, bottom - 88 * scale, 94 * scale, 2 * scale);
    ctx.fillStyle = '#b9d7df';
    ctx.font = '500 ' + type(53) + ' "Segoe UI", sans-serif';
    ctx.fillText(data.tracks.length + ' devices / ' + stations.length + ' base stations', m, bottom);
  });
  overlayItem(ui, staticImage, 10).position.set(width / 2, height / 2, 0);

  const time = paintTexture(405 * scale, 62 * scale);
  const timeLabel = overlayItem(ui, time, 12);
  timeLabel.position.set(m + 24 * scale + time.w / 2, height - 182 * scale - time.h / 2, 0);
  const chips = stations.map((base) => {
    const image = paintTexture(stationW, stationH, (ctx, w, h) => {
      ctx.beginPath();
      ctx.roundRect(scale, scale, w - 2 * scale, h - 2 * scale, 13 * scale);
      ctx.fillStyle = '#101c2bef';
      ctx.fill();
      ctx.strokeStyle = '#c7bba374';
      ctx.lineWidth = 2 * scale;
      ctx.stroke();
      ctx.fillStyle = '#e7dbc3';
      ctx.fillRect(16 * scale, h / 2 - 9 * scale, 18 * scale, 18 * scale);
      ctx.fillStyle = '#192535';
      ctx.fillRect(20 * scale, h / 2 - 5 * scale, 10 * scale, 10 * scale);
      ctx.fillStyle = '#f5ead4';
      ctx.textBaseline = 'middle';
      ctx.font = '600 ' + type(43) + ' "Segoe UI", sans-serif';
      ctx.fillText(base.label, 47 * scale, h / 2 - 2 * scale);
    });
    return overlayItem(ui, image, 12);
  });
  const leaders = new Strokes(stations.length * 2, ui, size, {order: 11, depth: false, additive: false});
  const project = V(), dir = V();
  const accent = color('#e4d4b4');
  const labels = [];
  const viewCenter = height * .50;
  const safeX = m + stationW / 2;
  const top = height - 312 * scale;
  const bottom = 248 * scale;
  const gap = stationH + 13 * scale;

  const status = paintTexture(920 * scale, 62 * scale);
  const lossLabel = overlayItem(ui, status, 12);
  lossLabel.position.set(width - m - status.w / 2, 80 * scale + status.h / 2, 0);
  let previous = '';
  return function updateHud(camera, seconds, fps, frame) {
    const lost = data.tracks.filter(t => t.flags[Math.floor(frame)] !== '0').map(t => t.name);
    const message = lost.length ? 'Loss / ' + lost.join(', ') : '';
    if (message !== previous) {
      const ctx = status.ctx;
      ctx.clearRect(0, 0, status.w, status.h);
      ctx.fillStyle = '#f5a64b';
      ctx.font = '600 ' + type(43) + ' "Segoe UI", sans-serif';
      ctx.textAlign = 'right';
      ctx.fillText(message, status.w, 46 * scale, status.w);
      status.texture.needsUpdate = true;
      previous = message;
    }
    const absoluteFrame = Math.floor(seconds * fps + 1e-7);
    const whole = Math.floor(absoluteFrame / fps);
    const digits = (n) => String(n).padStart(2, '0');
    const hours = Math.floor(whole / 3600);
    const prefix = hours ? digits(hours) + ':' : '';
    const tick = prefix + digits(Math.floor(whole / 60) % 60) + ':' + digits(whole % 60) + ':' + digits(absoluteFrame % fps);
    time.ctx.clearRect(0, 0, time.w, time.h);
    time.ctx.fillStyle = '#82e7d2';
    time.ctx.font = '500 ' + type(49) + ' Consolas, monospace';
    time.ctx.fillText(tick, 0, 46 * scale);
    time.texture.needsUpdate = true;

    labels.length = 0;
    for (const [i, base] of stations.entries()) {
      dir.copy(base.position).applyMatrix4(camera.matrixWorldInverse);
      const inFront = dir.z < -.08;
      if (inFront) project.copy(base.position).project(camera);
      const px = inFront ? (project.x * .5 + .5) * width : (dir.x < 0 ? 0 : width);
      const py = inFront ? (project.y * .5 + .5) * height : viewCenter + dir.y * 160 * scale;
      const left = px < width / 2;
      let x = px + (left ? -1 : 1) * (stationW / 2 + 24 * scale);
      const overBody = inFront && Math.abs(px - width / 2) < width * .235 &&
        py > height * .19 && py < height * .78;
      if (overBody) x = left ? safeX : width - safeX;
      x = clamp(x, safeX, width - safeX);
      labels.push({i, x, y: clamp(py + 20 * scale, bottom, top), px, py, left, inFront});
    }

    for (const left of [true, false]) {
      const stack = labels.filter((label) => label.left === left).sort((a, b) => a.y - b.y || a.i - b.i);
      const spacing = Math.min(gap, (top - bottom) / Math.max(1, stack.length - 1));
      for (let i = 1; i < stack.length; i++) stack[i].y = Math.max(stack[i].y, stack[i - 1].y + spacing);
      for (let i = stack.length - 1; i >= 0; i--) {
        stack[i].y = Math.min(stack[i].y, i + 1 < stack.length ? stack[i + 1].y - spacing : top);
      }
    }

    for (const {i, x, y, px, py, inFront} of labels) {
      chips[i].position.set(x, y, 0);
      const anchor = V(clamp(px, pad + 8 * scale, width - pad - 8 * scale),
        clamp(py, bottom - 46 * scale, top + 54 * scale), 0);
      const edge = V(x + (anchor.x < x ? -1 : 1) * stationW / 2, y, 0);
      if (Math.abs(anchor.x - x) > stationW / 2) {
        const elbow = V(lerp(edge.x, anchor.x, .65), edge.y, 0);
        leaders.add(edge, elbow, accent, .52, 1.30 * scale);
        leaders.add(elbow, anchor, accent, .40, 1.30 * scale);
      } else if (inFront && Math.abs(anchor.y - y) > stationH * .57) {
        leaders.add(V(x, y + Math.sign(anchor.y - y) * stationH / 2, 0),
          anchor, accent, .46, 1.30 * scale);
      }
    }
    leaders.commit();
  };
}

function makeCamera(data, width, height) {
  const camera = new THREE.PerspectiveCamera(42, width / height, .055, 80);
  const joint = V(), target = V(), right = V(), radial = V();
  const focal = Math.tan(THREE.MathUtils.degToRad(camera.fov / 2));
  const torso = data.tracks.find((track) => track.part === 'waist') ||
    data.tracks.find((track) => track.part === 'chest') || data.tracks[0];
  const center = V();

  const update = (seconds, frame) => {
    const angle = .22 + seconds * .043;
    radial.set(Math.sin(angle), 0, Math.cos(angle));
    right.set(radial.z, 0, -radial.x);
    let sx = 0, sz = 0, middleY = 0, spanY = 0, sideWidth = 0;
    for (let i = -3; i <= 3; i++) {
      const at = clamp(frame + i * data.rate * .16, 0, data.frames - 1);
      sample(torso, at, center);
      sx += center.x;
      sz += center.z;
      let y0 = Infinity, y1 = -Infinity, r0 = Infinity, r1 = -Infinity;
      for (const track of data.tracks) {
        sample(track, at, joint);
        const p = track.part === 'head' ? .105 : .045;
        y0 = Math.min(y0, joint.y - p);
        y1 = Math.max(y1, joint.y + p);
        const side = joint.dot(right);
        r0 = Math.min(r0, side);
        r1 = Math.max(r1, side);
      }
      const bias = (r0 + r1) / 2 - center.dot(right);
      sx += right.x * bias * .70;
      sz += right.z * bias * .70;
      middleY += (y0 + y1) / 2;
      spanY += y1 - y0;
      sideWidth += r1 - r0;
    }
    const subjectHeight = spanY / 7;
    target.set(sx / 7, middleY / 7 + subjectHeight * .04, sz / 7);
    const orbitRadius = Math.max(1.63, subjectHeight / (2 * focal * .62) + .25,
      (sideWidth / 7 + .17) / (2 * focal * camera.aspect * .65) + .21);
    camera.position.copy(target).addScaledVector(radial, orbitRadius);
    camera.position.y = target.y + clamp(subjectHeight * .26, .28, .53);
    camera.lookAt(target);
    camera.updateMatrixWorld();
    return target;
  };
  return {camera, update};
}

function buildDancer(scene, size, scale, data, stations) {
  const sphere = new THREE.SphereGeometry(1, 24, 16);
  const cylinder = new THREE.CylinderGeometry(1, 1, 1, 12, 1, true);
  const joints = data.tracks.map((track) => {
    const head = track.part === 'head';
    const point = new THREE.Mesh(sphere, new THREE.MeshPhongMaterial({
      color: '#b8f6ec', emissive: '#b4f4e4', emissiveIntensity: head ? .34 : .8,
      shininess: head ? 45 : 23,
    }));
    point.scale.setScalar(head ? .104 : (track.part === 'hand' || track.part === 'foot') ? .038 : .029);
    scene.add(point);
    return point;
  });
  const links = data.links.map(() => {
    const bone = new THREE.Mesh(cylinder, new THREE.MeshBasicMaterial({color: '#75f4d4'}));
    scene.add(bone);
    return bone;
  });
  const glowImage = paintTexture(128, 128, (ctx) => {
    const ramp = ctx.createRadialGradient(64, 64, 0, 64, 64, 64);
    ramp.addColorStop(0, '#ffffffa0');
    ramp.addColorStop(.24, '#ffffff60');
    ramp.addColorStop(.52, '#ffffff21');
    ramp.addColorStop(1, '#ffffff00');
    ctx.fillStyle = ramp;
    ctx.fillRect(0, 0, 128, 128);
  });
  const glows = joints.map(() => {
    const sprite = new THREE.Sprite(new THREE.SpriteMaterial({
      map: glowImage.texture, transparent: true, blending: THREE.AdditiveBlending,
      depthWrite: false, depthTest: false, opacity: .66,
    }));
    sprite.renderOrder = 7;
    scene.add(sprite);
    return sprite;
  });
  const rays = new Strokes(stations.length * data.tracks.length, scene, size, {order: 2});
  const trails = new Strokes(data.tracks.length * TRACES, scene, size, {order: 4});
  const bones = new Strokes(links.length, scene, size, {order: 5, depth: false});
  const historyA = V(), historyB = V(), direction = V();
  const shade = color('#ffffff'), rayColor = color('#ffffff');

  const update = (seconds, frame) => {
    const i = Math.floor(frame);
    for (const [j, track] of data.tracks.entries()) {
      const active = track.flags[i] === '0';
      const sinceChange = (frame - track.changed[i]) / data.rate;
      const prev = track.changed[i] - 1;
      const initial = prev < 0;
      const light = active ? (initial ? 1 : smooth(sinceChange, 0, RECOVERY)) : 0;
      const loss = active ? (initial ? 0 : 1 - smooth(sinceChange, 0, LOSS_LINGER)) :
        .62 + .38 * (1 - smooth(sinceChange, .28, 1.15));
      track.light = light;
      track.shade.copy(track.side > 0 ? mint : cyan).lerp(white, .26).lerp(orange, loss);
      sample(track, frame, track.current);
      const joint = joints[j], sprite = glows[j];
      joint.position.copy(track.current);
      joint.material.color.copy(track.shade).lerp(hot, .82 * loss).multiplyScalar(1 - .34 * loss);
      joint.material.emissive.copy(track.shade).lerp(hot, loss);
      joint.material.emissiveIntensity = (track.part === 'head' ? .34 : .60) * (1 - .28 * loss);
      sprite.position.copy(track.current);
      sprite.material.color.copy(track.shade);
      const glowSize = track.part === 'head' ? .46 : .25 + loss * .13;
      sprite.scale.set(glowSize, glowSize, 1);
      sprite.material.opacity = .52 + .27 * loss;

      if (track.part === 'hand' || track.part === 'foot') {
        for (let k = 0; k < TRACES; k++) {
          const age = k / TRACES, older = (k + 1) / TRACES;
          const sampleAt = Math.max(0, frame - age * data.rate);
          if (sampleAt === 0) break;
          sample(track, sampleAt, historyA);
          sample(track, Math.max(0, frame - older * data.rate), historyB);
          if (historyA.distanceToSquared(historyB) < .000012) continue;
          const fade = Math.pow(1 - age, 1.8);
          shade.copy(track.side > 0 ? mint : cyan);
          if (track.flags[Math.floor(sampleAt)] !== '0') shade.lerp(orange, .87);
          trails.add(historyA, historyB, shade, .57 * fade, (1.8 + 3.7 * fade) * scale, .54);
        }
      }
    }

    for (const [i, base] of stations.entries()) {
      for (const [j, track] of data.tracks.entries()) {
        if (!track.light) continue;
        const phase = ((i * 29 + j * 53 + 17) % 97) / 97;
        direction.copy(track.current).sub(base.rayStart).normalize();
        const coverage = .39 + .61 * smooth(direction.dot(base.forward), -.22, .57);
        const flicker = .82 + .11 * Math.sin(seconds * 39 + phase * 44) + .07 * Math.sin(seconds * 71 + phase * 73);
        rayColor.copy(i % 2 ? mint : cyan).lerp(cream, .16);
        rays.add(base.rayStart, track.current, rayColor, .113 * coverage * flicker * track.light,
          (1.8 + phase * .9) * scale, .50, phase);
      }
    }
    for (const [i, [a, b]] of data.links.entries()) {
      const first = data.tracks[a], last = data.tracks[b], bone = links[i];
      direction.copy(last.current).sub(first.current);
      const length = direction.length();
      bone.visible = length > 1e-6;
      if (!bone.visible) continue;
      bone.position.copy(first.current).lerp(last.current, .5);
      bone.quaternion.setFromUnitVectors(up, direction.multiplyScalar(1 / length));
      bone.scale.set(.0105, length, .0105);
      shade.copy(first.shade).lerp(last.shade, .5);
      bone.material.color.copy(shade);
      bones.add(first.current, last.current, shade, .27, 11.2 * scale, .94);
    }
    rays.commit(seconds);
    trails.commit();
    bones.commit();
  };
  return update;
}


function makeFramePacker(gl, renderer, width, height) {
  // Pack limited-range BT.709 planar 4:2:0 into the four channels of a small
  // RGBA buffer. Rows are written in video order, including the chroma planes.
  const packedWidth = width / 2;
  const bytes = width * height * 3 / 2;
  const packedHeight = Math.ceil(bytes / (packedWidth * 4));
  const pixels = new Uint8Array(packedWidth * packedHeight * 4);

  function texture(w, h) {
    const image = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, image);
    gl.texStorage2D(gl.TEXTURE_2D, 1, gl.RGBA8, w, h);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
    return image;
  }

  const input = texture(width, height);
  const output = texture(packedWidth, packedHeight);
  const buffer = gl.createFramebuffer();
  gl.bindFramebuffer(gl.FRAMEBUFFER, buffer);
  gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, output, 0);
  if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) {
    throw new Error('The video framebuffer is unavailable.');
  }
  const vao = gl.createVertexArray();
  const program = gl.createProgram();
  const shaders = [
    [gl.VERTEX_SHADER, `#version 300 es
      void main() {
        vec2 p = vec2(float((gl_VertexID << 1) & 2), float(gl_VertexID & 2));
        gl_Position = vec4(p * 2. - 1., 0., 1.);
      }
    `],
    [gl.FRAGMENT_SHADER, `#version 300 es
      precision highp float;
      precision highp int;
      uniform sampler2D image;
      uniform int width, height, packedWidth;
      out vec4 result;
      const vec3 luma = vec3(.2126, .7152, .0722);
      vec3 rgb(int x, int y) {
        return texelFetch(image, ivec2(x, height - 1 - y), 0).rgb;
      }
      float component(int i) {
        int plane = width * height;
        if (i < plane) {
          return (16. + 219. * dot(luma, rgb(i % width, i / width))) / 255.;
        }
        i -= plane;
        int chromaPlane = plane / 4;
        if (i >= chromaPlane * 2) return 0.;
        bool cb = i < chromaPlane;
        i = i % chromaPlane;
        int x = 2 * (i % (width / 2));
        int y = 2 * (i / (width / 2));
        vec3 average = (rgb(x, y) + rgb(x + 1, y) + rgb(x, y + 1) + rgb(x + 1, y + 1)) * .25;
        float yPrime = dot(luma, average);
        float chroma = cb ? (average.b - yPrime) / 1.8556 : (average.r - yPrime) / 1.5748;
        return (128. + 224. * chroma) / 255.;
      }
      void main() {
        int i = (int(gl_FragCoord.y) * packedWidth + int(gl_FragCoord.x)) * 4;
        result = vec4(component(i), component(i + 1), component(i + 2), component(i + 3));
      }
    `],
  ];
  for (const [type, source] of shaders) {
    const shader = gl.createShader(type);
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(shader));
    gl.attachShader(program, shader);
    gl.deleteShader(shader);
  }
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(program));
  gl.useProgram(program);
  gl.uniform1i(gl.getUniformLocation(program, 'image'), 0);
  gl.uniform1i(gl.getUniformLocation(program, 'width'), width);
  gl.uniform1i(gl.getUniformLocation(program, 'height'), height);
  gl.uniform1i(gl.getUniformLocation(program, 'packedWidth'), packedWidth);
  renderer.resetState();

  return () => {
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, input);
    gl.copyTexSubImage2D(gl.TEXTURE_2D, 0, 0, 0, 0, 0, width, height);
    gl.bindFramebuffer(gl.FRAMEBUFFER, buffer);
    gl.viewport(0, 0, packedWidth, packedHeight);
    gl.disable(gl.BLEND);
    gl.disable(gl.DEPTH_TEST);
    gl.disable(gl.CULL_FACE);
    gl.disable(gl.DITHER);
    gl.colorMask(true, true, true, true);
    gl.useProgram(program);
    gl.bindVertexArray(vao);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    gl.readPixels(0, 0, packedWidth, packedHeight, gl.RGBA, gl.UNSIGNED_BYTE, pixels);
    gl.bindVertexArray(null);
    gl.enable(gl.DITHER);
    renderer.resetState();
    return pixels.subarray(0, bytes);
  };
}

async function startPanel() {
  const response = await fetch('data');
  if (!response.ok) throw new Error('Could not load tracking data.');
  const data = await response.json();
  setupTracks(data);
  const width = window.innerWidth, height = window.innerHeight;
  const size = new THREE.Vector2(width, height);
  const scale = Math.min(width / 2160, height / 1920);
  const canvas = document.querySelector('canvas');
  const renderer = new THREE.WebGLRenderer({
    canvas, alpha: false, antialias: true, preserveDrawingBuffer: true, powerPreference: 'high-performance',
  });
  renderer.setPixelRatio(1);
  renderer.setSize(width, height, false);
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.autoClear = false;
  const gl = renderer.getContext();
  const info = gl.getExtension('WEBGL_debug_renderer_info');
  window.panelGPU = info ? gl.getParameter(info.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER);

  const scene = new THREE.Scene();
  const ui = new THREE.Scene();
  const uiCamera = new THREE.OrthographicCamera(0, width, height, 0, .1, 10);
  uiCamera.position.z = 2;
  scene.add(new THREE.HemisphereLight('#e7fcff', '#1f3a53', 1.45));
  const key = new THREE.DirectionalLight('#e4fffb', 2.3);
  key.position.set(-2, 5, 2);
  scene.add(key);

  const pool = buildFloor(scene, size, scale, floorBounds(data));
  const stations = data.stations.map((base) => buildStation(scene, base));
  const updateDancer = buildDancer(scene, size, scale, data, stations);
  const updateHud = buildHud(ui, width, height, scale, size, data, stations);
  const {camera, update: updateCamera} = makeCamera(data, width, height);
  const packFrame = makeFramePacker(gl, renderer, width, height);

  function draw(index, start, fps) {
    const seconds = start + index / fps;
    const sampleFrame = clamp(data.firstFrame + seconds * data.rate + 1e-8, 0, data.frames - 1);
    const target = updateCamera(seconds, sampleFrame);
    pool.set(target.x, target.z);
    updateDancer(seconds, sampleFrame);
    updateHud(camera, seconds, fps, sampleFrame);
    renderer.setClearColor(navy, 1);
    renderer.clear();
    renderer.render(scene, camera);
    renderer.clearDepth();
    renderer.render(ui, uiCamera);
    if (gl.isContextLost()) throw new Error('WebGL context lost while rendering.');
  }

  window.renderFrames = async ({first, last, start, fps}) => {
    for (let i = first; i < last; i++) {
      draw(i, start, fps);
      const result = await fetch('frames', {method: 'POST', body: packFrame()});
      if (!result.ok) throw new Error('Could not pass the frame to FFmpeg.');
    }
  };
  window.panelReady = true;
}

startPanel().catch((error) => { window.panelError = String(error); });
