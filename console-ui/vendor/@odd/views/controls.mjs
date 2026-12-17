import React from "react";

const h = React.createElement;

/** A labelled button with an optional decorative icon. Safe in static markup. */
export function ActionButton({
  children, icon, variant = "secondary", busy = false, disabled = false,
  className = "", type = "button", ...props
}) {
  if (!children && !props["aria-label"] && !props["aria-labelledby"])
    throw new TypeError("ActionButton needs an accessible name");
  if (!["primary", "secondary", "quiet", "danger"].includes(variant))
    throw new TypeError("Unknown button variant");
  return h("button", {
    ...props, type, className: `odd-button odd-${variant} ${className}`.trim(),
    disabled: disabled || busy, "aria-busy": busy || undefined,
  }, icon && h("span", { className: "odd-icon", "aria-hidden": true }, icon),
  children && h("span", { className: "odd-label" }, children));
}

/** Native radio group. Supports controlled and static/uncontrolled use. */
export function Segmented({
  name, label, options, value, defaultValue, onChange, className = "", ...props
}) {
  if (!name || !label || !Array.isArray(options) || !options.length ||
      options.some(o => !o.label || typeof o.value !== "string") ||
      new Set(options.map(o => o.value)).size !== options.length)
    throw new TypeError("Segmented needs a name, label and uniquely valued options");
  return h("fieldset", { ...props, className: `odd-segmented ${className}`.trim() },
    h("legend", null, label),
    h("div", { className: "odd-choices" }, options.map(option =>
      h("label", { key: option.value },
        h("input", {
          type: "radio", name, value: option.value, disabled: option.disabled,
          ...(value == null ? { defaultChecked: option.value === defaultValue }
                            : { checked: option.value === value, readOnly: !onChange }),
          onChange: e => onChange?.(option.value, e),
        }),
        h("span", null, option.icon && h("span", { "aria-hidden": true }, option.icon), option.label),
      ),
    )),
  );
}
