"""Secret-free hosted vehicle read-only QA build of VEXORA source.

The checked-in PyPI lock names every downloaded package, version, file, length
and SHA-256. The source's existing OCR pin separately verifies tesserocr/model
bytes. Build provenance records measured digest: no PyInstaller bit-for-bit
determinism claim and no dependency on a standalone published VEXORA release.
"""
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import urllib.request
from urllib.parse import urlsplit

REPO="Sh1kami/VEXORA"
COMMIT="1815e1df34893a5a94ae45d4a1aa2738e7202fa7"
TREE="01dfbc76889ba610f43999e2c3156781da18889f"
PRODUCT_TREE="12a784af05fcd1521501bac75ab44bf99deff2d9"
PRODUCT_BLOBS={
    "API.md": "af288c02e907960b7bb358c756c48bf5e257b8a5",
    "README.md": "2ee3d57121bf315521d5965b2b16e5d90333f227",
    "tests/test_vehicle_ocr.py": "1b9eb836ede90fb9e5ecbd784d5ffd86f66035e9",
    "ui/src/ScreenMonitor.svelte": "3122121fff55e5d74c5b630edc1da4233dee3873",
    "ui/src/VehicleEvidence.svelte": "35d7ccf2507a5cc0dce5768d5e075af2c1dca223",
    "ui/tests/vehicle_evidence_ui.py": "f25b6ed068ca06bd296e18bac7a66e66d276c568",
    "vexora/screen_monitor.py": "f4eb6feead82c8b328344bf80fc8478bd18834f1",
    "vexora/screen_monitor_api.py": "c1b732315de87bd726144c2a02ea39caba85d00a",
    "vexora/screen_ocr_worker.py": "a3b74c51a0bce373f53a7219773c5abf367de987",
    "vexora/vehicle_ocr.py": "b067499e9d48a03cff84c2c4c565bc6ecba14428"
}
QA_ONLY={".github/workflows/vehicle-readonly-qa.yml","scripts/prepare-vehicle-readonly-qa.py","scripts/vehicle-readonly-qa-lock.json","scripts/smoke_vehicle_pipe.py"}
BRANCH="refs/heads/preview/vehicle-readonly-qa"
EXE="VEXORA-0.1.0-Portable.exe"
BOOTSTRAP={"pip","wheel","setuptools","packaging"}
MAX_BYTES=80_000_000
LOCK_SHA="b61d2585fd56094b60176d8fac85fbff552847edd9591964071146d0c8f6805c"
PRIOR_AUDITED_LOCK_SHA="da963f2489762bc1c2e6eec2459409ff974e9fdb94cc0c89e114a4617e40dba8"

def need(value,message):
    if not value: raise RuntimeError(message)

def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file,"sha256").hexdigest()

def strict_json(path):
    def pairs(items):
        result={}
        for k,v in items:
            need(k not in result,"Duplicate key in lock")
            result[k]=v
        return result
    return json.loads(path.read_text(encoding="utf-8-sig"),object_pairs_hook=pairs)

def canonical(name):
    return re.sub(r"[-_.]+","-",name).lower()

# No repository, environment, access, CI runtime or signing-token inheritance.
# These Windows runtime variables are sufficient for Python, Node, npm, Rust-free
# VEXORA packaging and the existing hosted synthetic desktop tests.
SAFE_ENV_KEYS={key.upper() for key in (
    "PATH","PATHEXT","SYSTEMROOT","WINDIR","SYSTEMDRIVE","OS","TEMP","TMP",
    "USERPROFILE","LOCALAPPDATA","APPDATA","HOME","HOMEDRIVE","HOMEPATH",
    "PROGRAMFILES","PROGRAMFILES(X86)","PROGRAMW6432","COMMONPROGRAMFILES",
    "COMMONPROGRAMFILES(X86)","COMMONPROGRAMW6432","PROGRAMDATA","PUBLIC",
    "ALLUSERSPROFILE","COMSPEC","COMPUTERNAME","USERNAME","USERDOMAIN",
    "NUMBER_OF_PROCESSORS","PROCESSOR_ARCHITECTURE","PROCESSOR_IDENTIFIER",
    "PROCESSOR_LEVEL","PROCESSOR_REVISION","CI","GITHUB_ACTIONS",
    "RUNNER_ENVIRONMENT","RUNNER_OS","RUNNER_TEMP","GITHUB_REF","GITHUB_SHA",
    "GITHUB_REPOSITORY")}
def safe_env():
    env={k:v for k,v in os.environ.items() if k.upper() in SAFE_ENV_KEYS}
    env.update(PYTHONUTF8="1",PYTHONDONTWRITEBYTECODE="1",PIP_DISABLE_PIP_VERSION_CHECK="1",
               PIP_NO_INDEX="1",PIP_NO_CACHE_DIR="1",PIP_CONFIG_FILE=os.devnull,
               npm_config_loglevel="warn",npm_config_fund="false")
    return env

def run(args, cwd, env, timeout=1200, capture=False):
    result=subprocess.run([str(a) for a in args],cwd=cwd,env=env,check=True,timeout=timeout,
                          stdout=subprocess.PIPE if capture else None,text=capture,
                          encoding="utf-8" if capture else None)
    return result.stdout.strip() if capture else None

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*_args,**_kwargs):return None

def download(row,dest):
    name,version,filename,sha,size,url=(row[k] for k in ("name","version","filename","sha256","size","url"))
    need(canonical(name)==name and re.fullmatch(r"[A-Za-z0-9._+-]+",version),"Invalid package lock")
    need(re.fullmatch(r"[A-Za-z0-9._+-]+(?:\.whl|\.tar\.gz)",filename),"Invalid package filename")
    need(re.fullmatch(r"[a-f0-9]{64}",sha) and type(size) is int and 0<size<=MAX_BYTES,"Invalid package digest/size")
    u=urlsplit(url)
    need(u.scheme=="https" and u.hostname=="files.pythonhosted.org" and u.port in (None,443)
         and not(u.username or u.password or u.query or u.fragment) and u.path.endswith("/"+filename),
         "Unapproved PyPI asset origin")
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    path=dest/filename
    with opener.open(urllib.request.Request(url,headers={"User-Agent":"VEXORA-pinned-vehicle-QA"}),timeout=90) as src,path.open("xb") as out:
        total=0;h=hashlib.sha256()
        while True:
            chunk=src.read(65536)
            if not chunk:break
            total+=len(chunk);need(total<=size,"Dependency exceeds locked size")
            h.update(chunk);out.write(chunk)
    need(total==size and h.hexdigest()==sha,"PyPI file fails lock integrity")
    return path

def reqfile(path,rows):
    with path.open("x",encoding="utf-8",newline="\n") as out:
        for row in sorted(rows,key=lambda r:r["name"]):
            out.write(f'{row["name"]}=={row["version"]} --hash=sha256:{row["sha256"]}\n')

def verify_pe(path):
    need(path.is_file() and not path.is_symlink() and 100<=path.stat().st_size<=MAX_BYTES,"Unexpected sidecar file/size")
    with path.open("rb") as exe:
        need(exe.read(2)==b"MZ","Not DOS/PE")
        exe.seek(0x3c);header=struct.unpack("<I",exe.read(4))[0]
        need(0x40<=header<=path.stat().st_size-26,"Bad PE offset")
        exe.seek(header);need(exe.read(4)==b"PE\x00\x00" and struct.unpack("<H",exe.read(2))[0]==0x8664,"Not AMD64 PE")
        exe.seek(header+20);optional,flags=struct.unpack("<HH",exe.read(4))
        need(optional>=2 and header+24+optional<=path.stat().st_size
             and flags&2 and not flags&0x2000 and struct.unpack("<H",exe.read(2))[0]==0x20b,"Not PE32+ executable")

def main():
    need(os.name=="nt" and os.environ.get("GITHUB_ACTIONS")=="true"
         and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
         and os.environ.get("GITHUB_REPOSITORY")==REPO
         and os.environ.get("GITHUB_REF")==BRANCH,"Only separated hosted source QA branch allowed")
    parser=argparse.ArgumentParser()
    parser.add_argument("--source",type=Path,required=True)
    parser.add_argument("--lock",type=Path,required=True)
    parser.add_argument("--stage",type=Path,required=True)
    args=parser.parse_args()
    source=args.source.resolve(strict=True); lockpath=args.lock.resolve(strict=True)
    stage=args.stage.resolve()
    need(not stage.exists(),"Source staging directory must be fresh")
    stage.mkdir(parents=True,exist_ok=False)
    lock=strict_json(lockpath);locksha=hashlib.sha256(lockpath.read_bytes().replace(b"\r\n",b"\n")).hexdigest()
    need(locksha==LOCK_SHA,"Dependency lock digest mismatch")
    need(lock["schema"]==1 and lock["vexora_repository"]==REPO
         and lock["vexora_source_commit"]==COMMIT and lock["vexora_source_tree"]==TREE,
         "Unexpected VEXORA source/lock pin")
    env=safe_env();tools=lock["toolchain"]
    need(".".join(map(str,sys.version_info[:3]))==tools["python"],"Unexpected source Python patch")
    need(struct.calcsize("P")==8,"Expected x64 source Python")
    def git(*command):return run(["git","-C",source,*command],source,env,timeout=30,capture=True)
    head=git("rev-parse","HEAD");tree=git("rev-parse","HEAD^{tree}")
    need(head==os.environ["GITHUB_SHA"] and git("merge-base","HEAD",COMMIT)==COMMIT
         and git("rev-parse",COMMIT+"^{tree}")==TREE,"VEXORA baseline/checkout mismatch")
    changed=set(git("diff","--name-only",COMMIT,"HEAD").splitlines())
    need(changed==set(PRODUCT_BLOBS)|QA_ONLY,"Unexpected vehicle QA file scope")
    for name,blob in PRODUCT_BLOBS.items():
        need(git("rev-parse","HEAD:"+name)==blob,"Reviewed vehicle source blob mismatch")
    need(not git("diff","--name-only",COMMIT,"HEAD","--","requirements.txt","desktop/requirements.txt","ui/package-lock.json","desktop/ocr-assets.json"),
         "Dependency or OCR source pin changed")
    need(not git("status","--porcelain","--untracked-files=no"),"VEXORA tracked source not clean")
    need(run(["node","--version"],source,env,timeout=30,capture=True)=="v"+tools["node"],"Unexpected source Node version")
    need(run(["pwsh","-NoProfile","-NonInteractive","-Command","npm --version"],source,env,timeout=30,capture=True)==tools["npm"],"Unexpected source npm version")
    rows=lock["files"]
    need(len(rows)==40 and len({r["name"] for r in rows})==len(rows)
         and sum(r["size"] for r in rows)<=70_000_000,"Unexpected dependency lock shape")
    wheelhouse=stage/"wheelhouse";wheelhouse.mkdir()
    for row in rows:download(row,wheelhouse)
    boot=stage/"bootstrap.txt";deps=stage/"requirements.txt"
    reqfile(boot,[r for r in rows if r["name"] in BOOTSTRAP])
    reqfile(deps,[r for r in rows if r["name"] not in BOOTSTRAP])
    # The Windows venv Scripts/python.exe is a redirector process. VEXORA's
    # embedded lifecycle test deliberately checks exact launched process PID.
    # Copy the exact hosted CPython distribution instead, excluding all
    # toolcache packages/scripts. A normal copied python.exe preserves PID
    # semantics and discovers its adjacent standard library, not host packages.
    runtime=stage/"python-runtime"
    base=Path(sys.base_prefix).resolve()
    need((base/"python.exe").resolve()==Path(sys.executable).resolve(),"Expected direct hosted CPython executable")
    shutil.copytree(base,runtime,ignore=shutil.ignore_patterns("site-packages","Scripts","__pycache__","*.pyc","*.pyo"))
    python=runtime/"python.exe"
    old=env.get("PATH",env.get("Path",""))
    env["PATH"]=str(runtime)+os.pathsep+str(runtime/"Scripts")+os.pathsep+old
    env["PYTHONNOUSERSITE"]="1"
    env["PLAYWRIGHT_BROWSERS_PATH"]=str(stage/"playwright-browsers")
    prefixes=json.loads(run([python,"-c","import json,sys;print(json.dumps([sys.executable,sys.prefix,sys.base_prefix]))"],source,env,capture=True))
    need(Path(prefixes[0]).resolve()==python.resolve() and all(Path(p).resolve()==runtime.resolve() for p in prefixes[1:]),
         "Copied CPython must not use host Python prefix")
    run([python,"-m","ensurepip","--upgrade"],source,env)
    install=[python,"-m","pip","install","--no-index","--no-deps","--require-hashes",
             "--no-build-isolation","--no-cache-dir","--find-links",wheelhouse]
    run(install+["-r",boot],source,env)
    run(install+["-r",deps],source,env)
    def assert_distributions(include_ocr):
        observed=json.loads(run([python,"-c",
            "import importlib.metadata as m,json,re;print(json.dumps({re.sub(r'[-_.]+','-',x.metadata['Name']).lower():x.version for x in m.distributions()},sort_keys=True))"],
            source,env,capture=True))
        expected={r["name"]:r["version"] for r in rows}
        if include_ocr: expected["tesserocr"]="2.13.0"
        need(observed==expected,"Installed VEXORA package set differs from exact lock")
        return observed
    assert_distributions(False)
    run([python,"-m","pip","check"],source,env)
    run(["pwsh","-NoProfile","-NonInteractive","-File",source/"scripts/Prepare-PortableOCR.ps1"],source,env)
    observed=assert_distributions(True)
    run([python,"-m","pip","check"],source,env)
    run([python,"-m","unittest","discover","-s","tests","-v"],source,env)
    run([python,"scripts/smoke_passive_native.py"],source,env)
    run(["node","--test","ui/tests/embedded-auth.test.mjs"],source,env)
    run(["pwsh","-NoProfile","-NonInteractive","-Command","npm --prefix ui ci --no-audit --no-fund; if ($LASTEXITCODE) { exit $LASTEXITCODE }"],source,env)
    run(["pwsh","-NoProfile","-NonInteractive","-Command","npm --prefix ui run build; if ($LASTEXITCODE) { exit $LASTEXITCODE }"],source,env)
    run([python,"-m","playwright","install","chromium"],source,env)
    for test in ("glass_preferences","embedded_preferences","capture_import","telegram_setup","embedded_glass_layout","screen_monitor_ui","vehicle_evidence_ui","browser_smoke"):
        run([python,"ui/tests/"+test+".py"],source,env)
    run(["pwsh","-NoProfile","-NonInteractive","-File",source/"scripts/Build-Windows.ps1","-SkipUIBuild","-SkipInstaller"],source,env,timeout=2400)
    observed=assert_distributions(True)
    need(not git("status","--porcelain","--untracked-files=no"),"VEXORA build modified tracked source")
    exe=source/"dist/release"/EXE;verify_pe(exe)
    actual=digest(exe)
    sums=(source/"dist/release/SHA256SUMS.txt").read_text(encoding="ascii").splitlines()
    need(sums.count(actual+"  "+EXE)==1,"VEXORA packaging digest disagrees")
    run([python,"scripts/smoke_vehicle_pipe.py",exe],source,env,timeout=600)
    # The exact frozen EXE remains local to the disposable runner. Only
    # proof is uploaded, never the executable, ZIP or installer.
    need(digest(exe)==actual,"Vehicle smoke altered packaged executable")
    proof={
        "artifact_source":"vehicle-source-build-qa","verified_build":True,"source_commit":head,"source_tree":tree,
        "reviewed_base":COMMIT,"reviewed_base_tree":TREE,"reviewed_product_tree":PRODUCT_TREE,
        "dependency_lock_sha256":locksha,"prior_audited_dependency_lock_sha256":PRIOR_AUDITED_LOCK_SHA,"installed_distributions":observed,
        "toolchain":tools,"size_bytes":exe.stat().st_size,"sha256":actual,
        "python_isolation":"private CPython copy, no host site-packages",
        "runner_image":os.environ.get("ImageOS",""),"runner_image_version":os.environ.get("ImageVersion",""),
        "standalone_artifact_uploaded":False,
        "release_published":False,"physical_game_validation":False,"bit_reproducible_claim":False,
        "checks":{"source_tree":True,"locked_dependencies":True,"native_windows":True,"browser":True,
                  "packaged_ocr":True,"standalone_and_embedded_smoke":True,"amd64_pe":True,
                  "vehicle_three_modes_frozen_worker":True,"vehicle_two_frame_privacy_no_persistence_or_alert":True}}
    with (stage/"verified-vehicle-sidecar.json").open("x",encoding="utf-8") as out:json.dump(proof,out,indent=2)
    print(f"Verified VEXORA source-build sidecar SHA256 {actual}, size {exe.stat().st_size}; no standalone artifact upload.")

if __name__=="__main__":
    main()
