import { autoUpdate, computePosition, flip, offset, shift } from "@floating-ui/dom";
export { dataTable } from "./vendor/@odd/views/table.mjs";

// Keep descriptive text available to assistive tech even before a tooltip opens.
export function tooltips() {
  let active, cleanup, timer;
  function close() {
    clearTimeout(timer);
    cleanup?.();
    cleanup = null;
    if (active) active.hidden = true;
    active = null;
  }
  for (const [index, trigger] of document.querySelectorAll("[data-tip]").entries()) {
    const tip = document.createElement("div");
    tip.id = "tip-" + index;
    tip.setAttribute("role", "tooltip");
    tip.hidden = true;
    trigger.setAttribute("aria-describedby", tip.id);
    document.body.append(tip);
    function show() {
      close();
      tip.textContent = trigger.dataset.tip;
      tip.hidden = false;
      active = tip;
      cleanup = autoUpdate(trigger, tip, async () => {
        const { x, y } = await computePosition(trigger, tip, {
          strategy: "fixed", placement: "bottom",
          middleware: [offset(7), flip(), shift({ padding: 10 })]
        });
        if (active === tip) {
          tip.style.left = x + "px";
          tip.style.top = y + "px";
        }
      });
    }
    function leave() {
      clearTimeout(timer);
      if (active === tip && trigger !== document.activeElement) timer = setTimeout(close, 140);
    }
    trigger.addEventListener("mouseenter", () => {
      clearTimeout(timer);
      timer = setTimeout(show, 350);
    });
    trigger.addEventListener("mouseleave", leave);
    trigger.addEventListener("focus", show);
    trigger.addEventListener("blur", close);
    trigger.addEventListener("click", close);
    tip.addEventListener("mouseenter", () => clearTimeout(timer));
    tip.addEventListener("mouseleave", leave);
    new MutationObserver(() => { tip.textContent = trigger.dataset.tip; })
      .observe(trigger, { attributes: true, attributeFilter: ["data-tip"] });
    tip.textContent = trigger.dataset.tip;
  }
  document.addEventListener("keydown", e => { if (e.key === "Escape") close(); });
}

export function copyValue(button, value, status) {
  let timer;
  button.addEventListener("click", async () => {
    const text = value();
    clearTimeout(timer);
    try {
      await navigator.clipboard.writeText(text);
      status.textContent = "Copied";
      timer = setTimeout(() => status.replaceChildren(), 2500);
    } catch {
      const input = document.createElement("input");
      input.readOnly = true;
      input.value = text;
      input.setAttribute("aria-label", "Value to copy");
      status.replaceChildren("Use your device’s Copy command.", input);
      input.focus();
      input.select();
    }
  });
}

export function preferences(onUpdate) {
  const key = "roplu.console.v1";
  const panel = document.querySelector("#preferences");
  const status = panel.querySelector("#saved");
  const interval = panel.querySelector("#interval");
  const defaults = { theme: "light", palette: "slate", density: "comfortable", interval: "10" };
  const media = matchMedia("(prefers-color-scheme: dark)");
  function setTheme() {
    const theme = panel.querySelector("[name=theme]:checked").value;
    document.documentElement.dataset.theme = theme === "system" ? (media.matches ? "dark" : "light") : theme;
  }
  function apply(saved) {
    for (const name of ["theme", "palette", "density"]) {
      const radios = Array.from(panel.querySelectorAll(`input[name=${name}]`));
      (radios.find(r => r.value === saved?.[name]) || radios[0]).checked = true;
    }
    interval.value = Array.from(interval.options).some(o => o.value === saved?.interval)
      ? saved.interval : defaults.interval;
    setTheme();
    document.documentElement.dataset.sydPalette = panel.querySelector("[name=palette]:checked").value;
    document.documentElement.dataset.density = panel.querySelector("[name=density]:checked").value;
    onUpdate(Number(interval.value) * 1000);
  }
  const unavailable = "Only for this tab. Browser storage is unavailable.";
  let initial;
  try { initial = JSON.parse(localStorage.getItem(key)); }
  catch { status.textContent = unavailable; }
  apply(initial);
  media.addEventListener("change", setTheme);
  panel.addEventListener("change", () => {
    const values = { theme: panel.querySelector("[name=theme]:checked").value,
      palette: panel.querySelector("[name=palette]:checked").value,
      density: panel.querySelector("[name=density]:checked").value, interval: interval.value };
    apply(values);
    try {
      localStorage.setItem(key, JSON.stringify(values));
      status.textContent = "Saved in this browser";
    } catch { status.textContent = unavailable; }
  });
  panel.querySelector("#preferences-reset").addEventListener("click", () => {
    apply(defaults);
    try { localStorage.removeItem(key); status.textContent = "Defaults restored"; }
    catch { status.textContent = unavailable; }
  });
}
