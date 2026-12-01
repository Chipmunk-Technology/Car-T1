const $ = (id) => document.getElementById(id);

const ui = {
  stick: $("stick"),
  knob: $("knob"),
  estop: $("estop"),
  reset: $("reset-stop"),
  connect: $("connect"),
  disconnect: $("disconnect"),
  reason: $("reason"),
  video: $("video"),
  veil: $("veil"),
  veilTitle: $("veil-title"),
  veilCopy: $("veil-copy"),
  stage: $("stage"),
  speed: $("hud-speed"),
  steerRead: $("steer-read"),
  throttleRead: $("throttle-read"),
  steerBar: $("steer-bar"),
  throttleBar: $("throttle-bar"),
  pillLink: $("pill-link"),
  pillVideo: $("pill-video"),
  pillGear: $("pill-gear"),
  packets: $("tel-packets"),
  frames: $("tel-frames"),
  rtsp: $("tel-rtsp"),
  snap: $("snap"),
  record: $("record"),
  media: $("media-note"),
  rec: $("rec-dot"),
  toast: $("toast"),
};

const drive = {
  gear: 1,
  mode: "N",
  estop: false,
  lights: false,
  paused: false,
  pointer: false,
  stickX: 0,
  stickY: 0,
  keys: new Set(),
};

const GEAR_SPEED = { 1: 1.7, 2: 2.5, 3: 3.0 };
let speedUnit = "km/h";
let videoOn = false;
let lastFrames = -1;
let lastFrameAt = 0;
let located = false;
let toastTimer = 0;

function toast(text) {
  ui.toast.hidden = false;
  ui.toast.textContent = text;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { ui.toast.hidden = true; }, 3200);
}

let roadNoteTimer = 0;
let roadHideTimer = 0;

function showRoadNote(text) {
  const note = $("road-note");
  if (!note || !text) return;
  window.clearTimeout(roadNoteTimer);
  window.clearTimeout(roadHideTimer);
  note.hidden = false;
  note.textContent = text;
  note.classList.remove("is-in");
  void note.offsetWidth;
  note.classList.add("is-in");
  roadNoteTimer = window.setTimeout(() => {
    note.classList.remove("is-in");
    roadHideTimer = window.setTimeout(() => {
      if (!note.classList.contains("is-in")) note.hidden = true;
    }, 500);
  }, 5000);
}

function setGear(gear) {
  const changed = drive.gear !== gear;
  drive.gear = gear;
  document.querySelectorAll(".gear").forEach((button) => {
    button.classList.toggle("is-on", Number(button.dataset.gear) === gear);
  });
  const names = { 1: "Slow", 2: "Cruise", 3: "Fast" };
  ui.pillGear.textContent = `${names[gear]} · ${GEAR_SPEED[gear].toFixed(1)} ${speedUnit}`;
  const modeLabel = $("ws-mode");
  if (modeLabel) modeLabel.textContent = names[gear].toUpperCase();
  const fsMode = $("fs-mode");
  if (fsMode) fsMode.textContent = names[gear].toUpperCase();
  const limitLabel = $("ws-limit");
  if (limitLabel) limitLabel.textContent = GEAR_SPEED[gear].toFixed(1);
  $("limit-read").textContent = GEAR_SPEED[gear].toFixed(1);
  $("tile-limit").textContent = GEAR_SPEED[gear].toFixed(1);
  if (focusId === "speed") paintFocus();
  if (changed) showRoadNote({ 1: "Slow", 2: "Cruise", 3: "Fast" }[gear]);
}

function setMode(mode) {
  const changed = drive.mode !== mode;
  drive.mode = mode;
  drive.estop = mode === "P";
  document.body.classList.toggle("is-stopped", drive.estop);
  ui.estop.textContent = drive.estop ? "Stopped" : "Stop car";
  ui.reset.hidden = !drive.estop;
  document.querySelectorAll("#prnd [data-mode]").forEach((button) => {
    button.classList.toggle("is-on", button.dataset.mode === mode);
  });
  markKey("Space", mode === "P");
  const gearMark = $("ws-gear");
  if (gearMark) gearMark.textContent = mode;
  document.querySelectorAll(".cluster-gears [data-mode], .fs-gears [data-mode]").forEach((mark) => {
    mark.classList.toggle("is-on", mark.dataset.mode === mode);
  });
  if (changed) showRoadNote({ P: "P Park", R: "R Reverse", N: "N Neutral", D: "D Drive" }[mode]);
}

function setEstop(on) {
  if (on) setMode("P");
  else if (drive.mode === "P" || drive.mode === "N") setMode("D");
}

function rawCommand() {
  if (drive.keys.size) return keyAxes();
  const pad = gamepadCommand();
  if (pad) return pad;
  return { steer: drive.stickX, throttle: drive.stickY };
}

function keyAxes() {
  let steer = 0;
  let throttle = 0;
  const keys = drive.keys;
  if (keys.has("KeyA") || keys.has("ArrowLeft")) steer -= 1;
  if (keys.has("KeyD") || keys.has("ArrowRight")) steer += 1;
  if (keys.has("KeyW") || keys.has("ArrowUp")) throttle += 1;
  if (keys.has("KeyS") || keys.has("ArrowDown")) throttle -= 1;
  return { steer, throttle };
}

const voiceHold = { until: 0, steer: 0, throttle: 0 };

function stickCommand() {
  if (performance.now() < voiceHold.until) return { steer: voiceHold.steer, throttle: voiceHold.throttle };
  if (pxnLive && !drive.keys.size) {
    return { steer: hardware.steer, throttle: 0 };
  }
  const raw = rawCommand();
  if (raw.throttle > 0.06 && (drive.mode === "P" || drive.mode === "N")) setMode("D");
  const steer = raw.steer;
  if (drive.mode === "P" || drive.mode === "N") return { steer, throttle: 0 };
  const going = Math.max(0, raw.throttle);
  if (drive.mode === "R") return { steer, throttle: going ? -going : 0 };
  return { steer, throttle: going };
}

const padShift = { down: new Set(), last: 0 };

function padButton(pad, index) {
  const button = pad.buttons[index];
  if (!button) return 0;
  return button.value || (button.pressed ? 1 : 0);
}

function softenAxis(value) {
  const zone = 0.04;
  if (Math.abs(value) <= zone) return 0;
  const sign = Math.sign(value);
  return sign * (Math.abs(value) - zone) / (1 - zone);
}

function cycleSpeed() {
  const now = performance.now();
  if (now - padShift.last < 280) return;
  padShift.last = now;
  const order = [1, 2, 3];
  const index = Math.max(0, order.indexOf(drive.gear));
  setGear(order[(index + 1) % order.length]);
}

function readShifter(pad) {
  const shifter = [4, 5, 12, 13];
  for (let index = 16; index < pad.buttons.length; index += 1) shifter.push(index);
  for (const index of shifter) {
    const pressed = padButton(pad, index) > 0.5;
    if (pressed && !padShift.down.has(index)) cycleSpeed();
    if (pressed) padShift.down.add(index);
    else padShift.down.delete(index);
  }
}

const hardware = { present: false, steer: 0, throttle: 0 };
const pedalRest = { key: "", axes: [], samples: 0 };

function activePad() {
  const pads = navigator.getGamepads ? navigator.getGamepads() : [];
  let chosen = null;
  let best = -1;
  for (const item of pads) {
    if (!item || item.connected === false) continue;
    const id = String(item.id || "").toLowerCase();
    let score = (item.axes && item.axes.length) || 0;
    if (item.mapping === "standard") score += 5;
    if (id.includes("0079") || id.includes("189c") || id.includes("pxn") || id.includes("xbox") || id.includes("controller")) {
      score += 30;
    }
    if (score > best) {
      best = score;
      chosen = item;
    }
  }
  return chosen;
}

function rememberPedalRest(pad) {
  const key = `${pad.index}:${pad.id}`;
  if (pedalRest.key !== key) {
    pedalRest.key = key;
    pedalRest.axes = Array.from(pad.axes, (value) => Number(value) || 0);
    pedalRest.samples = 1;
    return false;
  }
  if (pedalRest.samples >= 20) return true;
  pad.axes.forEach((value, index) => {
    pedalRest.axes[index] = pedalRest.axes[index] * 0.8 + (Number(value) || 0) * 0.2;
  });
  pedalRest.samples += 1;
  return false;
}

function pressedFromRest(value, origin) {
  const toward = origin > 0.35 ? -1 : 1;
  const span = toward - origin;
  if (Math.abs(span) < 0.3) return 0;
  return Math.max(0, Math.min(1, (Number(value) - origin) / span));
}

function sampleHardware() {
  if (pxnLive) return;
  const pad = activePad();
  if (!pad) {
    hardware.present = false;
    hardware.steer = 0;
    hardware.throttle = 0;
    return;
  }
  hardware.present = true;
  readShifter(pad);
  if (padButton(pad, 1) > 0.5) setEstop(true);
  hardware.steer = softenAxis(Number(pad.axes[0]) || 0);
  let gas = padButton(pad, 7);
  let brake = padButton(pad, 6);
  if (rememberPedalRest(pad)) {
    const pedalAxes = [];
    for (let index = 1; index < pad.axes.length; index += 1) {
      if (Math.abs(pedalRest.axes[index] || 0) > 0.45) pedalAxes.push(index);
    }
    if (pedalAxes[0] != null) {
      gas = Math.max(gas, pressedFromRest(pad.axes[pedalAxes[0]], pedalRest.axes[pedalAxes[0]]));
    }
    if (pedalAxes[1] != null) {
      brake = Math.max(brake, pressedFromRest(pad.axes[pedalAxes[1]], pedalRest.axes[pedalAxes[1]]));
    }
  }
  const throttle = brake > gas ? -brake : gas;
  hardware.throttle = Math.max(-1, Math.min(1, throttle));
}

function levelRoad(steer) {
  const road = $("lane-view");
  if (!road) return;
  // The road lives inside the wheel. Undo that spin so the lane stays upright.
  road.style.transform = `translate(-50%, -50%) rotate(${-steer * 90}deg)`;
}

function paintWheel(steer) {
  const wheel = $("wheel");
  if (!wheel) return;
  levelRoad(steer);
  if (wheelDrag && !hardware.present) return;
  wheel.style.transformOrigin = "center center";
  wheel.style.transform = `translateX(-50%) rotate(${steer * 90}deg)`;
}

function gamepadCommand() {
  if (!hardware.present) return null;
  return { steer: hardware.steer, throttle: hardware.throttle };
}

function watchHardware() {
  sampleHardware();
  if (hardware.present) paintWheel(hardware.steer);
  requestAnimationFrame(watchHardware);
}
requestAnimationFrame(watchHardware);
window.addEventListener("gamepadconnected", () => sampleHardware());

let stickDir = 1;

function easedStickY() {
  if (dialShown < 0.02) return 0;
  return stickDir * Math.min(1, dialShown / 3);
}

function paintStick(x, y) {
  const sx = x == null ? (hardware.present ? hardware.steer : drive.stickX) : x;
  const sy = y == null ? easedStickY() : y;
  const size = ui.stick.clientWidth || 210;
  const knob = ui.knob.offsetWidth || 64;
  const travel = (size - knob) / 2;
  const origin = (size - knob) / 2;
  ui.knob.style.left = `${origin + sx * travel}px`;
  ui.knob.style.top = `${origin - sy * travel}px`;
  paintWheel(sx);
}

function commandedSpeed(throttle) {
  if (drive.estop || Math.abs(throttle) < 0.06) return 0;
  return Math.min(1, Math.abs(throttle)) * GEAR_SPEED[drive.gear];
}

function paintMeters(steer, throttle) {
  liveTarget = commandedSpeed(throttle);
  ui.steerRead.textContent = `${steer >= 0 ? "Right" : "Left"} ${Math.round(Math.abs(steer) * 100)}`;
  ui.throttleRead.textContent = `${throttle >= 0 ? "Forward" : "Back"} ${Math.round(Math.abs(throttle) * 100)}`;
  ui.steerBar.style.width = `${Math.round(Math.abs(steer) * 100)}%`;
  ui.throttleBar.style.width = `${Math.round(Math.abs(throttle) * 100)}%`;
  $("tile-steer").textContent = Math.abs(steer) < 0.08 ? "Center" : steer > 0 ? "Right" : "Left";
  document.querySelectorAll("#prnd [data-mode]").forEach((button) => {
    button.classList.toggle("is-on", button.dataset.mode === drive.mode);
  });
  const shownSteer = hardware.present ? hardware.steer : steer;
  const art = $("car-art");
  art.style.transform = `translateY(${(-throttle) * 36}px) rotate(${shownSteer * 18}deg)`;
  paintWheel(shownSteer);
  if (Math.abs(throttle) >= 0.06) stickDir = Math.sign(throttle);
  paintStick(shownSteer);
  const roadSpeed = drive.estop || Math.abs(throttle) < 0.06 ? 0 : Math.sign(throttle) * liveShown;
  if (window.laneScene) window.laneScene.setDrive(shownSteer, roadSpeed);
  art.classList.toggle("lights-on", drive.lights);
  art.classList.toggle("reversing", throttle < -0.05);
  art.classList.toggle("braking", drive.mode === "P" || throttle === 0 && drive.keys.has("KeyS"));
}

let pxnLive = false;
let seenRtClicks = 0;
let rtArm = 0;
let shotSerial = 0;
let lastSavedFile = null;

function noteRtClicks(count) {
  count = Number(count) || 0;
  if (count < seenRtClicks) seenRtClicks = count;
  const added = Math.min(3, count - seenRtClicks);
  seenRtClicks = count;
  for (let i = 0; i < added; i += 1) rtPress();
}

const recItems = ["rec", "pause", "play"];
const recDock = { open: false, index: 0, ltArm: 0 };
const seenPad = { lt: 0, left: 0, right: 0, up: 0, down: 0, lb: 0, rb: 0, start: 0 };
const focusTargets = [
  { id: "prnd", el: () => document.querySelector(".cluster-gears") },
  { id: "camera", el: () => $("cluster-camera") },
  { id: "lights", el: () => $("cluster-light") },
  { id: "smart", el: () => $("ws-smart") },
  { id: "connect", el: () => document.querySelector(".connect-actions") },
  { id: "unit", el: () => document.querySelector(".unit-toggle") },
  { id: "speed", el: () => document.querySelector(`.gear[data-gear="${drive.gear}"]`) },
];
let focusId = null;
let connectPick = "connect";
let cameraHeldOff = false;
const pillChoice = { camera: false, lights: false, smart: false };

function consumePresses(count, seen, fire) {
  count = Number(count) || 0;
  if (count < seen) seen = count;
  const added = Math.min(8, count - seen);
  for (let i = 0; i < added; i += 1) {
    try {
      fire();
    } catch (_error) {
      // One failed action must not block L1 or the direction pad after it.
    }
  }
  return count;
}

function targetEnabled(element) {
  if (!element || element.hidden || element.disabled) return false;
  if (element.closest("[hidden]")) return false;
  const style = getComputedStyle(element);
  if (style.display === "none" || style.visibility === "hidden") return false;
  if (Number.parseFloat(style.opacity) < 0.6) return false;
  return true;
}

function connectionButton() {
  return connectPick === "disconnect" ? $("disconnect") : $("connect");
}

function paintFocus() {
  document.querySelectorAll(".is-focus").forEach((element) => element.classList.remove("is-focus"));
  if (focusId === "connect") {
    const button = connectionButton();
    if (button) button.classList.add("is-focus");
    return;
  }
  const target = focusTargets.find((item) => item.id === focusId);
  const element = target && target.el();
  if (element && targetEnabled(element)) element.classList.add("is-focus");
  else focusId = null;
}

function moveFocus(step) {
  const enabled = focusTargets.filter((item) => targetEnabled(item.el()));
  if (!enabled.length) return;
  const index = enabled.findIndex((item) => item.id === focusId);
  const start = index < 0 ? (step > 0 ? -1 : 0) : index;
  focusId = enabled[(start + step + enabled.length) % enabled.length].id;
  paintFocus();
}

function focusNext() {
  moveFocus(1);
}

function focusPrevious() {
  moveFocus(-1);
}

function nudgeDriveMode(delta) {
  const order = ["P", "R", "N", "D"];
  const index = Math.max(0, order.indexOf(drive.mode));
  setMode(order[(index + delta + order.length) % order.length]);
}

function nudgeFocus(dx, dy) {
  if (pillChoice.camera) {
    if (!recDock.open) openRecPad();
    const direction = dx !== 0 ? dx : dy;
    if (direction) moveRecPad(direction);
    return;
  }
  const delta = dx !== 0 ? dx : dy;
  if (!focusId || focusId === "prnd") {
    if (delta) nudgeDriveMode(delta);
    return;
  }
  if (focusId === "connect") {
    connectPick = delta < 0 ? "connect" : "disconnect";
    paintFocus();
    return;
  }
  if (focusId === "unit") {
    chooseSpeedUnit(delta < 0 ? "m/m" : "km/h");
    return;
  }
  if (focusId === "speed") {
    const next = ((drive.gear - 1 + delta) % 3 + 3) % 3 + 1;
    setGear(next);
    return;
  }
  if (focusId === "lights") {
    choosePill("lights");
    return;
  }
  if (focusId === "smart") {
    choosePill("smart");
    return;
  }
  if (focusId === "camera") choosePill("camera");
}

function paintChoicePills() {
  const camera = $("cluster-camera");
  if (camera) {
    camera.textContent = pillChoice.camera ? "鏡頭 On" : "鏡頭 Off";
    camera.classList.toggle("is-on", pillChoice.camera);
  }
  const fsCamera = $("fs-camera");
  if (fsCamera) fsCamera.textContent = pillChoice.camera ? "鏡頭 On" : "鏡頭 Off";
  const lightLabel = pillChoice.lights ? "Lights on" : "Lights off";
  ["cluster-light", "lights", "fs-light"].forEach((id) => {
    const element = $(id);
    if (!element) return;
    element.textContent = lightLabel;
    element.classList.toggle("is-on", pillChoice.lights);
  });
  const smart = $("ws-smart");
  if (smart) {
    smart.textContent = pillChoice.smart ? "Smart Mode on" : "Smart Mode";
    smart.classList.toggle("is-on", pillChoice.smart);
  }
  const fsSmart = $("fs-smart");
  if (fsSmart) {
    fsSmart.textContent = pillChoice.smart ? "Smart on" : "Smart Mode";
    fsSmart.classList.toggle("is-on", pillChoice.smart);
  }
  const art = $("car-art");
  if (art) art.classList.toggle("lights-on", pillChoice.lights);
  if (window.laneScene) window.laneScene.setLights(pillChoice.lights);
}

function choosePill(name) {
  pillChoice[name] = !pillChoice[name];
  if (name === "lights") {
    drive.lights = pillChoice.lights;
    post("/api/lights", { on: drive.lights }).catch(() => {});
  }
  if (name === "smart") post("/api/smart", { on: pillChoice.smart }).catch(() => {});
  if (name === "camera") {
    cameraHeldOff = !pillChoice.camera;
    if (pillChoice.camera) {
      showCameraPreview();
      openRecPad();
    } else {
      closeRecPad();
      hideCameraPreview();
      ui.snap.disabled = true;
      ui.record.disabled = !drive.recording;
      const panelSnap = $("panel-snap");
      const panelRecord = $("panel-record");
      if (panelSnap) panelSnap.disabled = true;
      if (panelRecord) panelRecord.disabled = !drive.recording;
    }
  }
  paintChoicePills();
  const spoken = {
    camera: pillChoice.camera ? "Camera on" : "Camera off",
    lights: pillChoice.lights ? "Lights on" : "Lights off",
    smart: pillChoice.smart ? "Smart Mode on" : "Smart Mode off",
  };
  showRoadNote(spoken[name]);
}

let previewRetryAt = 0;
let previewToken = 0;
let previewWanted = false;

function showCameraPreview() {
  if (!previewWanted) return;
  const token = ++previewToken;
  const routeWait = $("route-wait");
  const fresh = document.createElement("img");
  fresh.id = "video";
  fresh.alt = "Live view from the car camera";
  ui.video.replaceWith(fresh);
  ui.video = fresh;
  fresh.hidden = false;
  ui.stage.classList.add("live");
  if (routeWait) routeWait.hidden = true;
  fresh.dataset.started = String(Date.now());
  fresh.src = `/video.mjpg?t=${Date.now()}`;
  videoOn = true;
  lastFrameAt = Date.now();
  setTimeout(() => {
    if (token !== previewToken || !previewWanted) return;
    if (ui.video !== fresh || cameraHeldOff || fresh.naturalWidth > 0) return;
    if (Date.now() - previewRetryAt < 5000) return;
    previewRetryAt = Date.now();
    showCameraPreview();
  }, 5000);
}

function hideCameraPreview() {
  previewToken += 1;
  previewWanted = false;
  ui.video.removeAttribute("src");
  ui.video.hidden = true;
  videoOn = false;
  ui.stage.classList.remove("live");
}

function notePadPresses(status) {
  seenPad.lt = consumePresses(status.pxnLt, seenPad.lt, ltPress);
  seenPad.left = consumePresses(status.pxnLeft, seenPad.left, () => nudgeFocus(-1, 0));
  seenPad.right = consumePresses(status.pxnRight, seenPad.right, () => nudgeFocus(1, 0));
  seenPad.up = consumePresses(status.pxnUp, seenPad.up, () => nudgeFocus(0, -1));
  seenPad.down = consumePresses(status.pxnDown, seenPad.down, () => nudgeFocus(0, 1));
  seenPad.lb = consumePresses(status.pxnLb, seenPad.lb, focusPrevious);
  seenPad.rb = consumePresses(status.pxnRb, seenPad.rb, focusNext);
  seenPad.start = consumePresses(status.pxnStart, seenPad.start, startPress);
}

function openRecPad() {
  recDock.open = true;
  const pad = $("rec-pad");
  if (!pad) return;
  pad.hidden = false;
  pad.classList.add("is-live");
  paintRecPad();
}

function closeRecPad() {
  recDock.open = false;
  if (recDock.ltArm) {
    window.clearTimeout(recDock.ltArm);
    recDock.ltArm = 0;
  }
  const pad = $("rec-pad");
  if (!pad) return;
  pad.hidden = true;
  pad.classList.remove("is-live");
}

function paintRecPad() {
  document.querySelectorAll("#rec-pad [data-rec]").forEach((button, index) => {
    button.classList.toggle("is-picked", index === recDock.index);
    if (button.dataset.rec === "rec") {
      button.querySelector("span").textContent = drive.recording ? "Stop" : "Rec";
    }
    if (button.dataset.rec === "pause") {
      button.querySelector("span").textContent = drive.recording && drive.paused ? "Resume" : "Pause";
    }
  });
  const flag = $("rec-dot");
  if (flag) {
    flag.hidden = !drive.recording;
    flag.textContent = "Rec";
  }
}

function moveRecPad(direction) {
  if (!recDock.open) return;
  recDock.index = (recDock.index + direction + recItems.length) % recItems.length;
  paintRecPad();
}

function triggerRecPad() {
  if (!recDock.open) return;
  const item = recItems[recDock.index];
  if (item === "rec") {
    recordAction(drive.recording ? "stop" : "start");
    return;
  }
  if (item === "pause") {
    if (drive.recording) recordAction(drive.paused ? "resume" : "pause");
    else {
      const video = $("clip-video");
      if (video) video.pause();
    }
    return;
  }
  const video = $("clip-video");
  if (!video || !video.src) {
    toast("Record a video before pressing Play.");
    return;
  }
  $("clip").hidden = false;
  const played = video.play();
  if (played) played.catch(() => toast("This video cannot play yet. Stop the recording, then press Play."));
}

function pressConnection() {
  const button = connectionButton();
  if (button && !button.disabled) button.click();
}

function startPress() {
  if (focusId !== "connect") return;
  pressConnection();
}

function ltPress() {
  if (focusId === "connect") {
    pressConnection();
    return;
  }
  if (!recDock.open) {
    openRecPad();
    return;
  }
  if (recDock.ltArm) {
    window.clearTimeout(recDock.ltArm);
    recDock.ltArm = 0;
    triggerRecPad();
    return;
  }
  recDock.ltArm = window.setTimeout(() => {
    recDock.ltArm = 0;
  }, 380);
}

function rtPress() {
  if (rtArm) {
    window.clearTimeout(rtArm);
    rtArm = 0;
    deleteShot();
    return;
  }
  rtArm = window.setTimeout(() => {
    rtArm = 0;
    takePhoto({ direct: true });
  }, 380);
}

let seenButtonSeq = 0;
let buttonTimer = 0;

function showPxnButton(status) {
  const seq = Number(status.pxnButtonSeq) || 0;
  if (!status.pxnButton || seq === seenButtonSeq) return;
  seenButtonSeq = seq;
  const label = $("pxn-name");
  if (!label) return;
  label.hidden = false;
  label.textContent = status.pxnButton;
  window.clearTimeout(buttonTimer);
  buttonTimer = window.setTimeout(() => {
    label.hidden = true;
  }, 1800);
}

function applyPxn(status) {
  if (status) {
    noteRtClicks(status.pxnClicks);
    notePadPresses(status);
    showPxnButton(status);
  }
  pxnLive = Boolean(status && status.pxn);
  setHornHeld("pxn", Boolean(pxnLive && status.pxnHorn));
  if (!pxnLive) return;
  hardware.present = true;
  hardware.steer = Number(status.steer) || 0;
  hardware.throttle = Number(status.throttle) || 0;
  if (focusId !== "speed" && status.gear && status.gear !== drive.gear) setGear(status.gear);
  paintWheel(hardware.steer);
  paintMeters(hardware.steer, hardware.throttle);
}

let panelWasOff = false;

function resetDrivePanel() {
  drive.lights = false;
  pillChoice.lights = false;
  post("/api/lights", { on: false }).catch(() => {});
  drive.stickX = 0;
  drive.stickY = 0;
  liveTarget = 0;
  dialShown = 0;
  liveShown = 0;
  const light = $("cluster-light");
  if (light) {
    light.textContent = "Lights off";
    light.classList.remove("is-on");
  }
  const sideLight = $("lights");
  if (sideLight) {
    sideLight.textContent = "Lights off";
    sideLight.classList.remove("is-on");
  }
  const art = $("car-art");
  if (art) art.classList.remove("lights-on");
  paintWheel(0);
  paintGauge(0);
  if (ui.speed) ui.speed.textContent = "0.0";
  if (window.laneScene) {
    window.laneScene.setLights(false);
    window.laneScene.setDrive(0, 0);
    window.laneScene.setBlocks([]);
  }
}

function paintSpeedUnit(unit) {
  speedUnit = unit === "m/m" || unit === "m/min" || unit === "m/h" ? "m/m" : "km/h";
  const toggle = $("unit-toggle");
  if (toggle) {
    const kilometers = speedUnit === "km/h";
    toggle.classList.toggle("is-kmh", kilometers);
    toggle.setAttribute("aria-checked", kilometers ? "true" : "false");
    toggle.setAttribute("aria-label", kilometers ? "Speed unit, kilometers per hour" : "Speed unit, meters per minute");
  }
  const meters = $("unit-mh");
  const kilometersLabel = $("unit-kmh");
  if (meters) meters.classList.toggle("is-on", speedUnit === "m/m");
  if (kilometersLabel) kilometersLabel.classList.toggle("is-on", speedUnit === "km/h");
  document.querySelectorAll(".speed-unit").forEach((label) => {
    label.textContent = speedUnit;
  });
  setGear(drive.gear);
}

async function chooseSpeedUnit(unit) {
  const previous = speedUnit;
  paintSpeedUnit(unit);
  if (previous !== speedUnit) showRoadNote(speedUnit);
  try {
    applyStatus(await post("/api/unit", { unit: speedUnit }));
  } catch (error) {
    paintSpeedUnit(previous);
    toast(error.message);
  }
}

function paintLinkLamps(status) {
  const reason = String(status.reason || "");
  const failed = Boolean(status.carOff) || /fail to connect|switched off|could not/i.test(reason);
  let mode = "grey";
  if (status.linked && !status.carOff) mode = "green";
  else if (failed && !connecting) mode = "red";
  document.querySelectorAll("#link-lamps .lamp").forEach((lamp) => {
    lamp.classList.toggle("is-lit", lamp.classList.contains(`lamp-${mode}`));
  });
}

function paintSetup(status) {
  const bluetooth = status.hasCamera === false || String(status.carId || "").startsWith("bt-");
  const step1Title = $("step1-title");
  const step1Copy = $("step1-copy");
  const step2Title = $("step2-title");
  const step2Copy = $("step2-copy");
  const mapCar = $("map-car");
  if (mapCar) mapCar.textContent = bluetooth ? (status.model || "RCCar") : "6405C";
  if (!step1Title || !step1Copy || !step2Title || !step2Copy) return;
  if (bluetooth) {
    step1Title.textContent = "Switch RCCar on";
    step1Copy.textContent = "Wait until it is advertising. It stays in the car menu on its own.";
    step2Title.textContent = "Press Connect car";
    step2Copy.textContent = "This page drives RCCar over Bluetooth. Hold W or the right trigger.";
    return;
  }
  step1Title.textContent = "Switch the car on";
  step1Copy.textContent = "Seat the camera on top. Wait until its light flashes green.";
  step2Title.textContent = "Press Connect car";
  step2Copy.textContent = "This computer joins the WL FPV CAR network by itself.";
}

function applyStatus(status) {
  if (status.unit && status.unit !== speedUnit) paintSpeedUnit(status.unit);
  applyPxn(status);
  if (ui.reason) ui.reason.textContent = status.reason || "";
  paintSetup(status);
  const carSelect = $("car-select");
  if (carSelect && status.carId && [...carSelect.options].some((option) => option.value === status.carId)) {
    carSelect.value = status.carId;
  }
  paintLinkLamps(status);
  ui.rtsp.textContent = status.rtsp;
  ui.pillLink.textContent = status.linked ? "Connected" : "Not connected";
  ui.pillLink.className = `pill ${status.linked ? "ok" : "bad"}`;
  ui.disconnect.disabled = !status.linked;
  if (!connecting) {
    ui.connect.textContent = status.linked ? "Connected" : "Connect car";
    ui.connect.disabled = Boolean(status.linked);
  }
  const carGone = Boolean(status.carOff) || !status.linked;
  const starting = !carGone && status.video === "starting";
  const serverLive = !carGone && !cameraHeldOff && status.video === "live";
  const keepDuringRec = Boolean(status.recording) && !carGone && !cameraHeldOff;
  const showLive = serverLive || keepDuringRec;
  previewWanted = showLive;
  ui.pillVideo.textContent = showLive ? "Camera on" : starting ? "Starting camera" : "Camera off";
  ui.pillVideo.className = `pill ${showLive ? "ok" : starting ? "warn" : status.video === "error" && !carGone ? "bad" : ""}`;
  ui.packets.textContent = `Commands ${status.packets}`;
  ui.frames.textContent = `Pictures ${status.frames}`;
  const cameraOn = showLive;
  const mediaReady = Boolean(status.linked) && !status.carOff && cameraOn;
  ui.snap.disabled = !mediaReady;
  ui.record.disabled = !mediaReady && !status.recording;
  const panelSnap = $("panel-snap");
  const panelRecord = $("panel-record");
  if (panelSnap) panelSnap.disabled = !mediaReady;
  if (panelRecord) panelRecord.disabled = !mediaReady && !status.recording;
  ui.record.hidden = Boolean(status.recording);
  const recordControls = $("record-controls");
  if (recordControls) recordControls.hidden = !status.recording;
  const recordPause = $("record-pause");
  if (recordPause) recordPause.textContent = status.paused ? "Continue" : "Pause";
  const recordLeft = $("record-left");
  if (recordLeft) recordLeft.textContent = `${Math.max(0, 30 - Math.floor(status.recordSeconds || 0))}s`;
  $("tile-link").textContent = status.linked ? "Ready" : "Down";
  $("tile-camera").textContent = status.video === "live" ? "On" : status.video === "starting" ? "Starting" : "Off";
  const clusterCamera = $("cluster-camera");
  const cameraText = status.carOff
    ? "鏡頭 Off"
    : !status.linked
      ? (pillChoice.camera ? "鏡頭 On" : "鏡頭 Off")
      : cameraHeldOff
        ? "鏡頭 Off"
        : showLive ? "鏡頭 On" : starting ? "鏡頭 …" : "鏡頭 Off";
  if (clusterCamera) {
    clusterCamera.textContent = cameraText;
    clusterCamera.classList.toggle("is-on", !status.linked ? pillChoice.camera : cameraText === "鏡頭 On");
  }
  const fsCamera = $("fs-camera");
  if (fsCamera) fsCamera.textContent = cameraText;
  if (status.temperature && $("readout-temp")) $("readout-temp").textContent = status.temperature;
  if (status.temperature && $("fs-temp")) $("fs-temp").textContent = status.temperature;
  const camNote = $("cam-note");
  const bluetoothCar = status.hasCamera === false || String(status.carId || "").startsWith("bt-");
  if (camNote) {
    camNote.textContent = bluetoothCar
      ? ""
      : status.carOff
        ? "The car is switched off."
        : showLive
          ? ""
          : status.linked
            ? "Camera is starting. Stay on the car Wi-Fi."
            : "Join WL_FPV_CAR, then press Connect car. The picture only plays on that network.";
  }
  if (!located) {
    $("map-place").textContent = bluetoothCar
      ? "Bluetooth"
      : status.linked
        ? status.carIp
        : "Camera Wi-Fi";
  }
  $("panel-record").textContent = status.recording ? "Stop" : "Video";
  $("valet").textContent = drive.estop ? "Drive again" : status.linked ? "Ready" : "Connect car";
  const pilot = $("autopilot");
  if (pilot) {
    pilot.classList.toggle("is-on", Boolean(status.autopilot));
    pilot.textContent = status.autopilot ? "Autopilot on" : "Autopilot";
  }
  const wsPilot = $("ws-pilot");
  if (wsPilot) wsPilot.classList.toggle("is-on", Boolean(status.autopilot));
  const fsPilot = $("fs-pilot");
  if (fsPilot) fsPilot.classList.toggle("is-on", Boolean(status.autopilot));
  const smart = $("ws-smart");
  if (status.linked) pillChoice.smart = Boolean(status.smart);
  if (smart) {
    smart.classList.toggle("is-on", status.linked ? Boolean(status.smart) : pillChoice.smart);
    smart.textContent = (status.linked ? status.smart : pillChoice.smart) ? "Smart Mode on" : "Smart Mode";
  }
  const fsSmart = $("fs-smart");
  if (fsSmart) {
    const smartOn = status.linked ? Boolean(status.smart) : pillChoice.smart;
    fsSmart.classList.toggle("is-on", smartOn);
    fsSmart.textContent = smartOn ? "Smart on" : "Smart Mode";
  }
  const autoNote = $("auto-note");
  if (autoNote) {
    autoNote.textContent = status.smart && !status.autopilot
      ? (status.smartNote || "")
      : (status.autoNote || "");
  }
  ui.rec.hidden = !status.recording;
  drive.recording = Boolean(status.recording);
  drive.paused = Boolean(status.paused);
  paintRecPad();
  if (wasRecording && !status.recording && status.recordFile) presentClip(status.recordFile);
  wasRecording = Boolean(status.recording);
  if (status.recordFile && status.recording) ui.media.textContent = `Recording ${status.recordFile}`;
  const mediaPath = $("media-path");
  if (mediaPath && status.capturesPath) mediaPath.textContent = status.capturesPath;
  const live = status.video === "live";
  if (status.linked && typeof status.lights === "boolean") {
    pillChoice.lights = status.lights;
    drive.lights = status.lights;
    const lightLabel = status.lights ? "Lights on" : "Lights off";
    ["cluster-light", "lights", "fs-light"].forEach((id) => {
      const element = $(id);
      if (!element) return;
      element.textContent = lightLabel;
      element.classList.toggle("is-on", status.lights);
    });
    const art = $("car-art");
    if (art) art.classList.toggle("lights-on", status.lights);
    if (window.laneScene) window.laneScene.setLights(status.lights);
  }
  if (status.carOff) pillChoice.camera = false;
  if (pillChoice.camera) openRecPad();
  else closeRecPad();
  ui.stage.classList.toggle("live", showLive);
  if (showLive) {
    if (status.frames !== lastFrames) {
      lastFrames = status.frames;
      lastFrameAt = Date.now();
    } else if (videoOn && lastFrameAt && Date.now() - lastFrameAt > 4000) {
      showCameraPreview();
    }
  }
  const routeWait = $("route-wait");
  const preview = $("video");
  const started = preview ? Number(preview.dataset.started || 0) : 0;
  const pictureStuck = Boolean(preview) && preview.naturalWidth === 0 && started > 0 && Date.now() - started > 5000;
  if (showLive && (!videoOn || !preview || pictureStuck)) showCameraPreview();
  if (!showLive && videoOn && !status.recording) {
    hideCameraPreview();
    if (routeWait) {
      routeWait.hidden = false;
      routeWait.textContent = status.carOff ? "Car off" : "Camera off";
    }
    renderBlocks([]);
  }
  if (status.carOff && !panelWasOff) resetDrivePanel();
  panelWasOff = Boolean(status.carOff);
  if (!status.linked) paintChoicePills();
  if (status.carOff) {
    ui.veilTitle.textContent = "The car is switched off";
    ui.veilCopy.textContent = "Switch it on and wait for the flashing green light, then press Connect car.";
  } else if (!status.linked && (status.hasCamera === false || String(status.carId || "").startsWith("bt-"))) {
    ui.veilTitle.textContent = status.model || "RCCar";
    ui.veilCopy.textContent = status.reason || "Press Connect car. This page drives it over Bluetooth.";
  } else if (!status.linked) {
    ui.veilTitle.textContent = "Connect the camera, then drive";
    ui.veilCopy.textContent = "The USB cable only charges the car. Picture and steering use the camera’s own Wi-Fi.";
  } else if (status.hasCamera === false) {
    ui.veilTitle.textContent = status.model || "Bluetooth car";
    ui.veilCopy.textContent = status.reason || "Connected over Bluetooth.";
  } else if (status.video === "error") {
    ui.veilTitle.textContent = "The picture stopped";
    ui.veilCopy.textContent = status.reason || "Starting the camera again.";
  } else if (!live) {
    ui.veilTitle.textContent = "Starting the camera";
    ui.veilCopy.textContent = status.reason;
  }
}

async function post(url, body, timeoutMs) {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
    signal: timeoutMs ? AbortSignal.timeout(timeoutMs) : undefined,
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Request failed");
  return data;
}

let driveBusy = false;
let statusBusy = false;

async function sendDrive() {
  if (driveBusy) return;
  driveBusy = true;
  try {
    const command = stickCommand();
    const steer = command.steer;
    if (!pxnLive) paintMeters(steer, command.throttle);
    const status = await post("/api/drive", {
      steer,
      throttle: command.throttle,
      gear: drive.gear,
      mode: drive.mode,
      estop: drive.estop,
      source: drive.keys.size ? "keys" : "page",
    });
    ui.packets.textContent = `Commands ${status.packets}`;
    noteServerOk();
    if (ui.pillLink.textContent === "App offline") applyStatus(status);
    else applyPxn(status);
  } catch (_error) {
    noteServerDown();
  } finally {
    driveBusy = false;
  }
}

function moveStick(event) {
  const rect = ui.stick.getBoundingClientRect();
  const cx = rect.left + rect.width / 2;
  const cy = rect.top + rect.height / 2;
  const max = rect.width / 2 - (ui.knob.offsetWidth || 64) / 2;
  let dx = event.clientX - cx;
  let dy = event.clientY - cy;
  const dist = Math.hypot(dx, dy);
  if (dist > max) {
    dx *= max / dist;
    dy *= max / dist;
  }
  drive.stickX = dx / max;
  drive.stickY = -dy / max;
  paintStick();
}

ui.stick.addEventListener("pointerdown", (event) => {
  ui.stick.setPointerCapture(event.pointerId);
  drive.pointer = true;
  moveStick(event);
});
ui.stick.addEventListener("pointermove", (event) => {
  if (drive.pointer) moveStick(event);
});
function releaseStick() {
  drive.pointer = false;
  drive.stickX = 0;
  drive.stickY = 0;
  paintStick();
}

const wheelEl = $("wheel");
let wheelDrag = null;

function wheelAngle(event) {
  const rect = wheelEl.getBoundingClientRect();
  return Math.atan2(event.clientY - (rect.top + rect.height / 2), event.clientX - (rect.left + rect.width / 2));
}

function hornHit(event) {
  const rect = wheelEl.getBoundingClientRect();
  const cx = rect.left + rect.width / 2;
  const cy = rect.top + rect.height / 2;
  return Math.hypot(event.clientX - cx, event.clientY - cy) <= rect.width * (40 / 260);
}

let hornPointer = null;

wheelEl.addEventListener("pointerdown", (event) => {
  if (hornHit(event)) {
    event.preventDefault();
    hornPointer = event.pointerId;
    wheelEl.setPointerCapture(event.pointerId);
    setHornHeld("hub", true);
    return;
  }
  wheelEl.setPointerCapture(event.pointerId);
  wheelEl.classList.add("is-turning");
  wheelDrag = { angle: wheelAngle(event), steer: drive.stickX };
});
wheelEl.addEventListener("pointermove", (event) => {
  if (!wheelDrag) {
    wheelEl.style.cursor = hornHit(event) ? "pointer" : "";
    return;
  }
  let delta = wheelAngle(event) - wheelDrag.angle;
  if (delta > Math.PI) delta -= Math.PI * 2;
  if (delta < -Math.PI) delta += Math.PI * 2;
  drive.stickX = Math.max(-1, Math.min(1, wheelDrag.steer + delta / (Math.PI / 2)));
  wheelEl.style.transformOrigin = "center center";
  wheelEl.style.transform = `translateX(-50%) rotate(${drive.stickX * 90}deg)`;
  paintStick();
});
function releaseWheel(event) {
  if (hornPointer != null && (!event || event.pointerId === hornPointer)) {
    hornPointer = null;
    setHornHeld("hub", false);
  }
  if (!wheelDrag) return;
  wheelDrag = null;
  wheelEl.classList.remove("is-turning");
  drive.stickX = 0;
  paintStick();
}
wheelEl.addEventListener("pointerup", releaseWheel);
wheelEl.addEventListener("pointercancel", releaseWheel);

let hornAudio = null;
let hornOn = false;
const hornHolders = new Set();

function setHornHeld(source, down) {
  if (down) hornHolders.add(source);
  else hornHolders.delete(source);
  if (hornHolders.size) startHorn();
  else stopHorn();
}

function hornFile() {
  const rate = 22050;
  const n = Math.floor(rate * 0.7);
  const samples = new Int16Array(n);
  for (let i = 0; i < n; i += 1) {
    const t = i / rate;
    const rise = Math.min(1, t / 0.012);
    const tone = 0.62 * Math.sin(2 * Math.PI * 466 * t) + 0.38 * Math.sin(2 * Math.PI * 558 * t);
    samples[i] = Math.max(-32767, Math.min(32767, tone * rise * 30000));
  }
  const buffer = new ArrayBuffer(44 + n * 2);
  const view = new DataView(buffer);
  const write = (offset, text) => {
    for (let i = 0; i < text.length; i += 1) view.setUint8(offset + i, text.charCodeAt(i));
  };
  write(0, "RIFF");
  view.setUint32(4, 36 + n * 2, true);
  write(8, "WAVE");
  write(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, rate, true);
  view.setUint32(28, rate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  write(36, "data");
  view.setUint32(40, n * 2, true);
  new Int16Array(buffer, 44).set(samples);
  return URL.createObjectURL(new Blob([buffer], { type: "audio/wav" }));
}

function ensureHorn() {
  if (hornAudio) return hornAudio;
  hornAudio = new Audio(hornFile());
  hornAudio.loop = true;
  hornAudio.volume = 1;
  hornAudio.preload = "auto";
  return hornAudio;
}

function startHorn() {
  const audio = ensureHorn();
  if (hornOn) return;
  hornOn = true;
  audio.volume = 1;
  audio.currentTime = 0;
  const played = audio.play();
  if (played) played.catch(() => { hornOn = false; });
  if (wheelEl) wheelEl.classList.add("is-honking");
}

function stopHorn() {
  hornOn = false;
  hornHolders.clear();
  if (hornAudio) {
    hornAudio.pause();
    hornAudio.currentTime = 0;
  }
  if (wheelEl) wheelEl.classList.remove("is-honking");
}

window.addEventListener("pointerdown", () => {
  const audio = ensureHorn();
  audio.volume = 0;
  const played = audio.play();
  if (!played) return;
  played.then(() => {
    if (!hornOn) {
      audio.pause();
      audio.currentTime = 0;
    }
    audio.volume = 1;
  }).catch(() => { audio.volume = 1; });
  unlockEngine();
}, { once: true });

let engineCtx = null;
let engineGain = null;
let engineFilter = null;
let engineLow = null;
let engineHigh = null;

function ensureEngine() {
  if (engineCtx) return engineCtx;
  const Context = window.AudioContext || window.webkitAudioContext;
  if (!Context) return null;
  engineCtx = new Context();
  engineGain = engineCtx.createGain();
  engineGain.gain.value = 0;
  engineFilter = engineCtx.createBiquadFilter();
  engineFilter.type = "lowpass";
  engineFilter.frequency.value = 280;
  engineLow = engineCtx.createOscillator();
  engineLow.type = "sawtooth";
  engineLow.frequency.value = 70;
  engineHigh = engineCtx.createOscillator();
  engineHigh.type = "triangle";
  engineHigh.frequency.value = 105;
  engineLow.connect(engineFilter);
  engineHigh.connect(engineFilter);
  engineFilter.connect(engineGain);
  engineGain.connect(engineCtx.destination);
  engineLow.start();
  engineHigh.start();
  return engineCtx;
}

function unlockEngine() {
  const ctx = ensureEngine();
  if (ctx && ctx.state === "suspended") ctx.resume();
}

function updateEngineSound(speed, gear) {
  const ctx = engineCtx;
  if (!ctx || !engineGain) return null;
  const shown = speed == null ? liveShown : speed;
  const chosen = gear == null ? drive.gear : gear;
  const top = GEAR_SPEED[chosen] || GEAR_SPEED[1];
  const rate = Math.max(0, Math.min(1, shown / top));
  const lift = (Math.max(1, Math.min(3, chosen)) - 1) / 2;
  const lowHz = 68 + lift * 36;
  const highHz = 148 + lift * 190;
  const hz = lowHz + (highHz - lowHz) * rate;
  const moving = shown > 0.08;
  const volume = moving ? 0.07 + rate * 0.2 : 0;
  const now = ctx.currentTime;
  engineLow.frequency.setTargetAtTime(hz, now, 0.08);
  engineHigh.frequency.setTargetAtTime(hz * 1.5, now, 0.08);
  engineFilter.frequency.setTargetAtTime(320 + rate * (900 + lift * 700), now, 0.1);
  engineGain.gain.setTargetAtTime(volume, now, 0.06);
  return { hz, volume, rate, gear: chosen };
}

window.addEventListener("keydown", unlockEngine);

function buildGauge() {
  const group = $("gauge-ticks");
  if (!group) return;
  const count = 24;
  const start = (118 * Math.PI) / 180;
  const sweep = (-200 * Math.PI) / 180;
  for (let i = 0; i < count; i += 1) {
    const t = i / (count - 1);
    const angle = start + sweep * t;
    const inner = 52;
    const outer = 72;
    const line = document.createElementNS("http://www.w3.org/2000/svg", "line");
    line.setAttribute("x1", String(80 + Math.cos(angle) * inner));
    line.setAttribute("y1", String(80 + Math.sin(angle) * inner));
    line.setAttribute("x2", String(80 + Math.cos(angle) * outer));
    line.setAttribute("y2", String(80 + Math.sin(angle) * outer));
    line.setAttribute("stroke-width", "3.2");
    line.setAttribute("stroke-linecap", "round");
    const color = t < 0.3 ? "#3dce6e" : t > 0.78 ? "#ff4b3a" : "#e7e7f2";
    line.dataset.color = color;
    line.setAttribute("stroke", color);
    line.setAttribute("opacity", "0.18");
    group.appendChild(line);
  }
}

function paintGauge(speed) {
  const ticks = document.querySelectorAll("#gauge-ticks line");
  if (!ticks.length) return;
  const lit = Math.max(0, Math.min(1, speed / 3));
  ticks.forEach((tick, index) => {
    const t = index / (ticks.length - 1);
    tick.setAttribute("opacity", lit > 0 && t <= lit ? "1" : "0.18");
  });
}

buildGauge();

const SPEED_SWEEP = 0.8;
let dialShown = 0;
let liveShown = 0;
let liveTarget = 0;
let rampStamp = 0;

function approachSpeed(current, target, dt) {
  const step = SPEED_SWEEP * dt;
  const gap = target - current;
  if (Math.abs(gap) <= step) return target;
  return current + Math.sign(gap) * step;
}

function rampReadouts(now) {
  if (!rampStamp) rampStamp = now;
  const dt = Math.min(0.05, (now - rampStamp) / 1000);
  rampStamp = now;
  dialShown = approachSpeed(dialShown, liveTarget, dt);
  liveShown = dialShown;
  updateEngineSound();
  const dialText = dialShown.toFixed(1);
  const liveText = dialText;
  ui.speed.textContent = dialText;
  const fsSpeed = $("fs-speed");
  if (fsSpeed) fsSpeed.textContent = dialText;
  paintGauge(dialShown);
  paintStick();
  $("panel-speed").textContent = liveText;
  $("badge-speed").textContent = liveText;
  $("tile-speed").textContent = liveText;
  requestAnimationFrame(rampReadouts);
}

requestAnimationFrame(rampReadouts);

function paintClock() {
  const now = new Date();
  const hours = String(now.getHours()).padStart(2, "0");
  const minutes = String(now.getMinutes()).padStart(2, "0");
  const clock = $("readout-time");
  if (clock) clock.textContent = `${hours}:${minutes}`;
  const fsClock = $("fs-time");
  if (fsClock) fsClock.textContent = `${hours}:${minutes}`;
}
paintClock();
setInterval(paintClock, 1000);

function paintBattery(level, charging) {
  const box = $("readout-battery");
  const fill = $("battery-fill");
  const label = $("readout-charge");
  if (!box || !fill || !label || !Number.isFinite(level)) return;
  const pct = Math.round(Math.max(0, Math.min(1, level)) * 100);
  fill.style.width = `${pct}%`;
  label.textContent = `${pct}%`;
  const fsFill = $("fs-battery-fill");
  const fsLabel = $("fs-charge");
  if (fsFill) fsFill.style.width = `${pct}%`;
  if (fsLabel) fsLabel.textContent = `${pct}%`;
  box.classList.toggle("is-low", pct <= 20 && !charging);
  box.setAttribute("aria-label", charging ? `Computer battery ${pct}%, charging` : `Computer battery ${pct}%`);
}

async function watchBattery() {
  if (!navigator.getBattery) return;
  try {
    const battery = await navigator.getBattery();
    const paint = () => paintBattery(battery.level, battery.charging);
    paint();
    battery.addEventListener("levelchange", paint);
    battery.addEventListener("chargingchange", paint);
  } catch (_error) {
    /* Leave the mark blank when this computer does not report a battery. */
  }
}
watchBattery();

const laneCanvas = document.createElement("canvas");
laneCanvas.width = 64;
laneCanvas.height = 40;
const laneCtx = laneCanvas.getContext("2d", { willReadFrequently: true });

function renderBlocks(items) {
  if (window.laneScene) window.laneScene.setBlocks(items);
}

function scanLane() {
  const img = ui.video;
  if (!img || img.hidden || !img.naturalWidth || !videoOn) {
    renderBlocks([]);
    return;
  }
  const width = laneCanvas.width;
  const height = laneCanvas.height;
  laneCtx.drawImage(img, 0, 0, width, height);
  let pixels;
  try {
    pixels = laneCtx.getImageData(0, 0, width, height).data;
  } catch (_error) {
    return;
  }
  const tone = (x, y) => {
    const clampedX = Math.max(0, Math.min(width - 1, x));
    const clampedY = Math.max(0, Math.min(height - 1, y));
    const i = (clampedY * width + clampedX) * 4;
    return pixels[i] * 0.3 + pixels[i + 1] * 0.59 + pixels[i + 2] * 0.11;
  };
  // The roof camera sees the road in the lower middle. The sky is above,
  // and the car body fills the bottom edge.
  const y0 = Math.floor(height * 0.46);
  const y1 = Math.floor(height * 0.9);
  const x0 = Math.floor(width * 0.2);
  const x1 = Math.floor(width * 0.8);
  const spanX = Math.max(1, x1 - x0);
  const spanY = Math.max(1, y1 - y0);
  const cols = 5;
  const rows = 4;
  const road = [];
  for (let col = 0; col < cols; col += 1) {
    const left = x0 + Math.floor(col * spanX / cols);
    const right = x0 + Math.floor((col + 1) * spanX / cols);
    const samples = [];
    const sampleTop = y0 + Math.floor(spanY * 0.72);
    for (let y = sampleTop; y < y1; y += 1) {
      for (let x = left; x < right; x += 1) samples.push(tone(x, y));
    }
    samples.sort((a, b) => a - b);
    road[col] = samples[Math.floor(samples.length / 2)] || 0;
  }
  const cells = [];
  for (let row = 0; row < rows; row += 1) {
    const top = y0 + Math.floor(row * spanY / rows);
    const bottom = y0 + Math.floor((row + 1) * spanY / rows);
    for (let col = 0; col < cols; col += 1) {
      const left = x0 + Math.floor(col * spanX / cols);
      const right = x0 + Math.floor((col + 1) * spanX / cols);
      let sum = 0;
      let edge = 0;
      let count = 0;
      let edgeCount = 0;
      for (let y = top; y < bottom; y += 1) {
        for (let x = left; x < right; x += 1) {
          const value = tone(x, y);
          sum += value;
          count += 1;
          if (x + 1 < right) {
            edge += Math.abs(value - tone(x + 1, y));
            edgeCount += 1;
          }
        }
      }
      const bright = count ? sum / count : road[col];
      const texture = edgeCount ? edge / edgeCount : 0;
      const aboveTop = Math.max(y0, top - Math.max(2, bottom - top));
      let aboveSum = 0;
      let aboveCount = 0;
      for (let y = aboveTop; y < top; y += 1) {
        for (let x = left; x < right; x += 1) {
          aboveSum += tone(x, y);
          aboveCount += 1;
        }
      }
      const above = aboveCount ? aboveSum / aboveCount : bright;
      const darkerThanRoad = road[col] - bright > 26;
      const hasTopEdge = above - bright > 14;
      const hasBody = texture > 7;
      cells.push({ row, col, hit: darkerThanRoad && hasTopEdge && hasBody, bright });
    }
  }
  const hits = [];
  for (let row = 0; row < rows; row += 1) {
    const rowHits = cells.filter((cell) => cell.row === row && cell.hit);
    if (!rowHits.length || rowHits.length > Math.ceil(cols * 0.6)) continue;
    let group = [rowHits[0]];
    const flush = () => {
      if (group.length > Math.ceil(cols * 0.6)) return;
      const center = group.reduce((sum, cell) => sum + cell.col, 0) / group.length;
      const darkness = road[Math.round(center)] - group.reduce((sum, cell) => sum + cell.bright, 0) / group.length;
      hits.push({
        x: (center + 0.5) / cols,
        row,
        rows,
        score: darkness,
      });
    };
    for (let i = 1; i < rowHits.length; i += 1) {
      if (rowHits[i].col === group[group.length - 1].col + 1) group.push(rowHits[i]);
      else {
        flush();
        group = [rowHits[i]];
      }
    }
    flush();
  }
  hits.sort((a, b) => b.score - a.score);
  renderBlocks(hits.slice(0, 3));
}

setInterval(scanLane, 500);
ui.stick.addEventListener("pointerup", releaseStick);
ui.stick.addEventListener("pointercancel", releaseStick);

document.querySelectorAll(".gear").forEach((button) => {
  button.addEventListener("click", () => setGear(Number(button.dataset.gear)));
});
ui.estop.addEventListener("click", () => setEstop(true));
ui.reset.addEventListener("click", () => setEstop(false));

window.addEventListener("keydown", (event) => {
  if ($("help-book").open) {
    if (event.code === "Escape") $("help-book").close();
    if (event.code === "ArrowRight") showHelp(helpIndex + 1);
    if (event.code === "ArrowLeft") showHelp(helpIndex - 1);
    return;
  }
  const driveKeysEarly = ["KeyW", "KeyA", "KeyS", "KeyD", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"];
  const arrowsEarly = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
  if (driveKeysEarly.includes(event.code) && !(arrowsEarly[event.code] && (focusId || pillChoice.camera))) {
    event.preventDefault();
    if (event.target.closest("select")) event.target.blur();
    drive.keys.add(event.code);
    markKey(event.code, true);
    return;
  }
  if (event.target.closest("input, textarea, select")) return;
  if (event.code === "KeyH" || event.key === "h" || event.key === "H") {
    event.preventDefault();
    if (!event.repeat) setHornHeld("key", true);
    return;
  }
  if (event.repeat) return;
  const arrows = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
  if (arrows[event.code] && (focusId || pillChoice.camera)) {
    event.preventDefault();
    nudgeFocus(arrows[event.code][0], arrows[event.code][1]);
    return;
  }
  if (event.code === "KeyC" || event.key === "c" || event.key === "C") {
    event.preventDefault();
    takePhoto();
    return;
  }
  if (event.code === "KeyV") {
    event.preventDefault();
    recordAction("toggle");
    return;
  }
  if (event.code === "KeyL") {
    event.preventDefault();
    toggleLights();
    return;
  }
  if (event.code === "Space" || event.code === "KeyQ") {
    event.preventDefault();
    setEstop(true);
    markKey(event.code, true);
    return;
  }
  if (event.code === "Digit1" || event.code === "Digit2" || event.code === "Digit3") {
    setGear(Number(event.code.slice(-1)));
    return;
  }
  const driveKeys = ["KeyW", "KeyA", "KeyS", "KeyD", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"];
  if (driveKeys.includes(event.code)) {
    event.preventDefault();
    drive.keys.add(event.code);
    markKey(event.code, true);
  }
});
window.addEventListener("keyup", (event) => {
  if (event.code === "KeyH") setHornHeld("key", false);
  drive.keys.delete(event.code);
  markKey(event.code, false);
});
window.addEventListener("blur", () => {
  stopHorn();
  drive.keys.clear();
  releaseStick();
  setEstop(true);
});

let connecting = false;
let serverMisses = 0;

function showServerOffline() {
  ui.pillLink.textContent = "App offline";
  ui.pillLink.className = "pill bad";
  ui.pillVideo.textContent = "Camera off";
  ui.pillVideo.className = "pill";
  if (!connecting) {
    ui.connect.textContent = "Connect car";
    ui.connect.disabled = false;
  }
  ui.disconnect.disabled = true;
  if (ui.reason) ui.reason.textContent = "The page lost the cockpit.";
  if (ui.veilTitle) ui.veilTitle.textContent = "The page lost the cockpit";
  if (ui.veilCopy) ui.veilCopy.textContent = "Reload the page. If the car is on, press Connect car.";
  document.querySelectorAll("#link-lamps .lamp").forEach((lamp) => {
    lamp.classList.toggle("is-lit", lamp.classList.contains("lamp-grey"));
  });
  const clusterCamera = $("cluster-camera");
  if (clusterCamera) {
    clusterCamera.textContent = "鏡頭 Off";
    clusterCamera.classList.remove("is-on");
  }
  previewWanted = false;
  if (videoOn) hideCameraPreview();
}

function noteServerOk() {
  serverMisses = 0;
}

function noteServerDown() {
  serverMisses += 1;
  if (serverMisses < 8) return;
  showServerOffline();
}

function fillCars(data) {
  const select = $("car-select");
  if (!select) return;
  const keep = select.value;
  select.replaceChildren();
  (data.cars || []).forEach((car) => {
    const option = document.createElement("option");
    option.value = car.id;
    const link = car.link === "bluetooth" ? "Bluetooth" : "Wi-Fi";
    option.textContent = `${car.name} · ${link}`;
    select.appendChild(option);
  });
  const preferred = [...select.options].some((option) => option.value === keep)
    ? keep
    : (data.selected || keep);
  if ([...select.options].some((option) => option.value === preferred)) select.value = preferred;
  if (data.usbNote) select.title = data.usbNote;
}

async function loadCars() {
  const select = $("car-select");
  if (!select) return;
  try {
    const response = await fetch("/api/cars");
    if (!response.ok) return;
    fillCars(await response.json());
  } catch (_error) {
    /* Keep the Wi-Fi car listed if the scan is slow. */
  }
}

$("car-select").addEventListener("change", async () => {
  try {
    applyStatus(await post("/api/car", { id: $("car-select").value }));
  } catch (error) {
    toast(error.message);
  }
});
loadCars();
setInterval(loadCars, 2000);

ui.connect.addEventListener("click", async () => {
  connecting = true;
  ui.connect.disabled = true;
  ui.connect.textContent = "Connecting...";
  try {
    const status = await post("/api/connect", {
      ip: "172.16.11.1",
      transport: "tcp",
      carId: $("car-select") ? $("car-select").value : "",
    }, 28000);
    connecting = false;
    applyStatus(status);
    if (!status.linked && status.reason) toast(status.reason);
  } catch (error) {
    connecting = false;
    ui.connect.disabled = false;
    ui.connect.textContent = "Connect car";
    if (ui.reason) ui.reason.textContent = error.message || "Could not connect to the selected car.";
    toast(error.message);
  }
});
ui.disconnect.addEventListener("click", async () => {
  setEstop(true);
  applyStatus(await post("/api/disconnect"));
});
ui.snap.addEventListener("click", () => takePhoto());
ui.record.addEventListener("click", () => recordAction("start"));

setInterval(sendDrive, 50);
setInterval(async () => {
  if (statusBusy) return;
  statusBusy = true;
  try {
    const response = await fetch("/api/status");
    if (!response.ok) throw new Error("status");
    noteServerOk();
    applyStatus(await response.json());
  } catch (_error) {
    noteServerDown();
  } finally {
    statusBusy = false;
  }
}, 1000);

function markKey(code, down) {
  document.querySelectorAll(`[data-drive="${code}"]`).forEach((button) => {
    button.classList.toggle("is-down", down);
  });
}

function locate() {
  if (!navigator.geolocation) {
    toast("This browser cannot read location.");
    return;
  }
  $("locate").disabled = true;
  $("locate-note").textContent = "Finding this computer…";
  navigator.geolocation.getCurrentPosition(async (position) => {
    const { latitude, longitude, accuracy } = position.coords;
    $("map-place").textContent = `${latitude.toFixed(5)}, ${longitude.toFixed(5)}`;
    $("locate-note").textContent = `This computer, within about ${Math.round(accuracy)} m. The car has no GPS of its own.`;
    $("map-pin").hidden = false;
    const pad = 0.008;
    const frame = $("map-frame");
    frame.hidden = false;
    frame.src = `https://www.openstreetmap.org/export/embed.html?bbox=${longitude - pad}%2C${latitude - pad}%2C${longitude + pad}%2C${latitude + pad}&layer=mapnik&marker=${latitude}%2C${longitude}`;
    try {
      const response = await fetch(`https://nominatim.openstreetmap.org/reverse?format=jsonv2&lat=${latitude}&lon=${longitude}`);
      if (response.ok) {
        const data = await response.json();
        const address = data.address || {};
        const shortName = [address.suburb || address.neighbourhood || address.road, address.city || address.town || address.state].filter(Boolean).join(", ");
        if (shortName) $("map-place").textContent = shortName;
      }
    } catch (_error) {
      /* Coordinates stay visible when the place name cannot be loaded. */
    }
    located = true;
    $("locate").disabled = false;
  }, (error) => {
    $("locate").disabled = false;
    $("locate-note").textContent = "Location was not allowed.";
    toast(error.message || "Allow location for this page, then try again.");
  }, { enableHighAccuracy: true, timeout: 12000 });
}

function setLayout(name) {
  if (!["guide", "panel", "focus"].includes(name)) name = "guide";
  document.body.classList.remove("layout-guide", "layout-panel", "layout-focus");
  document.body.classList.add(`layout-${name}`);
  document.querySelectorAll("[data-layout]").forEach((button) => {
    button.classList.toggle("is-on", button.dataset.layout === name);
  });
  localStorage.setItem("drive-layout", name);
  paintStick();
}

document.querySelectorAll("[data-layout]").forEach((button) => {
  button.addEventListener("click", () => setLayout(button.dataset.layout));
});
$("limit-down").addEventListener("click", () => setGear(Math.max(1, drive.gear - 1)));
$("limit-up").addEventListener("click", () => setGear(Math.min(3, drive.gear + 1)));
if ($("panel-scan")) {
  $("panel-scan").addEventListener("click", async () => {
    $("panel-scan").disabled = true;
    const previous = $("panel-scan").textContent;
    $("panel-scan").textContent = "Looking";
    try {
      const data = await fetch("/api/wifi").then((response) => response.json());
      if ($("tile-link") && !data.matches.length) $("tile-link").textContent = "Not found";
      else if ($("tile-link")) $("tile-link").textContent = data.matches[0];
    } catch (_error) {
      if ($("tile-link")) $("tile-link").textContent = "Try again";
    } finally {
      $("panel-scan").disabled = false;
      $("panel-scan").textContent = previous === "Looking" ? "Find Wi-Fi" : previous;
    }
  });
}
$("panel-snap").addEventListener("click", () => ui.snap.click());
$("panel-record").addEventListener("click", () => ui.record.click());
$("valet").addEventListener("click", () => {
  if (drive.estop) setEstop(false);
  else ui.connect.click();
});
document.querySelectorAll("[data-drive]").forEach((button) => {
  const code = button.dataset.drive;
  const press = (event) => {
    event.preventDefault();
    if (code === "Space" || code === "KeyQ") setMode("P");
    else drive.keys.add(code);
    button.classList.add("is-down");
  };
  const release = () => {
    if (code === "Space" || code === "KeyQ") return;
    drive.keys.delete(code);
    button.classList.remove("is-down");
  };
  button.addEventListener("pointerdown", press);
  button.addEventListener("pointerup", release);
  button.addEventListener("pointercancel", release);
  button.addEventListener("pointerleave", release);
});
$("locate").addEventListener("click", locate);
document.querySelectorAll("#prnd [data-mode], .cluster-gears [data-mode], .fs-gears [data-mode]").forEach((button) => {
  button.addEventListener("click", () => setMode(button.dataset.mode));
});
$("lights").addEventListener("click", toggleLights);
$("cluster-light").addEventListener("click", toggleLights);
const fsLightButton = $("fs-light");
if (fsLightButton) fsLightButton.addEventListener("click", toggleLights);
const fsPilotButton = $("fs-pilot");
if (fsPilotButton) fsPilotButton.addEventListener("click", () => $("autopilot").click());
async function toggleSmart() {
  choosePill("smart");
}
const unitToggle = $("unit-toggle");
if (unitToggle) {
  unitToggle.addEventListener("click", () => chooseSpeedUnit(speedUnit === "km/h" ? "m/m" : "km/h"));
}
const unitMeters = $("unit-mh");
if (unitMeters) unitMeters.addEventListener("click", () => chooseSpeedUnit("m/m"));
const unitKilometers = $("unit-kmh");
if (unitKilometers) unitKilometers.addEventListener("click", () => chooseSpeedUnit("km/h"));
const smartButton = $("ws-smart");
if (smartButton) smartButton.addEventListener("click", toggleSmart);
const fsSmartButton = $("fs-smart");
if (fsSmartButton) fsSmartButton.addEventListener("click", toggleSmart);
$("ws-pilot").addEventListener("click", () => $("autopilot").click());
$("fullscreen").addEventListener("click", () => {
  if (document.fullscreenElement) document.exitFullscreen();
  else ui.stage.requestFullscreen();
});
document.addEventListener("fullscreenchange", () => {
  const on = document.fullscreenElement === ui.stage;
  const button = $("fullscreen");
  button.classList.toggle("is-on", on);
  button.setAttribute("aria-label", on ? "Exit full screen" : "Full screen");
  button.querySelector(".fs-enter").hidden = on;
  button.querySelector(".fs-exit").hidden = !on;
});
$("autopilot").addEventListener("click", async () => {
  const turningOn = !$("autopilot").classList.contains("is-on");
  if (turningOn) setMode("D");
  else setMode("P");
  try {
    applyStatus(await post("/api/autopilot", { on: turningOn }));
  } catch (error) {
    toast(error.message);
  }
});
$("media-rec").addEventListener("click", () => recordAction(drive.recording ? "stop" : "start"));
$("media-pause").addEventListener("click", () => recordAction(drive.paused ? "resume" : "pause"));
$("media-stop").addEventListener("click", () => recordAction("stop"));
$("media-play").addEventListener("click", () => {
  const video = $("video-preview");
  if (video.paused) video.play();
  else video.pause();
});
$("media-close").addEventListener("click", () => { $("media-dock").hidden = true; });
$("shot-save").addEventListener("click", () => saveShot());
$("shot-close").addEventListener("click", clearShot);
document.querySelectorAll("#rec-pad [data-rec]").forEach((button, index) => {
  button.addEventListener("click", () => {
    recDock.index = index;
    if (!recDock.open) openRecPad();
    paintRecPad();
    triggerRecPad();
  });
});
$("record-pause").addEventListener("click", () => recordAction(drive.paused ? "resume" : "pause"));
$("record-stop").addEventListener("click", () => recordAction("stop"));
$("clip-save").addEventListener("click", () => saveClip());
$("clip-close").addEventListener("click", clearClip);

function toggleLights() {
  choosePill("lights");
}

function showMedia(kind, href, label) {
  const dock = $("media-dock");
  const photo = $("photo-preview");
  const video = $("video-preview");
  dock.hidden = false;
  photo.hidden = kind !== "photo";
  video.hidden = kind !== "video";
  if (kind === "photo") photo.src = href;
  if (kind === "video") {
    video.src = href;
    video.pause();
  }
  $("media-open").href = href;
  $("media-open").setAttribute("download", href.split("/").pop());
  $("media-state").textContent = label;
}

let lastShot = null;
let lastClip = null;
let wasRecording = false;

async function takePhoto(options) {
  const direct = Boolean(options && options.direct);
  if (!videoOn) {
    toast(direct ? "Turn the camera on before the snapshot." : "Turn the camera on before pressing C.");
    return;
  }
  const serial = ++shotSerial;
  try {
    const data = await post("/api/snapshot");
    if (serial !== shotSerial) {
      if (direct) await post("/api/snapshot/delete", { file: data.file });
      return;
    }
    const blob = await (await fetch(data.href)).blob();
    if (serial !== shotSerial) {
      if (direct) await post("/api/snapshot/delete", { file: data.file });
      return;
    }
    if (lastShot && lastShot.url) URL.revokeObjectURL(lastShot.url);
    const url = URL.createObjectURL(blob);
    lastShot = { file: data.file, blob, url };
    lastSavedFile = data.file;
    const image = $("shot-img");
    $("shot").hidden = false;
    image.src = url;
    if (direct) toast("Snapshot saved.");
  } catch (error) {
    toast(error.message);
  }
}

async function deleteShot() {
  shotSerial += 1;
  const file = (lastShot && lastShot.file) || lastSavedFile;
  clearShot();
  lastSavedFile = null;
  if (!file) return;
  try {
    await post("/api/snapshot/delete", { file });
    toast("Snapshot deleted.");
  } catch (error) {
    toast(error.message);
  }
}

function clearShot() {
  if (lastShot && lastShot.url) URL.revokeObjectURL(lastShot.url);
  lastShot = null;
  $("shot-img").removeAttribute("src");
  $("shot").hidden = true;
}

async function saveShot() {
  if (!lastShot) return;
  const name = lastShot.file || "snapshot.jpg";
  if (window.showSaveFilePicker) {
    try {
      const handle = await window.showSaveFilePicker({
        suggestedName: name,
        types: [{ description: "JPEG photo", accept: { "image/jpeg": [".jpg"] } }],
      });
      const writable = await handle.createWritable();
      await writable.write(lastShot.blob);
      await writable.close();
      toast("Snapshot saved.");
    } catch (error) {
      if (error.name !== "AbortError") toast(error.message);
    }
    return;
  }
  const link = document.createElement("a");
  link.href = lastShot.url;
  link.download = name;
  link.click();
}

async function recordAction(action) {
  if ((action === "start" || action === "toggle") && !videoOn && !drive.recording) {
    toast("Turn the camera on before recording.");
    return;
  }
  try {
    const status = await post("/api/record", { action });
    drive.recording = status.recording;
    drive.paused = Boolean(status.paused);
    applyStatus(status);
    if (status.reason && !status.recording && action === "start") toast(status.reason);
  } catch (error) {
    toast(error.message);
  }
}

function clearClip() {
  if (lastClip && lastClip.url) URL.revokeObjectURL(lastClip.url);
  lastClip = null;
  const video = $("clip-video");
  video.removeAttribute("src");
  video.load();
  $("clip").hidden = true;
}

async function presentClip(file) {
  let playName = file;
  if (/\.mpg$/i.test(file)) {
    const converted = await post("/api/clip/playable", { file });
    if (!converted.ok || !converted.file) {
      toast(converted.error || "This video cannot play in the browser.");
      return;
    }
    playName = converted.file;
  }
  const response = await fetch(`/captures/${playName}`);
  if (!response.ok) return;
  const blob = new Blob([await response.arrayBuffer()], { type: "video/mp4" });
  if (lastClip && lastClip.url) URL.revokeObjectURL(lastClip.url);
  const url = URL.createObjectURL(blob);
  lastClip = { file: playName, blob, url };
  const video = $("clip-video");
  video.src = url;
  video.load();
  $("clip").hidden = false;
  const played = video.play();
  if (played) played.catch(() => {});
}

async function saveClip() {
  if (!lastClip) return;
  const name = lastClip.file || "clip.mp4";
  if (window.showSaveFilePicker) {
    try {
      const handle = await window.showSaveFilePicker({
        suggestedName: name,
        types: [{ description: "MP4 video", accept: { "video/mp4": [".mp4"] } }],
      });
      const writable = await handle.createWritable();
      await writable.write(lastClip.blob);
      await writable.close();
      toast("Video saved.");
    } catch (error) {
      if (error.name !== "AbortError") toast(error.message);
    }
    return;
  }
  const link = document.createElement("a");
  link.href = lastClip.url;
  link.download = name;
  link.click();
}

const helpPages = [...document.querySelectorAll(".help-page")];
let helpIndex = 0;

function showHelp(index) {
  helpIndex = (index + helpPages.length) % helpPages.length;
  helpPages.forEach((page, number) => { page.hidden = number !== helpIndex; });
  $("help-count").textContent = `${helpIndex + 1} / ${helpPages.length}`;
  $("help-next").textContent = helpIndex === helpPages.length - 1 ? "Done" : "Next";
}

$("help-open").addEventListener("click", () => {
  showHelp(0);
  $("help-book").showModal();
});
$("help-close").addEventListener("click", () => $("help-book").close());
$("help-next").addEventListener("click", () => {
  if (helpIndex === helpPages.length - 1) $("help-book").close();
  else showHelp(helpIndex + 1);
});
$("help-prev").addEventListener("click", () => showHelp(helpIndex - 1));

const asked = new URLSearchParams(location.search).get("layout");
setLayout(asked || localStorage.getItem("drive-layout") || "guide");

const stations = [
  { name: "Groove Salad", url: "https://ice6.somafm.com/groovesalad-128-mp3" },
  { name: "Secret Agent", url: "https://ice6.somafm.com/secretagent-128-mp3" },
  { name: "Drone Zone", url: "https://ice6.somafm.com/dronezone-128-mp3" },
  { name: "Indie Pop", url: "https://ice6.somafm.com/indiepop-128-mp3" },
  { name: "Radio Paradise", url: "https://stream.radioparadise.com/mp3-128" },
];
const radio = $("radio-audio");
let currentStation = localStorage.getItem("radio-url") || "";

stations.forEach((station) => {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = station.name;
  button.dataset.url = station.url;
  if (station.url === currentStation) button.classList.add("is-on");
  button.addEventListener("click", () => {
    currentStation = station.url;
    $("radio-custom").value = "";
    document.querySelectorAll("#station-list button").forEach((item) => item.classList.remove("is-on"));
    button.classList.add("is-on");
    playRadio(station.url, station.name);
  });
  $("station-list").appendChild(button);
});

radio.volume = Number($("radio-volume").value);
$("radio-volume").addEventListener("input", () => { radio.volume = Number($("radio-volume").value); });

function playRadio(url, label) {
  if (!url) {
    toast("Choose a station or paste a stream address.");
    return;
  }
  radio.src = url;
  radio.play().then(() => {
    localStorage.setItem("radio-url", url);
    $("radio-now").textContent = `Playing ${label || url}`;
    $("ws-track").textContent = label || "Radio";
  }).catch(() => {
    $("radio-now").textContent = "This stream did not start. Try another station, or switch off the car Wi-Fi so this PC has internet.";
  });
}

$("radio-play").addEventListener("click", () => {
  const custom = $("radio-custom").value.trim();
  if (custom) {
    document.querySelectorAll("#station-list button").forEach((item) => item.classList.remove("is-on"));
    playRadio(custom, "custom stream");
    return;
  }
  const selected = document.querySelector("#station-list button.is-on");
  playRadio(selected ? selected.dataset.url : currentStation, selected ? selected.textContent : "radio");
});
$("radio-stop").addEventListener("click", () => {
  radio.pause();
  $("radio-now").textContent = "Stopped.";
});
radio.addEventListener("error", () => {
  $("radio-now").textContent = "The station could not be reached from this network.";
});

document.querySelectorAll("[data-sound]").forEach((button) => {
  button.addEventListener("click", () => {
    const youtube = button.dataset.sound === "youtube";
    document.querySelectorAll("[data-sound]").forEach((item) => item.classList.toggle("is-on", item === button));
    $("radio-panel").hidden = youtube;
    $("youtube-panel").hidden = !youtube;
    if (youtube) radio.pause();
  });
});

function youtubeEmbed(input) {
  const value = input.trim();
  const list = value.match(/[?&]list=([A-Za-z0-9_-]+)/);
  if (list) return `https://www.youtube-nocookie.com/embed/videoseries?list=${list[1]}`;
  const short = value.match(/youtu\.be\/([A-Za-z0-9_-]{6,})/);
  const watch = value.match(/[?&]v=([A-Za-z0-9_-]{6,})/);
  const id = (short && short[1]) || (watch && watch[1]);
  if (id) return `https://www.youtube-nocookie.com/embed/${id}?rel=0`;
  if (/^[A-Za-z0-9_-]{11}$/.test(value)) return `https://www.youtube-nocookie.com/embed/${value}?rel=0`;
  if (/^[A-Za-z0-9_-]{13,}$/.test(value)) return `https://www.youtube-nocookie.com/embed/videoseries?list=${value}`;
  return "";
}

function loadYoutube(input) {
  const src = youtubeEmbed(input);
  if (!src) {
    $("yt-note").textContent = "Paste a YouTube playlist link, a video link, or the list id.";
    return;
  }
  localStorage.setItem("yt-url", input.trim());
  $("yt-frame").innerHTML = `<iframe src="${src}" title="YouTube playlist" allow="autoplay; encrypted-media; picture-in-picture" allowfullscreen></iframe>`;
  $("yt-note").textContent = "Playing. Use the player for next, previous, and pause. This needs normal internet, not the car Wi-Fi.";
  $("ws-track").textContent = "YouTube";
}

$("yt-load").addEventListener("click", () => loadYoutube($("yt-url").value));
$("yt-url").addEventListener("keydown", (event) => {
  if (event.code === "Enter") {
    event.preventDefault();
    loadYoutube($("yt-url").value);
  }
});
$("yt-clear").addEventListener("click", () => {
  $("yt-frame").replaceChildren();
  $("yt-note").textContent = "Cleared.";
});
const savedYoutube = localStorage.getItem("yt-url");
if (savedYoutube) $("yt-url").value = savedYoutube;
if (new URLSearchParams(location.search).get("help") === "1") {
  showHelp(0);
  $("help-book").showModal();
}
paintStick();
setGear(1);
focusId = "connect";
paintFocus();

function setVoiceLights(on) {
  pillChoice.lights = on;
  drive.lights = on;
  paintChoicePills();
  post("/api/lights", { on }).catch(() => {});
}

function holdVoice(steer, throttle, mode, ms) {
  if (mode) setMode(mode);
  voiceHold.steer = steer;
  voiceHold.throttle = throttle;
  voiceHold.until = performance.now() + ms;
}

function runVoiceSkill(reply) {
  if (!reply.act) return;
  if (reply.skill === "connect" && ui.connect && !ui.connect.disabled) ui.connect.click();
  if (reply.skill === "disconnect" && ui.disconnect && !ui.disconnect.disabled) ui.disconnect.click();
  if (reply.skill === "stop") {
    voiceHold.until = 0;
    setEstop(true);
  }
  if (reply.skill === "forward") holdVoice(0, 0.45, "D", 1200);
  if (reply.skill === "back") holdVoice(0, -0.45, "R", 1200);
  if (reply.skill === "left") holdVoice(-0.8, 0.35, "D", 900);
  if (reply.skill === "right") holdVoice(0.8, 0.35, "D", 900);
  if (reply.skill === "center") holdVoice(0, 0, drive.mode === "P" ? "D" : drive.mode, 200);
  if (reply.skill === "lights-on") setVoiceLights(true);
  if (reply.skill === "lights-off") setVoiceLights(false);
  if (reply.skill === "slow") setGear(1);
  if (reply.skill === "cruise") setGear(2);
  if (reply.skill === "fast") setGear(3);
}

function voiceLang() {
  return $("voice-lang") ? $("voice-lang").value : "zh-CN";
}

function sayVoice(text) {
  const log = $("voice-log");
  if (!log || !text) return;
  const line = document.createElement("p");
  line.textContent = text;
  log.appendChild(line);
  log.scrollTop = log.scrollHeight;
}

async function askVoice(text) {
  const heard = String(text || "").trim();
  if (!heard) return;
  const log = $("voice-log");
  if (log) {
    const line = document.createElement("p");
    line.className = "you";
    line.textContent = heard;
    log.appendChild(line);
  }
  const state = $("voice-state");
  if (state) state.textContent = "Thinking";
  try {
    const chosen = $("voice-model") ? $("voice-model").selectedOptions[0] : null;
    const reply = await post("/api/voice", {
      text: heard,
      model: chosen ? chosen.value : "cockpit",
      params: chosen && chosen.dataset.params ? JSON.parse(chosen.dataset.params) : [],
      culture: voiceLang(),
    });
    runVoiceSkill(reply);
    sayVoice(reply.say || "");
    if (state) state.textContent = "Ready";
  } catch (error) {
    if (state) state.textContent = "Ready";
    sayVoice(error.message || "The voice skill did not answer.");
  }
}

function voiceIdle() {
  const talk = $("voice-talk");
  if (!talk) return;
  talk.classList.remove("is-on");
  talk.textContent = "Talk";
  talk.disabled = false;
  const state = $("voice-state");
  if (state && state.textContent === "Listening") state.textContent = "Ready";
}

function fillVoiceModels(data) {
  const select = $("voice-model");
  const note = $("voice-key-note");
  if (note && data.reason) note.textContent = data.reason;
  if (!select) return;
  const keep = select.value;
  select.replaceChildren();
  const local = document.createElement("option");
  local.value = "cockpit";
  local.textContent = "Cockpit skills, on this computer";
  select.appendChild(local);
  (data.models || []).forEach((model) => {
    const option = document.createElement("option");
    option.value = model.id;
    option.dataset.params = JSON.stringify(model.params || []);
    option.textContent = model.name || model.id;
    select.appendChild(option);
  });
  if ([...select.options].some((option) => option.value === keep)) select.value = keep;
}

async function loadVoiceModels() {
  try {
    const response = await fetch("/api/voice/models");
    fillVoiceModels(await response.json());
  } catch (_error) {
    const note = $("voice-key-note");
    if (note) note.textContent = "Could not reach the cockpit for the model list.";
  }
}

if ($("voice-connect")) {
  $("voice-connect").addEventListener("click", async () => {
    const note = $("voice-key-note");
    if (note) note.textContent = "Asking Cursor for models...";
    try {
      const key = $("voice-key").value.trim();
      if (!key) {
        await loadVoiceModels();
        return;
      }
      fillVoiceModels(await post("/api/voice/key", { key }));
      $("voice-key").value = "";
    } catch (error) {
      if (note) note.textContent = error.message;
    }
  });
  loadVoiceModels();
}

if ($("voice-talk")) {
  let listenAbort = null;
  $("voice-talk").addEventListener("click", async () => {
    if (listenAbort) {
      listenAbort.abort();
      post("/api/voice/stop", {}).catch(() => {});
      listenAbort = null;
      voiceIdle();
      return;
    }
    const control = new AbortController();
    listenAbort = control;
    $("voice-talk").classList.add("is-on");
    $("voice-talk").textContent = "Stop";
    $("voice-state").textContent = "Listening";
    try {
      const response = await fetch("/api/voice/listen", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ culture: voiceLang() }),
        signal: control.signal,
      });
      const heard = await response.json();
      if (!response.ok) throw new Error(heard.error || "Could not hear.");
      if (listenAbort !== control) return;
      listenAbort = null;
      voiceIdle();
      if (heard.stopped) return;
      if (heard.text) await askVoice(heard.text);
      else sayVoice(heard.say || "I didn't hear anything. Press Talk and speak.");
    } catch (error) {
      if (error.name === "AbortError") return;
      listenAbort = null;
      voiceIdle();
      sayVoice(error.message || "Could not hear.");
    }
  });
  document.querySelectorAll("#voice-card [data-skill]").forEach((button) => {
    button.addEventListener("click", () => {
      let phrase = button.dataset.skill;
      if (phrase === "lights on" && pillChoice.lights) phrase = "lights off";
      askVoice(phrase);
    });
  });
}
