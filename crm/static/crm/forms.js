document.addEventListener("DOMContentLoaded", function () {
  const company = document.getElementById("id_company");
  const companyField = document.querySelector("[data-new-company-field]");
  if (company && companyField) {
    const updateCompanyField = () => {
      companyField.hidden = company.value !== "__new__";
    };
    company.addEventListener("change", updateCompanyField);
    updateCompanyField();
  }

  const email = document.getElementById("id_email");
  const location = document.getElementById("id_location");
  if (email && location) {
    let manuallySelected = Boolean(location.value);
    location.addEventListener("change", () => {
      manuallySelected = true;
      const manualInput = document.getElementById("id_location_manual");
      if (manualInput) manualInput.value = "1";
    });
    email.addEventListener("input", () => {
      if (manuallySelected) return;
      const domain = email.value.trim().split("@");
      const suffix = domain.length === 2 ? domain[1].split(".").pop().toLowerCase() : "";
      const code = suffix === "uk" ? "GB" : suffix.toUpperCase();
      const match = suffix.length === 2 && Array.from(location.options).some(option => option.value === code);
      location.value = match ? code : "";
    });
  }

  const amount = document.querySelector("[data-grouped-amount]");
  if (amount) {
    amount.addEventListener("blur", () => {
      const value = amount.value.trim();
      if (/^\d+(?:\.\d+)?$/.test(value)) {
        const parts = value.split(".");
        parts[0] = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ",");
        amount.value = parts.join(".");
      }
    });
  }

  const documentForm = document.querySelector("[data-quote-suggestion]");
  if (documentForm && documentForm.dataset.quoteSuggestion) {
    const kind = document.getElementById("id_kind");
    const number = document.getElementById("id_number");
    kind.addEventListener("change", () => {
      if (kind.value === "quote" && !number.value.trim()) {
        number.value = documentForm.dataset.quoteSuggestion;
      }
    });
  }
});
