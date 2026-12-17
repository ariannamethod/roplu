// Apply saved preferences before first paint, even on slow controller responses.
// Only allow known values. Bad or unavailable storage leaves the HTML defaults.
(() => {
  try {
    const saved = JSON.parse(localStorage.getItem("roplu.console.v1"));
    const root = document.documentElement.dataset;
    if (["slate", "sand", "mono"].includes(saved?.palette)) root.sydPalette = saved.palette;
    if (saved?.density === "compact") root.density = "compact";
    if (saved?.theme === "dark" ||
        (saved?.theme === "system" && matchMedia("(prefers-color-scheme: dark)").matches)) {
      root.theme = "dark";
    }
  } catch { /* Storage is optional. */ }
})();
