// Radio buttons and selectable commands still work without JavaScript.
const install = document.querySelector("#install");
const button = install.querySelector(".grove-landing__copy-command");
const status = button.querySelector('[role="status"]');
const action = navigator.clipboard?.writeText ? "Copy" : "Select";
let reset;

function resetLabel() {
  clearTimeout(reset);
  status.textContent = action;
  button.setAttribute("aria-label", `${action} both commands`);
}

resetLabel();
button.hidden = false;
install.addEventListener("change", resetLabel);
button.addEventListener("click", async () => {
  const tool = install.querySelector("input:checked").value;
  const panel = install.querySelector(`[data-install="${tool}"]`);
  try {
    await navigator.clipboard.writeText(panel.textContent);
    status.textContent = "Copied";
  } catch {
    // HTTP on a LAN and browsers that deny clipboard access need manual copy.
    window.getSelection().selectAllChildren(panel);
    status.textContent = "Selected";
  }
  clearTimeout(reset);
  reset = setTimeout(resetLabel, 2000);
});
