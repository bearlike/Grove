// The theme's search script immediately downloads the entire docs index.
// Keep the keyboard shortcut, but start its worker only when search opens.
const input = document.querySelector("#mewbo-search-input");
input?.addEventListener("focus", () => {
  const script = document.createElement("script");
  script.src = new URL("../search/main.js", import.meta.url);
  script.onload = () => {
    // Replay a query typed while the worker was still indexing.
    window.searchWorker?.addEventListener("message", ({ data }) => {
      if (data.allowSearch && input.value) input.dispatchEvent(new Event("input"));
    });
  };
  document.head.append(script);
}, { once: true });

const scene = document.querySelector(".grove-factory-scene");
const motion = matchMedia("(prefers-reduced-motion: reduce)");
const connection = navigator.connection;
const constrained = navigator.deviceMemory <= 2 || connection?.saveData ||
  ["slow-2g", "2g", "3g"].includes(connection?.effectiveType);

// Keep the poster on constrained devices and when the browser lacks visibility tracking.
if (scene && !constrained && "IntersectionObserver" in window) {
  let visible = false;
  let pending = false;
  const observer = new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    schedule();
  });
  observer.observe(scene);
  motion.addEventListener("change", schedule);
  document.addEventListener("visibilitychange", schedule);
  window.addEventListener("load", schedule, { once: true });

  function eligible() {
    return visible && !document.hidden && !motion.matches && document.readyState === "complete";
  }

  function schedule() {
    if (pending || !eligible()) return;
    pending = true;
    const start = () => {
      pending = false;
      if (!eligible()) return;
      observer.disconnect();
      motion.removeEventListener("change", schedule);
      document.removeEventListener("visibilitychange", schedule);
      import("./grove-factory.min.js?v=13").catch(error => console.warn("Factory preview only", error));
    };
    if (window.requestIdleCallback) window.requestIdleCallback(start, { timeout: 2000 });
    else setTimeout(start, 200);
  }
}
