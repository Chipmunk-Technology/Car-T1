import * as THREE from "/vendor/three.module.js";

const view = document.getElementById("lane-view");
const canvas = document.getElementById("lane-canvas");
if (view && canvas) {
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: false, preserveDrawingBuffer: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setClearColor(0x1b2330, 1);
  renderer.outputColorSpace = THREE.SRGBColorSpace;

  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x1b2330);
  scene.fog = new THREE.Fog(0x1b2330, 28, 72);

  // Low, looking down the lane. The two edges and the center line meet at one point.
  const camera = new THREE.PerspectiveCamera(78, 1, 0.1, 140);
  camera.position.set(0, 1.35, 0.35);
  camera.lookAt(0, -3.7, -8.7);

  scene.add(new THREE.AmbientLight(0x9aabbf, 0.32));
  const sun = new THREE.DirectionalLight(0xe7eef8, 0.62);
  sun.position.set(2, 6, 4);
  scene.add(sun);
  scene.add(new THREE.HemisphereLight(0x243044, 0x14110e, 0.28));

  const road = new THREE.Mesh(
    new THREE.PlaneGeometry(14, 90),
    new THREE.MeshStandardMaterial({ color: 0x4c5668, roughness: 0.92, metalness: 0.02 }),
  );
  road.rotation.x = -Math.PI / 2;
  road.position.z = -36;
  scene.add(road);

  const edgeMat = new THREE.MeshStandardMaterial({ color: 0xc5ccd6, roughness: 0.5, emissive: 0x6d7684, emissiveIntensity: 0.35 });
  [-1.7, 1.7].forEach((x) => {
    const edge = new THREE.Mesh(new THREE.BoxGeometry(0.06, 0.012, 78), edgeMat);
    edge.position.set(x, 0.015, -32);
    scene.add(edge);
  });

  const dashGeo = new THREE.PlaneGeometry(0.09, 1.05);
  dashGeo.rotateX(-Math.PI / 2);
  const dashMat = new THREE.MeshStandardMaterial({
    color: 0xd5dbe4, roughness: 0.55, emissive: 0x8d97a6, emissiveIntensity: 0.18,
  });
  const dashes = new THREE.Group();
  const dashSpan = 2.4;
  const dashCount = 28;
  for (let i = 0; i < dashCount; i += 1) {
    const dash = new THREE.Mesh(dashGeo, dashMat);
    dash.position.set(0, 0.03, 1.2 - i * dashSpan);
    dashes.add(dash);
  }
  scene.add(dashes);

  const poolCanvas = document.createElement("canvas");
  poolCanvas.width = 256;
  poolCanvas.height = 512;
  const poolDraw = poolCanvas.getContext("2d");
  const poolGrad = poolDraw.createRadialGradient(128, 430, 6, 128, 360, 230);
  poolGrad.addColorStop(0, "rgba(255, 244, 210, 0.72)");
  poolGrad.addColorStop(0.3, "rgba(255, 206, 120, 0.32)");
  poolGrad.addColorStop(0.7, "rgba(255, 180, 70, 0.08)");
  poolGrad.addColorStop(1, "rgba(255, 170, 40, 0)");
  poolDraw.fillStyle = poolGrad;
  poolDraw.fillRect(0, 0, 256, 512);
  const poolMap = new THREE.CanvasTexture(poolCanvas);
  poolMap.colorSpace = THREE.SRGBColorSpace;
  const poolMat = new THREE.MeshBasicMaterial({
    map: poolMap,
    transparent: true,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
    opacity: 0,
  });
  const pool = new THREE.Mesh(new THREE.PlaneGeometry(3.1, 4.6), poolMat);
  pool.rotation.x = -Math.PI / 2;
  pool.position.set(0, 0.04, -3.2);
  pool.visible = false;
  scene.add(pool);

  const car = new THREE.Group();
  const paint = new THREE.MeshStandardMaterial({ color: 0xf26a1d, roughness: 0.4, metalness: 0.16 });
  const roofMat = new THREE.MeshStandardMaterial({ color: 0xf7f8fb, roughness: 0.35, metalness: 0.08 });
  const dark = new THREE.MeshStandardMaterial({ color: 0x1c2128, roughness: 0.4, metalness: 0.4 });
  const glass = new THREE.MeshStandardMaterial({
    color: 0x9ec9e0, roughness: 0.12, metalness: 0.5, transparent: true, opacity: 0.7,
  });
  const body = new THREE.Mesh(new THREE.BoxGeometry(1.05, 0.36, 1.95), paint);
  body.position.y = 0.36;
  const roof = new THREE.Mesh(new THREE.BoxGeometry(0.78, 0.1, 1.05), roofMat);
  roof.position.set(0, 0.58, -0.02);
  const cabin = new THREE.Mesh(new THREE.BoxGeometry(0.7, 0.28, 0.82), glass);
  cabin.position.set(0, 0.74, -0.05);
  const pod = new THREE.Mesh(new THREE.CylinderGeometry(0.13, 0.15, 0.1, 20), dark);
  pod.position.set(0, 0.7, -0.02);
  const lens = new THREE.Mesh(
    new THREE.CylinderGeometry(0.05, 0.05, 0.04, 16),
    new THREE.MeshStandardMaterial({ color: 0x111111, roughness: 0.2, metalness: 0.6 }),
  );
  lens.rotation.x = Math.PI / 2;
  lens.position.set(0, 0.7, -0.16);
  const antenna = new THREE.Mesh(new THREE.BoxGeometry(0.02, 0.22, 0.02), dark);
  antenna.position.set(0, 0.82, 0.42);
  const headMat = new THREE.MeshStandardMaterial({ color: 0x5c5348, emissive: 0x000000, emissiveIntensity: 0 });
  const headGeo = new THREE.BoxGeometry(0.16, 0.08, 0.05);
  const leftHead = new THREE.Mesh(headGeo, headMat);
  const rightHead = new THREE.Mesh(headGeo, headMat);
  leftHead.position.set(-0.32, 0.4, -0.98);
  rightHead.position.set(0.32, 0.4, -0.98);
  const tailMat = new THREE.MeshStandardMaterial({ color: 0x7a3030, emissive: 0x3a1010, emissiveIntensity: 0.4 });
  const tailGeo = new THREE.BoxGeometry(0.2, 0.07, 0.04);
  const leftTail = new THREE.Mesh(tailGeo, tailMat);
  const rightTail = new THREE.Mesh(tailGeo, tailMat);
  leftTail.position.set(-0.28, 0.4, 0.98);
  rightTail.position.set(0.28, 0.4, 0.98);
  const nose = new THREE.PointLight(0xffe2a8, 0, 4.5, 2);
  nose.position.set(0, 0.48, -0.85);
  car.add(nose);
  const beams = [-0.32, 0.32].map((x) => {
    const spot = new THREE.SpotLight(0xfff1c2, 0, 14, 0.55, 0.45, 1.1);
    spot.position.set(x, 0.46, -1.05);
    const target = new THREE.Object3D();
    target.position.set(x * 0.7, 0.02, -7);
    car.add(target);
    spot.target = target;
    car.add(spot);
    return spot;
  });
  const wheelMat = new THREE.MeshStandardMaterial({ color: 0x111111, roughness: 0.85 });
  const wheelGeo = new THREE.CylinderGeometry(0.16, 0.16, 0.12, 18);
  wheelGeo.rotateZ(Math.PI / 2);
  [[-0.56, 0.16, 0.55], [0.56, 0.16, 0.55], [-0.56, 0.16, -0.55], [0.56, 0.16, -0.55]].forEach(([x, y, z]) => {
    const mesh = new THREE.Mesh(wheelGeo, wheelMat);
    mesh.position.set(x, y, z);
    car.add(mesh);
  });
  car.add(body, roof, cabin, pod, lens, antenna, leftHead, rightHead, leftTail, rightTail);
  car.position.set(0, 0, -2.15);
  car.scale.setScalar(0.72);
  scene.add(car);

  const blockMat = new THREE.MeshStandardMaterial({ color: 0xc5ceda, roughness: 0.38, metalness: 0.22 });
  const blockGeo = new THREE.BoxGeometry(0.72, 0.62, 0.72);
  const blocks = Array.from({ length: 8 }, () => {
    const mesh = new THREE.Mesh(blockGeo, blockMat);
    mesh.visible = false;
    scene.add(mesh);
    return mesh;
  });

  let driveSpeed = 0;
  let driveSteer = 0;

  function resize() {
    const width = view.clientWidth || 1;
    const height = view.clientHeight || 1;
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
    renderer.setSize(width, height, false);
  }

  function setBlocks(items) {
    blockTravel = 0;
    blocks.forEach((mesh, index) => {
      const item = items[index];
      if (!item) {
        blockHomes[index] = null;
        mesh.visible = false;
        return;
      }
      const closeness = (item.row + 0.5) / item.rows;
      const lateral = (item.x - 0.5) * 2.5;
      const ahead = 2.4 + (1 - closeness) * 11;
      const scale = 0.38 + closeness * 0.7;
      blockHomes[index] = {
        x: lateral,
        y: scale * 0.31,
        z: -ahead,
        sx: scale,
        sy: scale * 0.85,
        sz: scale,
      };
    });
    placeBlocks();
  }

  function placeBlocks() {
    const moving = Math.abs(driveSpeed) > 0.05;
    blocks.forEach((mesh, index) => {
      const home = blockHomes[index];
      if (!home || !moving) {
        mesh.visible = false;
        return;
      }
      const z = home.z + blockTravel;
      if (z > -1.1) {
        mesh.visible = false;
        return;
      }
      mesh.visible = true;
      mesh.position.set(home.x, home.y, z);
      mesh.scale.set(home.sx, home.sy, home.sz);
    });
  }

  const blockHomes = [];
  let blockTravel = 0;

  function setDrive(steer, speed) {
    driveSteer = steer;
    driveSpeed = speed;
    // Steering turns the wheel around this view. The lane itself stays straight.
    car.rotation.y = 0;
    car.position.x = 0;
  }

  function setLights(on) {
    headMat.emissive.set(on ? 0xfff6d2 : 0x000000);
    headMat.emissiveIntensity = on ? 5 : 0;
    headMat.color.set(on ? 0xfff8e4 : 0x5c5348);
    tailMat.emissiveIntensity = on ? 1.5 : 0.35;
    nose.intensity = on ? 2.4 : 0;
    beams.forEach((spot) => { spot.intensity = on ? 5 : 0; });
    pool.visible = Boolean(on);
    poolMat.opacity = on ? 1 : 0;
  }

  new ResizeObserver(resize).observe(view);
  resize();

  function frame() {
    if (Math.abs(driveSpeed) > 0.05) {
      const step = driveSpeed * 0.02;
      blockTravel += step;
      dashes.children.forEach((dash) => {
        dash.position.z += step;
        const span = dashCount * dashSpan;
        if (dash.position.z > 2) dash.position.z -= span;
        if (dash.position.z < 2 - span) dash.position.z += span;
      });
      placeBlocks();
    }
    renderer.render(scene, camera);
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);

  window.laneScene = { setBlocks, setDrive, setLights };
}
