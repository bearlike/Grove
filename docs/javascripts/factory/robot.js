import * as THREE from "../vendor/three.module.js";
import { grain } from "./finishes.js";
import { DISPLAY_PADDING, FADE_SPAN, PALETTE, TRAVEL } from "./palette.js";
import { box, circle, cylinder, discStack, fasteners, material, roundedBox, setShadows, torus } from "./parts.js";

// One courier robot: a rounded shell with a chrome face bezel, a display that
// shows the agent's mark until the coils verify it, two antennae the
// activation arcs land on, and a rubber track either side.
//
// `spec` is the runner's own record. The robot writes the handles the
// choreography needs back onto it: display, displayMaterial, antennaTips,
// bodyMaterial and fadeMaterials.
export function buildRobot(spec) {
  const group = new THREE.Group();
  // Every material is this robot's own instance, so fading one robot never
  // fades its neighbours. Names are stable roles: the baker shares merged
  // geometry between robots by role, since every robot is built identically.
  const body = named(material(0xc1c3c5, 0.68, 0.47), "robot-body");
  const chrome = named(material(0xcacbcc, 0.89, 0.34), "robot-chrome");
  const graphite = named(material(0x303032, 0.66, 0.37), "robot-graphite");
  const rubber = named(material(0x202021, 0.02, 0.84), "robot-rubber");
  // Grain on the thin chrome bevel breaks a continuous reflection into sparkles.
  body.roughnessMap = grain;
  body.map = rubber.map = grain;
  const glow = named(material(0x7b7975, 0.6, 0.28, PALETTE.warmWhite, 0.13), "robot-glow");
  const screen = named(material(0x0e1012, 0.06, 0.14), "robot-screen");
  const displayMaterial = new THREE.MeshBasicMaterial({ transparent: true, depthWrite: false });

  const place = (mesh, x, y, z, name) => {
    mesh.position.set(x, y, z);
    if (name) mesh.name = name;
    group.add(mesh);
    return mesh;
  };

  // Casing, front to back. A dark reveal between two separate casings
  // survives lighting changes; painted lines on one box do not describe how
  // a machine is assembled.
  place(roundedBox(2.25, 2.18, 2.08, 0.31, body), 0, 0.18, 0);
  place(roundedBox(2.27, 2.2, 0.05, 0.31, graphite, 2), 0, 0.18, 0.76, "shell-seam");
  place(roundedBox(2.27, 2.2, 0.29, 0.31, chrome), 0, 0.18, 0.93);
  place(roundedBox(2.18, 2.11, 0.14, 0.29, graphite), 0, 0.18, 1.12);
  place(roundedBox(1.99, 1.92, 0.06, 0.23, glow), 0, 0.22, 1.21, "screen-halo");
  place(roundedBox(1.94, 1.87, 0.1, 0.22, screen), 0, 0.22, 1.27);
  const size = 1.03 * (1 + 2 * DISPLAY_PADDING);
  const display = place(new THREE.Mesh(new THREE.PlaneGeometry(size, size), displayMaterial), 0, 0.24, 1.335, "display");
  // Never flash an untextured display: the choreography shows it once a
  // texture is assigned.
  display.visible = false;

  // Recessed intake and a stamped access hatch on the roof. The phone's
  // steeper camera sees this face more clearly than the side covers.
  const hatch = place(roundedBox(1.54, 0.59, 0.035, 0.08, graphite, 2), 0, 1.27, -0.5, "intake");
  hatch.rotation.x = -Math.PI / 2;
  for (let i = -6; i <= 6; i += 1) {
    place(new THREE.Mesh(box(0.054, 0.045, 0.52), body), i * 0.11, 1.28, -0.5);
  }
  // Laser-marked asset plate between the contacts, baked with the housing.
  place(new THREE.Mesh(box(0.46, 0.012, 0.23), graphite), 0, 1.274, 0.33);
  for (const [x, width] of [[-0.17, 0.02], [-0.12, 0.04], [-0.05, 0.02], [0, 0.02], [0.07, 0.05], [0.15, 0.02]]) {
    place(new THREE.Mesh(box(width, 0.009, 0.15), body), x, 1.282, 0.33);
  }
  for (const x of [-0.83, 0.83]) {
    place(new THREE.Mesh(box(0.018, 0.018, 1.53), graphite), x, 1.27, -0.06);
  }
  spec.antennaTips = [-0.62, 0.62].map((x) => {
    const antenna = discStack([
      [0.19, 0.1, -0.015, graphite], [0.155, 0.06, 0.06, chrome],
      [0.125, 0.15, 0.15, graphite], [0.068, 0.27, 0.35, chrome],
      [0.115, 0.08, 0.49, graphite], [0.13, 0.065, 0.56, chrome],
      [0.082, 0.025, 0.6, body],
    ], 24);
    antenna.position.set(x, 1.31, 0.1);
    antenna.rotation.z = -Math.sign(x) * 0.14;
    // The point an activation arc lands on, tracked in world space per frame.
    const tip = new THREE.Object3D();
    tip.name = "antenna-tip";
    tip.position.y = 0.61;
    antenna.add(tip);
    group.add(antenna);
    return tip;
  });

  const bolts = [];
  for (const side of [-1, 1]) {
    const ear = discStack([
      [0.29, 0.12, 0, graphite], [0.245, 0.12, side * 0.055, chrome],
      [0.205, 0.13, side * 0.08, graphite], [0.12, 0.04, side * 0.15, chrome],
      [0.07, 0.02, side * 0.17, graphite],
    ], 32, "x");
    ear.name = "ear";
    ear.position.set(side * 1.19, 0.62, -0.02);
    group.add(ear);
    place(roundedBox(0.65, 0.19, 1.46, 0.07, body), side * 1.32, 0.12, -0.05);
    const panel = place(roundedBox(1.45, 0.98, 0.13, 0.18, graphite), side * 1.58, -0.28, -0.05, "service-panel");
    panel.rotation.y = side * Math.PI / 2;
    const lid = place(roundedBox(1.34, 0.87, 0.08, 0.14, body), side * 1.675, -0.28, -0.05);
    lid.rotation.copy(panel.rotation);
    for (let index = 0; index < 7; index += 1) {
      const slot = place(new THREE.Mesh(box(0.022, 0.29, 0.058), graphite), side * 1.715, -0.25, -0.4 + index * 0.115);
      slot.rotation.x = -0.22;
    }
    for (const z of [-0.59, 0.49]) {
      for (const y of [0.025, -0.48]) bolts.push({ position: [side * 1.72, y, z], rotation: [0, side * Math.PI / 2, 0] });
    }
    group.add(buildTrack(side, rubber, graphite, chrome));
  }
  for (const x of [-0.99, 0.99]) {
    for (const y of [-0.7, 1.07]) bolts.push({ position: [x, y, 1.193], rotation: [0, 0, 0] });
  }
  group.add(fasteners(bolts, chrome, graphite));
  for (const x of [-0.37, 0.37]) {
    place(new THREE.Mesh(torus(0.055, 0.017, 8, 20), chrome), x, -0.79, 1.198);
    place(new THREE.Mesh(circle(0.043, 20), graphite), x, -0.79, 1.198);
  }
  setShadows(group, true, true, display);

  Object.assign(spec, {
    display,
    displayMaterial,
    bodyMaterial: body,
    fadeMaterials: [body, chrome, graphite, rubber, glow, screen, displayMaterial],
  });
  return group;
}

function named(surface, name) {
  surface.name = name;
  return surface;
}

// A rubber track: a rounded tyre, one instanced draw for its ribs laid along
// the tyre's own stadium outline, and two hubs.
function buildTrack(side, rubber, graphite, chrome) {
  const track = new THREE.Group();
  track.name = "track";
  track.position.set(side * 1.32, -0.83, -0.05);
  const tire = roundedBox(2.65, 1.02, 0.58, 0.49, rubber);
  tire.rotation.y = Math.PI / 2;
  track.add(tire);

  const outline = new THREE.CurvePath();
  outline.add(new THREE.LineCurve(new THREE.Vector2(-0.815, -0.525), new THREE.Vector2(0.815, -0.525)));
  outline.add(new THREE.EllipseCurve(0.815, 0, 0.525, 0.525, -Math.PI / 2, Math.PI / 2));
  outline.add(new THREE.LineCurve(new THREE.Vector2(0.815, 0.525), new THREE.Vector2(-0.815, 0.525)));
  outline.add(new THREE.EllipseCurve(-0.815, 0, 0.525, 0.525, Math.PI / 2, Math.PI * 1.5));
  const treads = new THREE.InstancedMesh(box(0.64, 0.09, 0.125), rubber, 38);
  treads.name = "treads";
  const pose = new THREE.Object3D();
  for (let index = 0; index < treads.count; index += 1) {
    const point = outline.getPointAt(index / treads.count);
    const tangent = outline.getTangentAt(index / treads.count);
    pose.position.set(0, point.y, point.x);
    pose.rotation.x = -Math.atan2(tangent.y, tangent.x);
    pose.updateMatrix();
    treads.setMatrixAt(index, pose.matrix);
  }
  track.add(treads);

  for (const z of [-0.73, 0.73]) {
    const hub = discStack([
      [0.43, 0.09, 0, graphite], [0.34, 0.1, side * 0.045, chrome],
      [0.25, 0.11, side * 0.07, graphite], [0.12, 0.13, side * 0.095, chrome],
    ], 32, "x");
    hub.name = "hub";
    hub.position.set(side * 0.34, 0, z);
    for (let i = 0; i < 6; i += 1) {
      const angle = i * Math.PI / 3;
      const lug = new THREE.Mesh(cylinder(0.033, 0.033, 0.04, 6), chrome);
      lug.rotation.z = Math.PI / 2;
      lug.position.set(side * 0.131, 0.19 * Math.cos(angle), 0.19 * Math.sin(angle));
      hub.add(lug);
    }
    const ring = new THREE.Mesh(torus(0.365, 0.017, 6, 32), chrome);
    ring.rotation.y = Math.PI / 2;
    ring.position.x = side * 0.075;
    hub.add(ring);
    track.add(hub);
  }
  return track;
}

// Opacity as a smooth function of belt position: zero at either end of the
// run, one through the middle. Smoothstep so the fade has no visible kink.
export function riderOpacity(travel) {
  const edge = THREE.MathUtils.clamp(Math.min(travel + TRAVEL, TRAVEL - travel) / FADE_SPAN, 0, 1);
  return edge * edge * (3 - 2 * edge);
}

// Apply a fade to one robot. A robot is only TRANSPARENT while it is fading:
// transparent draws skip early depth rejection and are re-sorted every frame,
// and for most of its run a robot is simply solid.
export function applyFade(runner, opacity) {
  const fading = opacity < 1;
  for (const surface of runner.fadeMaterials) {
    surface.opacity = opacity;
    // The display is a glyph with its own alpha, so it always blends.
    if (surface !== runner.displayMaterial && surface.transparent !== fading) {
      surface.transparent = fading;
      surface.needsUpdate = true;
    }
  }
  // A shadow has no alpha, so a shell at 5% opacity would still drop a full
  // shadow on the deck and that shadow would be the pop the fade removes.
  const casts = opacity > 0.5;
  if (runner.castsShadow !== casts) {
    runner.castsShadow = casts;
    runner.group.traverse((part) => { if (part.isMesh && part !== runner.display) part.castShadow = casts; });
  }
  runner.fade = opacity;
}
