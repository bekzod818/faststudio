import "@testing-library/jest-dom/vitest";
import { afterEach } from "vitest";

import { LOCALE_STORAGE_KEY, setActiveLocale } from "@/i18n/locale";

// The active locale is module state: every test starts in English.
afterEach(() => {
  setActiveLocale("en");
  localStorage.removeItem(LOCALE_STORAGE_KEY);
  document.documentElement.lang = "en";
  document.title = "";
});

// jsdom lacks the Pointer Capture API that Radix primitives call on pointer
// events; provide inert stand-ins so user-event clicks behave as in browsers.
// jsdom has no <dialog> modal support; mimic open/close well enough for tests.
if (typeof HTMLDialogElement !== "undefined" && !("showModal" in HTMLDialogElement.prototype)) {
  Object.defineProperties(HTMLDialogElement.prototype, {
    showModal: {
      configurable: true,
      value(this: HTMLDialogElement) {
        this.open = true;
      },
    },
    close: {
      configurable: true,
      value(this: HTMLDialogElement) {
        this.open = false;
        this.dispatchEvent(new Event("close"));
      },
    },
  });
}

for (const name of ["hasPointerCapture", "setPointerCapture", "releasePointerCapture"] as const) {
  if (!(name in Element.prototype)) {
    Object.defineProperty(Element.prototype, name, {
      configurable: true,
      value: name === "hasPointerCapture" ? () => false : () => undefined,
    });
  }
}
