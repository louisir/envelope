"""Compile the pinned Windows observer twice in disposable local directories.

No NuGet, WPF process, live state or Windows client deployment is used.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from scripts.acceptance_evidence import read, sha, write_new
from scripts.acceptance_live_space import local_reading


def checked(condition):
    if not condition:
        raise ValueError('unexpected test input or output')


def newest(directory, prefix):
    return max((p for p in directory.glob(prefix + '*') if p.name.replace('.', '').isdigit()),
               key=lambda p: tuple(map(int, p.name.split('.'))))


def run(dest):
    lab = Path(os.environ['LOCALAPPDATA']) / 'EnvelopeAcceptance'
    archive = ROOT / 'artifacts/acceptance'
    pin = read(archive / 'CLIENTS-20261222-DYNAMIC/v28-verified.json')['compiled_input_hashes']
    manifest = read(archive / 'PARALLEL-20261222-PM/candidate-inbox9a-v2.json')
    core = lab / manifest['windows'] / 'Envelope.Windows.Core.dll'
    checked(manifest['windows'] == 'windows-live-v28' and
            sha(core) == manifest['windows_sha256'][core.name])
    inputs = {Path(name).name: ROOT / name for name in pin if Path(name).name in
              ('Observation.cs', 'LabTimingLog.cs', 'InspectSnapshot.cs')}
    checked(len(inputs) == 3 and all(sha(p) == pin[p.relative_to(ROOT).as_posix()] for p in inputs.values()))
    extension = ROOT / 'scripts/stage1/windows/PersistenceTiming.cs'
    harness = HERE / 'TimingHarness.cs'
    checked(not dest.exists() and dest.parent.is_dir())
    dotnet = Path(os.environ['ProgramFiles']) / 'dotnet'
    compiler = newest(dotnet / 'sdk', '') / 'Roslyn/bincore/csc.dll'
    refs = newest(dotnet / 'packs/Microsoft.NETCore.App.Ref', '8.') / 'ref/net8.0'
    checked(compiler.is_file() and (refs / 'System.Runtime.dll').is_file())

    def space():
        free = {key: local_reading(p) for key, p in [('workspace', dest.parent), ('local', lab)]}
        checked(all(v['status'] == 'ok' and v['margin_bytes'] > 2**30 for v in free.values()))
        return free

    report = dict(scope='synthetic_windows_inspection', formal_case_passed=False, wpf_started=False,
                  real_store=False, signatures_verified=False, space_start=space(),
                  hashes={p.name: sha(p) for p in [*inputs.values(), extension, harness, core, Path(__file__)]},
                  runs={})
    for mode in ('control', 'candidate'):
        start = time.monotonic()
        with TemporaryDirectory(dir=lab, prefix='inspection-') as name:
            folder = Path(name)
            checked(folder.resolve().parent == lab.resolve())
            shutil.copyfile(core, folder / core.name)
            checked(sha(folder / core.name) == report['hashes'][core.name])
            source = inputs['Observation.cs'].read_text(encoding='utf-8-sig')
            if mode == 'candidate':
                mark = 'ack_replicated = confirmed.Contains(message.EnvelopeId),'
                checked(source.count(mark) == 1)
                source = source.replace(mark, mark + '\n            persistence = '
                    'PersistenceTiming.ForRow(this, message, confirmed.Contains(message.EnvelopeId)),')
                for var in ('item', 'result'):
                    lhs = f'{var}.SignedResultJson is ' + ('not null' if var == 'item' else 'null')
                    checked(source.count(lhs) == 1)
                    source = source.replace(lhs, ('!' if var == 'item' else '') +
                                            f'string.IsNullOrWhiteSpace({var}.SignedResultJson)')
                shutil.copyfile(extension, folder / extension.name)
            (folder / 'Observation.cs').write_text(source, encoding='utf-8')
            (folder / 'Global.cs').write_text(''.join('global using ' + ns + ';\n' for ns in (
                'System', 'System.IO', 'System.Linq', 'System.Collections.Generic',
                'System.Threading', 'System.Threading.Tasks')), encoding='utf-8')
            for path in (inputs['LabTimingLog.cs'], inputs['InspectSnapshot.cs'], harness):
                shutil.copyfile(path, folder / path.name)
            # Use the Core project's existing test assembly for internal diagnostics.
            (folder / 'Envelope.Windows.Tests.runtimeconfig.json').write_text(json.dumps({'runtimeOptions': {
                'tfm': 'net8.0', 'framework': {'name': 'Microsoft.NETCore.App', 'version': '8.0.0'}}}))
            args = ['/nologo', '/noconfig', '/nostdlib+', '/nullable:enable', '/langversion:12',
                    '/parallel-', '/out:Envelope.Windows.Tests.dll', '/target:exe', '/reference:' + core.name]
            args += ['/reference:' + str(p) for p in sorted(refs.glob('*.dll'))]
            args += [p.name for p in sorted(folder.glob('*.cs'))]

            def cmd(argv):
                proc = subprocess.run([dotnet/'dotnet.exe', *argv], cwd=folder, timeout=25,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS,
                    env=dict(os.environ, DOTNET_PROCESSOR_COUNT='2', DOTNET_CLI_TELEMETRY_OPTOUT='1'))
                if proc.returncode:
                    print(proc.stdout.decode(errors='replace')[-1400:])
                    raise RuntimeError('isolated observer regression failed')
                return proc.stdout

            cmd([compiler, *args])
            result = json.loads(cmd(['Envelope.Windows.Tests.dll', mode]))
            checked([row['count'] for row in result] == [100, 101, 120, 220])
            checked(all(row['persisted_rows'] == row['replicated_rows'] == row['count'] and
                        row['stored_timestamp_count'] == row['replicated_timestamp_count'] ==
                        (row['count'] if mode == 'candidate' else 0) and
                        row['blank_result_flags'] == (0 if mode == 'candidate' else row['count'])
                        and row['restart_fabricated'] == 0 for row in result))
            report['runs'][mode] = dict(cases=result, elapsed_s=round(time.monotonic()-start, 3),
                                        observer_sha256=sha(folder/'Observation.cs'))
        report['space_end'] = space()
    write_new(dest, report)
    print(json.dumps(report['runs']))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    run(parser.parse_args().out.absolute())
