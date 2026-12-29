(function () {
  const root = document.documentElement;
  const storageKey = "grove-theme";
  const systemTheme = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
  let savedTheme = null;

  try {
    const saved = localStorage.getItem(storageKey);
    if (saved === "pastel" || saved === "dim") savedTheme = saved;
  } catch (error) {
    console.warn("Theme preference could not be loaded.", error);
  }
  let theme = savedTheme || (systemTheme && systemTheme.matches ? "dim" : "pastel");
  root.dataset.theme = theme;

  document.addEventListener("DOMContentLoaded", function () {
    const button = document.getElementById("theme-toggle");
    if (!button) return;

    function updateButton() {
      button.textContent = theme === "pastel" ? "☀️" : "🌑";
      const label = theme === "pastel" ? "Switch to dark mode" : "Switch to light mode";
      button.setAttribute("aria-label", label);
      button.title = label;
    }

    updateButton();
    button.hidden = false;
    if (systemTheme) {
      systemTheme.addEventListener("change", function (event) {
        if (savedTheme) return;
        theme = event.matches ? "dim" : "pastel";
        root.dataset.theme = theme;
        updateButton();
      });
    }
    button.addEventListener("click", function () {
      theme = theme === "pastel" ? "dim" : "pastel";
      savedTheme = theme;
      root.dataset.theme = theme;
      updateButton();
      try {
        localStorage.setItem(storageKey, theme);
      } catch (error) {
        console.warn("Theme preference could not be saved.", error);
      }
    });
  });
})();