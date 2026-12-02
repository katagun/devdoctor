import "@testing-library/jest-dom";

// jsdom has no layout engine. The virtualizer reads client dimensions for the
// viewport and offset dimensions for rows. Give the tagged scroll container
// and its rows deterministic dimensions so a window of rows mounts in tests.
const VIRTUAL_SCROLL_HEIGHT = 640;
const VIRTUAL_SCROLL_WIDTH = 900;
const DEFAULT_ELEMENT_HEIGHT = 40;
const DEFAULT_ELEMENT_WIDTH = 120;

function styleLength(el: HTMLElement, prop: "height" | "width"): number | null {
  const raw = el.style?.[prop];
  if (!raw) return null;
  const n = parseFloat(raw);
  return Number.isFinite(n) ? n : null;
}

Object.defineProperty(HTMLElement.prototype, "offsetHeight", {
  configurable: true,
  get(this: HTMLElement) {
    if (this.hasAttribute("data-virtual-scroll")) return VIRTUAL_SCROLL_HEIGHT;
    return styleLength(this, "height") ?? DEFAULT_ELEMENT_HEIGHT;
  },
});

Object.defineProperty(HTMLElement.prototype, "offsetWidth", {
  configurable: true,
  get(this: HTMLElement) {
    if (this.hasAttribute("data-virtual-scroll")) return VIRTUAL_SCROLL_WIDTH;
    return styleLength(this, "width") ?? DEFAULT_ELEMENT_WIDTH;
  },
});

Object.defineProperty(HTMLElement.prototype, "clientHeight", {
  configurable: true,
  get(this: HTMLElement) {
    if (this.hasAttribute("data-virtual-scroll")) return VIRTUAL_SCROLL_HEIGHT;
    return 0;
  },
});

Object.defineProperty(HTMLElement.prototype, "clientWidth", {
  configurable: true,
  get(this: HTMLElement) {
    if (this.hasAttribute("data-virtual-scroll")) return VIRTUAL_SCROLL_WIDTH;
    return 0;
  },
});
