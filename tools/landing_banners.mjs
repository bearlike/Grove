// Renders the GitHub banners from the built landing page. Driven by
// tools/landing_banners.py, which builds and serves the site and passes SITE
// (its URL) and OUT (the directory to write into).
//
// Both banners are the real page with its chrome hidden, so the typography,
// the aura and the 3D scene are the ones the page ships, and a redesign of
// the landing page is a re-run of this script, not a hand edit. The scene
// is parked at a fixed moment (the bolt landed on one robot, the verified
// one leaving) and rendered at full quality, whatever the governor would
// pick for this machine.
import { writeFile } from "node:fs/promises";
import { chromium } from "../webapp/node_modules/@playwright/test/index.mjs";

const SITE = process.env.SITE;
const OUT = process.env.OUT;
const CHROME = `
  .grove-landing { margin-top: 0; padding-top: 0; }
  .grove-landing__nav, .grove-landing__install, .grove-landing__actions, .grove-overview { display: none !important; }
  /* A separator along the bottom edge: the aura's own solar ramp, sun white
     through amber and ember to burgundy, so the banner ends on the theme
     rather than on black. */
  .grove-landing::after { content: ""; position: absolute; left: 0; right: 0; bottom: 0; height: var(--separator, 8px); z-index: 9; background: linear-gradient(90deg, #ffd98a 0%, #fbb238 18%, #ee8214 38%, #d4520c 58%, #a82a08 78%, #5c0a07 100%); }
`;
// The scene exposes nothing on the page; the banner build patches the entry
// module (see tools/landing_banners.py) so the canvas carries its scene.
const PARK = (pixelRatio) => `
  const scene = document.querySelector("[data-grove-factory-canvas]").__scene;
  scene.elapsed = 1.3;
  scene.updateRobots();
  scene.applyQuality({ pixelRatio: ${pixelRatio}, samples: 4, shadow: 2048 });
`;

const banners = {
  // GitHub's social preview: 1280x640, GitHub's own recommended size. The
  // hero as is, minus the chrome, with the brand enlarged so it reads at
  // thumbnail size. GitHub's repository card then CROPS this 2:1 image to
  // about 2.6:1, showing only the middle ~490 px: measured on the live
  // card, the top 75 px (the brand) and the bottom 75 px (the separator)
  // were cut. So the brand starts below an 80 px safe margin. The separator
  // is a thin line on the bottom EDGE, as it is everywhere else the image
  // is shown whole (link unfurls, the settings preview); a line thick enough
  // to survive that one card's crop was a 98 px block in the full image.
  "github-social.png": {
    width: 1280, height: 640, scale: 1,
    css: `${CHROME}
      .grove-landing__copy p { display: none !important; }
      /* Shown at thumbnail size, so the separator is thicker here. */
      .grove-landing { height: 640px !important; min-height: 0 !important; --separator: 18px; }
      /* The supported-tool marks stay, scaled with the headline. */
      .grove-landing__support { --mark-size: 2.3rem; gap: 0.65rem; margin-top: 1.6rem; }
      .grove-landing__header {
        position: absolute; inset: 0 0 auto; background: none; border: 0; backdrop-filter: none;
        padding: calc(80px + 0.6rem) 2.6rem 0 !important;
      }
      .grove-landing__brand img { width: 4.8rem !important; height: 4.8rem !important; border-radius: 1rem !important; }
      .grove-landing__brand { font-size: 3.9rem !important; line-height: 1 !important; gap: 1.1rem !important; align-items: center !important; }
      .grove-landing__brand img { margin-top: -0.1rem; }
      /* Centre the headline in the strip instead of lifting it toward the
         header the way the page does for its install card. */
      .grove-landing__hero { position: absolute; inset: 0; padding: 0 !important; }
      .grove-landing__copy { width: 42% !important; max-width: none !important; }
      .grove-landing__copy h1 { font-size: 3.6rem !important; }`,
    park: PARK(1),
  },
  // The README header: a 4:1 strip at 2x, replacing the logo, the title and
  // the row of supported-tool marks. The page's own copy block is hidden and
  // a banner block laid out in its place; the scene is reframed for a strip.
  "readme-banner.png": {
    width: 1600, height: 400, scale: 2,
    css: `${CHROME}
      .grove-landing__copy, .grove-landing__header { display: none !important; }
      /* Keep the strip independent of the page's viewport height. */
      .grove-landing { height: 400px !important; min-height: 0 !important; }
      .grove-landing__visual { inset: -300px -60px -240px 46% !important; clip-path: polygon(18% 0, 100% 0, 100% 100%, 0 100%) !important; -webkit-mask-image: linear-gradient(100deg, transparent 10%, #000 24%) !important; mask-image: linear-gradient(100deg, transparent 10%, #000 24%) !important; }
      .grove-banner { position: absolute; top: 0; bottom: 0; left: 0; width: 44%; z-index: 5; display: flex; flex-direction: column; justify-content: center; padding: 0 0 0 3.6rem; color: #f3ece4; }
      .grove-banner__brand { display: flex; align-items: center; gap: 1.2rem; }
      .grove-banner__brand img { width: 5.6rem; height: 5.6rem; filter: brightness(0) invert(1); }
      .grove-banner__brand span { font-size: 5rem; font-weight: 600; line-height: 1; letter-spacing: -0.05em; }
      .grove-banner__tag { font-size: 1.95rem; font-weight: 500; letter-spacing: -0.035em; line-height: 1.25; margin: 1.1rem 0 0; color: var(--factory-muted); }
      .grove-banner .grove-landing__support { --mark-size: 2rem; gap: 0.6rem; margin-top: 1.3rem; }`,
    compose: () => {
      const support = document.querySelector(".grove-landing__support");
      const banner = document.createElement("div");
      banner.className = "grove-banner";
      banner.innerHTML = `
        <div class="grove-banner__brand"><img src="img/grove-logo.svg" alt=""><span>Grove</span></div>
        <p class="grove-banner__tag">${document.querySelector("#grove-landing-title").innerHTML.replace("<br>", " ")}</p>
        ${support.outerHTML}`;
      document.querySelector("[data-grove-landing]").append(banner);
    },
    park: `${PARK(2)}
      // Pulled back along the same line of sight, no view offset, so the
      // station and the robots either side of it fit a strip at mid height.
      // Applied after EVERY resize, not once: the scene resets its own camera
      // there, and a resize that lands after this (a font swap moving the
      // layout, a quality change) put the page's closer framing in the banner.
      const resize = scene.resize.bind(scene);
      scene.resize = () => {
        resize();
        scene.camera.position.set(14, 10.5, 17).multiplyScalar(1.32);
        scene.camera.lookAt(0.4, 1.0, -0.4);
        scene.camera.clearViewOffset();
        scene.camera.updateProjectionMatrix();
        scene.composer.render();
      };
      scene.resize();`,
  },
};

const browser = await chromium.launch({ args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"] });
for (const [file, banner] of Object.entries(banners)) {
  const page = await browser.newPage({ viewport: { width: banner.width, height: banner.height }, deviceScaleFactor: banner.scale });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto(SITE, { waitUntil: "load", timeout: 180_000 });
  // The live page keeps its poster in reduced motion. Captures need the parked renderer.
  await page.evaluate(() => import(new URL('javascripts/grove-factory.min.js', document.baseURI)));
  await page.addStyleTag({ content: banner.css });
  if (banner.compose) await page.evaluate(banner.compose);
  await page.waitForFunction(() => document.querySelector("[data-grove-factory-canvas]")?.dataset.ready === "true", null, { timeout: 240_000 });
  await page.evaluate(banner.park);
  await page.waitForTimeout(1500);
  await page.screenshot({ path: `${OUT}/${file}` });
  console.log(`wrote ${file} (${banner.width * banner.scale}x${banner.height * banner.scale})`);
  await page.close();
}
// Capture just the unmasked canvas. The page applies the same edge mask to both layers.
for (const [file, width, height, scale] of [["factory.webp", 1440, 900, 1.5], ["factory-mobile.webp", 390, 844, 2]]) {
  const page = await browser.newPage({ viewport: { width, height }, reducedMotion: "reduce" });
  await page.goto(SITE);
  await page.evaluate(() => import(new URL('javascripts/grove-factory.min.js', document.baseURI)));
  await page.waitForSelector('canvas[data-ready="true"]', { timeout: 120_000 });
  const data = await page.locator("[data-grove-factory-canvas]").evaluate((canvas, pixelRatio) => {
    // Match the widest stacked layout so short phones and tablets keep the whole belt.
    if (innerWidth <= 900) canvas.parentElement.style.width = "900px";
    canvas.__scene.applyQuality({ pixelRatio, samples: 4, shadow: 2048 });
    return canvas.toDataURL("image/webp", 0.86);
  }, scale);
  if (!data.startsWith("data:image/webp;")) throw new Error(`Could not encode ${file}`);
  await writeFile(`${OUT}/${file}`, Buffer.from(data.split(",")[1], "base64"));
  await page.close();
}
await browser.close();
