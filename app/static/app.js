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
  pointer: false,
  stickX: 0,
  stickY: 0,
  keys: new Set(),
};

const GEAR_SPEED = { 1: 1.7, 2: 2.5, 3: 3.0 };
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

function setGear(gear) {
  drive.gear = gear;
  document.querySelectorAll(".gear").forEach((button) => {
    button.classList.toggle("is-on", Number(button.dataset.gear) === gear);
  });
  const names = { 1: "Slow", 2: "Cruise", 3: "Fast" };
  ui.pillGear.textContent = `${names[gear]} · ${GEAR_SPEED[gear].toFixed(1)} km/h`;
  const modeLabel = $("ws-mode");
  if (modeLabel) modeLabel.textContent = names[gear].toUpperCase();
  const fsMode = $("fs-mode");
  if (fsMode) fsMode.textContent = names[gear].toUpperCase();
  const limitLabel = $("ws-limit");
  if (limitLabel) limitLabel.textContent = GEAR_SPEED[gear].toFixed(1);
  $("limit-read").textContent = GEAR_SPEED[gear].toFixed(1);
  $("tile-limit").textContent = GEAR_SPEED[gear].toFixed(1);
}

function setMode(mode) {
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
}

function setEstop(on) {
  if (on) setMode("P");
  else if (drive.mode === "P" || drive.mode === "N") setMode("D");
}

function rawCommand() {
  const pad = gamepadCommand();
  if (pad) return pad;
  if (drive.keys.size) return keyAxes();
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

function stickCommand() {
  const raw = rawCommand();
  if (raw.throttle < -0.08 && drive.mode !== "R") setMode("R");
  else if (raw.throttle > 0.08 && drive.mode !== "D") setMode("D");
  if (drive.mode === "P") return { steer: 0, throttle: 0 };
  if (drive.mode === "N") return { steer: raw.steer, throttle: 0 };
  if (drive.mode === "R") return { steer: raw.steer, throttle: Math.min(0, raw.throttle) };
  return { steer: raw.steer, throttle: Math.max(0, raw.throttle) };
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

function paintWheel(steer) {
  const wheel = $("wheel");
  if (!wheel) return;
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

function paintStick() {
  const size = ui.stick.clientWidth || 210;
  const knob = ui.knob.offsetWidth || 64;
  const travel = (size - knob) / 2;
  const origin = (size - knob) / 2;
  ui.knob.style.left = `${origin + drive.stickX * travel}px`;
  ui.knob.style.top = `${origin - drive.stickY * travel}px`;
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
  if (window.laneScene) window.laneScene.setDrive(shownSteer, liveShown);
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

function applyPxn(status) {
  if (status) noteRtClicks(status.pxnClicks);
  pxnLive = Boolean(status && status.pxn);
  if (!pxnLive) return;
  hardware.present = true;
  hardware.steer = Number(status.steer) || 0;
  hardware.throttle = Number(status.throttle) || 0;
  if (status.gear && status.gear !== drive.gear) setGear(status.gear);
  if (hardware.throttle > 0.08) setMode("D");
  else if (hardware.throttle < -0.08) setMode("R");
  paintWheel(hardware.steer);
  paintMeters(hardware.steer, hardware.throttle);
}

let panelWasOff = false;

function resetDrivePanel() {
  setMode("N");
  setGear(1);
  drive.lights = false;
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

function applyStatus(status) {
  applyPxn(status);
  if (ui.reason) ui.reason.textContent = status.reason || "";
  ui.rtsp.textContent = status.rtsp;
  ui.pillLink.textContent = status.linked ? "Connected" : "Not connected";
  ui.pillLink.className = `pill ${status.linked ? "ok" : "bad"}`;
  ui.disconnect.disabled = !status.linked;
  if (!connecting) {
    ui.connect.textContent = status.linked ? "Connected" : "Connect car";
    ui.connect.disabled = Boolean(status.linked);
  }
  const videoLabel = { idle: "Camera off", starting: "Starting camera", live: "Camera on", error: "Camera problem" };
  ui.pillVideo.textContent = videoLabel[status.video] || status.video;
  ui.pillVideo.className = `pill ${status.video === "live" ? "ok" : status.video === "error" ? "bad" : "warn"}`;
  ui.packets.textContent = `Commands ${status.packets}`;
  ui.frames.textContent = `Pictures ${status.frames}`;
  ui.record.disabled = status.video !== "live" && !status.recording;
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
  const cameraText = status.video === "live" ? "鏡頭 On" : status.video === "starting" ? "鏡頭 …" : "鏡頭 Off";
  if (clusterCamera) clusterCamera.textContent = cameraText;
  const fsCamera = $("fs-camera");
  if (fsCamera) fsCamera.textContent = cameraText;
  if (status.temperature && $("readout-temp")) $("readout-temp").textContent = status.temperature;
  if (status.temperature && $("fs-temp")) $("fs-temp").textContent = status.temperature;
  const camNote = $("cam-note");
  if (camNote) {
    camNote.textContent = status.video === "live"
      ? ""
      : status.linked
        ? "Camera is starting. Stay on the car Wi-Fi."
        : "Join WL_FPV_CAR, then press Connect car. The picture only plays on that network.";
  }
  if (!located) $("map-place").textContent = status.linked ? status.carIp : "Camera Wi-Fi";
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
  const autoNote = $("auto-note");
  if (autoNote) autoNote.textContent = status.autoNote || "";
  ui.rec.hidden = !status.recording;
  if (wasRecording && !status.recording && status.recordFile) presentClip(status.recordFile);
  wasRecording = Boolean(status.recording);
  if (status.recordFile && status.recording) ui.media.textContent = `Recording ${status.recordFile}`;
  const mediaPath = $("media-path");
  if (mediaPath && status.capturesPath) mediaPath.textContent = status.capturesPath;
  const live = status.video === "live";
  ui.stage.classList.toggle("live", live);
  if (live) {
    if (status.frames !== lastFrames) {
      lastFrames = status.frames;
      lastFrameAt = Date.now();
    } else if (videoOn && lastFrameAt && Date.now() - lastFrameAt > 1200) {
      ui.video.src = `/video.mjpg?t=${Date.now()}`;
      lastFrameAt = Date.now();
    }
  }
  const routeWait = $("route-wait");
  if (live && !videoOn) {
    ui.video.hidden = false;
    ui.video.src = `/video.mjpg?t=${Date.now()}`;
    if (routeWait) routeWait.hidden = true;
    videoOn = true;
  }
  if (!live && videoOn && status.video !== "starting") {
    ui.video.removeAttribute("src");
    ui.video.hidden = true;
    if (routeWait) routeWait.hidden = false;
    renderBlocks([]);
    videoOn = false;
  }
  if (status.carOff && !panelWasOff) resetDrivePanel();
  panelWasOff = Boolean(status.carOff);
  if (!status.linked || status.carOff) {
    ui.veilTitle.textContent = "Connect the camera, then drive";
    ui.veilCopy.textContent = "The USB cable only charges the car. Picture and steering use the camera’s own Wi-Fi.";
  } else if (status.video === "error") {
    ui.veilTitle.textContent = "The picture stopped";
    ui.veilCopy.textContent = status.reason || "Starting the camera again.";
  } else if (!live) {
    ui.veilTitle.textContent = "Starting the camera";
    ui.veilCopy.textContent = status.reason;
  }
}

async function post(url, body) {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Request failed");
  return data;
}

async function sendDrive() {
  const command = stickCommand();
  const steer = command.steer;
  if (!pxnLive) paintMeters(steer, command.throttle);
  try {
    const status = await post("/api/drive", {
      steer,
      throttle: command.throttle,
      gear: drive.gear,
      estop: drive.estop,
    });
    ui.packets.textContent = `Commands ${status.packets}`;
    applyPxn(status);
  } catch (_error) {
    ui.pillLink.textContent = "Not connected";
    ui.pillLink.className = "pill bad";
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

wheelEl.addEventListener("pointerdown", (event) => {
  wheelEl.setPointerCapture(event.pointerId);
  wheelEl.classList.add("is-turning");
  wheelDrag = { angle: wheelAngle(event), steer: drive.stickX };
});
wheelEl.addEventListener("pointermove", (event) => {
  if (!wheelDrag) return;
  let delta = wheelAngle(event) - wheelDrag.angle;
  if (delta > Math.PI) delta -= Math.PI * 2;
  if (delta < -Math.PI) delta += Math.PI * 2;
  drive.stickX = Math.max(-1, Math.min(1, wheelDrag.steer + delta / (Math.PI / 2)));
  wheelEl.style.transformOrigin = "center center";
  wheelEl.style.transform = `translateX(-50%) rotate(${drive.stickX * 90}deg)`;
  paintStick();
});
function releaseWheel() {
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
}, { once: true });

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
  const dialText = dialShown.toFixed(1);
  const liveText = dialText;
  ui.speed.textContent = dialText;
  const fsSpeed = $("fs-speed");
  if (fsSpeed) fsSpeed.textContent = dialText;
  paintGauge(dialShown);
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
  if (!img || img.hidden || !img.naturalWidth) {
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
    const i = (y * width + x) * 4;
    return (pixels[i] + pixels[i + 1] + pixels[i + 2]) / 3;
  };
  let floorSum = 0;
  let floorCount = 0;
  const floorTop = Math.floor(height * 0.78);
  const floorLeft = Math.floor(width * 0.38);
  const floorRight = Math.floor(width * 0.62);
  for (let y = floorTop; y < height; y += 1) {
    for (let x = floorLeft; x < floorRight; x += 1) {
      floorSum += tone(x, y);
      floorCount += 1;
    }
  }
  const floor = floorSum / floorCount;
  const cols = 7;
  const rows = 4;
  const y0 = Math.floor(height * 0.38);
  const hits = [];
  for (let row = 0; row < rows; row += 1) {
    const top = y0 + Math.floor(row * (height - y0) / rows);
    const bottom = y0 + Math.floor((row + 1) * (height - y0) / rows);
    const rowHits = [];
    for (let col = 0; col < cols; col += 1) {
      const left = Math.floor(col * width / cols);
      const right = Math.floor((col + 1) * width / cols);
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
      const bright = sum / count;
      const texture = edgeCount ? edge / edgeCount : 0;
      if (floor - bright > 34 && texture > 11) {
        rowHits.push({ col, bright });
      }
    }
    if (rowHits.length === 0 || rowHits.length > cols / 2) continue;
    let group = [rowHits[0]];
    const flush = () => {
      const center = group.reduce((sum, cell) => sum + cell.col, 0) / group.length;
      hits.push({
        x: (center + 0.5) / cols,
        row,
        rows,
        score: floor - (group.reduce((sum, cell) => sum + cell.bright, 0) / group.length),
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
  renderBlocks(hits.slice(0, 4));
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
  if (event.target.closest("input, textarea, select")) return;
  if (event.code === "KeyH" || event.key === "h" || event.key === "H") {
    event.preventDefault();
    if (!event.repeat) startHorn();
    return;
  }
  if (event.repeat) return;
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
  if (event.code === "KeyH") stopHorn();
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

ui.connect.addEventListener("click", async () => {
  connecting = true;
  ui.connect.disabled = true;
  ui.connect.textContent = "Connecting...";
  try {
    const status = await post("/api/connect", { ip: "172.16.11.1", transport: "tcp" });
    connecting = false;
    applyStatus(status);
    if (!status.linked && status.reason) toast(status.reason);
  } catch (error) {
    connecting = false;
    ui.connect.disabled = false;
    ui.connect.textContent = "Connect car";
    if (ui.reason) ui.reason.textContent = "Fail to connect the car due to the car is not switched on";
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
  try {
    applyStatus(await fetch("/api/status").then((response) => response.json()));
  } catch (_error) {
    ui.pillLink.textContent = "App offline";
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
document.querySelectorAll("#prnd [data-mode]").forEach((button) => {
  button.addEventListener("click", () => setMode(button.dataset.mode));
});
$("lights").addEventListener("click", toggleLights);
$("cluster-light").addEventListener("click", toggleLights);
const fsLightButton = $("fs-light");
if (fsLightButton) fsLightButton.addEventListener("click", toggleLights);
const fsPilotButton = $("fs-pilot");
if (fsPilotButton) fsPilotButton.addEventListener("click", () => $("autopilot").click());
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
$("record-pause").addEventListener("click", () => recordAction(drive.paused ? "resume" : "pause"));
$("record-stop").addEventListener("click", () => recordAction("stop"));
$("clip-save").addEventListener("click", () => saveClip());
$("clip-close").addEventListener("click", clearClip);

function toggleLights() {
  drive.lights = !drive.lights;
  const label = drive.lights ? "Lights on" : "Lights off";
  $("lights").textContent = label;
  $("lights").classList.toggle("is-on", drive.lights);
  const clusterLight = $("cluster-light");
  if (clusterLight) {
    clusterLight.textContent = label;
    clusterLight.classList.toggle("is-on", drive.lights);
  }
  const fsLight = $("fs-light");
  if (fsLight) {
    fsLight.textContent = label;
    fsLight.classList.toggle("is-on", drive.lights);
  }
  $("car-art").classList.toggle("lights-on", drive.lights);
  if (window.laneScene) window.laneScene.setLights(drive.lights);
  post("/api/lights", { on: drive.lights }).then((status) => {
    if (!status.linked) toast("Connect the car to switch the lamps on the car.");
  }).catch((error) => toast(error.message));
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
  const response = await fetch(`/captures/${file}`);
  if (!response.ok) return;
  const blob = await response.blob();
  if (lastClip && lastClip.url) URL.revokeObjectURL(lastClip.url);
  const url = URL.createObjectURL(blob);
  lastClip = { file, blob, url };
  const video = $("clip-video");
  video.src = url;
  $("clip").hidden = false;
}

async function saveClip() {
  if (!lastClip) return;
  const name = lastClip.file || "clip.mpg";
  if (window.showSaveFilePicker) {
    try {
      const handle = await window.showSaveFilePicker({
        suggestedName: name,
        types: [{ description: "MPEG video", accept: { "video/mpeg": [".mpg"] } }],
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
