import * as THREE from "/vendor/three.module.js";

const view = document.getElementById("lane-view");
const canvas = document.getElementById("lane-canvas");
if (view && canvas) {
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: false });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setClearColor(0x05060a, 1);
  renderer.outputColorSpace = THREE.SRGBColorSpace;

  const scene = new THREE.Scene();
  scene.fog = new THREE.Fog(0x05060a, 9, 24);

  const camera = new THREE.PerspectiveCamera(38, 1, 0.1, 60);
  camera.position.set(0, 2.15, 3.55);
  camera.lookAt(0, 0.32, -8);

  scene.add(new THREE.AmbientLight(0xb7c3d6, 0.42));
  const sun = new THREE.DirectionalLight(0xffffff, 1.35);
  sun.position.set(3, 8, 6);
  scene.add(sun);
  const fill = new THREE.HemisphereLight(0x243044, 0x1a140e, 0.45);
  scene.add(fill);

  const road = new THREE.Mesh(
    new THREE.PlaneGeometry(8, 46),
    new THREE.MeshStandardMaterial({ color: 0x10141b, roughness: 0.96, metalness: 0.02 }),
  );
  road.rotation.x = -Math.PI / 2;
  road.position.z = -16;
  scene.add(road);

  const edgeMat = new THREE.MeshStandardMaterial({ color: 0x3a4150, roughness: 0.8 });
  [-1.55, 1.55].forEach((x) => {
    const edge = new THREE.Mesh(new THREE.BoxGeometry(0.04, 0.01, 40), edgeMat);
    edge.position.set(x, 0.01, -16);
    scene.add(edge);
  });

  const dashGeo = new THREE.PlaneGeometry(0.08, 0.85);
  dashGeo.rotateX(-Math.PI / 2);
  const dashMat = new THREE.MeshStandardMaterial({
    color: 0xdfe6f0, roughness: 0.35, emissive: 0x9eb0c8, emissiveIntensity: 0.45,
  });
  const dashes = new THREE.Group();
  const dashSpan = 1.55;
  const dashCount = 26;
  [-0.55, 0, 0.55].forEach((x) => {
    for (let i = 0; i < dashCount; i += 1) {
      const dash = new THREE.Mesh(dashGeo, dashMat);
      dash.position.set(x, 0.02, 1.2 - i * dashSpan);
      dashes.add(dash);
    }
  });
  scene.add(dashes);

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
  const beams = [-0.32, 0.32].map((x) => {
    const spot = new THREE.SpotLight(0xfff1c2, 0, 9, 0.45, 0.35, 1.2);
    spot.position.set(x, 0.42, -1);
    const target = new THREE.Object3D();
    target.position.set(x, 0.05, -6);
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
  car.position.set(0, 0, 1.15);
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
    blocks.forEach((mesh, index) => {
      const item = items[index];
      if (!item) {
        mesh.visible = false;
        return;
      }
      const closeness = (item.row + 0.5) / item.rows;
      const lateral = (item.x - 0.5) * 2.5;
      const ahead = 2.4 + (1 - closeness) * 11;
      const scale = 0.38 + closeness * 0.7;
      mesh.visible = true;
      mesh.position.set(lateral, scale * 0.31, -ahead);
      mesh.scale.set(scale, scale * 0.85, scale);
    });
  }

  function setDrive(steer, speed) {
    driveSteer = steer;
    driveSpeed = speed;
    car.rotation.y = -steer * 0.22;
    car.position.x = 0;
  }

  function setLights(on) {
    headMat.emissive.set(on ? 0xffe08a : 0x000000);
    headMat.emissiveIntensity = on ? 2.4 : 0;
    headMat.color.set(on ? 0xfff4cf : 0x5c5348);
    tailMat.emissiveIntensity = on ? 1.1 : 0.35;
    beams.forEach((spot) => { spot.intensity = on ? 6 : 0; });
  }

  new ResizeObserver(resize).observe(view);
  resize();

  function frame() {
    const step = Math.max(driveSpeed, 0.15) * 0.012;
    dashes.children.forEach((dash) => {
      dash.position.z += step;
      if (dash.position.z > 2) dash.position.z -= dashCount * dashSpan;
    });
    renderer.render(scene, camera);
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);

  window.laneScene = { setBlocks, setDrive, setLights };
}
