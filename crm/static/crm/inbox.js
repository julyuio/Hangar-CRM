document.addEventListener("htmx:afterRequest", function (event) {
  const inbox = event.target;
  if (inbox.id !== "inbox-table") return;
  inbox.setAttribute("aria-busy", "false");
  if (!event.detail.successful) {
    const error = document.getElementById("inbox-load-error");
    inbox.replaceChildren(error.content.cloneNode(true));
  }
});
