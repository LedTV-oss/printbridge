const ids = ["enabled", "server", "printer", "token"];
async function load() {
  const d = await chrome.storage.sync.get(
    {server: "http://127.0.0.1:8099", printer: "ad5x", token: "", enabled: true});
  for (const id of ids) {
    const el = document.getElementById(id);
    if (el.type === "checkbox") el.checked = !!d[id]; else el.value = d[id] ?? "";
  }
  document.getElementById("srv").textContent = d.server;
}
document.getElementById("save").onclick = async () => {
  const o = {};
  for (const id of ids) {
    const el = document.getElementById(id);
    o[id] = el.type === "checkbox" ? el.checked : el.value.trim();
  }
  o.server = o.server.replace(/\/+$/, "");
  await chrome.storage.sync.set(o);
  const ok = document.getElementById("ok");
  ok.hidden = false; setTimeout(() => ok.hidden = true, 1500);
};
load();
