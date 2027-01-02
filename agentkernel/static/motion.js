(() => {
  const control = document.querySelector("[data-motion-control]");
  if (!control) return;
  const preference = matchMedia("(prefers-reduced-motion: reduce)");
  let paused = preference.matches;
  function update() {
    document.documentElement.classList.toggle("motion-paused", paused);
    control.textContent = paused ? "Play motion" : "Pause motion";
    control.disabled = preference.matches;
    if (control.disabled) control.textContent = "Reduced motion on";
  }
  control.addEventListener("click", () => { paused = !paused; update(); });
  preference.addEventListener("change", () => { paused = preference.matches; update(); });
  update();
})();