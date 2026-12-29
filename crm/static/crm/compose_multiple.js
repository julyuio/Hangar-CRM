document.addEventListener("DOMContentLoaded", function () {
  const form = document.querySelector("[data-multiple-email-form]");
  const search = document.getElementById("contact-search");
  const choices = Array.from(form.querySelectorAll("#contact-choices .contact-choice"));
  const count = form.querySelector("[data-contact-count]");
  const selectControl = form.querySelector("[data-select-matches-control]");
  const selectMatches = document.getElementById("select-matching-contacts");

  function update() {
    const query = search.value.trim().toLocaleLowerCase();
    choices.forEach(choice => {
      choice.hidden = !choice.textContent.toLocaleLowerCase().includes(query);
    });
    const matching = choices.filter(choice => !choice.hidden);
    const matchingSelected = matching.filter(choice => choice.querySelector("input").checked).length;
    const selected = choices.filter(choice => choice.querySelector("input").checked).length;
    selectMatches.disabled = matching.length === 0;
    selectMatches.checked = matching.length > 0 && matchingSelected === matching.length;
    selectMatches.indeterminate = matchingSelected > 0 && matchingSelected < matching.length;
    count.textContent = `${selected} selected (${matching.length} matching)`;
  }
  selectMatches.addEventListener("change", () => {
    choices.filter(choice => !choice.hidden).forEach(choice => {
      choice.querySelector("input").checked = selectMatches.checked;
    });
  });
  search.addEventListener("input", update);
  form.addEventListener("change", update);
  form.addEventListener("submit", () => {
    form.querySelector('button[type="submit"]').disabled = true;
  });
  selectControl.hidden = false;
  update();
});
