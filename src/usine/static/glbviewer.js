// 26/12 (the owner) : visionneuse 3D du Studio — 3 modes : complete (textures), fil de fer, argile (monochrome, impression 3D).
import * as THREE from 'three';
import { GLTFLoader } from '/static/vendor/loaders/GLTFLoader.js';
import { OrbitControls } from '/static/vendor/controls/OrbitControls.js';

const GlbViewer = (() => {
  let renderer = null, scene = null, camera = null, controls = null, canvas = null;
  let model = null, raf = 0;
  let mode = 'complete';
  const originals = new Map();
  const origGeo = new Map();
  const wireGeoms = new Map();
  const wireMat = new THREE.MeshBasicMaterial({ color: 0x9fd3ff, wireframe: true, transparent: true, opacity: 0.9 });
  const clayMat = new THREE.MeshStandardMaterial({ color: 0xd9d1c4, roughness: 0.88, metalness: 0.0 });

  function ensure() {
    if (renderer) return true;
    canvas = document.getElementById('glb-canvas');
    if (!canvas) return false;
    renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setClearColor(0x111316, 1);
    scene = new THREE.Scene();
    camera = new THREE.PerspectiveCamera(32, 1, 0.01, 1000);
    scene.add(new THREE.HemisphereLight(0xffffff, 0x3a3a44, 2.4));
    const d1 = new THREE.DirectionalLight(0xffffff, 2.4); d1.position.set(1.5, 2.5, 3); scene.add(d1);
    const d2 = new THREE.DirectionalLight(0xffffff, 1.1); d2.position.set(-2.5, 1.5, -2); scene.add(d2);
    controls = new OrbitControls(camera, canvas);
    controls.enableDamping = true; controls.dampingFactor = 0.08;
    controls.autoRotate = true; controls.autoRotateSpeed = 1.5;
    controls.addEventListener('start', () => { controls.autoRotate = false; });
    return true;
  }

  function resize() {
    if (!renderer || !canvas) return;
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (w < 2 || h < 2) return;
    const pr = renderer.getPixelRatio();
    if (canvas.width !== Math.round(w * pr) || canvas.height !== Math.round(h * pr)) renderer.setSize(w, h, false);
    const a = w / h;
    if (Math.abs(camera.aspect - a) > 1e-3) { camera.aspect = a; camera.updateProjectionMatrix(); }
  }

  // 26/12 : un maillage de 700 000 triangles dessine en fil de fer plein devient une silhouette pleine (aretes sous le pixel).
  // On echantillonne les triangles (~12 000) pour un fil de fer lisible, fait pour lire la structure.
  function wireGeometry(geometry) {
    if (wireGeoms.has(geometry)) return wireGeoms.get(geometry);
    const pos = geometry.attributes.position;
    const idx = geometry.index ? geometry.index.array : null;
    const triCount = Math.floor((idx ? idx.length : pos.count) / 3);
    const step = Math.max(1, Math.ceil(triCount / 12000));
    const out = [];
    const push = (i) => out.push(pos.getX(i), pos.getY(i), pos.getZ(i));
    for (let t = 0; t < triCount; t += step) {
      const a = idx ? idx[t * 3] : t * 3, b = idx ? idx[t * 3 + 1] : t * 3 + 1, c = idx ? idx[t * 3 + 2] : t * 3 + 2;
      push(a); push(b); push(b); push(c); push(c); push(a);
    }
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.Float32BufferAttribute(out, 3));
    wireGeoms.set(geometry, g);
    return g;
  }

  function applyMode() {
    if (model) model.traverse((o) => {
      if (!o.isMesh) return;
      const g0 = origGeo.get(o) || o.geometry;
      if (mode === 'wire') { o.geometry = wireGeometry(g0); o.material = wireMat; }
      else if (mode === 'clay') { o.geometry = g0; o.material = clayMat; }
      else { o.geometry = g0; o.material = originals.get(o) || o.material; }
    });
    document.querySelectorAll('[data-glb-mode]').forEach((b) => b.setAttribute('aria-pressed', String(b.getAttribute('data-glb-mode') === mode)));
  }

  function setMode(m) { if (m === 'complete' || m === 'wire' || m === 'clay') { mode = m; applyMode(); } }

  function tick() { raf = requestAnimationFrame(tick); if (!renderer) return; resize(); controls.update(); renderer.render(scene, camera); }
  function start() { if (!raf) raf = requestAnimationFrame(tick); }
  function stop() { if (raf) { cancelAnimationFrame(raf); raf = 0; } }

  function clear() {
    stop();
    if (model) {
      scene.remove(model);
      model.traverse((o) => { if (o.isMesh) { const g = origGeo.get(o); if (g && g.dispose) g.dispose(); } });
      model = null;
    }
    originals.clear();
    origGeo.clear();
    for (const g of wireGeoms.values()) { try { if (g.dispose) g.dispose(); } catch (e) {} }
    wireGeoms.clear();
    if (canvas) canvas.removeAttribute('data-loaded');
  }

  function load(url) {
    if (!ensure()) return;
    clear();
    const loader = new GLTFLoader();
    loader.load(url, (gltf) => {
      model = gltf.scene;
      model.traverse((o) => { if (o.isMesh) { originals.set(o, o.material); origGeo.set(o, o.geometry); } });
      scene.add(model);
      const box = new THREE.Box3().setFromObject(model);
      const size = box.getSize(new THREE.Vector3()), center = box.getCenter(new THREE.Vector3());
      const r = size.length() || 1;
      controls.target.copy(center);
      camera.near = Math.max(r / 200, 0.0001); camera.far = r * 100; camera.updateProjectionMatrix();
      resize();
      const tf = Math.tan((camera.fov * Math.PI / 180) / 2);
      const dist = Math.max(size.y / 2 / tf, size.x / 2 / (tf * camera.aspect)) * 1.22 + size.z / 2;
      camera.position.set(center.x + dist * 0.12, center.y + dist * 0.05, center.z + dist);
      controls.update();
      applyMode();
      canvas.dataset.loaded = '1';
      start();
    }, undefined, (e) => console.error('glb viewer:', e));
  }

  document.addEventListener('click', (e) => {
    const b = e.target && e.target.closest ? e.target.closest('[data-glb-mode]') : null;
    if (b) setMode(b.getAttribute('data-glb-mode'));
  });

  return { load, clear, setMode };
})();
window.GlbViewer = GlbViewer;
