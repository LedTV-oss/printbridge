// PrintBridge auto-convert on .3mf download (MV3 service worker).
const HOSTS = ["makerworld.com", "printables.com", "crealitycloud.com",
  "makeronline.com", "snapmaker.com", "meshy.ai"];
const SKIP_RE = /__(ad5x|ad5m|ad5m_pro|creator5|creator5_pro)\.3mf$/i;

async function cfg() {
  const d = await chrome.storage.sync.get(
    {server: "http://127.0.0.1:8099", printer: "ad5x", token: "", enabled: true});
  d.server = (d.server || "").replace(/\/+$/, "");
  return d;
}
function supported(url) {
  try { const h = new URL(url).hostname.toLowerCase(); return HOSTS.some(s => h === s || h.endsWith("." + s)); }
  catch { return false; }
}
chrome.downloads.onChanged.addListener(async (delta) => {
  if (!delta.state || delta.state.current !== "complete") return;
  const c = await cfg();
  if (!c.enabled || !c.token) return;
  const [item] = await chrome.downloads.search({id: delta.id});
  if (!item || !/\.3mf$/i.test(item.filename || "")) return;
  if (SKIP_RE.test(item.filename)) return;               // our own converted file
  if (!supported(item.url) && !supported(item.referrer || "")) return;
  try {
    const src = await (await fetch(item.url)).blob();
    const r = await fetch(`${c.server}/api/convert?printer=${encodeURIComponent(c.printer)}`, {
      method: "POST", headers: {"X-Token": c.token, "Content-Type": "application/octet-stream"},
      body: src});
    const j = await r.json();
    if (!j.ok) throw new Error(j.error || r.status);
    await chrome.downloads.download({
      url: `${c.server}${j.download}?token=${encodeURIComponent(c.token)}`,
      filename: j.filename, saveAs: false, conflictAction: "uniquify"});
  } catch (e) {
    chrome.notifications.create({type: "basic", iconUrl: "icon48.png",
      title: "PrintBridge: не сконвертировано",
      message: `${item.filename}: ${e.message}. Откройте ${c.server}/app вручную.`});
  }
});
