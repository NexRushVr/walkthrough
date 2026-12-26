import * as THREE from 'three';
import { OrbitControls } from 'orbit-controls';

const data = JSON.parse(document.getElementById('room-data').textContent);
const byId = id => document.getElementById(id);
const stage = byId('stage');
const tip = byId('tip');
const error = byId('error');
const baseSelect = byId('base');
const signalSelect = byId('signal');
const deviceSelect = byId('radio-device');
const pathSelect = byId('path-device');
const switches = [...document.querySelectorAll('[data-layer]')];
const presets = [...document.querySelectorAll('[data-camera]')];
const all = '';
const themeRoot = document.documentElement;
const baseEntries = Object.entries(data.bases);
const pathColors = {
  dark: ['#52bde5', '#ffbf70', '#a1da78', '#f197be', '#97a5fb', '#63dcc8',
    '#f79588', '#c6d875', '#b6a6e7', '#8bdac6', '#e7ad7e', '#82a5da'],
  light: ['#006987', '#9e5500', '#387028', '#ac386d', '#474fb5', '#007164',
    '#a7382e', '#626e00', '#755a9e', '#14694f', '#945123', '#3966a1'],
};
const vector = value => new THREE.Vector3(...value);
const floor = data.bounds[0][1];
const roomLow = vector(data.bounds[0]);
const roomHigh = vector(data.bounds[1]);
const center = roomLow.clone().add(roomHigh).multiplyScalar(.5);
const radius = roomHigh.distanceTo(roomLow) / 2;
const scene = new THREE.Scene();
const groups = Object.fromEntries(switches.map(input => [input.dataset.layer, new THREE.Group()]));
scene.add(...Object.values(groups));

let renderer;
let camera;
let controls;
let mode = 'free';
let pickables = [];
let labels = [];
let framePending = false;
const raycaster = new THREE.Raycaster();
const mouse = new THREE.Vector2();
const cursor = new THREE.Vector2();
let pendingPointer = false;
let dragging = false;
const matrix = new THREE.Matrix4();
const color = new THREE.Color();
const cube = new THREE.BoxGeometry();
const diamond = new THREE.OctahedronGeometry(1);
const perspective = new THREE.PerspectiveCamera(38, 1, .025, Math.max(120, radius * 40));
const orthographic = new THREE.OrthographicCamera(-1, 1, 1, -1, .025, Math.max(120, radius * 40));

const css = name => getComputedStyle(themeRoot).getPropertyValue(`--${name}`).trim();
const count = value => value == null ? 'unavailable' : value.toLocaleString('en-US', { maximumFractionDigits: 2 });
const pct = value => value == null ? 'unavailable' : `${value.toFixed(2)}%`;
const coordinates = p => `X ${p[0].toFixed(2)} · Y ${p[1].toFixed(2)} · Z ${p[2].toFixed(2)} m`;
const height = p => `${(p[1] - floor).toFixed(2)} m above display floor`;
// "Base station 9" as everywhere else. A report with hidden IDs holds the label "Base ch 9" instead of a serial.
// "Base K" has no known channel.
const shortBase = id => /^Base (ch |[A-Z])/.test(id) ? id.replace(/^Base (ch )?/, 'Base station ') :
  data.bases[id]?.channel ? `Base station ${data.bases[id].channel}` : id;
const baseName = id => /^Base /.test(id) || shortBase(id) === id ? shortBase(id) : `${shortBase(id)} · ${id}`;
const pathName = id => {
  const path = data.paths.find(row => row.id === id);
  return path && path.role !== 'Unassigned' ? `${path.role} · ${id}` : id;
};

function fillSelect(select, options, initialLabel) {
  const previous = select.value;
  select.replaceChildren();
  if (initialLabel != null) select.add(new Option(initialLabel, all));
  for (const [value, label] of options) select.add(new Option(label, value));
  if (options.some(([value]) => value === previous)) select.value = previous;
  select.disabled = !options.length;
}

function setUpLegend() {
  const seconds = Math.round(data.duration);
  const minutes = Math.floor(seconds / 60);
  const time = `${minutes}:${String(seconds % 60).padStart(2, "0")}`;
  byId('recording').textContent = `${data.recording}  ·  ${time}  ·  ${baseEntries.length} base stations`;
  byId('floor').textContent = `Y up · Floor ${floor.toFixed(2)} m · Grid 0.5 m`;
  byId('floor-note').textContent = data.floorNote;
  byId('stage-key').replaceChildren();
  for (const content of ['Openhouse room frame · metres', ...data.missing.map(layer => `${layer} unavailable`)]) {
    const chip = document.createElement('span');
    chip.textContent = content;
    byId('stage-key').append(chip);
  }
  const refl = data.reflections;
  const summary = refl.surfaces.length || refl.hits.length ?
    `${count(refl.surfaces.length)} surfaces · ${count(refl.hits.length)} displayed locations. ` : '';
  byId('reflection-note').textContent = summary + refl.note;
  fillSelect(baseSelect, [...new Set([...Object.keys(data.bases), ...Object.keys(data.coverage.bases)])]
    .map(id => [id, baseName(id)]), 'All bases');
  fillSelect(pathSelect, data.paths.map(path => [
    path.id, pathName(path.id) + (path.samples ? '' : ' (no fresh poses)')
  ]), 'All devices');
  fillSelect(signalSelect, data.radio.signals.map(signal => [signal.id, signal.label]),
    data.radio.signals.length ? null : 'No radio data');
  setRadioDevices();
  makePathKey();
}

function makePathKey() {
  const list = byId('path-key');
  list.replaceChildren();
  data.paths.forEach((path, i) => {
    const item = document.createElement('li');
    const swatch = document.createElement('i');
    const label = document.createElement('span');
    const serial = document.createElement('span');
    swatch.className = 'swatch';
    swatch.style.setProperty('--swatch', deviceColor(i));
    label.textContent = path.role;
    if (!path.samples) label.textContent += ' (no fresh poses)';
    serial.textContent = path.id;
    item.append(swatch, label, serial);
    list.append(item);
  });
}

function setRadioDevices() {
  const signal = data.radio.signals.find(item => item.id === signalSelect.value);
  fillSelect(deviceSelect, Object.keys(signal?.devices ?? {}).map(id => [id, pathName(id)]), 'All devices');
}

function deviceColor(index) {
  const palette = pathColors[themeRoot.dataset.theme];
  return palette[index % palette.length];
}

function lines(group, values, shade, opacity = 1) {
  if (!values.length) return;
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.Float32BufferAttribute(values, 3));
  group.add(new THREE.LineSegments(geometry, new THREE.LineBasicMaterial({
    color: shade, opacity, transparent: opacity < 1, depthWrite: opacity === 1,
  })));
}

function addSegment(list, first, second) {
  list.push(...first, ...second);
}

function boxEdges(group, position, size, shade, opacity = 1) {
  const edges = new THREE.EdgesGeometry(cube);
  const material = new THREE.LineBasicMaterial({ color: shade, opacity, transparent: opacity < 1 });
  const box = new THREE.LineSegments(edges, material);
  box.position.copy(position);
  box.scale.copy(size);
  group.add(box);
  return box;
}

function addLabel(group, point, text, kind) {
  const label = document.createElement('span');
  label.className = 'scene-label';
  label.dataset.kind = kind;
  label.textContent = text;
  label.hidden = true;
  stage.append(label);
  labels.push({ group, point, label });
}

function buildRoom() {
  const group = groups.room;
  const width = roomHigh.x - roomLow.x;
  const depth = roomHigh.z - roomLow.z;
  const floorGeometry = new THREE.PlaneGeometry(width, depth);
  floorGeometry.rotateX(-Math.PI / 2);
  const slab = new THREE.Mesh(floorGeometry, new THREE.MeshBasicMaterial({ color: css('floor'), side: THREE.DoubleSide }));
  slab.position.set(center.x, floor - .003, center.z);
  group.add(slab);

  const minor = [], major = [];
  for (let x = roomLow.x; x <= roomHigh.x; x += .5) {
    addSegment(Number.isInteger(x) ? major : minor, [x, floor, roomLow.z], [x, floor, roomHigh.z]);
  }
  for (let z = roomLow.z; z <= roomHigh.z; z += .5) {
    addSegment(Number.isInteger(z) ? major : minor, [roomLow.x, floor, z], [roomHigh.x, floor, z]);
  }
  lines(group, minor, css('grid'), .82);
  lines(group, major, css('grid-major'), .9);
  boxEdges(group, center, roomHigh.clone().sub(roomLow), css('bounds'), .72);

  const origin = new THREE.Vector3(0, floor + .02, 0);
  if (origin.x >= roomLow.x && origin.x <= roomHigh.x && origin.z >= roomLow.z && origin.z <= roomHigh.z) {
    for (const [axis, length, label, shade] of [
      [new THREE.Vector3(1, 0, 0), Math.min(.58, roomHigh.x), '+X', css('lit')],
      [new THREE.Vector3(0, 0, -1), Math.min(.58, -roomLow.z), '−Z', css('accent')],
    ]) {
      if (length < .16) continue;
      group.add(new THREE.ArrowHelper(axis, origin, length, shade, .08, .065));
      addLabel(group, origin.clone().addScaledVector(axis, length), label, 'axis');
    }
  }
}

function stationRotation(rotation) {
  return new THREE.Matrix4().set(
    ...rotation[0], 0, ...rotation[1], 0, ...rotation[2], 0, 0, 0, 0, 1,
  );
}

function buildStations() {
  const shade = css('station');
  for (const [id, base] of baseEntries) {
    const transform = stationRotation(base.rotation);
    const position = vector(base.position);
    const box = new THREE.Mesh(cube, new THREE.MeshBasicMaterial({ color: shade }));
    box.quaternion.setFromRotationMatrix(transform);
    box.position.copy(position);
    box.scale.set(.15, .15, .10);
    groups.stations.add(box);
    const forward = new THREE.Vector3(0, 0, -1).transformDirection(transform);
    groups.stations.add(new THREE.ArrowHelper(forward, position, .48, shade, .12, .085));
    lines(groups.stations, [...base.position, position.x, floor, position.z], shade, .22);
    addLabel(groups.stations, position, shortBase(id), 'station');
    box.userData.tip = () => `${baseName(id)}\n${coordinates(base.position)}\n${height(base.position)}\nFacing local −Z`;
    pickables.push([groups.stations, box]);

    // The base view cone uses horizontal azimuth and elevation above the horizontal ray.
    // The far outline truncates the angular frustum at a fixed radius for display.
    const range = Math.min(1.45, radius * .4);
    const h = THREE.MathUtils.degToRad(80);
    const v = THREE.MathUtils.degToRad(57.5);
    const edge = (azimuth, elevation) => new THREE.Vector3(
      Math.sin(azimuth) * Math.cos(elevation), Math.sin(elevation), -Math.cos(azimuth) * Math.cos(elevation),
    ).multiplyScalar(range).applyMatrix4(transform).add(position).toArray();
    const values = [];
    const steps = 12;
    for (const sign of [-1, 1]) {
      for (let i = 0; i < steps; i++) {
        const a = -1 + 2 * i / steps;
        const b = -1 + 2 * (i + 1) / steps;
        addSegment(values, edge(a * h, sign * v), edge(b * h, sign * v));
        addSegment(values, edge(sign * h, a * v), edge(sign * h, b * v));
      }
      for (const elevation of [-v, v]) addSegment(values, base.position, edge(sign * h, elevation));
    }
    lines(groups.fov, values, shade, .55);
  }
}

function boxes(group, entries, { geometry = cube, shade, opacity = 1, order = 0, pick = true } = {}) {
  if (!entries.length) return;
  const mesh = new THREE.InstancedMesh(geometry, new THREE.MeshBasicMaterial({
    color: shade ?? '#ffffff', transparent: opacity < 1, opacity, depthWrite: opacity === 1,
  }), entries.length);
  entries.forEach((entry, index) => {
    const [x, y, z] = entry.size;
    matrix.makeScale(x, y, z).setPosition(...entry.position);
    mesh.setMatrixAt(index, matrix);
    if (entry.color) mesh.setColorAt(index, color.set(entry.color));
  });
  mesh.renderOrder = order;
  mesh.computeBoundingSphere();
  group.add(mesh);
  if (pick) {
    mesh.userData.tip = index => entries[index].tip;
    pickables.push([group, mesh]);
  }
}

function buildOptical() {
  const sources = Object.entries(data.coverage.bases).filter(([id]) => !baseSelect.value || id === baseSelect.value);
  const records = new Map();
  let litCount = 0, shadowCount = 0, capped = 0, blockers = 0;
  const size = data.coverage.size;
  function sweepLine(record) {
    const raw = `${count(record.seen)} / ${count(record.expected)}`;
    const adjusted = `${count(record.adjustedSeen)} / ${count(record.adjustedExpected)}`;
    const rate = record.adjustedExpected && record.adjustedSeen != null ?
      ` (${pct(100 * record.adjustedSeen / record.adjustedExpected)})` : '';
    return `${shortBase(record.base)} · ${record.shadow ? 'shadow' : 'lit'}\n` +
      `  Seen / expected ${raw}\n  Adjusted ${adjusted}${rate}`;
  }
  for (const [base, source] of sources) {
    litCount += source.lit;
    shadowCount += source.shadow;
    capped += source.lit + source.shadow - source.cells.length;
    for (const [i, j, k, shadow, seen, expected, adjustedSeen, adjustedExpected] of source.cells) {
      const key = `${i},${j},${k}`;
      if (!records.has(key)) records.set(key, { position: [i, j, k].map(axis => (axis + .5) * size), observations: [] });
      records.get(key).observations.push({ base, shadow, seen, expected, adjustedSeen, adjustedExpected });
    }
    for (const blocker of source.blockers) {
      blockers++;
      const position = vector(blocker.position);
      const shade = css(blocker.confidence === 'probable' ? 'probable' : 'weak');
      const full = size * 1.02;
      const edge = boxEdges(groups.blockers, position, new THREE.Vector3(full, full, full), shade,
        blocker.confidence === 'probable' ? 1 : .72);
      edge.renderOrder = 4;
      const depth = blocker.depth ? `${blocker.depth[0].toFixed(2)}–${blocker.depth[1].toFixed(2)} m` : 'unavailable';
      boxes(groups.blockers, [{ position: blocker.position, size: [full, full, full],
        tip: `${blocker.confidence} blocker · ${baseName(base)}\n${coordinates(blocker.position)}\n` +
          `${height(blocker.position)}\n${count(blocker.shadow)} shadow rays · ${count(blocker.lit)} lit rays\n` +
          `Median target seen ${pct(blocker.targetSeen)} · compatible depth ${depth}\n` +
          `${blocker.devices.length} supporting devices`,
      }], { shade, opacity: blocker.confidence === 'probable' ? .5 : .31, order: 3 });
    }
  }
  const litBoxes = [], shadowBoxes = [];
  const litSize = size * .29, shadowSize = size * (baseSelect.value ? .82 : .65);
  for (const { position, observations } of records.values()) {
    const lit = observations.some(record => !record.shadow);
    const shadow = observations.some(record => record.shadow);
    const label = [coordinates(position), ...observations.map(sweepLine)].join('\n');
    if (lit) litBoxes.push({ position, size: [litSize, litSize, litSize], tip: label });
    if (shadow) shadowBoxes.push({ position, size: [shadowSize, shadowSize, shadowSize], tip: label });
  }
  boxes(groups.coverage, litBoxes, { shade: css('lit'), opacity: .62, order: 1 });
  boxes(groups.coverage, shadowBoxes, { shade: css('shadow'), opacity: baseSelect.value ? .27 : .19, order: 2 });
  const coverageNote = litCount || shadowCount ? `${count(litCount)} lit · ${count(shadowCount)} shadow · ${size} m voxels.` :
    (data.missing.includes('Optical coverage') ? 'No occlusion JSON available.' : 'No classified voxels for this selection.');
  byId('coverage-note').textContent = coverageNote + (capped ? ` ${count(capped)} omitted by display cap.` : '') +
    (!baseSelect.value && litCount && shadowCount ? ' Mixed cells show both colors.' : '');
  byId('blocker-note').textContent = blockers ? `${blockers} ${blockers === 1 ? 'candidate' : 'candidates'} for selected bases.` :
    'None reported for selected bases.';
}

function radioScale(signal) {
  const rates = Object.values(signal.devices).flatMap(rows => rows.map(([, , good, lost]) => 100 * lost / (good + lost)));
  rates.sort((a, b) => a - b);
  const high = rates[Math.floor((rates.length - 1) * .97)] ?? 0;
  return Math.min(100, Math.max(5, 5 * Math.ceil(high / 5)));
}

function buildRadio() {
  const signal = data.radio.signals.find(item => item.id === signalSelect.value);
  const note = byId('radio-note');
  const max = byId('loss-max');
  if (!signal) {
    max.textContent = 'No scale';
    note.textContent = data.missing.includes('Radio loss') ? 'No wireless map available.' : 'No radio cells with mapped observations.';
    return;
  }
  const size = data.radio.size;
  const wanted = deviceSelect.value;
  const entries = Object.entries(signal.devices).filter(([id]) => !wanted || wanted === id);
  const tiles = new Map();
  for (const [id, cells] of entries) {
    for (const [x, z, good, lost, hotspot, reports = 0] of cells) {
      const key = `${x},${z}`;
      if (!tiles.has(key)) tiles.set(key, { x, z, good: 0, lost: 0, flags: [], devices: 0, reports: 0 });
      const tile = tiles.get(key);
      tile.good += good;
      tile.lost += lost;
      tile.devices++;
      tile.reports += reports;
      if (hotspot) tile.flags.push(id);
    }
  }
  const highest = radioScale(signal);
  max.textContent = `${highest}%+`;
  const low = new THREE.Color(css('loss-low'));
  const mid = new THREE.Color(css('loss-mid'));
  const high = new THREE.Color(css('loss-high'));
  const hot = css('hot');
  const tileSize = size * .94;
  const outlines = [];
  const instances = [];
  const y = floor + .016;
  for (const tile of tiles.values()) {
    const rate = 100 * tile.lost / (tile.good + tile.lost);
    const weight = Math.min(rate / highest, 1);
    const shade = weight < .5 ? low.clone().lerp(mid, 2 * weight) : mid.clone().lerp(high, 2 * weight - 1);
    const x = (tile.x + .5) * size, z = (tile.z + .5) * size;
    const evidence = signal.id === 'exchanges' ?
      `${count(tile.good + tile.lost)} s of pose time across ${count(tile.reports)} report contributions` :
      `${count(tile.lost)} missing / ${count(tile.good + tile.lost)} samples`;
    const tips = [`${signal.label} · ${pct(rate)}`, coordinates([x, floor, z]), evidence,
      wanted ? pathName(wanted) : `${tile.devices} contributing ${tile.devices === 1 ? 'device' : 'devices'}`];
    if (tile.flags.length) {
      tips.push(`Hotspot: ${tile.flags.map(pathName).join(', ')}`);
      const half = tileSize / 2;
      const h = y + .009;
      const corners = [[x - half, h, z - half], [x + half, h, z - half], [x + half, h, z + half], [x - half, h, z + half]];
      for (let i = 0; i < 4; i++) addSegment(outlines, corners[i], corners[(i + 1) % 4]);
    }
    instances.push({ position: [x, y, z], size: [tileSize, .009, tileSize], color: `#${shade.getHexString()}`, tip: tips.join('\n') });
  }
  boxes(groups.radio, instances);
  lines(groups.radio, outlines, hot);
  const flags = [...tiles.values()].filter(tile => tile.flags.length).length;
  const diagnostics = signal.id === 'exchanges';
  note.textContent = `${count(tiles.size)} floor cells` + (diagnostics && !flags ? '.' : ` · ${count(flags)} hotspots.`) +
    (!wanted && !diagnostics ? ' Combined by sample count. A rim marks any device hotspot.' : '') +
    (signal.note ? ` ${signal.note}` : '');
}

function buildPaths() {
  const selected = pathSelect.value;
  const endpoints = [];
  data.paths.forEach((path, index) => {
    if (selected && selected !== path.id) return;
    const shade = deviceColor(index);
    const values = [];
    for (const segment of path.segments) {
      for (let i = 3; i < segment.length; i += 3) {
        values.push(...segment.slice(i - 3, i + 3));
      }
    }
    lines(groups.paths, values, shade, selected ? .82 : .29);
    const last = path.segments.at(-1)?.slice(-3);
    if (!last) return;
    const endpoint = .045;
    endpoints.push({ position: last, size: [endpoint, endpoint, endpoint], color: shade,
      tip: `${pathName(path.id)}\n${coordinates(last)}\n${count(path.samples)} fresh pose bins\n` +
        `Role confidence ${path.confidence == null ? 'unavailable' : path.confidence.toFixed(3) + ' (heuristic)'}` });
    if (selected) addLabel(groups.paths, vector(last), pathName(path.id), 'path');
  });
  boxes(groups.paths, endpoints, { geometry: diamond });
}

function buildReflections() {
  const group = groups.reflections;
  const shade = css('reflection');
  for (const surface of data.reflections.surfaces) {
    const vertices = [], outline = [];
    const hull = surface.hull;
    for (let i = 0; i < hull.length; i++) addSegment(outline, hull[i], hull[(i + 1) % hull.length]);
    for (let i = 1; i + 1 < hull.length; i++) vertices.push(...hull[0], ...hull[i], ...hull[i + 1]);
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.Float32BufferAttribute(vertices, 3));
    const mesh = new THREE.Mesh(geometry, new THREE.MeshBasicMaterial({
      color: shade, transparent: true, opacity: .29, side: THREE.DoubleSide, depthWrite: false,
    }));
    mesh.renderOrder = 4;
    mesh.userData.tip = () => `${surface.label} · fitted reflection plane\n${surface.facing || ''}\n` +
      `${count(surface.hits)} supporting hits · ${count(surface.looks)} looks`;
    pickables.push([group, mesh]);
    group.add(mesh);
    lines(group, outline, shade);
  }
  const points = data.reflections.hits.map(hit => ({ position: hit.position, size: [.025, .025, .025],
    tip: `${hit.label}\n${coordinates(hit.position)}` + (hit.hits ? `\n${count(hit.hits)} reflected hits` : '') +
      (hit.device ? `\n${pathName(hit.device)}` : ''),
  }));
  boxes(group, points, { geometry: diamond, shade: css('hit'), opacity: .78, order: 5 });
}

function syncVisibility() {
  switches.forEach(input => { groups[input.dataset.layer].visible = input.checked; });
  hideTip();
  requestDraw();
}

function rebuild() {
  for (const group of Object.values(groups)) {
    group.traverse(object => {
      if (object.geometry && object.geometry !== cube && object.geometry !== diamond) object.geometry.dispose();
      object.material?.dispose();
      if (object.isInstancedMesh) object.dispose();
    });
    group.clear();
  }
  for (const { label } of labels) label.remove();
  labels = [];
  pickables = [];
  scene.background = new THREE.Color(css('stage'));
  buildRoom();
  buildStations();
  buildOptical();
  buildRadio();
  buildPaths();
  buildReflections();
  syncVisibility();
}

function viewport() {
  return [Math.max(1, stage.clientWidth), Math.max(1, stage.clientHeight)];
}

function resize() {
  const [width, height] = viewport();
  const aspect = width / height;
  perspective.aspect = aspect;
  perspective.updateProjectionMatrix();
  const fitted = radius * 1.05 / Math.min(1, aspect);
  orthographic.left = -fitted * aspect;
  orthographic.right = fitted * aspect;
  orthographic.top = fitted;
  orthographic.bottom = -fitted;
  orthographic.updateProjectionMatrix();
  renderer.setSize(width, height, false);
  requestDraw();
}

function fitCamera(preset) {
  mode = preset;
  camera = preset === 'free' ? perspective : orthographic;
  controls.object = camera;
  controls.target.copy(center);
  camera.zoom = 1;
  const direction = preset === 'top' ? new THREE.Vector3(0, 1, .00001) :
    (preset === 'side' ? new THREE.Vector3(0, 0, 1) : new THREE.Vector3(1.12, 1.1, 1.63));
  const [width, height] = viewport();
  const vertical = THREE.MathUtils.degToRad(perspective.fov / 2);
  const diagonalFit = radius / Math.sin(Math.min(vertical, Math.atan(Math.tan(vertical) * width / height)));
  camera.position.copy(center).addScaledVector(direction.normalize(), diagonalFit * .98);
  camera.updateProjectionMatrix();
  controls.update();
  presets.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.camera === preset)));
  hideTip();
  requestDraw();
}

function projectLabels() {
  const [width, height] = viewport();
  const projected = new THREE.Vector3();
  const occupied = [];
  for (const { group, point, label } of labels) {
    projected.copy(point).project(camera);
    const x = Math.round((projected.x + 1) * width / 2) + 7;
    let y = Math.round((1 - projected.y) * height / 2) - 18;
    label.hidden = !group.visible || Math.abs(projected.z) > 1 || x < 0 || x > width - 25 || y < 0 || y > height - 17;
    if (label.hidden) continue;
    const labelWidth = label.offsetWidth;
    for (const earlier of occupied) {
      if (Math.abs(y - earlier.y) < 23 && x < earlier.x + earlier.width + 4 && x + labelWidth > earlier.x - 4) {
        y = earlier.y - 24;
      }
    }
    occupied.push({ x, y, width: labelWidth });
    label.style.transform = `translate(${x}px, ${Math.max(0, y)}px)`;
  }
}

function requestDraw() {
  if (framePending || !renderer) return;
  framePending = true;
  requestAnimationFrame(() => {
    framePending = false;
    renderer.render(scene, camera);
    projectLabels();
    if (pendingPointer && !dragging) pick();
  });
}

function hideTip() {
  pendingPointer = false;
  tip.hidden = true;
}

function pick() {
  pendingPointer = false;
  const [width, height] = viewport();
  mouse.set(2 * cursor.x / width - 1, 1 - 2 * cursor.y / height);
  raycaster.setFromCamera(mouse, camera);
  const objects = pickables.filter(([group]) => group.visible).map(([, mesh]) => mesh);
  const [hit] = raycaster.intersectObjects(objects, false);
  if (!hit) {
    tip.hidden = true;
    return;
  }
  tip.textContent = hit.object.userData.tip(hit.instanceId);
  tip.hidden = false;
  const x = Math.max(4, Math.min(cursor.x + 14, width - tip.offsetWidth - 6));
  const y = cursor.y + tip.offsetHeight + 18 > height ? cursor.y - tip.offsetHeight - 8 : cursor.y + 14;
  tip.style.left = `${x}px`;
  tip.style.top = `${Math.max(4, y)}px`;
}

function startView(view, index) {
  const layers = {
    movement: ['paths'],
    problems: ['paths', 'blockers'],
    coverage: ['coverage', 'blockers'],
    reflections: ['reflections'],
  };
  if (!Object.hasOwn(layers, view)) view = 'movement';
  const visible = new Set(['room', 'stations', ...layers[view]]);
  const requested = index !== undefined;
  const path = requested ? data.paths[index] :
    data.paths.find(p => p.id === pathSelect.value) || data.paths.find(p => p.samples);
  pathSelect.value = path?.id || '';
  if (!path) visible.delete('paths');
  switches.forEach(input => { input.checked = visible.has(input.dataset.layer); });
  if (view === 'coverage' && !baseSelect.value && baseSelect.options.length > 1) {
    const bases = Object.entries(data.coverage.bases);
    const first = bases.find(([, b]) => b.blockers.length) || bases.find(([, b]) => b.cells.length);
    baseSelect.value = first ? first[0] : baseSelect.options[1].value;
  }
  let note = view === 'problems' ?
    'Path gaps and possible obstructions are clues. Check Timeline for confirmed interruptions.' : '';
  if (!path?.samples && (requested || layers[view].includes('paths'))) {
    note = (path ? path.id : 'Selected tracker') + ' path unavailable. No fresh positions to show.';
  }
  byId('view-note').textContent = note;
  rebuild();
}

function initialize() {
  setUpLegend();
  try {
    renderer = new THREE.WebGLRenderer({ antialias: true });
  } catch (failure) {
    error.textContent = 'This room requires WebGL 2. Use the two-dimensional tracker or coverage map in your report instead.';
    console.error(failure);
    return;
  }
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  const canvas = renderer.domElement;
  canvas.tabIndex = 0;
  canvas.setAttribute('aria-label', '3D view. Drag to orbit, right-drag or use arrow keys to pan, scroll to zoom.');
  stage.prepend(canvas);
  camera = perspective;
  controls = new OrbitControls(camera, canvas);
  controls.minDistance = .12;
  controls.maxDistance = radius * 20;
  controls.minZoom = .22;
  controls.maxZoom = 15;
  controls.listenToKeyEvents(canvas);
  controls.addEventListener('change', requestDraw);
  controls.addEventListener('start', () => { dragging = true; hideTip(); });
  controls.addEventListener('end', () => { dragging = false; });
  canvas.addEventListener('dblclick', () => fitCamera(mode));
  canvas.addEventListener('pointerleave', hideTip);
  canvas.addEventListener('pointermove', event => {
    if (dragging) return;
    const bounds = canvas.getBoundingClientRect();
    cursor.set(event.clientX - bounds.left, event.clientY - bounds.top);
    pendingPointer = true;
    requestDraw();
  });
  canvas.addEventListener('webglcontextlost', () => {
    error.textContent = 'The graphics context was interrupted. Reload this file to reopen the room.';
    error.hidden = false;
  });
  canvas.addEventListener('webglcontextrestored', () => { error.hidden = true; requestDraw(); });
  switches.forEach(input => input.addEventListener('change', syncVisibility));
  presets.forEach(button => button.addEventListener('click', () => fitCamera(button.dataset.camera)));
  baseSelect.addEventListener('change', rebuild);
  pathSelect.addEventListener('change', () => {
    const path = data.paths.find(p => p.id === pathSelect.value);
    byId('view-note').textContent = path && !path.samples ? path.id + ' path unavailable. No fresh positions to show.' : '';
    rebuild();
  });
  signalSelect.addEventListener('change', () => { setRadioDevices(); rebuild(); });
  deviceSelect.addEventListener('change', rebuild);
  byId('theme').addEventListener('click', event => {
    const light = themeRoot.dataset.theme === 'dark';
    themeRoot.dataset.theme = light ? 'light' : 'dark';
    event.currentTarget.setAttribute('aria-pressed', String(light));
    event.currentTarget.textContent = light ? 'Dark theme' : 'Light theme';
    makePathKey();
    rebuild();
  });
  new ResizeObserver(resize).observe(stage);
  resize();
  fitCamera('free');
  byId('reset').addEventListener('click', () => fitCamera('free'));
  document.querySelectorAll('[data-view]').forEach(button => {
    button.addEventListener('click', () => startView(button.dataset.view));
  });
  const [view, ...parts] = location.hash.slice(1).split('-');
  const index = parts.join('-');
  startView(view, !parts.length ? undefined : /^\d+$/.test(index) ? Number(index) : -1);
  error.hidden = true;
  stage.dataset.loaded = 'true';
}

initialize();
