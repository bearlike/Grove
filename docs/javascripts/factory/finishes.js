import * as THREE from "../vendor/three.module.js";

// Linear data, generated once. Mipmaps average out machining marks as the
// riders recede; screen-space noise would crawl over the moving parts.
function tile(size, sample) {
  const pixels = new Uint8Array(size * size * 4);
  for (let y = 0; y < size; y += 1) {
    for (let x = 0; x < size; x += 1) {
      const i = (y * size + x) * 4;
      const value = Math.round(255 * sample(x / size, y / size));
      pixels[i] = pixels[i + 1] = pixels[i + 2] = value;
      pixels[i + 3] = 255;
    }
  }
  const map = new THREE.DataTexture(pixels, size, size);
  map.wrapS = map.wrapT = THREE.RepeatWrapping;
  map.magFilter = THREE.LinearFilter;
  map.minFilter = THREE.LinearMipmapLinearFilter;
  map.generateMipmaps = true;
  map.needsUpdate = true;
  return map;
}

// A constant seed keeps the reduced-motion frame and the banners repeatable.
let seed = 31;
function noise() {
  seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
  return seed / 4294967296;
}

let line;
export const grain = tile(128, (x) => {
  if (x === 0) line = noise();
  return 0.64 + 0.14 * line + 0.22 * noise();
});
grain.repeat.set(0.48, 0.63);

// One soft footprint for the undercarriage and two denser contact patches
// below the treads. This is independent of the directional shadow resolution.
export const footprint = tile(64, (u, v) => {
  const x = Math.abs(2 * u - 1);
  const z = Math.abs(2 * v - 1);
  const deck = Math.exp(-4 * (x ** 4 + z ** 4));
  const tracks = Math.exp(-43 * (x - 0.59) ** 2 - 8 * z ** 4);
  return Math.min(1, 0.72 * deck + 0.58 * tracks);
});
