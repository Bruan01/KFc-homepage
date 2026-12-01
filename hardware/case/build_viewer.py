#!/usr/bin/env python3
"""生成自包含的离线 3D 查看器 viewer.html。

把 three.js、OrbitControls 与三个 STL（base64）全部内嵌进单个 HTML，
双击即可在浏览器里旋转/缩放查看，无需安装任何软件、无需联网。

用法：python3 build_viewer.py
输出：viewer.html
"""

import base64
import os
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
BUILD_STAMP = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

PARTS = [
    ("front_bezel.stl", "前面板", "#7aa6d8"),
    ("partition.stl", "绝缘隔板", "#57b894"),
    ("back_box.stl", "后壳", "#b9c4cf"),
]

with open(os.path.join(HERE, "three.min.js"), "r", encoding="utf-8") as f:
    THREE_JS = f.read()
with open(os.path.join(HERE, "OrbitControls.js"), "r", encoding="utf-8") as f:
    ORBIT_JS = f.read()


def b64(name):
    with open(os.path.join(HERE, name), "rb") as f:
        return base64.b64encode(f.read()).decode("ascii")


part_js = ",\n".join(
    '  {{ name: "{label}", color: "{color}", data: "{data}" }}'.format(
        label=label, color=color, data=b64(fname))
    for fname, label, color in PARTS
)

HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>KFlow Terminal 外壳 3D 预览</title>
<style>
  html, body { margin:0; padding:0; height:100%; overflow:hidden;
    font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
    background:#f4f6f9; color:#26313d; }
  #view { position:absolute; inset:0; }
  #panel { position:absolute; left:18px; top:18px; background:rgba(255,255,255,.94);
    border:1px solid #d8dee6; border-radius:10px; padding:14px 16px;
    box-shadow:0 6px 22px rgba(40,55,75,.12); max-width:290px; }
  #panel h1 { font-size:15px; margin:0 0 4px; }
  #panel p { font-size:12px; color:#6b7785; margin:0 0 10px; line-height:1.5; }
  .row { display:flex; align-items:center; gap:8px; margin:7px 0; font-size:12px; }
  .row label { flex:0 0 62px; color:#55616e; }
  input[type=range] { flex:1; }
  .chips { display:flex; gap:6px; flex-wrap:wrap; margin-top:8px; }
  button { font:inherit; font-size:11px; padding:5px 9px; border-radius:6px;
    border:1px solid #cbd4de; background:#fff; color:#3a4653; cursor:pointer; }
  button.on { background:#2f6db5; border-color:#2f6db5; color:#fff; }
  #hint { position:absolute; right:18px; bottom:16px; font-size:11px; color:#8a95a2; }
  #status { position:absolute; left:18px; bottom:16px; font-size:11px; color:#8a95a2; }
</style>
</head>
<body>
<div id="view"></div>
<div id="panel">
  <h1>KFlow Terminal 外壳</h1>
  <p>58 × 100 × 66.0 mm · 三个件可单独显示或拆解查看</p>
  <p id="build-stamp" style="font-size:10px;color:#2f6db5;font-weight:600">构建于 __STAMP__</p>
  <div class="chips" id="chips"></div>
  <div class="row"><label>拆解距离</label><input id="explode" type="range" min="0" max="90" value="32"></div>
  <div class="row"><label>自动旋转</label><input id="spin" type="checkbox"></div>
</div>
<div id="status"></div>
<div id="hint">左键旋转 · 滚轮缩放 · 右键平移</div>

<script>__THREE__</script>
<script>__ORBIT__</script>
<script>
var PARTS = [__PARTS__];

function parseSTL(b64) {
  var bin = atob(b64), len = bin.length;
  var buf = new ArrayBuffer(len), u8 = new Uint8Array(buf);
  for (var i = 0; i < len; i++) u8[i] = bin.charCodeAt(i);
  var dv = new DataView(buf);
  var n = dv.getUint32(80, true);
  var pos = new Float32Array(n * 9);
  var off = 84;
  for (var t = 0; t < n; t++) {
    for (var k = 0; k < 3; k++) {
      // 法线 3 float + 顶点 3 float，每三角 50 字节
      var base = off + t * 50 + 12;
      for (var c = 0; c < 3; c++)
        pos[t * 9 + k * 3 + c] = dv.getFloat32(base + k * 12 + c * 4, true);
    }
  }
  return pos;
}

var scene = new THREE.Scene();
scene.background = new THREE.Color(0xf4f6f9);
var camera = new THREE.PerspectiveCamera(42, innerWidth / innerHeight, 1, 5000);
camera.position.set(175, 145, -190);   // 从正面（开窗侧）斜看，雕刻文字正立可读
var renderer = new THREE.WebGLRenderer({ antialias: true });
renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
renderer.setSize(innerWidth, innerHeight);
document.getElementById('view').appendChild(renderer.domElement);

var controls = new THREE.OrbitControls(camera, renderer.domElement);
controls.enableDamping = true;
controls.dampingFactor = 0.08;
controls.target.set(31, 52, 34);

scene.add(new THREE.HemisphereLight(0xffffff, 0xd6dde6, 0.75));
var key = new THREE.DirectionalLight(0xffffff, 0.7);
key.position.set(60, 200, -180); scene.add(key);
var fill = new THREE.DirectionalLight(0xffffff, 0.3);
fill.position.set(-150, 60, 140); scene.add(fill);

var grid = new THREE.GridHelper(400, 40, 0xc4ccd6, 0xdde3ea);
grid.position.set(29, -1, 32); scene.add(grid);

var meshes = [];
PARTS.forEach(function (p, idx) {
  var geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(parseSTL(p.data), 3));
  geo.computeVertexNormals();
  var mat = new THREE.MeshPhongMaterial({
    color: p.color, shininess: 28, side: THREE.DoubleSide,
    transparent: true, opacity: idx === 1 ? 0.92 : 1.0
  });
  var mesh = new THREE.Mesh(geo, mat);
  mesh.userData.baseZ = 0;
  scene.add(mesh); meshes.push(mesh);
});

// 拆解方向：前面板往前(-Z)、隔板居中、后壳往后(+Z)
var dirs = [-1, 0, 1];
function applyExplode(v) {
  meshes.forEach(function (m, i) {
    m.position.z = dirs[i] * v;
  });
}

var chips = document.getElementById('chips');
var vis = [true, true, true];
PARTS.forEach(function (p, i) {
  var b = document.createElement('button');
  b.textContent = p.name; b.className = 'on';
  b.onclick = function () {
    vis[i] = !vis[i];
    meshes[i].visible = vis[i];
    b.className = vis[i] ? 'on' : '';
  };
  chips.appendChild(b);
});

var explodeEl = document.getElementById('explode');
explodeEl.oninput = function (e) { applyExplode(parseFloat(e.target.value)); };
applyExplode(parseFloat(explodeEl.value));   // 默认展开，一眼看清三个件
var spin = document.getElementById('spin');
document.getElementById('status').textContent =
  '三角形总数 ' + meshes.reduce(function (s, m) {
    return s + m.geometry.attributes.position.count / 3;
  }, 0).toLocaleString();

addEventListener('resize', function () {
  camera.aspect = innerWidth / innerHeight; camera.updateProjectionMatrix();
  renderer.setSize(innerWidth, innerHeight);
});

function animate() {
  requestAnimationFrame(animate);
  if (spin.checked) {
    var t = controls.target;
    camera.position.sub(t).applyAxisAngle(new THREE.Vector3(0, 1, 0), 0.004).add(t);
  }
  controls.update();
  renderer.render(scene, camera);
}
animate();
</script>
</body>
</html>
"""

HTML = (HTML.replace("__THREE__", THREE_JS)
            .replace("__ORBIT__", ORBIT_JS)
            .replace("__PARTS__", part_js)
            .replace("__STAMP__", BUILD_STAMP))

out = os.path.join(HERE, "viewer.html")
with open(out, "w", encoding="utf-8") as f:
    f.write(HTML)
print("已生成 %s (%.1f MB)" % (out, os.path.getsize(out) / 1048576.0))
