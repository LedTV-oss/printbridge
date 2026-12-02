# /// script
# requires-python = ">=3.12"
# dependencies = []
#
# [tool.orcaslicer.plugin]
# name = "PrintBridge"
# description = "Convert Bambu/Prusa 3MF projects for your Flashforge via a local PrintBridge server."
# author = "PrintBridge"
# version = "0.2.0"
# ///

"""PrintBridge tab for OrcaSlicer: convert the opened/downloaded .3mf
for your Flashforge without leaving the slicer.

Install: copy this file to
  ~/.config/OrcaSlicer/orca_plugins/printbridge/printbridge.py
then restart OrcaSlicer and open the PrintBridge tab.
The local server must run:  python3 ~/project/forgebridge-clone/server.py
"""

import base64
import io
import json
import urllib.request

try:
    import orca
except ImportError:  # outside OrcaSlicer (tests): stubbed by test harness
    orca = None  # type: ignore

PAGE = """<h2>PrintBridge — 3MF для Flashforge</h2>
<p>Сервер: <input id="srv" size="26" value="http://127.0.0.1:8099">
Токен: <input id="tok" size="20" type="password" placeholder="API-токен из /account"></p>
<p>Принтер: <select id="pr">
<option value="ad5x">Flashforge AD5X</option><option value="ad5m">Adventurer 5M</option>
<option value="ad5m_pro">Adventurer 5M Pro</option><option value="creator5">Creator 5</option>
<option value="creator5_pro">Creator 5 Pro</option></select>
<input type="file" id="f" accept=".3mf"> <button id="go">Конвертировать</button></p>
<pre id="out">Выберите .3mf (Bambu/Prusa проект).</pre>
<script>
const $=id=>document.getElementById(id);
try{const s=JSON.parse(localStorage.getItem("pb")||"{}");if(s.srv)$("srv").value=s.srv;if(s.tok)$("tok").value=s.tok;if(s.pr)$("pr").value=s.pr;}catch(e){}
function save(){try{localStorage.setItem("pb",JSON.stringify({srv:$("srv").value,tok:$("tok").value,pr:$("pr").value}));}catch(e){}}
$("go").onclick=()=>{
  const f=$("f").files[0]; if(!f){$("out").textContent="Нет файла";return;}
  save();
  const rd=new FileReader();
  rd.onload=()=>{ $("out").textContent="Конвертация "+f.name+" …";
    orca.postMessage({type:"convert",server:$("srv").value,token:$("tok").value,
      printer:$("pr").value,name:f.name,b64:rd.result.split(",",2)[1]}); };
  rd.readAsDataURL(f);
};
orca.onMessage(d=>{
  if(d.type==="result"&&d.ok){ $("out").textContent="Готово: "+d.filename+"\\n"+d.notes.join("\\n")+
    "\\nСкачано: "+d.saved+"\\nОткройте через Файл → Открыть проект."; }
  else if(d.type==="result"){ $("out").textContent="Ошибка: "+d.error; }
});
</script>"""

SERVER_TIMEOUT = 300


def convert_via_server(server: str, token: str, printer: str,
                       name: str, data: bytes) -> dict:
    """POST raw .3mf to the local PrintBridge server, return parsed report."""
    req = urllib.request.Request(
        f"{server.rstrip('/')}/api/convert?printer={printer}", data=data,
        headers={"Content-Type": "application/octet-stream", "X-Token": token})
    with urllib.request.urlopen(req, timeout=SERVER_TIMEOUT) as r:
        rep = json.loads(r.read().decode("utf-8"))
    if not rep.get("ok"):
        return {"ok": False, "error": rep.get("error", "convert_failed")}
    return {"ok": True, "report": rep}


def download_result(server: str, token: str, rep: dict, folder: str) -> str:
    """Fetch converted bytes into folder, return saved path."""
    import os
    url = f"{server.rstrip('/')}{rep['download']}?token={token}"
    with urllib.request.urlopen(url, timeout=SERVER_TIMEOUT) as r:
        blob = r.read()
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, rep["filename"])
    with open(path, "wb") as f:
        f.write(blob)
    return path


def handle_message(data: dict, post, download_folder: str = "") -> None:
    """Plugin message entry point (testable without Orca)."""
    import os
    if data.get("type") != "convert":
        post({"type": "result", "ok": False, "error": "unknown_message"})
        return
    try:
        raw = base64.b64decode(data["b64"])
        rep = convert_via_server(data["server"], data.get("token", ""),
                                 data["printer"], data.get("name", "upload.3mf"), raw)
        if not rep.get("ok"):
            post({"type": "result", "ok": False, "error": rep.get("error")})
            return
        report = rep["report"]
        folder = download_folder or os.path.expanduser("~/Загрузки")
        saved = download_result(data["server"], data.get("token", ""), report, folder)
        notes = [f"{n['code']}: {n['text']}" for n in report.get("notices", [])]
        post({"type": "result", "ok": True, "filename": report["filename"],
              "saved": saved, "notes": notes})
    except Exception as e:  # surface as dialog text, never crash the host
        post({"type": "result", "ok": False, "error": f"{type(e).__name__}: {e}"})


if orca is not None:

    class PrintBridgePage(orca.pages.PagesPluginCapabilityBase):
        def get_name(self):
            return "PrintBridge"

        def get_ui(self):
            return PAGE

        def on_message(self, data):
            self.post_message({"type": "ack"})
            handle_message(data, self.post_message)

    @orca.plugin
    class PrintBridgePlugin(orca.base):
        def register_capabilities(self):
            orca.request_permissions(
                network_http=["http://127.0.0.1:8099", "http://localhost:8099"])
            orca.register_capability(PrintBridgePage)
