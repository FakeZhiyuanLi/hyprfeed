// Light or dark: the visitor's system decides, until they press the switch.
// Runs before the page is drawn, so the switch starts in place and slides only when pressed.
const root = document.documentElement, dark = matchMedia("(prefers-color-scheme: dark)");
const saved = () => { try { return localStorage.theme; } catch {} };
const show = theme => {
  root.dataset.theme = theme;
  document.querySelector(".theme")?.setAttribute("aria-checked", theme === "dark");
};
const start = () => show(saved() || (dark.matches ? "dark" : "light"));
start();
dark.addEventListener("change", start);
addEventListener("pageshow", start);        // also a page the Back button brings back as it was
addEventListener("DOMContentLoaded", () => {
  start();
  document.querySelector(".theme").addEventListener("click", () => {
    const theme = root.dataset.theme === "dark" ? "light" : "dark";
    try { localStorage.theme = theme; } catch {}
    show(theme);
  });
});
