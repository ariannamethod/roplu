// Roplu adaptation of ODD Views. Sort the local entries and slice the current page.

const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

function element(tag, { role, className, text } = {}) {
  const node = document.createElement(tag);
  if (role) node.setAttribute("role", role);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function visibleValue(cell) {
  const time = cell?.localName === "time" ? cell : cell?.querySelector?.("time[datetime]");
  if (time?.dateTime) {
    const instant = Date.parse(time.dateTime);
    return Number.isNaN(instant) ? time.dateTime : instant;
  }
  return cell?.nodeType ? cell.textContent : cell;
}

function sortValue(value) {
  if (typeof value === "number") return Number.isFinite(value) ? value : null;
  const text = String(value ?? "").trim();
  if (!text || text === "—") return null;
  if (/^[+-]?(?:\d+\.?\d*|\.\d+)$/.test(text) && Number.isFinite(Number(text))) {
    return Number(text);
  }
  return text;
}

function compareValues(left, right, desc) {
  if (left == null || right == null) return Number(left == null) - Number(right == null);
  let order;
  if (typeof left !== typeof right) order = typeof left === "number" ? -1 : 1;
  else if (typeof left === "number") order = left - right;
  else order = collator.compare(left, right);
  return desc ? -order : order;
}

function selectField(className, label, focusKey, value, options, onSelect) {
  const field = element("label", { className });
  const select = element("select");
  select.dataset.tableFocus = focusKey;
  for (const [optionValue, title] of options) {
    const option = element("option", { text: title });
    option.value = optionValue;
    select.append(option);
  }
  select.value = value;
  select.addEventListener("change", () => onSelect(select.value));
  field.append(element("span", { text: label }), select);
  return field;
}

function mobileSort(sortable, headers, state, emit) {
  const options = [["", "Original order"]];
  for (const index of sortable) {
    options.push([`${index}:asc`, `${headers[index]} (ascending)`]);
    options.push([`${index}:desc`, `${headers[index]} (descending)`]);
  }
  const value = state.sort == null ? "" : `${state.sort}:${state.desc ? "desc" : "asc"}`;
  return selectField("table-mobile-sort", "Sort", "sort-mobile", value, options, (selection) => {
    const [index, direction] = selection.split(":");
    emit({ sort: selection ? Number(index) : null, desc: direction === "desc", page: 1 }, "sort-mobile");
  });
}

function tableHead(headers, sortable, state, emit) {
  const head = element("thead", { role: "rowgroup" });
  const row = element("tr", { role: "row" });
  for (const [index, label] of headers.entries()) {
    const active = state.sort === index;
    const header = element("th", { role: "columnheader" });
    header.scope = "col";
    if (active) header.setAttribute("aria-sort", state.desc ? "descending" : "ascending");
    if (!emit || !sortable.has(index)) {
      header.textContent = label;
    } else {
      const key = `sort:${index}`;
      const button = element("button", { className: "table-sort-button", text: label });
      const arrow = element("span", {
        className: "table-sort-arrow",
        text: active ? (state.desc ? "↓" : "↑") : "↕",
      });
      arrow.setAttribute("aria-hidden", "true");
      button.type = "button";
      button.dataset.tableFocus = key;
      button.append(arrow);
      button.addEventListener("click", () => emit({
        sort: active && state.desc ? null : index,
        desc: active && !state.desc,
        page: 1,
      }, key));
      header.append(button);
    }
    row.append(header);
  }
  head.append(row);
  return head;
}

function tableBody(headers, rows) {
  const body = element("tbody", { role: "rowgroup" });
  for (const cells of rows) {
    const row = element("tr", { role: "row" });
    for (const [index, label] of headers.entries()) {
      const cell = element("td", { role: "cell" });
      cell.dataset.label = label;
      cell.append(cells[index] ?? "—");
      row.append(cell);
    }
    body.append(row);
  }
  return body;
}

function pagination(page, pageSize, pageSizes, emit) {
  const footer = element("div", { className: "table-pagination" });
  if (emit) {
    const sizes = [...new Set([...pageSizes, pageSize])].filter(
      (size) => Number.isInteger(size) && size >= 0,
    );
    footer.append(selectField("table-page-size", "Rows", "page-size", String(pageSize),
      sizes.map((size) => [String(size), size ? String(size) : "All"]),
      (value) => emit({ page: 1, pageSize: Number(value) }, "page-size")));
  }
  const start = (page.page - 1) * page.pageSize + 1;
  const end = start + page.rows.length - 1;
  footer.append(element("span", {
    className: "table-page-range",
    text: page.total ? `${start}–${end} of ${page.total}` : "0 of 0",
  }));
  if (emit && page.pageCount > 1) {
    const buttons = element("div", { className: "table-page-buttons" });
    const controls = [
      ["first", "First page", "«", 1],
      ["prev", "Previous page", "‹", page.page - 1],
      ["next", "Next page", "›", page.page + 1],
      ["last", "Last page", "»", page.pageCount],
    ];
    for (const [name, label, icon, target] of controls) {
      const key = `page-${name}`;
      const inactive = target < 1 || target > page.pageCount || target === page.page;
      const button = element("button", { className: "table-page-button", text: icon });
      button.type = "button";
      button.dataset.tableFocus = key;
      button.setAttribute("aria-label", label);
      button.setAttribute("aria-disabled", String(inactive));
      button.addEventListener("click", () => {
        if (!inactive) emit({ page: target }, key);
      });
      buttons.append(button);
    }
    footer.append(buttons);
  }
  return footer;
}

export function dataTable({
  headers, rows, empty = "No rows to display.", label, state = {}, columns = [],
  pageSizes = [10, 25, 50, 0], onChange,
}) {
  if (!rows.length) return element("p", { className: "empty", text: empty });

  const sortable = new Set(headers.flatMap((_, index) => columns[index]?.sortable === false ? [] : [index]));
  const sort = sortable.has(state.sort) ? state.sort : null;
  const desc = sort !== null && state.desc === true;
  const pageSize = Number.isInteger(state.pageSize) && state.pageSize > 0 ? state.pageSize : 0;
  const requestedPage = Number.isInteger(state.page) && state.page > 0 ? state.page : 1;
  let ordered = rows;
  if (sort !== null) {
    const value = columns[sort]?.value;
    const entries = rows.map((row) => ({
      row,
      key: sortValue(value ? value(row[sort], row) : visibleValue(row[sort])),
    }));
    ordered = entries.sort((left, right) => compareValues(left.key, right.key, desc))
      .map(({ row }) => row);
  }
  const width = pageSize || Math.max(rows.length, 1);
  const pageCount = Math.max(1, Math.ceil(rows.length / width));
  const number = Math.min(requestedPage, pageCount);
  const page = { page: number, pageCount, pageSize: width, total: rows.length,
    rows: ordered.slice((number - 1) * width, number * width) };
  const current = { sort, desc, page: page.page, pageSize };
  const emit = typeof onChange === "function"
    ? (next, key) => onChange({ ...current, ...next }, key)
    : null;

  const wrapper = element("div", { className: "table-wrap" });
  const table = element("table", { role: "table" });
  if (label) table.append(element("caption", { className: "table-caption", text: label }));
  else table.setAttribute("aria-label", "Data table");
  table.append(tableHead(headers, sortable, current, emit), tableBody(headers, page.rows));
  if (emit && sortable.size) wrapper.append(mobileSort(sortable, headers, current, emit));
  wrapper.append(table);
  if (pageSize || (emit && rows.length > 10)) wrapper.append(pagination(page, pageSize, pageSizes, emit));
  return wrapper;
}
