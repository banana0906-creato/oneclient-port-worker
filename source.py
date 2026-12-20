"""Validate and prepare open-source Java Fabric sources for the isolated worker."""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile


class PortError(Exception):
    pass


def digest(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def jar_matches(file, request):
    try:
        with zipfile.ZipFile(file) as jar:
            entry = jar.getinfo("fabric.mod.json")
            if entry.file_size > 65536:
                return False
            metadata = json.loads(jar.read(entry))
        versions = metadata.get("depends", {}).get("minecraft", [])
        if isinstance(versions, str):
            versions = [versions]
        target = request["target_version"]
        return metadata.get("id") == request["mod_id"] and any(
            candidate in (target, "=" + target) for candidate in versions
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError, zipfile.BadZipFile):
        return False


FAST_XP = "eb109808fb4e9a605db6c5f6e42b62c69ae640724cce1dc1470d43f41f012454"
PINS = {("shikaru0/fast-xp", FAST_XP): "8b206fa4fcbd203898691b9f93d587093cf5035c"}
LICENSES = "MIT Apache-2.0 BSD-2-Clause BSD-3-Clause ISC MPL-2.0 GPL-2.0-only GPL-2.0-or-later GPL-3.0-only GPL-3.0-or-later LGPL-2.1-only LGPL-2.1-or-later LGPL-3.0-only LGPL-3.0-or-later".split()


def versions(r):
    # Only strip explicit source-game / loader suffixes. Keep prereleases.
    value=r["installed_version"]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,79}",value) or ".." in value:
        raise PortError("標籤和來源遊戲或模組版本不一致。")
    mc=re.escape(r['source_version'])
    bare=re.sub(r"(?i)(?:[+-]fabric)?[+-](?:mc[.-]?)?"+mc+r"(?:-fabric)?$","",value)
    bare=bare.removesuffix("-fabric")
    return list(dict.fromkeys(v for v in (value,bare) if v))

def source_tags(r):
    tags=[]
    for v in versions(r):
        tags.extend([v, "v"+v])
    v=versions(r)[-1]
    tags.extend([v+"+"+r["source_version"],v+"+mc"+r["source_version"],r["source_version"]+"-"+v])
    return list(dict.fromkeys(tags))[:7]

def archive(repo,r):
    class Direct(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,*args): return None
    direct=urllib.request.build_opener(urllib.request.ProxyHandler({}),Direct())
    pin=PINS.get((repo.lower(),r['original_hash']))
    tags=source_tags(r)
    for ref in ([pin] if pin else ['refs/tags/'+x for x in tags]):
        try:
            with direct.open('https://codeload.github.com/'+repo+'/zip/'+ref,timeout=50) as res:
                data=res.read(32*1024**2+1)
            if len(data)>32*1024**2:raise PortError("原始碼封裝超過限制。")
            return data,ref
        except urllib.error.HTTPError as e:
            if e.code!=404:raise PortError("無法下載對應原始碼。") from None
    raise PortError("找不到對應來源標籤，保留原檔停用。")


def extract(source,data,r):
    import io
    java=source/'java'
    res=source/'resources'
    java.mkdir();res.mkdir()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if len(z.filelist)>6000 or sum(e.file_size for e in z.filelist)>96*1024**2:
            raise PortError("原始碼解壓大小超過限制。")
        manifests=[e.filename.partition("/")[2] for e in z.filelist if e.filename.endswith("/fabric.mod.json")]
        roots=[prefix for prefix in ("","fabric/") if any(prefix+"src/"+side+"/resources/fabric.mod.json" in manifests for side in ("main","client"))]
        if len(roots)!=1:raise PortError("需要標準 Fabric Java 目錄。")
        for e in z.filelist:
            if e.is_dir():continue
            parts=e.filename.split('/')[1:]
            if not parts or any(not re.fullmatch(r"[A-Za-z0-9_+.$@ -]+",s) or s.endswith((' ','.')) or
                    re.fullmatch(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?",s,re.I) for s in parts):
                raise PortError("原始碼路徑不安全。")
            if roots[0] and parts[0] in ("fabric","common") and len(parts)>1 and parts[1]=="src":
                parts=parts[1:]
            elif roots[0] and parts[0]=="src":
                raise PortError("需要標準 Fabric Java 目錄。")
            n='/'.join(parts)
            if (e.external_attr>>16)&0o170000==0o120000:raise PortError("不接受連結。")
            if re.fullmatch(r'(LICENSE|COPYING|NOTICE)([-.].*)?',n,re.I):dest=res/n
            elif roots[0] and n=="fabric/gradle.properties":
                dest=source/"fabric.properties"
            elif n in ('gradle.properties','versions/26.3/gradle.properties'):
                dest=source/('version.properties' if '/' in n else n)
            elif re.fullmatch(r'src/(main|client)/java/.+\.java',n):dest=java.joinpath(*parts[3:])
            elif re.fullmatch(r'src/(main|client)/resources/.+',n):
                dest=res.joinpath(*parts[3:])
                if dest.suffix.lower() in ('.class','.jar','.dll','.exe','.so','.dylib'):
                    raise PortError("不接受內嵌程式。")
            elif re.match(r'src/(main|client)/.*\.(kt|scala|groovy)$',n):
                raise PortError("只支援 Java 專案。")
            else:continue
            dest.parent.mkdir(parents=True,exist_ok=True)
            if dest.exists():raise PortError("目錄含重複的檔案。")
            with dest.open('xb') as f:f.write(z.read(e))
    if not any(p.name.upper().startswith(('LICENSE','COPYING')) for p in res.iterdir()):
        raise PortError("找不到可保留的授權文件。")
    props={}
    for path in [source/'gradle.properties',source/'fabric.properties',source/'version.properties']:
        if path.exists():props.update(re.findall(r'(?m)^([\w.]+)\s*=\s*(\S+)',path.read_text(encoding='utf-8-sig')))
    mc={props[k] for k in ("minecraft_version","minecraft.version","minecraftVersion","mc_version") if k in props}
    declared={props[k] for k in ("mod_version","mod.version","modVersion") if k in props} or {props.get("version")}
    if mc!={r["source_version"]} or len(declared)!=1 or not declared.issubset(versions(r)):
        raise PortError("標籤和來源遊戲或模組版本不一致。")
    path=res/'fabric.mod.json'
    if not path.is_file() or not list(java.rglob('*.java')):raise PortError("需要標準 Fabric Java 目錄。")
    m=json.loads(path.read_text(encoding='utf-8-sig'))
    if m.get('id') in ('$'+'{mod_id}','$'+'{modId}') and props.get("mod_id")==r['mod_id']:m["id"]=props["mod_id"]
    if m.get('id')!=r['mod_id'] or m.get('license')!=r['license'] or m.get('jars'):
        raise PortError("原始碼模組身分、授權或內嵌相依無法確認。")
    m['version']=versions(r)[-1].split('+')[0]+'+oneclient.mc'+r['target_version']
    m['depends']['minecraft']=r['target_version']
    if '$'+'{' in json.dumps(m):raise PortError("模組有未解析的版本參數。")
    path.write_text(json.dumps(m,indent=2)+'\n',encoding='utf8',newline='\n')
    return java,res

def check_output(r,status,logs):
    marker="PASS native-port "+r['mod_id']+" "+r['target_version']+" entrypoints="
    if status!=0 or "Loading Minecraft "+r['target_version']+" with Fabric Loader 0.20.1" not in logs or marker not in logs:
        raise PortError("未通過指定版本的 Fabric 用戶端啟動與模組初始化測試。")
    if r['mod_id']=='fast-xp' and "PASS client injection and config roundtrip" not in logs:
        raise PortError("未通過 Fast XP 設定及掛鉤測試。")


