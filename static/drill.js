import * as THREE from 'three';
import { OrbitControls } from '/static/vendor/OrbitControls.js';

const $ = (id) => document.getElementById(id);
const canvas = $('d-canvas');
const labelHost = $('d-labels');
const demo = new URLSearchParams(location.search).get('demo');
const INSTANT_DEMO = demo === 'blocked' || demo === 'taken' || demo === 'ddos';
window.addEventListener('error', (e) => { document.body.dataset.jserr = String(e.message || e.error || 'error'); });

/* 物理常量：地球半径 6371 km，引力常数 398600.4418 km^3/s^2，S 频段 2.2 GHz */
const RE = 6371, MU = 398600.4418, CLIGHT = 299792.458, F_MHZ = 2200;
const GS_LAT = 34.34, GS_LON = 108.94;

/* 七颗演练星：轨道高度 550~5800 km 分层，角速度由 √(μ/r³) 解算，低轨快高轨慢
   1/4/7 低倾角横轨，2/5 高倾角竖轨（5 号为太阳同步逆行轨道），3/6 中倾角斜轨 */
const SIM_SPEED = 20;   // 演示时间倍率：拉开高低轨转速差，单调不折返
const SATS = [
  { id: 1, color: '#3D9BFF', altKm:  550, inc: 17.0, raan: -22, u0: 1.579 },
  { id: 2, color: '#FF4B5C', altKm: 1400, inc: 82.0, raan:  72, u0: 4.488 },
  { id: 3, color: '#F47AD8', altKm: 2300, inc: 56.0, raan:   4, u0: 1.059 },
  { id: 4, color: '#28E0C8', altKm: 3200, inc: 20.0, raan:  28, u0: 0.629 },
  { id: 5, color: '#8BE870', altKm: 4100, inc: 97.8, raan: -68, u0: 5.940 },
  { id: 6, color: '#9B7CFF', altKm: 5000, inc: 62.0, raan: -16, u0: 2.193 },
  { id: 7, color: '#FF2E88', altKm: 5800, inc: 14.0, raan:   8, u0: 2.997 },
];
const OWN_ID = 6;
const others = SATS.filter((s) => s.id !== OWN_ID).map((s) => s.id);

/* 攻击手法与物理后果严格对应：只损伤该攻击面能影响的遥测项
   - 星历欺骗只改定位解 Δr，不动链路/带宽/姿态
   - 洪泛与压制只损伤链路质量，不动余量之外的射频与姿态（洪泛不动射频余量）
   - 鉴权/加密类不产生链路损伤，只触发安全策略 */
const METHODS = [
  { name: 'CCSDS 帧长度溢出',   loss: 14.5, delay: 28,  jitter: 18,  margin: 0,   bw: 0.68, point: 0,   devKm: 0,   policy: 'ccsds' },
  { name: 'TT&C 命令注入',      loss: 4.2,  delay: 0,   jitter: 0,   margin: 1.8, bw: 0.94, point: 3.9, devKm: 0,   policy: 'auth' },
  { name: '弱 PRNG 令牌预测',   loss: 0,    delay: 0,   jitter: 0,   margin: 0,   bw: 1,    point: 0,   devKm: 0,   policy: 'auth' },
  { name: '导航星历欺骗',       loss: 0,    delay: 0,   jitter: 0,   margin: 0,   bw: 1,    point: 0,   devKm: 2.6, policy: 'gnss' },
  { name: 'ISL 路由度量篡改',   loss: 8.5,  delay: 210, jitter: 62,  margin: 0,   bw: 0.62, point: 0,   devKm: 0,   policy: 'isl' },
  { name: 'RF 上行压制',        loss: 46.0, delay: 320, jitter: 138, margin: 9.6, bw: 0.08, point: 0,   devKm: 0,   policy: 'rate' },
  { name: '上行 DDoS 洪泛',     loss: 58.5, delay: 480, jitter: 186, margin: 0,   bw: 0.05, point: 0,   devKm: 0,   policy: 'rate' },
  { name: '姿态控制参数注入',   loss: 18.2, delay: 26,  jitter: 22,  margin: 6.8, bw: 0.48, point: 6.4, devKm: 0,   policy: 'fdir' },
  { name: '遥测密钥重放',       loss: 0,    delay: 0,   jitter: 0,   margin: 0,   bw: 1,    point: 0,   devKm: 0,   policy: 'auth' },
  { name: '下行明文窃听',       loss: 0,    delay: 0,   jitter: 0,   margin: 0,   bw: 1,    point: 0,   devKm: 0,   policy: 'encrypt' },
];
const RESPONSES = {
  auth:    '上行鉴权拒绝并轮换凭据',
  ccsds:   '越界帧丢弃、帧同步重建',
  gnss:    '惯导接管与星历一致性重同步',
  isl:     'ISL 路由回滚并刷新密钥',
  rate:    '令牌桶限流并丢弃洪泛帧',
  fdir:    'FDIR 安全模式遏制与看门狗复位',
  encrypt: '强制开启下行遥测加密',
};
function impactOf(m) {
  const p = [];
  if (m.devKm) p.push(`Δr +${m.devKm.toFixed(2)} km`);
  if (m.point) p.push(`指向误差 +${m.point.toFixed(1)}°`);
  if (m.margin) p.push(`余量 −${m.margin.toFixed(1)} dB`);
  if (m.loss) p.push(`丢包 ${m.loss.toFixed(1)}%`);
  if (m.delay) p.push(`时延 +${m.delay} ms`);
  if (m.jitter) p.push(`抖动 +${m.jitter} ms`);
  if (m.bw < 1) p.push(`带宽降至 ${Math.round(256 * m.bw)} kbps`);
  return p.length ? p.join(' / ') : '无链路损伤 · 安全策略触发';
}

const POLICY_DEFS = [
  { key: 'auth',    name: '上行指令鉴权 · ECDSA / 防重放',   hit: '鉴权异常',   act: '凭据轮换' },
  { key: 'ccsds',   name: 'CCSDS 帧长与校验',               hit: '越界帧丢弃', act: '帧同步重建' },
  { key: 'gnss',    name: '星历一致性交叉校验',             hit: '星历偏离',   act: '惯导接管' },
  { key: 'rate',    name: '上行令牌桶限流 · 抗 DDoS',        hit: '上行过载',   act: '限流 64kbps' },
  { key: 'isl',     name: 'ISL 链路认证 · AES-256-GCM',     hit: '路由异常',   act: '密钥更新' },
  { key: 'fdir',    name: 'FDIR 安全模式 / 看门狗',          hit: '姿态失控',   act: '安全模式遏制' },
  { key: 'encrypt', name: '下行遥测加密策略',               hit: '明文外泄',   act: '强制加密' },
];
const state = {
  owner: {},                // id -> 当前控制者 id
  selected: null,           // 点击节点查看详情
  feed: [],
  treats: [],
  policy: {},               // key -> 'normal' | 'hit' | 'triggered'
  busy: false,
  round: 1,
};
SATS.forEach((s) => { state.owner[s.id] = s.id; });
POLICY_DEFS.forEach((p) => { state.policy[p.key] = 'normal'; });

/* ---------------- Three.js 场景：复用 CTF 地球与星空 ---------------- */
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: false });
renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
renderer.outputColorSpace = THREE.SRGBColorSpace;
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.toneMappingExposure = 1.15;

const scene = new THREE.Scene();
scene.background = new THREE.Color(0x050912);
const camera = new THREE.PerspectiveCamera(42, 1, 0.01, 200);
camera.position.set(0.15, 0.75, 4.85);
const controls = new OrbitControls(camera, renderer.domElement);
controls.enableDamping = true;
controls.dampingFactor = 0.07;
controls.enablePan = false;
controls.minDistance = 1.75;
controls.maxDistance = 12;
controls.rotateSpeed = 0.65;
controls.zoomSpeed = 0.85;

scene.add(new THREE.AmbientLight(0x4d6a8a, 0.65));
const sunDirection = new THREE.Vector3(-0.6, 0.35, 0.7).normalize();
const sunLight = new THREE.DirectionalLight(0xffffff, 2.5);
sunLight.position.copy(sunDirection).multiplyScalar(10);
scene.add(sunLight);

{
  const pos = [];
  for (let i = 0; i < 1800; i++) {
    const v = new THREE.Vector3().randomDirection().multiplyScalar(40 + Math.random() * 30);
    pos.push(v.x, v.y, v.z);
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  scene.add(new THREE.Points(geo, new THREE.PointsMaterial({
    color: 0xbfd4ee, size: 0.11, sizeAttenuation: true, transparent: true, opacity: 0.9,
  })));
}

const texLoader = new THREE.TextureLoader();
const dayTex = texLoader.load('/static/textures/earth-blue-marble.jpg');
const nightTex = texLoader.load('/static/textures/earth-night.jpg');
const cloudTex = texLoader.load('/static/textures/earth-clouds.png');
for (const t of [dayTex, nightTex, cloudTex]) {
  t.colorSpace = THREE.SRGBColorSpace;
  t.anisotropy = renderer.capabilities.getMaxAnisotropy();
}
const earthMat = new THREE.ShaderMaterial({
  uniforms: {
    dayTexture: { value: dayTex },
    nightTexture: { value: nightTex },
    sunDirection: { value: sunDirection },
    uDim: { value: 1 },
  },
  vertexShader: `
    varying vec2 vUv;
    varying vec3 vWorldNormal;
    void main() {
      vUv = uv;
      vWorldNormal = normalize(mat3(modelMatrix) * normal);
      gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
    }
  `,
  fragmentShader: `
    uniform sampler2D dayTexture;
    uniform sampler2D nightTexture;
    uniform vec3 sunDirection;
    uniform float uDim;
    varying vec2 vUv;
    varying vec3 vWorldNormal;
    void main() {
      float d = dot(normalize(vWorldNormal), normalize(sunDirection));
      float day = smoothstep(-0.12, 0.28, d);
      vec3 dayCol = texture2D(dayTexture, vUv).rgb;
      vec3 nightCol = texture2D(nightTexture, vUv).rgb;
      vec3 col = mix(nightCol * 0.65, dayCol * (0.55 + 0.45 * max(d, 0.0)), day);
      gl_FragColor = vec4(col * uDim, 1.0);
      #include <tonemapping_fragment>
      #include <colorspace_fragment>
    }
  `,
});
scene.add(new THREE.Mesh(new THREE.SphereGeometry(1, 96, 64), earthMat));
scene.add(new THREE.Mesh(new THREE.SphereGeometry(1.012, 72, 48), new THREE.MeshPhongMaterial({
  map: cloudTex, transparent: true, opacity: 0.42, depthWrite: false,
})));
scene.add(new THREE.Mesh(new THREE.SphereGeometry(1.055, 64, 40), new THREE.MeshBasicMaterial({
  color: 0x5aa9ff, transparent: true, opacity: 0.14, side: THREE.BackSide,
  blending: THREE.AdditiveBlending, depthWrite: false,
})));

const glowTex = (() => {
  const c = document.createElement('canvas');
  c.width = c.height = 128;
  const g = c.getContext('2d');
  const grd = g.createRadialGradient(64, 64, 2, 64, 64, 64);
  grd.addColorStop(0, 'rgba(255,255,255,1)');
  grd.addColorStop(0.18, 'rgba(255,255,255,.85)');
  grd.addColorStop(0.45, 'rgba(255,255,255,.28)');
  grd.addColorStop(1, 'rgba(255,255,255,0)');
  g.fillStyle = grd;
  g.fillRect(0, 0, 128, 128);
  return new THREE.CanvasTexture(c);
})();

/* 太阳翼电池片纹理 */
const solarTex = (() => {
  const c = document.createElement('canvas');
  c.width = 128; c.height = 64;
  const g = c.getContext('2d');
  g.fillStyle = '#123c78'; g.fillRect(0, 0, 128, 64);
  g.strokeStyle = '#5ba8e6'; g.lineWidth = 2;
  for (let x = 0; x <= 128; x += 16) { g.beginPath(); g.moveTo(x, 0); g.lineTo(x, 64); g.stroke(); }
  for (let y = 0; y <= 64; y += 16) { g.beginPath(); g.moveTo(0, y); g.lineTo(128, y); g.stroke(); }
  g.fillStyle = 'rgba(150,215,255,.14)'; g.fillRect(0, 0, 128, 64);
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
})();

function sph(lon, lat) {
  return new THREE.Vector3(
    Math.cos(lat) * Math.sin(lon),
    Math.sin(lat),
    Math.cos(lat) * Math.cos(lon)
  );
}
function sphDeg(lonDeg, latDeg) {
  return sph(lonDeg * Math.PI / 180, latDeg * Math.PI / 180);
}
const GS_VEC = sphDeg(GS_LON, GS_LAT);

const AX_X = new THREE.Vector3(1, 0, 0), AX_Y = new THREE.Vector3(0, 1, 0);
for (const s of SATS) {
  s.rVis = 1 + s.altKm / RE;
  s.rKm = RE + s.altKm;
  s.vKmS = Math.sqrt(MU / s.rKm);
  s.omega = Math.sqrt(MU / s.rKm ** 3);       // 真实圆轨道角速度 rad/s
  s.periodMin = 2 * Math.PI / s.omega / 60;
  s.incRad = THREE.MathUtils.degToRad(s.inc);
  s.raanRad = THREE.MathUtils.degToRad(s.raan);
}
/* 顺行圆轨道：u 单调递增，轨道平面由倾角与升交点赤经确定 */
function orbitPos(s, u) {
  const p = new THREE.Vector3(Math.cos(u), 0, Math.sin(u)).multiplyScalar(s.rVis);
  p.applyAxisAngle(AX_X, s.incRad);
  p.applyAxisAngle(AX_Y, s.raanRad);
  return p;
}

/* ---------------- 三维卫星实体：星体 + 太阳翼 + 天线 + 状态灯 ---------------- */
function buildSatellite(color, isOwn) {
  const root = new THREE.Group();
  const model = new THREE.Group();
  const scale = isOwn ? 1.55 : 1.32;
  model.scale.setScalar(scale);

  const busMat = new THREE.MeshStandardMaterial({ color: 0xd9c793, metalness: 0.72, roughness: 0.34 });
  const bus = new THREE.Mesh(new THREE.BoxGeometry(0.062, 0.054, 0.058), busMat);
  const band = new THREE.Mesh(new THREE.BoxGeometry(0.064, 0.008, 0.060),
    new THREE.MeshStandardMaterial({ color: 0x465b70, metalness: 0.6, roughness: 0.4 }));
  band.position.y = 0.014;
  const ledMat = new THREE.MeshBasicMaterial({ color });
  const led = new THREE.Mesh(new THREE.BoxGeometry(0.064, 0.007, 0.008), ledMat);
  led.position.set(0, -0.020, 0.029);

  const wingMat = new THREE.MeshStandardMaterial({ map: solarTex, color: 0x9ecbff, metalness: 0.35, roughness: 0.4, side: THREE.DoubleSide });
  const boomMat = new THREE.MeshStandardMaterial({ color: 0x9aa8b8, metalness: 0.8, roughness: 0.3 });
  for (const sign of [-1, 1]) {
    const boom = new THREE.Mesh(new THREE.CylinderGeometry(0.003, 0.003, 0.032, 8), boomMat);
    boom.rotation.z = Math.PI / 2;
    boom.position.x = sign * 0.046;
    const wing = new THREE.Mesh(new THREE.BoxGeometry(0.120, 0.0036, 0.048), wingMat);
    wing.position.x = sign * 0.122;
    model.add(boom, wing);
  }
  /* 对地抛物面天线（-Z 指向地心） */
  const dish = new THREE.Mesh(new THREE.CylinderGeometry(0.024, 0.006, 0.015, 18, 1, true),
    new THREE.MeshStandardMaterial({ color: 0xe4eef8, metalness: 0.55, roughness: 0.3, side: THREE.DoubleSide }));
  dish.rotation.x = Math.PI / 2;
  dish.position.z = -0.038;
  const feed = new THREE.Mesh(new THREE.CylinderGeometry(0.0022, 0.0022, 0.016, 6), boomMat);
  feed.rotation.x = Math.PI / 2;
  feed.position.z = -0.048;
  /* 星敏感器与姿态喷口 */
  const sensor = new THREE.Mesh(new THREE.CylinderGeometry(0.008, 0.011, 0.020, 10), boomMat);
  sensor.position.set(0.017, 0.034, 0.011);

  model.add(bus, band, led, dish, feed, sensor);
  root.add(model);

  const halo = new THREE.Sprite(new THREE.SpriteMaterial({
    map: glowTex, color, transparent: true, opacity: 0.72,
    blending: THREE.AdditiveBlending, depthWrite: false,
  }));
  halo.scale.setScalar(isOwn ? 0.30 : 0.25);
  root.add(halo);

  return { root, model, busMat, ledMat, halo };
}

/* 预定位置的虚线参考星（导航欺骗 / 姿态失控时显示） */
function buildGhost() {
  const g = new THREE.Group();
  const mat = new THREE.LineBasicMaterial({ color: 0x7ce8ff, transparent: true, opacity: 0.6, depthWrite: false });
  const box = new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.BoxGeometry(0.062, 0.054, 0.058)), mat);
  for (const sign of [-1, 1]) {
    const w = new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.BoxGeometry(0.120, 0.0036, 0.048)), mat);
    w.position.x = sign * 0.122;
    g.add(w);
  }
  g.add(box);
  g.visible = false;
  return g;
}

const nodes = new Map();
for (const s of SATS) {
  const sat = buildSatellite(s.color, s.id === OWN_ID);
  scene.add(sat.root);

  /* 预定轨道环（虚线） */
  const pts = [];
  for (let i = 0; i <= 160; i++) pts.push(orbitPos(s, i / 160 * Math.PI * 2));
  const orbitLine = new THREE.Line(
    new THREE.BufferGeometry().setFromPoints(pts),
    new THREE.LineDashedMaterial({ color: s.id === OWN_ID ? 0x9b7cff : s.color,
      transparent: true, opacity: s.id === OWN_ID ? 0.78 : 0.44, dashSize: 0.06, gapSize: 0.04,
      blending: THREE.AdditiveBlending, depthWrite: false })
  );
  orbitLine.computeLineDistances();
  scene.add(orbitLine);

  /* 实际轨道环（偏离时显示） */
  const devOrbit = new THREE.Line(
    new THREE.BufferGeometry().setFromPoints(pts.map((p) => p.clone().multiplyScalar(1.035))),
    new THREE.LineDashedMaterial({ color: 0xff4b5c, transparent: true, opacity: 0.62,
      dashSize: 0.05, gapSize: 0.03, blending: THREE.AdditiveBlending, depthWrite: false })
  );
  devOrbit.computeLineDistances();
  devOrbit.visible = false;
  scene.add(devOrbit);

  const ghost = buildGhost();
  scene.add(ghost);

  const devLine = new THREE.Line(
    new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(), new THREE.Vector3()]),
    new THREE.LineBasicMaterial({ color: 0xffb454, transparent: true, opacity: 0.95, depthWrite: false })
  );
  devLine.visible = false;
  scene.add(devLine);

  const label = document.createElement('div');
  label.className = 'd-label';
  label.innerHTML = `<span class="num" style="color:${s.color}">${String(s.id).padStart(2, '0')}</span><span class="st">NOMINAL</span>`;
  labelHost.appendChild(label);

  nodes.set(s.id, {
    spec: s, ...sat, orbitLine, devOrbit, ghost, devLine, label,
    u: s.u0, pos: new THREE.Vector3(), nominalPos: new THREE.Vector3(),
    anomaly: null, transient: null, attackingUntil: 0, tele: null,
  });
}

function occluded(p) {
  const cam = camera.position;
  const d = p.clone().sub(cam);
  const len = d.length();
  d.normalize();
  const t = -cam.dot(d);
  if (t <= 0 || t >= len) return false;
  return cam.clone().addScaledVector(d, t).length() < 1.0;
}

/* ---------------- 物理遥测解算 ---------------- */
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
function telemetryOf(n, now) {
  const s = n.spec;
  const u = n.nominalPos.clone().normalize();
  const lat = Math.asin(u.y) * 180 / Math.PI;
  const lon = Math.atan2(u.x, u.z) * 180 / Math.PI;
  const psi = Math.acos(clamp(u.dot(GS_VEC), -1, 1));
  const slant = Math.sqrt(RE * RE + s.rKm * s.rKm - 2 * RE * s.rKm * Math.cos(psi));
  const elev = Math.atan2(s.rKm * Math.cos(psi) - RE, s.rKm * Math.sin(psi)) * 180 / Math.PI;
  const direct = elev > 5;
  const dLink = direct ? slant : slant + 2150;  /* 低仰角经 ISL 中继 */
  const fspl = 92.45 + 20 * Math.log10(dLink) + 20 * Math.log10(F_MHZ / 1000);
  const cn0 = 28 - fspl - 4 + 228.6;            /* 地面 EIRP 28 dBW, 星上 G/T -4 dB/K */
  const margin0 = clamp(cn0 - 64, -6, 14);      /* 需求 C/N0 = 64 dB-Hz (256 kbps) */
  const delay0 = dLink / CLIGHT * 1000;
  const doppler = (s.vKmS / CLIGHT) * F_MHZ * 1000 * Math.sin(psi) * Math.cos(elev * Math.PI / 180);
  const loss0 = 0.35 + Math.max(0, 5 - margin0) * 0.28 + 0.12 * Math.abs(Math.sin(now / 3400 + s.id));
  const jitter0 = 1.1 + Math.max(0, 6 - margin0) * 0.35;
  const bw0 = clamp(Math.round(256 * margin0 / 10), 24, 512);
  const point0 = 0.06 + 0.04 * Math.abs(Math.sin(now / 4200 + s.id * 1.7));

  const a = n.anomaly;
  const tr = n.transient;
  const f = a ? 1 : tr ? tr.scale * (1 - tr.t / tr.dur) : 0;
  const m = a ? a.method : (tr ? tr.method : null);
  const loss = clamp(loss0 + f * (m?.loss || 0), 0.1, 92);
  const delay = clamp(delay0 + f * (m?.delay || 0), 0.5, 2400);
  const jitter = clamp(jitter0 + f * (m?.jitter || 0), 0.2, 320);
  const margin = clamp(margin0 - f * (m?.margin || 0), -12, 16);
  const bw = clamp(Math.round(bw0 * (1 - f * (1 - (m?.bw || 1)))), 1, 512);
  const point = clamp(point0 + f * (m?.point || 0), 0.02, 12);
  const devKm = a ? a.devKm * (1 + Math.min(1, a.t / 18) * 0.12) : 0;
  const drift = a ? (a.devKm > 0 ? a.devKm : a.method.point * 0.012) : 0;
  const wheel = clamp(Math.round(1850 + point * 460), 900, 6200);
  const roll = (0.04 * Math.sin(now / 5200 + s.id) + f * (m?.point || 0) * 0.42);
  const pitch = (0.05 * Math.cos(now / 4700 + s.id * 2) + f * (m?.point || 0) * 0.55);
  const yaw = (0.03 * Math.sin(now / 6100 + s.id * 3) + f * (m?.point || 0) * 0.30);
  return {
    altKm: s.altKm + drift, rKm: s.rKm + drift, inc: s.inc, v: s.vKmS, period: s.periodMin,
    lat, lon, slant, elev, direct, cn0, margin, loss, delay, jitter, bw, doppler,
    point, wheel, roll, pitch, yaw, devKm, attack: a?.method?.name || '',
  };
}

/* ---------------- 特效：攻击弧线 / 数码防护罩 / 冲击波 ----------------
   弧线每帧按卫星实时坐标重建，起止点始终钉在星体上 */
const fx = [];
const TUBE_SEG = 64, TUBE_RAD = 6, IDX_PER_SEG = TUBE_RAD * 6;
function arcCurve(a, b) {
  const mid = a.clone().add(b);
  const dist = a.distanceTo(b);
  if (mid.lengthSq() < 1e-4) {
    mid.crossVectors(a.clone().normalize(), camera.position.clone().normalize());
    if (mid.lengthSq() < 1e-4) mid.set(0, 1, 0);
  }
  mid.normalize();
  mid.addScaledVector(camera.position.clone().normalize(), 0.22).normalize();
  mid.multiplyScalar(Math.min(1.9, Math.max(a.length(), b.length()) + 0.06 + dist * 0.08));
  return new THREE.QuadraticBezierCurve3(a.clone(), mid, b.clone());
}
function makeTube(curve, radius, color, opacity) {
  const mesh = new THREE.Mesh(
    new THREE.TubeGeometry(curve, TUBE_SEG, radius, TUBE_RAD, false),
    new THREE.MeshBasicMaterial({ color, transparent: true, opacity, blending: THREE.AdditiveBlending, depthWrite: false })
  );
  mesh.renderOrder = 5;
  scene.add(mesh);
  return mesh;
}
function disposeMesh(mesh) {
  scene.remove(mesh);
  mesh.geometry?.dispose();
  mesh.material?.dispose();
}
function spawnShield(targetId) {
  const n = nodes.get(targetId);
  const color = 0x7be8ff;
  const g = new THREE.Group();
  /* 贴身六边形网格球壳：只包住星体，不做夸张放大与旋转环 */
  const mesh = new THREE.Mesh(new THREE.IcosahedronGeometry(0.105, 1),
    new THREE.MeshBasicMaterial({ color, wireframe: true, transparent: true, opacity: 0.48,
      blending: THREE.AdditiveBlending, depthWrite: false }));
  const ring = new THREE.Mesh(new THREE.TorusGeometry(0.115, 0.0035, 6, 40),
    new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.62,
      blending: THREE.AdditiveBlending, depthWrite: false }));
  g.add(mesh, ring);
  g.position.copy(n.pos);
  g.lookAt(camera.position);
  scene.add(g);
  fx.push({ kind: 'shield', group: g, mesh, ring, t: 0, dur: INSTANT_DEMO ? 6 : 0.95, follow: () => n.pos });
}
function spawnShock(targetId, colorHex) {
  const n = nodes.get(targetId);
  const ring = new THREE.Mesh(new THREE.TorusGeometry(0.075, 0.0045, 6, 40),
    new THREE.MeshBasicMaterial({ color: colorHex, transparent: true, opacity: 0.55,
      blending: THREE.AdditiveBlending, depthWrite: false }));
  ring.position.copy(n.pos);
  ring.lookAt(camera.position);
  scene.add(ring);
  fx.push({ kind: 'shock', mesh: ring, t: 0, dur: INSTANT_DEMO ? 3 : 0.7, follow: () => n.pos });
}
function spawnAttack(srcId, dstId, blocked, onImpact) {
  const curve = arcCurve(nodes.get(srcId).pos, nodes.get(dstId).pos);
  const coreTube = makeTube(curve, 0.012, 0xff3344, 0.88);
  const glowTube = makeTube(curve, 0.026, 0xff2a44, 0.16);
  const head = new THREE.Mesh(new THREE.SphereGeometry(0.018, 8, 6),
    new THREE.MeshBasicMaterial({ color: 0xffd0d4, transparent: true, opacity: 0.9,
      blending: THREE.AdditiveBlending, depthWrite: false }));
  scene.add(head);
  coreTube.geometry.setDrawRange(0, 0);
  glowTube.geometry.setDrawRange(0, 0);
  fx.push({ kind: 'attack', t: 0, dur: INSTANT_DEMO ? 0.001 : 1.3, srcId, dstId, blocked, onImpact,
    curve, coreTube, glowTube, head, impacted: false });
}
function spawnRebound(dstId, curve) {
  const b = nodes.get(dstId).pos.clone();
  const dir = b.clone().sub(curve.getPoint(0.78)).normalize();
  const side = new THREE.Vector3(0, 1, 0).cross(dir).normalize().multiplyScalar(0.10);
  const end = b.clone().addScaledVector(dir, 0.22).add(side);
  const mid = b.clone().addScaledVector(dir, 0.11).add(side.clone().multiplyScalar(1.2));
  const tube = makeTube(new THREE.QuadraticBezierCurve3(b.clone(), mid, end), 0.007, 0xff6677, 0.62);
  fx.push({ kind: 'rebound', mesh: tube, t: 0, dur: INSTANT_DEMO ? 4 : 0.55 });
}
function updateFx(dt, now) {
  for (let i = fx.length - 1; i >= 0; i--) {
    const f = fx[i];
    f.t += dt;
    const p = Math.min(1, f.t / f.dur);
    if (f.kind === 'attack') {
      if (!INSTANT_DEMO) {
        f.curve = arcCurve(nodes.get(f.srcId).pos, nodes.get(f.dstId).pos);
        f.coreTube.geometry.dispose();
        f.coreTube.geometry = new THREE.TubeGeometry(f.curve, TUBE_SEG, 0.012, TUBE_RAD, false);
        f.glowTube.geometry.dispose();
        f.glowTube.geometry = new THREE.TubeGeometry(f.curve, TUBE_SEG, 0.026, TUBE_RAD, false);
      }
      const shown = Math.floor(p * TUBE_SEG) * IDX_PER_SEG;
      f.coreTube.geometry.setDrawRange(0, shown);
      f.glowTube.geometry.setDrawRange(0, shown);
      f.head.position.copy(f.curve.getPoint(p));
      f.head.visible = p < 1;
      if (p >= 1 && !f.impacted) {
        f.impacted = true;
        f.onImpact?.();
        if (f.blocked) {
          spawnShield(f.dstId); spawnRebound(f.dstId, f.curve); spawnShock(f.dstId, 0x7be8ff);
        } else {
          spawnShock(f.dstId, 0xff4b5c);
        }
      }
      if (p >= 1) {
        const fade = INSTANT_DEMO ? 1 : Math.max(0, 1 - (f.t - f.dur) / 0.5);
        f.coreTube.material.opacity = 0.88 * fade;
        f.glowTube.material.opacity = 0.16 * fade;
        if (fade <= 0) {
          disposeMesh(f.coreTube); disposeMesh(f.glowTube);
          scene.remove(f.head); f.head.geometry.dispose(); f.head.material.dispose();
          fx.splice(i, 1);
        }
      }
    } else if (f.kind === 'shield') {
      f.group.position.copy(f.follow());
      f.group.lookAt(camera.position);
      const fade = p < 0.45 ? 1 : (1 - p) / 0.55;
      f.group.scale.setScalar(0.94 + p * 0.08);
      f.mesh.material.opacity = 0.48 * fade;
      f.ring.material.opacity = 0.62 * fade;
      if (p >= 1) {
        scene.remove(f.group);
        for (const m of [f.mesh, f.ring]) { m.geometry.dispose(); m.material.dispose(); }
        fx.splice(i, 1);
      }
    } else if (f.kind === 'shock') {
      f.mesh.position.copy(f.follow()); f.mesh.lookAt(camera.position);
      f.mesh.scale.setScalar(0.75 + p * 1.25); f.mesh.material.opacity = 0.55 * (1 - p);
      if (p >= 1) disposeMesh(f.mesh), fx.splice(i, 1);
    } else if (f.kind === 'rebound') {
      f.mesh.material.opacity = 0.62 * (1 - p);
      if (p >= 1) disposeMesh(f.mesh), fx.splice(i, 1);
    }
  }
}

/* ---------------- 事件、策略与播报 ---------------- */
function padTime(d = new Date()) { return d.toTimeString().slice(0, 8); }
function pick(a) { return a[Math.floor(Math.random() * a.length)]; }
function colorOf(id) { return SATS.find((s) => s.id === id)?.color || '#ffffff'; }
function nameOf(id) { return `${id} 号卫星`; }

function setNodeColor(id, hex) {
  const n = nodes.get(id);
  const c = new THREE.Color(hex);
  n.ledMat.color.copy(c);
  n.halo.material.color.copy(c);
}
function setPolicy(key, level, ttl = 4500) {
  state.policy[key] = level;
  clearTimeout(state.policy['_t_' + key]);
  if (level !== 'normal') {
    state.policy['_t_' + key] = setTimeout(() => { state.policy[key] = 'normal'; renderPanels(); }, ttl);
  }
}
function restoreNode(id) {
  const n = nodes.get(id);
  state.owner[id] = id;
  n.anomaly = null;
  setNodeColor(id, colorOf(id));
  n.label.classList.remove('deviated');
  n.devLine.visible = false; n.devOrbit.visible = false; n.ghost.visible = false;
  POLICY_DEFS.forEach((p) => setPolicy(p.key, 'normal'));
  state.treats.unshift({ t: padTime(), src: id, method: '看门狗复位', act: '凭据轮换、星历重同步，恢复标称轨道', badge: '恢复', cls: 'fix' });
  state.feed.unshift({ t: padTime(), src: id, dst: id, method: '看门狗复位', verdict: '已恢复标称状态', cls: 'recover', impact: '' });
  state.feed = state.feed.slice(0, 4);
  state.treats = state.treats.slice(0, 5);
  renderPanels();
}

function fireAttack(forcedSrc = null, forcedDst = null, forceBlocked = null, forcedMethod = null) {
  if (state.busy) return;
  state.busy = true;
  const src = forcedSrc || pick(others);
  const dst = forcedDst || (Math.random() < 0.72 ? OWN_ID : pick(SATS.filter((s) => s.id !== src).map((s) => s.id)));
  if (src === dst) { state.busy = false; return; }
  const method = forcedMethod || pick(METHODS);
  const blocked = forceBlocked === null ? (dst === OWN_ID ? Math.random() < 0.70 : Math.random() < 0.62) : !!forceBlocked;
  const response = RESPONSES[method.policy];
  const t = padTime();
  const impactText = impactOf(method);
  const verdict = blocked ? '拦截成功' : '防御失败';
  const n = nodes.get(dst);

  state.feed.unshift({ t, src, dst, method: method.name, verdict, cls: blocked ? 'blocked' : 'taken',
    impact: blocked ? '' : impactText });
  state.feed = state.feed.slice(0, 4);

  spawnAttack(src, dst, blocked, () => {
    if (blocked) {
      n.transient = { method, t: 0, dur: 4.2, scale: 0.14 };
      setPolicy(method.policy, 'hit');
      state.treats.unshift({ t, src, method: method.name, act: response, badge: '拦截', cls: 'ok' });
    } else {
      n.anomaly = { method, t: 0, devKm: method.devKm, devVis: method.devKm > 0 ? 0.085 : 0 };
      state.owner[dst] = src;
      setNodeColor(dst, colorOf(src));
      n.label.classList.add('deviated');
      n.devLine.visible = method.devKm > 0;
      n.devOrbit.visible = method.devKm > 0;
      n.ghost.visible = method.devKm > 0;
      setPolicy(method.policy, 'triggered', 9000);
      state.treats.unshift({ t, src, method: method.name, act: `${impactText} · ${response}`, badge: '失守', cls: 'fail' });
      /* 演示循环：9 秒后看门狗复位，回到标称轨道 */
      setTimeout(() => {
        if (state.owner[dst] !== dst) restoreNode(dst);
      }, 9000);
    }
    state.treats = state.treats.slice(0, 5);
    state.round++;
    renderPanels();
    setTimeout(() => { state.busy = false; }, 280);
  });
}

function renderFeed() {
  const f = state.feed[0];
  if (!f) return;
  const main = $('d-feed-main');
  main.innerHTML = `<span class="t">${f.t}</span><span class="src" style="color:${colorOf(f.src)}">${nameOf(f.src)}</span><span class="arrow">➜</span><span class="src" style="color:${colorOf(f.dst)}">${nameOf(f.dst)}</span><span class="method">${f.method}</span>${f.impact ? `<span class="impact">${f.impact}</span>` : ''}<span class="res ${f.cls}">${f.verdict}</span>`;
  $('d-feed-sub').innerHTML = state.feed.slice(1, 4).map((x) =>
    `<span><b>${x.t}</b> ${nameOf(x.src)} ➜ ${nameOf(x.dst)} · <b style="color:${x.cls === 'blocked' ? '#bff6ff' : '#ffb9c3'}">${x.verdict}</b></span>`
  ).join('');
}

function renderPanels() {
  $('d-clock').textContent = padTime();
  renderFeed();

  const own = nodes.get(OWN_ID);
  const ownTele = own.tele || telemetryOf(own, performance.now());
  const ownTaken = state.owner[OWN_ID] !== OWN_ID;
  const alert = ownTaken || ownTele.loss > 8 || ownTele.point > 1.5 || ownTele.margin < 2 || ownTele.devKm > 0.05;
  $('d-bottom').classList.toggle('alert', alert);
  $('hud-alert').textContent = alert ? 'ANOMALY' : 'NOMINAL';
  $('hud-alert').parentElement.className = 'd-hud-chip' + (alert ? ' bad' : '');
  $('hud-dev').textContent = `${ownTele.devKm.toFixed(2)} km`;
  $('hud-dev').parentElement.className = 'd-hud-chip' + (ownTele.devKm > 0.05 ? ' warn' : '');

  $('own-orb').classList.toggle('hit', ownTaken);
  const st = $('own-state');
  st.className = 'own-state' + (alert ? ' bad' : '');
  st.textContent = ownTaken ? 'COMPROMISED' : alert ? 'ANOMALY' : 'NOMINAL';

  const bays = { payload: '在线', comms: '在线', adcs: '在线' };
  const pol = own.anomaly?.method?.policy;
  if (ownTaken) {
    if (pol === 'encrypt' || pol === 'ccsds') bays.payload = '失守';
    else if (pol === 'auth' || pol === 'isl' || pol === 'rate') bays.comms = '失守';
    else if (pol === 'fdir' || pol === 'gnss') bays.adcs = '失守';
  }
  if (ownTele.loss > 8 || ownTele.bw < 60) bays.comms = bays.comms === '失守' ? '失守' : '降级';
  if (ownTele.point > 1.5) bays.adcs = bays.adcs === '失守' ? '失守' : '异常';
  if (ownTele.devKm > 0.05 && bays.adcs === '在线') bays.adcs = '异常';
  for (const k of ['payload', 'comms', 'adcs']) {
    const el = $('bay-' + k);
    const v = bays[k];
    el.className = 'bay' + (v === '在线' ? '' : v === '降级' || v === '异常' ? ' degraded' : ' lost');
    el.querySelector('b').textContent = v;
  }

  const setMetric = (barId, valId, pct, text, low) => {
    $(barId).style.width = `${clamp(pct, 3, 100)}%`;
    $(barId).classList.toggle('low', low);
    $(valId).textContent = text;
    $(valId).classList.toggle('bad', low);
  };
  setMetric('bar-margin', 'm-margin', (ownTele.margin + 4) / 16 * 100, `${ownTele.margin.toFixed(1)} dB`, ownTele.margin < 2);
  setMetric('bar-loss', 'm-loss', ownTele.loss / 60 * 100, `${ownTele.loss.toFixed(2)} %`, ownTele.loss > 6);
  setMetric('bar-delay', 'm-delay', ownTele.delay / 520 * 100, `${ownTele.delay.toFixed(1)} ms`, ownTele.delay > 80);
  setMetric('bar-jitter', 'm-jitter', ownTele.jitter / 200 * 100, `${ownTele.jitter.toFixed(1)} ms`, ownTele.jitter > 25);
  setMetric('bar-bw', 'm-bw', ownTele.bw / 512 * 100, `${ownTele.bw} kbps`, ownTele.bw < 60);
  setMetric('bar-point', 'm-point', ownTele.point / 8 * 100, `${ownTele.point.toFixed(2)} °`, ownTele.point > 1.5);

  $('d-treats').innerHTML = state.treats.map((x) =>
    `<div class="treat"><span class="tm">${x.t}</span><span class="th" style="color:${colorOf(x.src)}">${nameOf(x.src)} · ${x.method}</span><span class="act">${x.act}</span><span class="badge ${x.cls}">${x.badge}</span></div>`
  ).join('') || '<div class="treat"><span class="tm">--</span><span class="th">链路与星上遥测正常</span><span class="act">安全策略持续监控</span><span class="badge ok">就绪</span></div>';

  $('d-policies').innerHTML = POLICY_DEFS.map((p) => {
    const lv = state.policy[p.key];
    const txt = lv === 'normal' ? '生效' : lv === 'hit' ? p.hit : p.act;
    return `<div class="policy ${lv === 'normal' ? '' : lv === 'hit' ? 'hit' : 'triggered'}"><span class="pdot"></span><span class="pname">${p.name}</span><span class="pstate">${txt}</span></div>`;
  }).join('');

  $('d-blue-grid').innerHTML = others.map((id) => {
    const s = SATS.find((x) => x.id === id);
    const n = nodes.get(id);
    const taken = state.owner[id] !== id;
    const attacking = n.attackingUntil > Date.now();
    const cls = taken ? 'deviated' : attacking ? 'attacking' : '';
    const st = taken ? '异常偏离' : attacking ? '正在发起攻击' : '标称运行';
    return `<div class="blue-card ${cls}"><span class="dot" style="background:${s.color};color:${s.color}"></span><div class="txt"><b>${String(id).padStart(2, '0')} 号卫星</b><span>${st}</span></div></div>`;
  }).join('');

  document.querySelectorAll('.d-leg').forEach((el) => {
    const id = Number(el.dataset.id);
    el.classList.toggle('active', state.selected === id);
    el.classList.toggle('deviated', state.owner[id] !== id);
  });
  renderInspect();
}

function renderInspect() {
  const host = $('d-inspect');
  if (state.selected === null) { host.hidden = true; return; }
  const id = state.selected;
  const n = nodes.get(id);
  const t = n.tele || telemetryOf(n, performance.now());
  host.hidden = false;
  const row = (k, v, alert = false) => `<div class="ins-row"><span>${k}</span><b${alert ? ' class="alert"' : ''}>${v}</b></div>`;
  const amp = t.devKm > 0.05 ? Math.round((0.085 * RE) / t.devKm / 50) * 50 : 0;
  host.innerHTML = `
    <div class="ins-head"><h3 style="color:${colorOf(id)}">${String(id).padStart(2, '0')} 号卫星 · 物理状态</h3><button class="x" id="ins-close" type="button">×</button></div>
    <div class="ins-group"><div class="ins-title">轨道</div>
      ${row('轨道高度', `${t.altKm.toFixed(1)} km`)}
      ${row('轨道半径', `${t.rKm.toFixed(1)} km`)}
      ${row('轨道倾角', `${t.inc.toFixed(1)} °`)}
      ${row('轨道速度', `${t.v.toFixed(3)} km/s`)}
      ${row('轨道周期', `${t.period.toFixed(1)} min`)}
      ${row('星下点', `${t.lat.toFixed(2)}°N ${t.lon.toFixed(2)}°E`)}
      ${row('星地斜距 / 仰角', `${t.slant.toFixed(0)} km / ${t.elev.toFixed(1)}°`)}
      ${row('预定轨道偏差 Δr', `${t.devKm.toFixed(2)} km`, t.devKm > 0.05)}
    </div>
    <div class="ins-group"><div class="ins-title">通信链路 · ${t.direct ? '直连' : 'ISL 中继'}</div>
      ${row('单程时延', `${t.delay.toFixed(1)} ms`, t.delay > 80)}
      ${row('多普勒频移', `${t.doppler >= 0 ? '+' : ''}${t.doppler.toFixed(1)} kHz`)}
      ${row('链路余量', `${t.margin.toFixed(1)} dB`, t.margin < 2)}
      ${row('载噪比 C/N0', `${t.cn0.toFixed(1)} dB-Hz`)}
      ${row('丢包率', `${t.loss.toFixed(2)} %`, t.loss > 6)}
      ${row('时延抖动', `${t.jitter.toFixed(1)} ms`, t.jitter > 25)}
      ${row('可用带宽', `${t.bw} kbps`, t.bw < 60)}
    </div>
    <div class="ins-group"><div class="ins-title">姿态</div>
      ${row('滚转 / 俯仰 / 偏航', `${t.roll.toFixed(2)}° / ${t.pitch.toFixed(2)}° / ${t.yaw.toFixed(2)}°`)}
      ${row('指向误差', `${t.point.toFixed(2)} °`, t.point > 1.5)}
      ${row('飞轮转速', `${t.wheel} rpm`, t.wheel > 4200)}
      ${row('太阳翼转角', `${(90 + t.yaw * 2).toFixed(1)} °`)}
    </div>
    ${t.attack ? `<div class="ins-note">异常来源：${t.attack} · 预定轨道虚线与偏离线为 ×${amp} 示意放大，遥测数值为实际量级</div>` : ''}
  `;
  $('ins-close').addEventListener('click', () => { state.selected = null; renderPanels(); });
}

/* 编号条：点击只查看物理状态 */
const legend = $('d-legend');
for (const s of SATS) {
  const el = document.createElement('div');
  el.className = 'd-leg';
  el.dataset.id = s.id;
  el.innerHTML = `<span class="sw" style="background:${s.color};color:${s.color}"></span>${String(s.id).padStart(2, '0')}`;
  el.addEventListener('click', () => { state.selected = state.selected === s.id ? null : s.id; renderPanels(); });
  legend.appendChild(el);
}

/* 点击 3D 卫星查看详情 */
const raycaster = new THREE.Raycaster();
const pointer = new THREE.Vector2();
canvas.addEventListener('click', (ev) => {
  const rect = canvas.getBoundingClientRect();
  pointer.x = ((ev.clientX - rect.left) / rect.width) * 2 - 1;
  pointer.y = -((ev.clientY - rect.top) / rect.height) * 2 + 1;
  raycaster.setFromCamera(pointer, camera);
  let best = null, bestD = 0.16;
  for (const [id, n] of nodes) {
    const v = n.pos.clone().project(camera);
    const d = Math.hypot((v.x - pointer.x) * rect.width / 2, (v.y - pointer.y) * rect.height / 2);
    if (d < bestD * rect.width && v.z < 1 && !occluded(n.pos)) { bestD = d / rect.width; best = id; }
  }
  if (best !== null) { state.selected = state.selected === best ? null : best; renderPanels(); }
});

/* ---------------- 主循环 ---------------- */
function resize() {
  const rect = canvas.getBoundingClientRect();
  const w = Math.max(1, Math.floor(rect.width));
  const h = Math.max(1, Math.floor(rect.height));
  renderer.setSize(w, h, false);
  camera.aspect = w / h;
  camera.updateProjectionMatrix();
}
new ResizeObserver(resize).observe(canvas);
resize();

let last = performance.now();
let autoTimer = 10;
let panelTimer = 0;
const proj = new THREE.Vector3();

function frame(now) {
  requestAnimationFrame(frame);
  const dt = Math.min(0.12, (now - last) / 1000);
  last = now;

  for (const [id, n] of nodes) {
    n.u += dt * n.spec.omega * SIM_SPEED;
    n.nominalPos.copy(orbitPos(n.spec, n.u));

    const a = n.anomaly;
    if (a) a.t += dt;
    if (n.transient) {
      n.transient.t += dt;
      if (n.transient.t >= n.transient.dur) n.transient = null;
    }
    if (a && a.devVis > 0) {
      const tang = n.nominalPos.clone().normalize().cross(new THREE.Vector3(0, 1, 0)).normalize();
      const radial = n.nominalPos.clone().normalize();
      n.pos.copy(n.nominalPos).addScaledVector(tang, a.devVis * 0.75).addScaledVector(radial, a.devVis * 0.55);
      n.ghost.visible = true;
      n.ghost.position.copy(n.nominalPos);
      n.ghost.lookAt(n.nominalPos.clone().multiplyScalar(2));
      n.devOrbit.visible = true;
      n.devLine.visible = true;
      n.devLine.geometry.setFromPoints([n.nominalPos, n.pos]);
    } else {
      n.pos.copy(n.nominalPos);
      n.ghost.visible = false; n.devOrbit.visible = false; n.devLine.visible = false;
    }

    n.tele = telemetryOf(n, now);
    n.root.position.copy(n.pos);
    n.root.lookAt(n.pos.clone().multiplyScalar(2));
    const att = n.tele.point * Math.PI / 180;
    n.model.rotation.set(att * 0.6, att * 0.5, att * 0.35);

    const v = proj.copy(n.pos).project(camera);
    const hide = v.z > 1 || occluded(n.pos);
    n.label.style.display = hide ? 'none' : '';
    if (!hide) {
      const rect = canvas.getBoundingClientRect();
      n.label.style.left = `${(v.x * 0.5 + 0.5) * rect.width}px`;
      n.label.style.top = `${(-v.y * 0.5 + 0.5) * rect.height - 34}px`;
      const st = n.tele.devKm > 0.05 ? `Δr ${n.tele.devKm.toFixed(2)}km` :
        n.tele.point > 1.5 ? `θ ${n.tele.point.toFixed(1)}°` :
        n.tele.loss > 8 ? `LOSS ${n.tele.loss.toFixed(0)}%` : 'NOMINAL';
      n.label.querySelector('.st').textContent = st;
    }
  }

  updateFx(dt, now);
  controls.update();
  renderer.render(scene, camera);

  autoTimer -= dt;
  if (autoTimer <= 0 && !state.busy) {
    fireAttack();
    const n = nodes.get(state.feed[0]?.src);
    if (n) n.attackingUntil = now + 1200;
    autoTimer = 10 + Math.random() * 4;
  }
  panelTimer += dt;
  if (panelTimer >= 0.25) { panelTimer = 0; renderPanels(); }
}

/* 初始状态与演示定帧 */
for (const [id, n] of nodes) {
  n.u = n.spec.u0;
  n.nominalPos.copy(orbitPos(n.spec, n.u));
  n.pos.copy(n.nominalPos);
  n.tele = telemetryOf(n, performance.now());
}
const inspectId = Number(new URLSearchParams(location.search).get('inspect'));
if (inspectId >= 1 && inspectId <= 7) state.selected = inspectId;
renderPanels();
if (INSTANT_DEMO) {
  autoTimer = 9999;
  const demoMethod = METHODS.find((m) => m.name === (demo === 'ddos' ? '上行 DDoS 洪泛' : '导航星历欺骗'));
  fireAttack(2, OWN_ID, demo === 'blocked', demoMethod);
  updateFx(0.002, performance.now());
  renderer.render(scene, camera);
} else {
  fireAttack(2, OWN_ID);
  autoTimer = 10;
}
requestAnimationFrame(frame);

window.__drill = { state, fireAttack, nodes, SATS };
