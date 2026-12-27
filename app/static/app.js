document.querySelectorAll("form[data-confirm]").forEach(f =>
  f.addEventListener("submit", e => { if (!confirm(f.dataset.confirm)) e.preventDefault(); }));
// USB scanners end with Enter; do not submit the product form from the barcode box.
document.querySelectorAll("[data-noenter]").forEach(i =>
  i.addEventListener("keydown", e => { if (e.key === "Enter") e.preventDefault(); }));
const printButton = document.getElementById("print");
if (printButton) printButton.addEventListener("click", () => print());
// Idle logout in the browser; the server enforces the same limit independently.
const idle = Number(document.body.dataset.idle);
if (idle) {
  let last = Date.now();
  ["mousemove", "keydown", "click", "touchstart"].forEach(n => addEventListener(n, () => last = Date.now()));
  setInterval(() => {
    if (Date.now() - last > idle * 1000) document.getElementById("logout").submit();
  }, 15000);
}
