"""Review disjoint host tests, including offline resources. Never count these as device runs."""
import json
import sys
import zipfile
from pathlib import Path

from p0_ledger import ROOT, check, sha

DIR=ROOT/'artifacts/acceptance/Continue-20261230-0838/v10'
APP=ROOT/'apps/envelope_app'
WIN=ROOT/'apps/envelope_windows'
FILES=[
    APP/'test/legacy_envelope_reader_test.dart', APP/'test/attachment_name_test.dart',
    APP/'test/mailbox_boundary_test.dart', APP/'lib/legacy_envelope_reader.dart',
    APP/'lib/attachment_name.dart', APP/'lib/main.dart', APP/'lib/app_localizations.dart',
    WIN/'Envelope.Windows.Tests/OfflineSizeVerification.cs',
    WIN/'Envelope.Windows.Tests/DeliveryReliabilityVerification.cs',
    WIN/'Envelope.Windows.Tests/Program.cs', ROOT/'docs/android-user-manual.html',
    ROOT/'docs/windows-user-manual.html', ROOT/'docs/design.md', ROOT/'README.md',
    WIN/'Envelope.Windows/Resources/Strings.zh-CN.xaml',WIN/'Envelope.Windows/Resources/Strings.en-US.xaml',
    APP/'assets/manual/android-user-manual.html',
]


def check_local():
    logs={name:DIR/name for name in ('windows-2.log','flutter-2.log','stream-64.log','stream-256.log',
                                    'stream-1024.log','legacy-12.log','legacy-64.log')}
    windows=logs['windows-2.log'].read_text('utf8')
    flutter=logs['flutter-2.log'].read_text('utf8')
    check(windows.count('[PASS]')>=30 and '[FAIL]' not in windows and
          all(x in windows for x in ('portable backup verification','Durable delivery','Networking protocol verification')),
          'Windows regression')
    check(flutter.strip().endswith('+466: All tests passed!') and
          all(n in flutter for n in ('legacy_envelope_reader_test','attachment_name_test','mailbox_boundary_test')),
          'Flutter regression')
    def read(name):return json.loads(logs[name].read_text('utf8'))
    samples=[read('stream-'+str(n)+'.log') for n in (64,256,1024)]
    retry=read('legacy-64.log')
    check([s['mib'] for s in samples]==[64,256,1024] and
          all(s['peakBytes']>0 and s['wireBytes']>s['mib']*1024**2 and
              min(s['cpuMs'],s['sealMs'],s['openMs'])>0 and len(bytes.fromhex(s['sha256']))==32
              for s in [*samples,retry]),'resource samples')
    check(read('legacy-12.log')==dict(mib=12,accepted=2,oversized=1) and retry['cacheCleanup']
          and retry['sourceChangeAndCancel'] and samples[0]['sourceChangeAndCancel'],'legacy and retry')
    check(sha(APP/'assets/manual/android-user-manual.html')==sha(ROOT/'docs/android-user-manual.html'),'manual')
    for f in (ROOT/'docs/android-user-manual.html',ROOT/'docs/windows-user-manual.html',
              WIN/'Envelope.Windows/Resources/Strings.zh-CN.xaml',APP/'lib/app_localizations.dart'):
        check(all(word in f.read_text('utf8') for word in ('独立安全审计','前向保密','入侵后安全')),'security wording')
    return dict(inputs={str(p.relative_to(ROOT)):sha(p) for p in FILES},
                logs={k:sha(p) for k,p in logs.items()},windows=windows.count('[PASS]'),flutter=466,
                single_device_windows=samples,cache=retry,real=False,formal_case_passed=False)


def pin(work):
    data=check_local()
    lib='Envelope.Windows.Core.dll'
    check(sha(work/'sizes'/lib)==sha(work/'win/worker'/lib)==sha(work/'testsbin'/lib),'core')
    apk=work/'phone/build/app/outputs/flutter-apk/app-profile.apk'
    with zipfile.ZipFile(apk) as z:
        check(z.read('lib/arm64-v8a/libenvelope_ffi.so')==(work/'stripped.so').read_bytes(),'ffi')
        check(z.read('assets/flutter_assets/assets/manual/android-user-manual.html')==
              (APP/'assets/manual/android-user-manual.html').read_bytes(),'embedded user manual')
    data.update(core=sha(work/'sizes'/lib),apk=sha(apk),tests=sha(work/'sizes/Envelope.Windows.Tests.dll'))
    with (DIR/'local-proof.json').open('x',encoding='utf8') as f:
        json.dump(data,f,ensure_ascii=False,indent=2)
    print(data['windows'],data['flutter'],data['apk'],sha(DIR/'local-proof.json'))


if __name__=='__main__':pin(Path(sys.argv[1]))

