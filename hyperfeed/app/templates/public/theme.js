// Light or dark: the visitor's system decides, until they press the button.
const root = document.documentElement, dark = matchMedia("(prefers-color-scheme: dark)");
try { if (localStorage.theme) root.dataset.theme = localStorage.theme; } catch {}
addEventListener("DOMContentLoaded", () => {
  const button = document.querySelector(".theme");
  const other = () => (root.dataset.theme || (dark.matches ? "dark" : "light")) === "dark" ? "light" : "dark";
  const label = () => { button.textContent = other() === "dark" ? "Dark mode" : "Light mode"; };
  button.addEventListener("click", () => {
    root.dataset.theme = other();
    try { localStorage.theme = root.dataset.theme; } catch {}
    label();
  });
  dark.addEventListener("change", label);
  label();
  button.hidden = false;
});
