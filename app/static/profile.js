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
        field.value = field.type === "number" ? "0" : "";
      });
    }
  }
});
