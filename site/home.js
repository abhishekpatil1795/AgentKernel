(() => {
  const demo = document.querySelector("#story");
  const buttons = [...demo.querySelectorAll("button")];
  const panels = [...demo.querySelectorAll("[data-scene]")];
  function show(index) {
    buttons.forEach((button, i) => button.setAttribute("aria-pressed", String(i === index)));
    panels.forEach((panel, i) => { panel.hidden = i !== index; });
  }
  buttons.forEach((button, index) => button.addEventListener("click", () => show(index)));
  show(0);
  demo.classList.add("interactive");
})();