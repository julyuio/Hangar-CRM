(function () {
  const form = document.querySelector("[data-bulk-form]");
  if (!form) return;
  const controls = form.querySelector("[data-bulk-controls]");
  const toggle = form.querySelector("[data-bulk-toggle]");
  const actions = form.querySelector("[data-bulk-actions]");
  const action = form.querySelector("#resource-bulk-action");
  const submit = actions.querySelector("button");

  function update() {
    form.querySelectorAll("[data-bulk-column]").forEach(column => {
      column.hidden = !toggle.checked;
    });
    actions.hidden = !toggle.checked;
    let valueMissing = false;
    form.querySelectorAll("[data-bulk-value]").forEach(select => {
      const active = toggle.checked && select.dataset.bulkValue === action.value;
      select.hidden = !active;
      select.disabled = !active;
      select.required = active;
      if (!active) select.value = "";
      if (active && !select.value) valueMissing = true;
    });
    submit.disabled = !toggle.checked || !action.value || valueMissing || !form.querySelector('input[name="contacts"]:checked, input[name="companies"]:checked, input[name="deals"]:checked, input[name="tasks"]:checked');
  }

  toggle.addEventListener("change", () => {
    if (!toggle.checked) {
      form.querySelectorAll('input[name="contacts"]:checked, input[name="companies"]:checked, input[name="deals"]:checked, input[name="tasks"]:checked').forEach(input => { input.checked = false; });
      action.value = "";
    }
    update();
  });
  form.addEventListener("change", update);
  document.body.addEventListener("htmx:afterSwap", event => {
    if (event.detail.target.id === "results") update();
  });
  controls.hidden = false;
  update();
})();
