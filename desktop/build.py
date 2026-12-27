"""Build the Windows application from a small explicit list of assets and the repository core."""
import argparse
from hashlib import sha256
from importlib.metadata import version
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
CORE = HERE.parent / "source"
NAME = "P2A Skill Manager"
ASSETS = ("index.html","app.js","app.css","mark.svg","workflow.html","workflow.css",
          "manage.js","manage.css")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=HERE/"dist")
    args=parser.parse_args()
    if sys.platform!="win32" or sys.version_info[:2]!=(3,13) or sys.maxsize<=2**32:
        parser.error("Build with 64-bit Python 3.13 on Windows.")
    if version("pyinstaller")!="6.22.3":
        parser.error("Install the desktop build requirements in an isolated environment.")
    dest=args.out.resolve()
    exe=dest/(NAME+".exe")
    if exe.exists():
        parser.error("Output already exists. Select a new --out directory.")
    dest.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(prefix="p2a-build-",dir=dest) as temp:
        work=Path(temp)
        command=[sys.executable,"-B","-I","-X","utf8","-m","PyInstaller","--onefile","--windowed",
                 "--noupx","--name",NAME,"--distpath",str(dest),"--workpath",str(work/"build"),
                 "--specpath",str(work),"--paths",str(CORE),"--paths",str(HERE),
                 "--icon",str(HERE/"P2A.ico"),"--version-file",str(HERE/"version.txt"),
                 "--exclude-module","tkinter","--exclude-module","tiktoken",
                 "--exclude-module","p2a.monitor_panel"]
        for asset in ASSETS:
            command.extend(["--add-data",str(HERE/asset)+os.pathsep+"."])
        example=Path("examples/skills/p2a-add")
        command.extend(["--add-data",str(CORE/example/"SKILL.md")+os.pathsep+str(example)])
        licenses=[Path(sys.base_prefix)/"LICENSE.txt",
                  Path(sys.prefix)/"Lib/site-packages/pyinstaller-6.22.3.dist-info/licenses/COPYING.txt"]
        for license_file in licenses:
            command.extend(["--add-data",str(license_file)+os.pathsep+"licenses"])
        env=dict(os.environ,PYINSTALLER_CONFIG_DIR=str(work/"cache"))
        subprocess.run([*command,str(HERE/"formal.py")],check=True,cwd=work,env=env)
    print(exe)
    print("SHA256",sha256(exe.read_bytes()).hexdigest())


if __name__=="__main__":
    main()
