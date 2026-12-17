import React from "react";

const h = React.createElement;

/** Render caller-provided rows as a semantic ordered or unordered list. */
export function DataList({
  items = [],
  renderItem,
  ordered = false,
  empty = null,
  className,
  ...props
}) {
  if (typeof renderItem !== "function")
    throw new TypeError("renderItem must be a function");
  if (!items.length && empty != null)
    return h("div", { className, ...props }, empty);
  return h(
    ordered ? "ol" : "ul",
    { className, ...props },
    items.map((item, index) =>
      h("li", { key: item?.id ?? index }, renderItem(item, index)),
    ),
  );
}

/** Controlled page navigation; page is one-based and callbacks receive the next page. */
export function Pagination({
  page,
  pageCount,
  onPageChange,
  label = "Pagination",
  previousLabel = "Previous",
  nextLabel = "Next",
  className,
}) {
  if (
    !Number.isInteger(page) ||
    !Number.isInteger(pageCount) ||
    page < 1 ||
    pageCount < 0
  )
    throw new RangeError(
      "page must be positive and pageCount non-negative integers",
    );
  const button = (text, target, disabled) =>
    h(
      "button",
      { type: "button", disabled, onClick: () => onPageChange?.(target) },
      text,
    );
  return h(
    "nav",
    { "aria-label": label, className },
    button(previousLabel, Math.max(1, page - 1), page <= 1 || pageCount === 0),
    h("span", { "aria-live": "polite" }, `${page} / ${pageCount}`),
    button(
      nextLabel,
      Math.min(pageCount, page + 1),
      page >= pageCount || pageCount === 0,
    ),
  );
}

/** A neutral toolbar landmark for caller-composed controls. */
export function Toolbar({ label = "Toolbar", children, className, ...props }) {
  return h(
    "div",
    { role: "toolbar", "aria-label": label, className, ...props },
    children,
  );
}

/** Announce concise asynchronous or count information accessibly. */
export function Status({
  children,
  busy = false,
  assertive = false,
  className,
}) {
  return h(
    "div",
    {
      role: "status",
      "aria-live": assertive ? "assertive" : "polite",
      "aria-busy": busy || undefined,
      className,
    },
    children,
  );
}

/** Display a caller-supplied empty message and optional recovery action. */
export function EmptyState({ title, children, action, className }) {
  return h(
    "section",
    { className, role: "status" },
    title != null && h("h2", null, title),
    children,
    action && h("div", null, action),
  );
}

/** Present selection count and optional clear action; selection stays caller-owned. */
export function SelectionSummary({
  selectedIds = [],
  children,
  onClear,
  clearLabel = "Clear selection",
  className,
}) {
  return h(
    "div",
    { className, "aria-live": "polite" },
    children ?? `${selectedIds.length} selected`,
    onClear &&
      selectedIds.length > 0 &&
      h("button", { type: "button", onClick: onClear }, clearLabel),
  );
}

/** Controlled checkbox with an associated visible or visually-hidden label. */
export function CheckboxField({
  id,
  label,
  checked = false,
  onChange,
  disabled = false,
  className,
  ...props
}) {
  if (!id || !label) throw new TypeError("CheckboxField requires id and label");
  return h(
    "label",
    { className },
    h("input", {
      id,
      type: "checkbox",
      checked: Boolean(checked),
      onChange: (event) => onChange?.(event.target.checked, event),
      disabled,
      ...props,
    }),
    label,
  );
}

/** Controlled search input with optional clear affordance. */
export function SearchField({
  id,
  label,
  value = "",
  onChange,
  onClear,
  className,
  ...props
}) {
  if (!id || !label) throw new TypeError("SearchField requires id and label");
  return h(
    "div",
    { className },
    h("label", { htmlFor: id }, label),
    h("input", {
      id,
      type: "search",
      value,
      onChange: (e) => onChange?.(e.target.value, e),
      ...props,
    }),
    onClear &&
      value !== "" &&
      h(
        "button",
        { type: "button", onClick: onClear, "aria-label": `Clear ${label}` },
        "Clear",
      ),
  );
}

/** Controlled select field; options are { value, label, disabled? } records. */
export function SelectField({
  id,
  label,
  value,
  options = [],
  onChange,
  className,
  ...props
}) {
  if (!id || !label) throw new TypeError("SelectField requires id and label");
  return h(
    "div",
    { className },
    h("label", { htmlFor: id }, label),
    h(
      "select",
      { id, value, onChange: (e) => onChange?.(e.target.value, e), ...props },
      options.map((option, index) =>
        h(
          "option",
          {
            key: option.value ?? index,
            value: option.value,
            disabled: option.disabled,
          },
          option.label,
        ),
      ),
    ),
  );
}

/** Controlled text input with native validation and description hooks. */
export function TextField({
  id,
  label,
  value = "",
  onChange,
  className,
  ...props
}) {
  if (!id || !label) throw new TypeError("TextField requires id and label");
  return h(
    "div",
    { className },
    h("label", { htmlFor: id }, label),
    h("input", {
      id,
      type: "text",
      value,
      onChange: (e) => onChange?.(e.target.value, e),
      ...props,
    }),
  );
}
