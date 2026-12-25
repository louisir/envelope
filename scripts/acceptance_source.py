"""Create/verify a complete Git worktree source candidate without committing it.

Only Git-visible source inputs are archived. Ignored build outputs and secrets
are deliberately external prerequisites, never copied by recursive directory walk.
"""
import argparse
import hashlib
import io
import json
import re
from pathlib import Path, PurePosixPath
import subprocess
import sys
import zipfile


def digest(data):
    return hashlib.sha256(data).hexdigest()


def git(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args])


def safe_name(name):
    p = PurePosixPath(name)
    return bool(p.parts) and not p.is_absolute() and all(
        part not in ('', '.', '..') and not part.endswith((' ', '.'))
        and not re.search(r'[\x00-\x1f<>:"/\\|?*]', part)
        and not re.fullmatch(r'CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³]',
                             part.split('.')[0].rstrip(), re.I)
        for part in p.parts
    ) and p.as_posix() == name


def validate_names(names):
    folded = {name.casefold() for name in names}
    if (len(folded) != len(names) or any(not safe_name(name) for name in names)
            or any(parent.as_posix().casefold() in folded
                   for name in names for parent in PurePosixPath(name).parents)):
        raise ValueError('unsafe or conflicting source paths')


def unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('duplicate manifest field')
    return result


def forbidden(name):
    p = PurePosixPath(name.lower())
    return (any(x in {'.git', 'keys', '.local-secrets', 'node_modules', '.dart_tool',
                     'target', 'artifacts', 'build', 'obj', '.gradle', '.venv'} for x in p.parts)
            or p.name in {'local.properties', 'key.properties', '.env', '.ds_store'}
            or p.suffix in {'.jks', '.keystore', '.p12', '.pfx', '.sqlite3', '.db', '.zip', '.apk'}
            or p.name.endswith('-private.pem')
            or (p.name.startswith('.env.') and not p.name.endswith('.example')))


def check_content(name, payload):
    if re.search(rb'^[ \t]*-----BEGIN (?:OPENSSH |RSA |EC |DSA |ENCRYPTED )?PRIVATE KEY-----[ \t\r]*$', payload, re.M):
        raise ValueError('private key marker in source input: ' + name)


def snapshot_identity(root):
    return (git(root, 'rev-parse', 'HEAD').decode().strip(),
            git(root, 'branch', '--show-current').decode().strip(),
            git(root, 'status', '--porcelain=v1', '-z'),
            git(root, 'ls-files', '--stage', '-z'))


def create(root, destination, candidate):
    root, destination = root.resolve(), destination.resolve()
    if destination.exists():
        raise ValueError('destination already exists; use a new candidate directory')
    if not isinstance(candidate, str) or not candidate.strip() or len(candidate) > 100:
        raise ValueError('candidate ID is required')
    identity = snapshot_identity(root)
    head, branch, baseline_status, index = identity
    listed = set(git(root, 'ls-files', '-c', '-o', '--exclude-standard', '-z').decode().split('\0')) - {''}
    validate_names(listed)
    excluded = sorted(name for name in listed if forbidden(name))
    if excluded:
        raise ValueError('Git-visible prohibited inputs must be reviewed before archiving: ' + ', '.join(excluded))
    missing = sorted(name for name in listed if not (root/name).exists() and not (root/name).is_symlink())
    names = sorted(listed - set(missing))
    if not names:
        raise ValueError('empty source candidate')
    modes = {}
    for entry in index.decode().split('\0'):
        if not entry:
            continue
        metadata, name = entry.split('\t', 1)
        mode, _, stage = metadata.split()
        if stage != '0' or mode not in ('100644', '100755'):
            raise ValueError('unmerged/symlink/submodule source requires explicit handling: '+name)
        modes[name] = mode
    payloads, manifest = {}, {}
    for name in names:
        path = root/name
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
            raise ValueError('non-regular source input: ' + name)
        payload = path.read_bytes()
        check_content(name, payload)
        payloads[name] = payload
        manifest[name] = {'sha256': digest(payload), 'bytes': len(payload), 'mode': modes.get(name, '100644')}
    # Catch edits during collection, including ignored-to-visible changes.
    after = set(git(root, 'ls-files', '-c', '-o', '--exclude-standard', '-z').decode().split('\0')) - {''}
    for name in names:
        path = root/name
        if (path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root)
                or digest(path.read_bytes()) != manifest[name]['sha256']):
            raise ValueError('source changed during capture: ' + name)
    if after != listed or identity != snapshot_identity(root):
        raise ValueError('worktree changed during source capture')
    destination.mkdir(parents=True)
    archive = destination/'source.zip'
    with zipfile.ZipFile(archive, 'x', compression=zipfile.ZIP_DEFLATED) as z:
        for name in names:
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = int(manifest[name]['mode'], 8) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, payloads[name])
    data = {
        'schema_version': 1, 'candidate_id': candidate,
        'scope': 'local_source_candidate_not_release_or_device_acceptance',
        'head': head, 'branch': branch,
        'status_porcelain': baseline_status.decode().replace('\0', '\n'),
        'deleted_source_paths': missing, 'archive': archive.name,
        'archive_sha256': digest(archive.read_bytes()), 'files': manifest,
        'external_prerequisites': ['toolchains and package caches', 'Android SDK/NDK and local.properties',
            'release signing keys', 'isolated cluster trust/configuration', 'generated native libraries'],
        'secret_scan': 'blocked known secret paths and PEM private-key markers; not a general DLP audit',
    }
    (destination/'manifest.json').write_text(json.dumps(data, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    verify(destination/'manifest.json')
    return data


def verify(manifest_path, extract=None):
    manifest_path = Path(manifest_path).resolve()
    m = json.loads(manifest_path.read_text(encoding='utf-8'), object_pairs_hook=unique_fields)
    if (type(m.get('schema_version')) is not int or m['schema_version'] != 1
            or not isinstance(m.get('candidate_id'), str) or not m['candidate_id'].strip()
            or len(m['candidate_id']) > 100 or not isinstance(m.get('files'), dict)
            or not m['files'] or not safe_name(m['archive'])):
        raise ValueError('invalid source manifest')
    deleted = m.get('deleted_source_paths', [])
    if not isinstance(deleted, list) or any(not isinstance(name, str) or forbidden(name) for name in deleted):
        raise ValueError('invalid deletion list')
    validate_names([*m['files'], *deleted])
    archive = manifest_path.parent/m['archive']
    if archive.is_symlink() or not archive.resolve().is_relative_to(manifest_path.parent):
        raise ValueError('archive outside candidate')
    archive_bytes = archive.read_bytes()
    if digest(archive_bytes) != m['archive_sha256']:
        raise ValueError('archive hash mismatch')
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as z:
        names = z.namelist()
        if len(names) != len(set(names)) or set(names) != set(m['files']):
            raise ValueError('archive file set mismatch')
        validate_names(names)
        for name in names:
            if forbidden(name):
                raise ValueError('unsafe archive member')
            info = z.getinfo(name)
            mode = m['files'][name].get('mode')
            if mode not in ('100644', '100755') or (info.external_attr >> 16) != int(mode, 8):
                raise ValueError('source type or mode mismatch: ' + name)
            if type(m['files'][name]['bytes']) is not int or info.file_size != m['files'][name]['bytes']:
                raise ValueError('source size mismatch: ' + name)
            payload = z.read(name)
            check_content(name, payload)
            if len(payload) != m['files'][name]['bytes'] or digest(payload) != m['files'][name]['sha256']:
                raise ValueError('source hash mismatch: ' + name)
        if extract is not None:
            extract = Path(extract).resolve()
            if extract.exists():
                raise ValueError('extract destination must not exist')
            extract.mkdir(parents=True)
            for name in names:
                path = extract/name
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open('xb') as destination:
                    destination.write(z.read(name))
                path.chmod(int(m['files'][name]['mode'], 8) & 0o777)
    return {'verified': True, 'candidate_id': m['candidate_id'], 'files': len(names),
            'archive_sha256': m['archive_sha256'], 'extracted': str(extract) if extract else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('create')
    p.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--candidate', required=True)
    p = sub.add_parser('verify')
    p.add_argument('--manifest', type=Path, required=True)
    p.add_argument('--extract', type=Path)
    args = parser.parse_args()
    try:
        if args.command == 'create':
            m = create(args.root, args.out, args.candidate)
            result = {'candidate_id': m['candidate_id'], 'files': len(m['files']), 'archive_sha256': m['archive_sha256']}
        else:
            result = verify(args.manifest, args.extract)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (ValueError, OSError, KeyError, zipfile.BadZipFile, subprocess.CalledProcessError) as e:
        print(f'ERROR: {e}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
