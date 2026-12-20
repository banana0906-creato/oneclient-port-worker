"""Batch Fabric 26.3 to 26.4 or 26.4.1 builds. No user credentials or submitted build scripts."""
import concurrent.futures, hashlib, json, os, re, shutil, subprocess, tempfile, urllib.request, zipfile
from pathlib import Path
from source import PortError, archive, extract, jar_matches, check_output, digest, LICENSES, FAST_XP

BASE=Path(__file__).resolve().parent
def parse(job):
    if set(job) != set("mod_id source_version target_version installed_version source_url license original_hash".split()):
        raise ValueError("schema")
    if job["source_version"]!="26.3" or job["target_version"] not in ("26.4","26.4.1") or job["license"] not in LICENSES:
        raise ValueError("unsupported")
    for k,pattern in (("mod_id",r"[a-z][a-z0-9_-]{1,63}"),("installed_version",r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,79}"),("original_hash",r"[0-9a-f]{64}")):
        if not re.fullmatch(pattern,job[k]) or ".." in job[k]: raise ValueError(k)
    url=job["source_url"]
    m=re.fullmatch(r"https://github\.com/([A-Za-z0-9_-]+/[A-Za-z0-9_][A-Za-z0-9_.-]*?)(?:\.git)?/?",url)
    if not m or ".." in url or len(url)>300: raise ValueError("source")
    return m[1]

def runtime(root,target):
    suffix={"26.4":"","26.4.1":"-26.4.1"}[target]
    def get(row):
        name,(url,h)=row
        target=root/name
        target.parent.mkdir(exist_ok=True,parents=True)
        with urllib.request.urlopen(url,timeout=35) as r:
            data=r.read(100*1024**2)
        if hashlib.new("sha256" if len(h)==64 else "sha1",data).hexdigest()!=h:raise ValueError(name)
        target.write_bytes(data)
    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        list(pool.map(get,json.loads((BASE/f"runtime{suffix}.json").read_text()).items()))
    with zipfile.ZipFile(root/"libs"/"client.jar") as mc:
        if json.loads(mc.read("version.json"))["id"]!=target:raise ValueError("runtime target")
    with zipfile.ZipFile(next((root/"mods").glob("fabric-api*.jar"))) as z:
        for name,h in json.loads((BASE/f"modules{suffix}.json").read_text()).items():
            data=z.read("META-INF/jars/"+name)
            if hashlib.sha256(data).hexdigest()!=h:raise ValueError(name)
            (root/"compile"/name).write_bytes(data)

def run(root,wd,args):
    # The only writable mount is a fresh scratch directory for this mod.
    cmd=["docker","run","--rm","--network=none","--cap-drop=ALL","--security-opt=no-new-privileges",
         "--read-only","--ulimit","fsize=67108864:67108864","--pids-limit=128","--memory=1800m","--cpus=2","--user",f"{os.getuid()}:{os.getgid()}",
         "--tmpfs","/tmp:rw,nosuid,size=192m","-v",f"{root}:/runtime:ro","-v",f"{wd}:/job:rw",
         "-w","/job","-e","HOME=/tmp","eclipse-temurin:25-jdk",*args]
    with tempfile.TemporaryFile() as log:
        result=subprocess.run(cmd,stdout=log,stderr=subprocess.STDOUT,timeout=110)
        if result.returncode:raise RuntimeError("sandbox")
        log.seek(0)
        return log.read(4*1024*1024).decode(errors="replace")

# Direct import moves observed in both official client JARs. Never rewrite arbitrary text.
MOVES={
    "com.mojang.blaze3d.systems.ScissorState": "com.mojang.renderpearl.util.ScissorState",
    "com.mojang.renderpearl.api.pipeline.RenderPipeline": "com.mojang.blaze3d.pipeline.RenderPipeline",
    "com.mojang.renderpearl.api.pipeline.ShaderSource": "com.mojang.blaze3d.pipeline.ShaderSource",
    "com.mojang.renderpearl.api.vertex.VertexFormat": "com.mojang.blaze3d.vertex.VertexFormat",
    "com.mojang.renderpearl.api.vertex.VertexFormatElement": "com.mojang.blaze3d.vertex.VertexFormatElement",
    "com.mojang.renderpearl.backend.api.SpvModule": "com.mojang.renderpearl.api.pipeline.SpvModule",
    "com.mojang.renderpearl.frontend.shaders.GlslCompiler": "com.mojang.blaze3d.pipeline.GlslCompiler",
    "com.mojang.renderpearl.frontend.shaders.PipelineBuilder": "com.mojang.blaze3d.pipeline.PipelineBuilder",
    "net.minecraft.client.renderer.RenderPipelines": "net.minecraft.client.renderer.pipeline.RenderPipelines",
    "net.minecraft.commands.synchronization.ArgumentUtils": "net.minecraft.commands.ArgumentUtils",
    "net.minecraft.commands.synchronization.SuggestionProviders": "net.minecraft.commands.suggestions.SuggestionProviders",
    "net.minecraft.server.packs.DownloadCacheCleaner": "net.minecraft.client.resources.server.DownloadCacheCleaner",
    "net.minecraft.server.packs.DownloadQueue": "net.minecraft.client.resources.server.DownloadQueue",
    "net.minecraft.util.CryptException": "net.minecraft.util.crypto.CryptException",
    "net.minecraft.world.level.NoiseColumn": "net.minecraft.world.level.levelgen.NoiseColumn"
}
IMPORT=re.compile(r"(?m)^([ \t]*import[ \t]+(?:static[ \t]+)?)([\w.]+(?:\.\*)?)([ \t]*;)")

def migrate_java(source):
    def replace(m):
        value=m[2]
        for old,new in MOVES.items():
            if value==old or value.startswith(old+"."):
                return m[1]+new+value[len(old):]+m[3]
        return m[0]
    return IMPORT.sub(replace,source)

def rebuild(job,root,work):
    repo=parse(job)
    raw,ref=archive(repo,job)
    if job["original_hash"]==FAST_XP and hashlib.sha256(raw).hexdigest()!="5fef6428c1aefbc94b921a9f71d103bf2c54ae0841ee0d941c7292b413122798":
        raise ValueError("pin")
    src,res=extract(work,raw,job)
    files=[str(f.relative_to(work)) for f in sorted(src.rglob("*.java"))]
    if not 0<len(files)<=220:raise ValueError("size")
    for name in files:
        java=work/name
        original=java.read_text(encoding="utf8")
        edited=migrate_java(original)
        if edited!=original: java.write_text(edited,encoding="utf8")
    javac=["javac","-proc:none","--release","25","-encoding","UTF-8","-cp","/runtime/libs/*:/runtime/compile/*","-d"]
    run(root,work,[*javac,"classes",*files])
    jar=work/"result.jar"
    with zipfile.ZipFile(jar,"w",zipfile.ZIP_DEFLATED) as z:
        for folder in [res,work/"classes"]:
            for p in sorted(folder.rglob("*")):
                if p.is_file():z.write(p,p.relative_to(folder).as_posix())
    if not jar_matches(jar,job) or jar.stat().st_size>12*1024**2:raise ValueError("output")
    return jar,ref

def verify(root,work,job,jar):
    test=work/"test"
    shutil.copytree(root/"mods",test/"mods")
    shutil.copy2(jar,test/"mods/result.jar")
    shutil.copy2(BASE/"NativePortCheck.java",test)
    run(root,test,["javac","-proc:none","--release","25","-cp","/runtime/libs/*","-d","probe","NativePortCheck.java"])
    logs=run(root,test,["java","-XX:ActiveProcessorCount=2","-Xmx900m","-Duser.home=/tmp",
            "-Dfabric.gameJarPath=/runtime/libs/client.jar","-Dfabric.modsFolder=/job/mods",
            "-cp","probe:/runtime/libs/*","NativePortCheck",job["mod_id"],job["target_version"]])
    check_output(job,0,logs)
    output=test/"mods/result.jar"
    if output.is_symlink() or not output.is_file() or output.stat().st_size!=jar.stat().st_size or digest(jar)!=digest(output):
        raise ValueError("mutated")

# Keep the v1 envelope compatible. Each verified result binds its exact target.
def seal(report,recipient):
    from cryptography.hazmat.primitives import serialization, hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    import base64
    key=serialization.load_der_public_key(base64.b64decode(recipient,validate=True))
    if not isinstance(key,rsa.RSAPublicKey) or key.key_size!=3072 or key.public_numbers().e!=65537:
        raise ValueError("recipient")
    secret=os.urandom(32)
    nonce=os.urandom(12)
    wrapped=key.encrypt(secret,padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=None))
    return wrapped+nonce+AESGCM(secret).encrypt(nonce,json.dumps(report).encode(),b"fabric-26.4-v1")

def rejection(stage,error):
    # No arbitrary exception text, paths or compiler output cross the boundary.
    if isinstance(error, (TimeoutError, subprocess.TimeoutExpired)):return "timeout"
    if stage=="fabric":return "fabric"
    if isinstance(error,PortError):
        codes={"找不到對應來源標籤":"tag","無法下載對應原始碼":"fetch","找不到可保留的授權":"license_file",
               "需要標準 Fabric":"layout","只支援 Java":"language","標籤和來源":"version","原始碼模組身分":"identity",
               "模組有未解析":"placeholder","原始碼封裝":"size","原始碼解壓":"size","目錄含重複":"layout",
               "原始碼路徑":"archive","不接受":"archive"}
        return next((v for k,v in codes.items() if str(error).startswith(k)),"build")
    if isinstance(error, (zipfile.BadZipFile,UnicodeError,json.JSONDecodeError)):return "archive"
    if isinstance(error, OSError):return "fetch"
    if isinstance(error, RuntimeError) and str(error)=="sandbox":return "compile"
    if isinstance(error, ValueError) and str(error) in ("pin","output","size"):return str(error)
    return "build"

def main():
    import base64
    event=json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    recipient=event["inputs"]["recipient"]
    seal({},recipient)
    jobs=json.loads(event["inputs"]["batch"])
    if not isinstance(jobs,list) or not 1<=len(jobs)<=6:raise ValueError("batch")
    for j in jobs: parse(j)
    targets={j["target_version"] for j in jobs}
    if len(targets)!=1:raise ValueError("mixed targets")
    if len({j["original_hash"] for j in jobs})!=len(jobs):raise ValueError("duplicate")
    output=BASE/"out"
    output.mkdir()
    report={}
    with tempfile.TemporaryDirectory() as rt:
        root=Path(rt)
        runtime(root,jobs[0]["target_version"])
        subprocess.run(["docker","pull","eclipse-temurin:25-jdk"],check=True,timeout=100)
        for job in jobs:
            key=job["original_hash"]
            stage="build"
            try:
                with tempfile.TemporaryDirectory() as wd:
                    work=Path(wd)
                    jar,ref=rebuild(job,root,work)
                    stage="fabric"
                    verify(root,work,job,jar)
                    data=base64.b64encode(jar.read_bytes()).decode("ascii")
                    report[key]=dict(id=job["mod_id"],sha256=digest(jar),target=job["target_version"],ref=ref,verified=True,jar=data)
            except Exception as error:
                print("Rejected",stage,type(error).__name__)
                report[key]=dict(verified=False,stage=stage,detail=rejection(stage,error))
    (output/"bundle.bin").write_bytes(seal(report,recipient))
    if event["inputs"].get("mirror") == "home-v1":
        (output/"windows.bin").write_bytes(seal(report,"MIIBojANBgkqhkiG9w0BAQEFAAOCAY8AMIIBigKCAYEAr55Zki0T4+h1kTHOJ50Y+Y+YpD+lnWsZWd+UD99l2zkF+ty7RKycbkR2mPQq3YY8RAgFhPsjhJe6rgc5xwCKsae4+1TtYg7lHjUvWfZaX9+5wCzZgcez4MkmGMrVjuprXBBxAnXKRApDUVADEASCmnYDAiiuL1I8NHCcRFq9nkqP6kuV2f58lryV03aZTuI5JhuTIIFLVYxr8Nzc3SIr4Y1Heem2d1gRCWSR5C9PAWe9bCVO5qqskpIqfN3Pi3D5jW/CXb0THHRWeWI3v6BnyOmV+XL5AT5M6FfEggBYtFKRrr4CoxqNn0yXP2SK7POslj/bHmZkv9P9vofC8Wc+q51eUz8LMkEFuCDhh3We/wLap2kP7F0JHAtfEkTOmV2oJZPy0Ekw4ba+VxVA6Q+B86xh491hGpr9a/weGcXH4t+i1YQNZSDK4yOOCYl29NpMaHLNtcSi3z3prrttbNRIv0zbn9FvZfAIYg5nJBalegOfVSghdGc+qWbwcORgxECTAgMBAAE="))
    print("Fabric verified",sum(i["verified"] for i in report.values()),"/",len(jobs))

if __name__=="__main__":main()
