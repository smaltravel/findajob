function splitDirections(value) {
  return String(value || "")
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean);
}

function renderDirectionChips(root) {
  const scope = root || document;
  const input = scope.querySelector("[data-direction-input]");
  const wrap = scope.querySelector("[data-direction-chips]");
  if (!input || !wrap) {
    return;
  }
  wrap.replaceChildren();
  splitDirections(input.value).forEach((label) => {
    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = "pill chip";
    chip.textContent = label;
    chip.addEventListener("click", () => {
      input.value = splitDirections(input.value)
        .filter((item) => item.toLowerCase() !== label.toLowerCase())
        .join(", ");
      renderDirectionChips(scope);
    });
    wrap.appendChild(chip);
  });
}

document.body.addEventListener("input", (event) => {
  if (event.target && event.target.matches("[data-direction-input]")) {
    renderDirectionChips(document);
  }
});

document.body.addEventListener("htmx:afterSwap", () => {
  renderDirectionChips(document);
});

renderDirectionChips(document);
