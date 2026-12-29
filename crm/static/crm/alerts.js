document.addEventListener("DOMContentLoaded", function () {
  const scheduled = new WeakSet();

  function scheduleAlerts(element) {
    if (!(element instanceof Element)) return;
    const alerts = element.matches(".alert") ? [element] : [];
    alerts.push(...element.querySelectorAll(".alert"));
    for (const alert of alerts) {
      if (scheduled.has(alert)) continue;
      scheduled.add(alert);
      setTimeout(() => alert.remove(), 8000);
    }
  }

  scheduleAlerts(document.body);
  new MutationObserver(records => {
    for (const record of records) {
      for (const node of record.addedNodes) scheduleAlerts(node);
    }
  }).observe(document.body, { childList: true, subtree: true });
});
