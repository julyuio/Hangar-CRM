document.addEventListener("DOMContentLoaded", function () {
  const details = document.querySelector(".contact-details, .funding-details");
  if (!details) return;
  const error = details.querySelector(".contact-edit-error");
  if (!error) return;

  details.addEventListener("keydown", event => {
    if (event.key === " " && event.target.matches(".contact-editable, .contact-edit-label")) event.preventDefault();
  });
  details.addEventListener("htmx:beforeRequest", event => {
    if (!event.target.closest(".detail-row")) return;
    error.hidden = true;
  });
  details.addEventListener("htmx:afterSwap", event => {
    const form = event.target.matches(".contact-inline-form") ? event.target : null;
    if (form) form.querySelector("input:not([type=hidden]), select, textarea")?.focus();
  });
  for (const eventName of ["htmx:responseError", "htmx:sendError", "htmx:timeout"]) {
    details.addEventListener(eventName, event => {
      if (!event.target.closest(".detail-row")) return;
      error.textContent = event.detail.xhr?.status === 401
        ? "Your session has expired. Reload the page to sign in."
        : "Unable to update this detail. Please try again.";
      error.hidden = false;
    });
  }
});
