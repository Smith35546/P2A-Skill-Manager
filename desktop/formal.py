"""Formal window. Only this entry serves per-item previews and explicit confirmation."""
from pathlib import Path
import json
import sys

HERE=Path(__file__).resolve().parent
sys.dont_write_bytecode=True
sys.path.insert(0,str(HERE))
import desktop
import panel
from management import Blocked, Management

ASSETS={"manage.js":"text/javascript","manage.css":"text/css"}
POSTS={"api/initialize":{"confirmed"},
       "api/preview":{"id","action"},
       "api/cancel":{"preview"},
       "api/apply":{"id","action","preview","confirmed"}}


def document(live):
    html=(HERE/"index.html").read_text("utf-8")
    title,scope=("桌面版","正式库") if live else ("验收副本","验收副本")
    html=html.replace("P2A Skill Manager · 只读整合版","P2A Skill Manager · "+title)
    html=html.replace('id="version"','id="version" data-desktop="0.8.4.1"')
    html=html.replace("</head>",'<link rel="stylesheet" href="manage.css">\n'
                                '<script defer src="manage.js"></script>\n</head>')
    html=html.replace('<body>',f'<body data-store="{scope}">')
    html=html.replace('仅查看登记、验收及监测记录','单项变更需先预览，确认后备份并提交')
    html=html.replace('data-icon="lock"></i>本机只读',f'data-icon="shield"></i>{scope} · 逐项确认')
    html=html.replace("准入和启用状态取自正式库。能力池、触发方式、功能分类及暂缓原因取自治理台账。点击行可查看对应档案。",
                      f"点击 Skill 查看档案、管理登记与准入。变更仅作用于{scope}中的单个 Skill，历史验收保持只读。")
    return html.encode().replace(b"<!--workflow-->",(HERE/"workflow.html").read_bytes())


def unique_fields(pairs):
    obj=dict(pairs)
    if len(obj)!=len(pairs):
        raise ValueError
    return obj


class ManagerWindow(desktop.ReadOnlyWindow):
    def reply(self,data,status=200):
        self.send(status,json.dumps(data,ensure_ascii=False,allow_nan=False).encode(),"application/json")

    def local(self):
        return (self.headers.get_all("Host")==[self.server.host] and
                self.headers.get_all("Origin") in (None,[self.server.origin]) and
                self.headers.get("Sec-Fetch-Site","none") in ("same-origin","none"))

    def do_GET(self):
        if not self.local():
            return self.send(403)
        if not self.path.startswith(self.server.prefix):
            return self.send(404)
        key=self.path[len(self.server.prefix):]
        try:
            if key=="":
                return self.send(200,document(self.server.ops.live),"text/html")
            if key in ASSETS:
                return self.send(200,(HERE/key).read_bytes(),ASSETS[key])
            if key=="api/library":
                return self.reply(self.server.ops.library())
            return super().do_GET()
        except (TimeoutError,ConnectionError):
            return
        except panel.READ_ERRORS:
            return self.reply({"error":"本机数据暂不可用，请刷新。"},503)

    def do_POST(self):
        if (not self.local() or self.headers.get_all("Origin")!=[self.server.origin] or
                self.headers.get_all("Sec-Fetch-Site")!=["same-origin"]):
            return self.send(403)
        key=self.path.removeprefix(self.server.prefix)
        if not self.path.startswith(self.server.prefix) or key not in POSTS:
            return self.send(404)
        if self.headers.get_content_type()!="application/json":
            return self.send(415)
        size=self.headers.get("Content-Length","")
        if ("Transfer-Encoding" in self.headers or not size.isascii() or not size.isdigit() or
                len(size)>4 or not 0<int(size)<=1024 or len(self.headers.get_all("Content-Length"))!=1):
            return self.send(400)
        try:
            self.connection.settimeout(5)
            value=json.loads(self.rfile.read(int(size)),object_pairs_hook=unique_fields)
        except (OSError,ValueError,RecursionError):
            return self.send(400)
        if not isinstance(value,dict) or set(value)!=POSTS[key]:
            return self.send(400)
        ops=self.server.ops
        try:
            if key=="api/initialize":
                return self.reply(ops.initialize(confirmed=value["confirmed"]))
            if key=="api/cancel":
                ops.cancel(value["preview"])
                return self.reply({"cancelled":True})
            if key=="api/preview":
                return self.reply(ops.preview(value["id"],value["action"]))
            result=ops.apply(value["id"],value["action"],value["preview"],confirmed=value["confirmed"])
            return self.reply(result)
        except (TimeoutError,ConnectionError):
            return
        except Blocked as e:
            return self.reply({"error":str(e)},409)
        except panel.READ_ERRORS:
            if key=="api/initialize":
                return self.reply({"error":"建库未能完成。请刷新并检查目录权限和剩余磁盘空间。"},503)
            return self.reply({"error":"无法完成操作核对，请刷新并检查库状态及备份，勿重复提交。"},503)


def make_management(ops=None):
    ops=ops or Management()
    srv=desktop.make_server(ops.paths)
    srv.RequestHandlerClass=ManagerWindow
    srv.ops=ops
    return srv


if __name__=="__main__":
    try:
        desktop.open_window(make_management)
    except (OSError,ValueError) as error:
        if sys.platform!="win32":
            raise
        import ctypes
        problem=("请检查本机 paths.json 和管理库路径。" if isinstance(error,ValueError)
                 else "请检查 Microsoft Edge、本机路径以及本地回环连接。")
        ctypes.windll.user32.MessageBoxW(None,"P2A 未能启动。\n"+problem,"P2A Skill Manager",0x10)
        sys.exit(1)
