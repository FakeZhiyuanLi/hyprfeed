// Light or dark: the visitor's system decides, until they press the switch.
const root = document.documentElement, dark = matchMedia("(prefers-color-scheme: dark)");
try { if (localStorage.theme) root.dataset.theme = localStorage.theme; } catch {}
addEventListener("DOMContentLoaded", () => {
  const button = document.querySelector(".theme");
  const isDark = () => (root.dataset.theme || (dark.matches ? "dark" : "light")) === "dark";
  const show = () => button.setAttribute("aria-checked", isDark());
  button.addEventListener("click", () => {
    root.dataset.theme = isDark() ? "light" : "dark";
    try { localStorage.theme = root.dataset.theme; } catch {}
    show();
  });
  dark.addEventListener("change", show);
  show();
  button.hidden = false;
});
