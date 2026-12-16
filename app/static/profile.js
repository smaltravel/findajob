document.body.addEventListener("click", (event) => {
  const addButton = event.target.closest("[data-add-row]");
  if (addButton) {
    const list = document.querySelector(addButton.dataset.addRow);
    const template = document.querySelector(addButton.dataset.template);
    if (list && template) {
      list.appendChild(template.content.cloneNode(true));
    }
    return;
  }

  const removeButton = event.target.closest("[data-remove-row]");
  if (removeButton) {
    const row = removeButton.closest("[data-row]");
    const list = row && row.parentElement;
    if (row && list && list.querySelectorAll("[data-row]").length > 1) {
      row.remove();
    } else if (row) {
      row.querySelectorAll("input, textarea").forEach((field) => {
        if (field.type === "checkbox") {
          field.checked = false;
        } else if (field.type === "hidden" && field.hasAttribute("data-current-value")) {
          field.value = "0";
        } else {
          field.value = field.type === "number" ? "" : "";
        }
      });
      row.querySelectorAll("select").forEach((field) => {
        field.selectedIndex = 0;
      });
    }
  }
});

document.body.addEventListener("change", (event) => {
  const toggle = event.target.closest("[data-current-toggle]");
  if (!toggle) {
    return;
  }
  const row = toggle.closest("[data-row]");
  if (!row) {
    return;
  }
  const hidden = row.querySelector("[data-current-value]");
  if (hidden) {
    hidden.value = toggle.checked ? "1" : "0";
  }
  row.querySelectorAll("[data-end-date]").forEach((field) => {
    if (toggle.checked) {
      field.value = "";
    }
  });
});
