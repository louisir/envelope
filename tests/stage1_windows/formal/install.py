"""Only install the verified retail APK on an empty package slot. No launch."""
from phones import run,inventory,live,require,APP
from pathlib import Path
import sys,hashlib,json,subprocess
apk,bt=map(Path,sys.argv[1:3])
sha=hashlib.sha256(apk.read_bytes()).hexdigest()
require(sha==sys.argv[3].lower(),'digest')
def check(name,*args):
    return subprocess.check_output([str(bt/name),*args,str(apk)],encoding='utf8',errors='replace')
require('certificate SHA-256 digest: d2a659b5426f12cc5ca39f85b00ebe3e008f6d74cf9b08bee22a673eb5779761' in check('apksigner.bat','verify','--print-certs'),'signer')
info=check('aapt.exe','dump','badging')
require(info.startswith("package: name='"+APP+"' versionCode='"+sys.argv[4]+"' versionName='"+sys.argv[5]+"'") and 'application-debuggable' not in info,'release')
def install(p,d):
    item=inventory(p,d)
    require(not item['active'],'active')
    if not item['installed']:
        require(b'Success' in live.adb(p,d,'install','-R',str(apk),timeout=160),'install')
    item=inventory(p,d)
    print(d,json.dumps(item),flush=True)
    require(item['apk']==sha and sys.argv[5] in item['version'],'readback')
if __name__=='__main__':run(install)

