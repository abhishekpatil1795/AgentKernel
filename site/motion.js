(() => {
  const controls = [...document.querySelectorAll("[data-motion-control]")];
  if (!controls.length) return;
  const preference = matchMedia("(prefers-reduced-motion: reduce)");
  let paused = preference.matches;
  function update() {
    document.documentElement.classList.add("motion-ready");
    document.documentElement.classList.toggle("motion-paused", paused);
    for (const control of controls) {
      control.disabled = preference.matches;
      control.textContent = preference.matches ? "Reduced motion on" : paused ? "Play motion" : "Pause motion";
    }
  }
  for (const control of controls) control.addEventListener("click", () => { paused = !paused; update(); });
  preference.addEventListener("change", () => { paused = preference.matches; update(); });
  update();
})();