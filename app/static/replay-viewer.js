// The 3D replay: the same simulation the clip shows, rebuilt so it can be turned
// around.
//
// A clip is one camera angle of a rollout. This loads the body poses that
// rollout recorded -- every rigid body's world position and orientation, frame
// by frame -- puts the robot's own meshes on those bodies, and lets the visitor
// orbit, zoom, scrub and slow down. Nothing is re-simulated in the browser: the
// motion is exactly what MuJoCo produced, which is what makes it worth showing
// next to the clip rather than instead of it.
//
// Everything here is progressive enhancement. Without JavaScript the section
// says so; if WebGL or a fetch fails it says that instead of leaving an empty
// box that looks like it is still loading.

// three.js is imported at run time, from a URL the page supplies with a version
// on it. A static `import` would be simpler, but nginx serves /assets/ as
// immutable and a static import inside a module cannot carry a cache-buster.
let THREE = null;

const configEl = document.getElementById("replay-config");
const root = document.getElementById("replay");

if (configEl && root) {
  start(root, JSON.parse(configEl.textContent)).catch((err) => {
    fail(root, err);
  });
}

function fail(rootEl, err) {
  const box = rootEl.querySelector(".replay__fallback");
  if (!box) return;
  box.hidden = false;
  box.textContent = "三维回放没能加载出来（" + (err && err.message ? err.message : err) + "）。上面的视频不受影响。";
  rootEl.classList.add("replay--failed");
  if (window.console) console.warn("replay: " + (err && err.stack ? err.stack : err));
}

async function fetchJson(url) {
  const response = await fetch(url, { credentials: "same-origin" });
  if (!response.ok) throw new Error(url + " -> HTTP " + response.status);
  return response.json();
}

async function fetchBuffer(url) {
  const response = await fetch(url, { credentials: "same-origin" });
  if (!response.ok) throw new Error(url + " -> HTTP " + response.status);
  return response.arrayBuffer();
}

// MuJoCo is z-up and three.js is y-up. Rather than convert every pose, the whole
// scene lives under one group rotated a quarter turn about X: (x, y, z) becomes
// (x, z, -y), so MuJoCo's up is three's up.
function makeWorld() {
  const world = new THREE.Group();
  world.rotation.x = -Math.PI / 2;
  return world;
}

function buildRobot(sceneDoc, meshBuffer, world) {
  const vertexBase = 0;
  const faceBase = sceneDoc.vertexBytes;
  const IndexArray = sceneDoc.faceIndexBytes === 2 ? Uint16Array : Uint32Array;
  const indexBytes = sceneDoc.faceIndexBytes;

  // One geometry per mesh, shared by every geom that uses it.
  const geometries = sceneDoc.meshes.map((mesh) => {
    const positions = new Float32Array(
      meshBuffer,
      vertexBase + mesh.vertexOffset * 12,
      mesh.vertexCount * 3
    );
    const indices = new IndexArray(
      meshBuffer,
      faceBase + mesh.faceOffset * 3 * indexBytes,
      mesh.faceCount * 3
    );
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
    geometry.setIndex(new THREE.BufferAttribute(indices, 1));
    // No vertex normals here on purpose. MuJoCo draws a mesh one triangle at a
    // time, with each triangle's own normal -- a cube comes out with flat
    // faces and hard edges. Averaging normals over the vertices the mesh
    // happens to share rounds those edges off, and the duck stops looking like
    // the duck in the clip beside it. The material below shades flat for the
    // same reason MuJoCo does.
    return geometry;
  });

  const bodies = sceneDoc.bodies.map((name) => {
    const group = new THREE.Group();
    group.name = name;
    world.add(group);
    return group;
  });

  const materials = new Map();
  for (const geom of sceneDoc.geoms) {
    const key = geom.rgba.join(",");
    let material = materials.get(key);
    if (!material) {
      material = new THREE.MeshStandardMaterial({
        // MuJoCo's rgba are sRGB; three works in linear, so say which one these
        // are or every part comes out paler than the clip shows it.
        color: new THREE.Color().setRGB(
          geom.rgba[0],
          geom.rgba[1],
          geom.rgba[2],
          THREE.SRGBColorSpace
        ),
        roughness: 0.55,
        metalness: 0.05,
        // One normal per triangle, the way MuJoCo draws the clip. Smooth
        // shading here rounds every edge of every part off, and the duck in
        // the 3D view stops matching the duck in the video next to it.
        flatShading: true,
      });
      materials.set(key, material);
    }
    const mesh = new THREE.Mesh(geometries[geom.mesh], material);
    mesh.position.set(geom.pos[0], geom.pos[1], geom.pos[2]);
    // MuJoCo stores quaternions as (w, x, y, z); three wants (x, y, z, w).
    mesh.quaternion.set(geom.quat[1], geom.quat[2], geom.quat[3], geom.quat[0]);
    // The clip casts a shadow on the floor; without one the duck looks pasted
    // onto the grid rather than standing on it.
    mesh.castShadow = true;
    mesh.receiveShadow = true;
    bodies[geom.body].add(mesh);
  }
  return bodies;
}

// The floor, in MuJoCo's own coordinates: this group is already rotated so that
// MuJoCo's z is three's y, so a plane geometry (which lies in three's XY, facing
// +Z) lands on MuJoCo's ground with no rotation of its own. Rotating it again
// would stand it up as a wall behind the duck.
function buildFloor(sceneDoc, world, renderer) {
  if (!sceneDoc.floor) return null;
  // Squares small enough to read the duck's travel against, with a lighter line
  // every half metre so the scale is visible without counting squares.
  const SQUARE = 0.1; // metres
  const BLOCK = 0.5; // metres between grid lines
  const SIZE = 60; // metres of floor; the fog hides where it ends
  const PX = 100; // texture pixels across one block
  const perBlock = Math.round(BLOCK / SQUARE);
  const cell = PX / perBlock;

  const canvas = document.createElement("canvas");
  canvas.width = PX;
  canvas.height = PX;
  const ctx = canvas.getContext("2d");
  for (let i = 0; i < perBlock; i++) {
    for (let j = 0; j < perBlock; j++) {
      ctx.fillStyle = (i + j) % 2 ? "#1b3149" : "#142639";
      ctx.fillRect(i * cell, j * cell, cell, cell);
    }
  }
  ctx.fillStyle = "#4f6580";
  ctx.fillRect(0, 0, PX, 2);
  ctx.fillRect(0, 0, 2, PX);

  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.wrapS = THREE.RepeatWrapping;
  texture.wrapT = THREE.RepeatWrapping;
  texture.repeat.set(SIZE / BLOCK, SIZE / BLOCK);
  // Crisp squares up close, mip-mapped far away so the floor does not shimmer
  // into noise at the grazing angles this camera spends its time at.
  texture.magFilter = THREE.NearestFilter;
  texture.minFilter = THREE.LinearMipmapLinearFilter;
  texture.anisotropy = Math.min(8, renderer.capabilities.getMaxAnisotropy());

  const material = new THREE.MeshStandardMaterial({ map: texture, roughness: 0.95 });
  const plane = new THREE.Mesh(new THREE.PlaneGeometry(SIZE, SIZE), material);
  plane.position.z = sceneDoc.floor.pos[2];
  plane.receiveShadow = true;
  world.add(plane);
  return plane;
}

async function start(rootEl, config) {
  THREE = await import(config.threeUrl || "./vendor/three.module.min.js");

  const canvas = rootEl.querySelector(".replay__canvas");
  const playButton = rootEl.querySelector(".replay__play");
  const scrub = rootEl.querySelector(".replay__scrub");
  const frameLabel = rootEl.querySelector(".replay__frame");
  const speed = rootEl.querySelector(".replay__speed select");
  const reset = rootEl.querySelector(".replay__reset");
  const stage = rootEl.querySelector(".replay__stage");

  const [sceneDoc, posesDoc] = await Promise.all([
    fetchJson(config.sceneUrl),
    fetchJson(config.posesUrl),
  ]);
  const version = config.version ? "?v=" + config.version : "";
  // The mesh belongs to the scene, not to this policy, so it carries the scene's
  // version: a scene can change while every policy's poses stay the same, and
  // nginx serves /assets/ as immutable for 30 days.
  const sceneVersion = config.sceneVersion ? "?v=" + config.sceneVersion : version;
  // The point the clip's camera looked at, frame by frame. It is a separate file
  // because it is not a body pose: the camera follows the duck's current joint
  // position, which is one control step ahead of the recorded bodies. A recording
  // without it still works -- the camera then follows the trunk as drawn.
  const lookatUrl =
    posesDoc.camera && posesDoc.camera.file
      ? config.base + posesDoc.camera.file + version
      : null;
  const [meshBuffer, poseBuffer, lookatBuffer] = await Promise.all([
    fetchBuffer(config.base + sceneDoc.meshFile + sceneVersion),
    fetchBuffer(config.base + posesDoc.poseFile + version),
    lookatUrl ? fetchBuffer(lookatUrl).catch(() => null) : Promise.resolve(null),
  ]);
  const lookats = lookatBuffer ? new Float32Array(lookatBuffer) : null;

  const frames = posesDoc.frames;
  const bodyCount = posesDoc.bodies;
  const hz = posesDoc.hz;
  // The pose buffer holds a position and a quaternion per body (7 floats),
  // and optionally a scale (8). The scale is what the human's bones need:
  // each bone is a unit box stretched to the bone's real length, and the
  // length differs from clip to clip, so it cannot live in the scene.
  const stride = posesDoc.stride || 7;
  if (!frames || frames < 1 || !bodyCount) throw new Error("回放数据是空的");
  const poses = new Float32Array(poseBuffer);
  if (poses.length !== frames * bodyCount * stride) {
    throw new Error("回放数据和它的说明对不上");
  }
  if (lookats && lookats.length !== frames * 3) {
    throw new Error("相机数据和它的说明对不上");
  }

  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: false });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  // The clip is lit and shadowed; without a shadow map the 3D view reads as a
  // cut-out floating over the grid rather than a duck standing on the floor.
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;

  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x0b0b10);
  // The floor runs out to the horizon; fog fades it into the background instead of
  // ending it in a hard edge. It starts past the furthest the camera can zoom out,
  // so the duck itself is never fogged.
  scene.fog = new THREE.Fog(0x0b0b10, 4, 26);
  const world = makeWorld();
  scene.add(world);

  const bodies = buildRobot(sceneDoc, meshBuffer, world);
  // The scene is shared by every clip, but a clip without a human (the ones
  // retargeted from a recording rather than from mocap) has no poses for
  // the human's bones. Those groups would sit at the origin, a pile of
  // boxes in the middle of the floor -- so they are hidden.
  for (let b = bodyCount; b < bodies.length; b++) bodies[b].visible = false;
  buildFloor(sceneDoc, world, renderer);

  scene.add(new THREE.HemisphereLight(0xffffff, 0x404048, 1.15));
  const key = new THREE.DirectionalLight(0xffffff, 1.6);
  key.position.set(0.6, 1.4, 0.9);
  key.castShadow = true;
  key.shadow.mapSize.set(1024, 1024);
  key.shadow.camera.near = 0.05;
  key.shadow.camera.far = 6;
  // A shadow map of a 25 cm duck: a small bias, or the shadow detaches from the
  // feet; a normal bias, or the thin legs shadow themselves.
  key.shadow.bias = -0.0005;
  key.shadow.normalBias = 0.015;
  // The duck walks away from the origin, so the shadow camera follows it rather
  // than shadowing one corner of the floor.
  const SHADOW_SPAN = 0.5; // metres around the duck
  key.shadow.camera.left = -SHADOW_SPAN;
  key.shadow.camera.right = SHADOW_SPAN;
  key.shadow.camera.top = SHADOW_SPAN;
  key.shadow.camera.bottom = -SHADOW_SPAN;
  key.shadow.camera.updateProjectionMatrix();
  scene.add(key);
  scene.add(key.target);

  // The clip's camera, taken from the recording rather than re-derived. MuJoCo's
  // azimuth convention is easy to get wrong by ninety degrees -- it was, once --
  // and a 3D view that says it starts where the clip was filmed has to start there.
  const shot = posesDoc.camera || {};
  const camForward = shot.forward || [0, 0.9848, -0.1736];
  const camDistance = shot.distance || 0.75;
  const LOOKAT_HEIGHT = shot.lookat_z === undefined ? 0.12 : shot.lookat_z;
  // MuJoCo (x, y, z) is three's (x, z, -y), so the camera's offset from the point
  // it looks at -- minus its own forward direction times its distance -- becomes:
  const camOffset = new THREE.Vector3(
    -camForward[0] * camDistance,
    -camForward[2] * camDistance,
    camForward[1] * camDistance
  );
  const CLIP_VIEW = {
    azimuth: Math.atan2(camOffset.z, camOffset.x),
    polar: Math.acos(camOffset.y / camOffset.length()),
    distance: camOffset.length(),
  };

  const camera = new THREE.PerspectiveCamera(shot.fovy || 45, 16 / 9, 0.02, 60);
  const view = { ...CLIP_VIEW };
  const target = new THREE.Vector3();

  function applyView() {
    const sinP = Math.sin(view.polar);
    camera.position.set(
      target.x + view.distance * sinP * Math.cos(view.azimuth),
      target.y + view.distance * Math.cos(view.polar),
      target.z + view.distance * sinP * Math.sin(view.azimuth)
    );
    camera.lookAt(target);
  }

  const qa = new THREE.Quaternion();
  const qb = new THREE.Quaternion();

  function applyFrame(position) {
    const clamped = Math.max(0, Math.min(frames - 1, position));
    const i0 = Math.floor(clamped);
    const i1 = Math.min(frames - 1, i0 + 1);
    const t = clamped - i0;
    for (let b = 0; b < bodyCount; b++) {
      const o0 = (i0 * bodyCount + b) * stride;
      const o1 = (i1 * bodyCount + b) * stride;
      const group = bodies[b];
      group.position.set(
        poses[o0] + (poses[o1] - poses[o0]) * t,
        poses[o0 + 1] + (poses[o1 + 1] - poses[o0 + 1]) * t,
        poses[o0 + 2] + (poses[o1 + 2] - poses[o0 + 2]) * t
      );
      qa.set(poses[o0 + 4], poses[o0 + 5], poses[o0 + 6], poses[o0 + 3]);
      qb.set(poses[o1 + 4], poses[o1 + 5], poses[o1 + 6], poses[o1 + 3]);
      group.quaternion.slerpQuaternions(qa, qb, t);
      if (stride > 7) {
        // The body's own length: the human's bones are unit boxes stretched
        // along the body's X, which is the direction they point.
        group.scale.set(poses[o0 + 7] + (poses[o1 + 7] - poses[o0 + 7]) * t, 1, 1);
      }
    }
    // Follow the point the clip's camera looked at, so the default view is that
    // camera rather than a close copy of it. Without the recording, follow the
    // trunk as drawn. Either way the floor is what moves, which is what makes the
    // duck's travel readable.
    if (lookats) {
      const l0 = i0 * 3;
      const l1 = i1 * 3;
      target.set(
        lookats[l0] + (lookats[l1] - lookats[l0]) * t,
        lookats[l0 + 2] + (lookats[l1 + 2] - lookats[l0 + 2]) * t,
        -(lookats[l0 + 1] + (lookats[l1 + 1] - lookats[l0 + 1]) * t)
      );
    } else {
      const trunk = bodies[1] || bodies[0];
      target.set(trunk.position.x, LOOKAT_HEIGHT, -trunk.position.y);
    }
    // The shadow camera travels with the duck: the shadow map covers a metre
    // around it, so it has to be moved there or the shadow lands off in a
    // corner of the floor.
    key.position.set(target.x + 0.6, target.y + 1.4, target.z + 0.9);
    key.target.position.set(target.x, target.y, target.z);
    key.target.updateMatrixWorld();
    return clamped;
  }

  let cursor = 0;
  let playing = !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  let rate = Number(speed && speed.value) || 1;
  let last = performance.now();

  function resize() {
    const width = stage.clientWidth;
    const height = stage.clientHeight;
    if (!width || !height) return;
    renderer.setSize(width, height, false);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
  }

  function paint() {
    const shown = applyFrame(cursor);
    applyView();
    renderer.render(scene, camera);
    if (scrub) scrub.value = String(Math.round(shown));
    if (frameLabel) {
      frameLabel.textContent = "帧 " + (Math.round(shown) + 1) + " / " + frames;
    }
  }

  function tick(now) {
    const dt = Math.min(0.1, (now - last) / 1000);
    last = now;
    if (playing) {
      cursor += dt * hz * rate;
      if (cursor >= frames - 1) {
        // Loop: a one-shot skill is more useful on repeat than frozen at its
        // last frame, and the clip beside it loops too.
        cursor = 0;
      }
      paint();
    }
    window.requestAnimationFrame(tick);
  }

  // -- controls ---------------------------------------------------------------

  if (playButton) {
    playButton.textContent = playing ? "暂停" : "播放";
    playButton.addEventListener("click", () => {
      playing = !playing;
      playButton.textContent = playing ? "暂停" : "播放";
    });
  }
  if (scrub) {
    scrub.max = String(frames - 1);
    scrub.addEventListener("input", () => {
      cursor = Number(scrub.value);
      paint();
    });
  }
  if (speed) {
    speed.addEventListener("change", () => {
      rate = Number(speed.value) || 1;
    });
  }
  if (reset) {
    reset.addEventListener("click", () => {
      Object.assign(view, CLIP_VIEW);
      paint();
    });
  }

  // Drag to orbit, wheel or pinch to zoom. Written out rather than pulled from
  // three's examples so the page ships one module instead of a bundle.
  let dragging = null;
  const pointers = new Map();
  let pinch = 0;

  canvas.addEventListener("pointerdown", (event) => {
    canvas.setPointerCapture(event.pointerId);
    pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    dragging = { x: event.clientX, y: event.clientY };
    if (pointers.size === 2) {
      const [a, b] = [...pointers.values()];
      pinch = Math.hypot(a.x - b.x, a.y - b.y);
    }
  });

  canvas.addEventListener("pointermove", (event) => {
    if (!pointers.has(event.pointerId)) return;
    pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    if (pointers.size === 2) {
      const [a, b] = [...pointers.values()];
      const now = Math.hypot(a.x - b.x, a.y - b.y);
      if (pinch > 0) {
        view.distance = Math.max(0.25, Math.min(3, (view.distance * pinch) / now));
      }
      pinch = now;
    } else if (dragging) {
      view.azimuth -= (event.clientX - dragging.x) * 0.008;
      view.polar = Math.max(0.15, Math.min(Math.PI - 0.15, view.polar - (event.clientY - dragging.y) * 0.008));
      dragging = { x: event.clientX, y: event.clientY };
    }
    paint();
  });

  const endDrag = (event) => {
    pointers.delete(event.pointerId);
    dragging = null;
    pinch = 0;
  };
  canvas.addEventListener("pointerup", endDrag);
  canvas.addEventListener("pointercancel", endDrag);

  canvas.addEventListener(
    "wheel",
    (event) => {
      event.preventDefault();
      view.distance = Math.max(0.25, Math.min(3, view.distance * (event.deltaY > 0 ? 1.1 : 0.9)));
      paint();
    },
    { passive: false }
  );

  if ("ResizeObserver" in window) {
    new ResizeObserver(() => {
      resize();
      paint();
    }).observe(stage);
  } else {
    window.addEventListener("resize", () => {
      resize();
      paint();
    });
  }

  resize();
  applyFrame(0);
  paint();
  rootEl.classList.add("replay--ready");
  window.requestAnimationFrame(tick);
}
