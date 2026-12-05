"""Fetch a container image from a registry and flatten it into one tar a phone can unpack.

No Docker on the controller is involved, so nothing here can change the images or tags of
containers that run on the controller itself. The registry is asked directly (its v2 HTTP
interface), every layer is checked against its digest, and the layers are merged in order.

The result holds plain files, directories and symbolic links only: hard links become
copies, device nodes and pipes are left out, deletions between layers (whiteouts) are
applied. A phone unpacks it as an ordinary user and runs it under proot.
"""
import gzip
import hashlib
import json
import os
import posixpath
import re
import shutil
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REFERENCE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/@-]{0,254}')
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')
INDEX_TYPES = ('application/vnd.oci.image.index.v1+json', 'application/vnd.docker.distribution.manifest.list.v2+json')
MANIFEST_TYPES = ('application/vnd.oci.image.manifest.v1+json', 'application/vnd.docker.distribution.manifest.v2+json')
PLAIN_LAYERS = ('application/vnd.oci.image.layer.v1.tar', 'application/vnd.docker.image.rootfs.diff.tar')
GZIP_LAYERS = ('application/vnd.oci.image.layer.v1.tar+gzip', 'application/vnd.docker.image.rootfs.diff.tar.gzip')
ARCH = {'aarch64': ('arm64', (None, 'v8')), 'arm': ('arm', ('v7', 'v6', None))}
MAX_COMPRESSED = 1024 ** 3
MAX_FLAT = 3 * 1024 ** 3
MAX_JSON = 4 * 1024 * 1024


class ImageError(ValueError):
    """The image cannot be used. str() is a short machine word."""


class _KeepAuthAtHome(urllib.request.HTTPRedirectHandler):
    # Registries hand out blobs through signed links on another host, and those hosts
    # refuse a request that also carries the registry's own token.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urllib.parse.urlsplit(newurl).netloc != urllib.parse.urlsplit(req.full_url).netloc:
            new.headers = {k: v for k, v in new.headers.items() if k.lower() != 'authorization'}
            new.unredirected_hdrs = {k: v for k, v in new.unredirected_hdrs.items() if k.lower() != 'authorization'}
        return new


_OPENER = urllib.request.build_opener(_KeepAuthAtHome())


def default_open(request, timeout):
    return _OPENER.open(request, timeout=timeout)


def parse_reference(image):
    """'redis:7-alpine' -> (registry host, repository, tag or digest)."""
    if not isinstance(image, str) or not REFERENCE.fullmatch(image) or '..' in image or '//' in image:
        raise ImageError('invalid_image_name')
    name, reference = image, 'latest'
    if '@' in name:
        name, reference = name.split('@', 1)
        if not DIGEST.fullmatch(reference):
            raise ImageError('invalid_image_name')
    elif ':' in name.rsplit('/', 1)[-1]:
        name, reference = name.rsplit(':', 1)
    first, _, rest = name.partition('/')
    if rest and ('.' in first or ':' in first or first == 'localhost'):
        registry, repository = first, rest
    else:
        registry, repository = 'registry-1.docker.io', name
    if registry in ('docker.io', 'index.docker.io'):
        registry = 'registry-1.docker.io'
    if registry == 'registry-1.docker.io' and '/' not in repository:
        repository = 'library/' + repository
    if not repository or not reference or repository != repository.lower():
        raise ImageError('invalid_image_name')
    return registry, repository, reference


class Registry:
    """The few registry calls needed, with the token dance most public registries want."""

    def __init__(self, registry, repository, opener=default_open, timeout=60):
        self.base = 'https://' + registry + '/v2/' + repository
        self.opener = opener
        self.timeout = timeout
        self.token = None

    def _request(self, url, accept=None):
        headers = {'Accept': ', '.join(accept)} if accept else {}
        if self.token:
            headers['Authorization'] = 'Bearer ' + self.token
        return urllib.request.Request(url, headers=headers)

    def open(self, url, accept=None):
        try:
            return self.opener(self._request(url, accept), self.timeout)
        except urllib.error.HTTPError as exc:
            challenge = exc.headers.get('WWW-Authenticate', '') if exc.code == 401 and self.token is None else ''
            if not challenge.lower().startswith('bearer '):
                raise ImageError('image_not_found' if exc.code in (401, 403, 404) else 'registry_error') from exc
            fields = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
            realm = fields.pop('realm', '')
            if not realm.startswith('https://'):
                raise ImageError('registry_error') from exc
            try:
                with self.opener(urllib.request.Request(realm + '?' + urllib.parse.urlencode(fields)), self.timeout) as answer:
                    data = json.loads(answer.read(MAX_JSON))
            except (OSError, ValueError) as inner:
                raise ImageError('registry_error') from inner
            self.token = data.get('token') or data.get('access_token')
            if not isinstance(self.token, str) or not self.token:
                raise ImageError('registry_error') from exc
        except OSError as exc:
            raise ImageError('registry_unreachable') from exc
        try:
            return self.opener(self._request(url, accept), self.timeout)
        except urllib.error.HTTPError as exc:
            raise ImageError('image_not_found' if exc.code in (401, 403, 404) else 'registry_error') from exc
        except OSError as exc:
            raise ImageError('registry_unreachable') from exc

    def json(self, url, accept=None):
        try:
            with self.open(url, accept) as answer:
                raw = answer.read(MAX_JSON + 1)
        except OSError as exc:
            raise ImageError('registry_unreachable') from exc
        if len(raw) > MAX_JSON:
            raise ImageError('registry_error')
        try:
            return json.loads(raw), 'sha256:' + hashlib.sha256(raw).hexdigest()
        except ValueError as exc:
            raise ImageError('registry_error') from exc

    def blob(self, digest, size, target):
        """Download one blob to `target`, checked against its digest. Reuses a good copy."""
        if not DIGEST.fullmatch(digest):
            raise ImageError('registry_error')
        target = Path(target)
        if target.exists() and target.stat().st_size == size and _sha256(target) == digest:
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        handle, temp = tempfile.mkstemp(dir=target.parent, prefix='.blob-')
        try:
            seen = hashlib.sha256()
            total = 0
            with os.fdopen(handle, 'wb') as out, self.open(self.base + '/blobs/' + digest) as answer:
                while True:
                    chunk = answer.read(1 << 20)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > size:
                        raise ImageError('registry_error')
                    seen.update(chunk)
                    out.write(chunk)
            if total != size or 'sha256:' + seen.hexdigest() != digest:
                raise ImageError('layer_checksum_mismatch')
            os.replace(temp, target)
        except OSError as exc:
            raise ImageError('registry_unreachable') from exc
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
        return target


def _sha256(path):
    seen = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b''):
            seen.update(chunk)
    return 'sha256:' + seen.hexdigest()


def choose_manifest(index, arch):
    """The entry of a multi-platform index that fits a phone of this architecture."""
    wanted, variants = ARCH[arch]
    found = {}
    for entry in index.get('manifests') or []:
        platform = entry.get('platform') or {}
        if platform.get('os') == 'linux' and platform.get('architecture') == wanted and isinstance(entry.get('digest'), str):
            found.setdefault(platform.get('variant'), entry['digest'])
    for variant in variants:
        if variant in found:
            return found[variant]
    raise ImageError('no_build_for_this_phone')


def clean_path(name):
    """A member name as a relative path inside the root, or None when it must be dropped."""
    parts = [p for p in name.replace('\\', '/').split('/') if p not in ('', '.')]
    if not parts or '..' in parts:
        return None
    return '/'.join(parts)


def _hidden(path, whiteouts, opaque):
    parent = posixpath.dirname(path)
    if path in whiteouts:
        return True
    while parent:
        if parent in whiteouts or parent in opaque:
            return True
        parent = posixpath.dirname(parent)
    return False


def select_members(layers):
    """Which member of which layer ends up in the merged root.

    `layers` are open tarfiles, base first. Returns {path: (layer index, TarInfo)}.
    """
    final = {}
    whiteouts, opaque = set(), set()
    for index in range(len(layers) - 1, -1, -1):
        here_whiteouts, here_opaque = set(), set()
        for member in layers[index]:
            path = clean_path(member.name)
            if path is None:
                continue
            parent, base = posixpath.dirname(path), posixpath.basename(path)
            if base == '.wh..wh..opq':
                here_opaque.add(parent)
                continue
            if base.startswith('.wh.'):
                here_whiteouts.add(posixpath.join(parent, base[4:]))
                continue
            if path in final or _hidden(path, whiteouts, opaque):
                continue
            if not (member.isreg() or member.isdir() or member.issym() or member.islnk()):
                continue
            # A layer above may have put a file where this layer still has a directory.
            above, blocked = parent, False
            while above:
                if above in final and not final[above][1].isdir():
                    blocked = True
                    break
                above = posixpath.dirname(above)
            if not blocked:
                final[path] = (index, member)
        whiteouts |= here_whiteouts
        opaque |= here_opaque
    return final


def write_flat(layers, final, target, limit=MAX_FLAT):
    """Write the merged root as one tar. Returns (files, bytes)."""
    files = size = 0
    with tarfile.open(target, 'w', format=tarfile.GNU_FORMAT) as out:
        def entry(path, member, kind):
            info = tarfile.TarInfo(path)
            info.type = kind
            info.mtime = int(member.mtime)
            info.mode = (member.mode & 0o777) | (0o700 if kind == tarfile.DIRTYPE else 0o600)
            return info
        for path in sorted(p for p, (_, m) in final.items() if m.isdir()):
            out.addfile(entry(path, final[path][1], tarfile.DIRTYPE))
        for index, layer in enumerate(layers):
            names = None
            for path, (owner, member) in final.items():
                if owner != index or member.isdir():
                    continue
                if member.issym():
                    info = entry(path, member, tarfile.SYMTYPE)
                    info.linkname = member.linkname
                    out.addfile(info)
                    files += 1
                    continue
                source = member
                if member.islnk():
                    if names is None:
                        names = {clean_path(m.name): m for m in layer.getmembers()}
                    source = names.get(clean_path(member.linkname))
                    if source is None or not source.isreg():
                        continue
                size += source.size
                if size > limit:
                    raise ImageError('image_too_large')
                info = entry(path, member, tarfile.REGTYPE)
                info.size = source.size
                out.addfile(info, layer.extractfile(source))
                files += 1
    return files, size


def image_config(config):
    """The parts of an image's configuration that decide how it is started."""
    inner = config.get('config') or {}
    env = {}
    for item in inner.get('Env') or []:
        if isinstance(item, str) and '=' in item:
            key, value = item.split('=', 1)
            if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', key):
                env[key] = value
    ports = sorted({int(p.split('/')[0]) for p in (inner.get('ExposedPorts') or {}) if p.split('/')[0].isdigit()})
    strings = lambda value: [x for x in value if isinstance(x, str)] if isinstance(value, list) else []
    return {'entrypoint': strings(inner.get('Entrypoint')), 'cmd': strings(inner.get('Cmd')), 'env': env,
            'workdir': inner.get('WorkingDir') if isinstance(inner.get('WorkingDir'), str) and inner.get('WorkingDir', '').startswith('/') else '/',
            'ports': ports, 'user': inner.get('User') if isinstance(inner.get('User'), str) else ''}


def fetch(image, arch, cache, opener=default_open, max_compressed=MAX_COMPRESSED, max_flat=MAX_FLAT, refresh=False):
    """Make sure the flattened image for this architecture is in `cache`.

    Returns {'tar': Path, 'config': {...}, 'digest': str, 'bytes': int, 'files': int, 'image': str, 'arch': str}.
    """
    if arch not in ARCH:
        raise ImageError('no_build_for_this_phone')
    registry_host, repository, reference = parse_reference(image)
    cache = Path(cache)
    key = hashlib.sha256((registry_host + '/' + repository + ':' + reference + '|' + arch).encode()).hexdigest()[:20]
    tar_path, meta_path = cache / (key + '.tar'), cache / (key + '.json')
    if not refresh and tar_path.exists() and meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding='utf-8'))
            if meta.get('bytes_on_disk') == tar_path.stat().st_size:
                return dict(meta, tar=tar_path)
        except (OSError, ValueError):
            pass
    registry = Registry(registry_host, repository, opener)
    manifest, digest = registry.json(registry.base + '/manifests/' + reference, INDEX_TYPES + MANIFEST_TYPES)
    if manifest.get('mediaType') in INDEX_TYPES or 'manifests' in manifest:
        digest = choose_manifest(manifest, arch)
        manifest, _ = registry.json(registry.base + '/manifests/' + digest, MANIFEST_TYPES)
    layers = manifest.get('layers')
    config_ref = manifest.get('config') or {}
    if not isinstance(layers, list) or not layers or not isinstance(config_ref.get('digest'), str):
        raise ImageError('registry_error')
    if any(not isinstance(l, dict) or not isinstance(l.get('digest'), str) or type(l.get('size')) is not int for l in layers):
        raise ImageError('registry_error')
    if any(l.get('mediaType') not in PLAIN_LAYERS + GZIP_LAYERS for l in layers):
        raise ImageError('unsupported_layer_format')
    if sum(l['size'] for l in layers) > max_compressed:
        raise ImageError('image_too_large')
    config, _ = registry.json(registry.base + '/blobs/' + config_ref['digest'])
    if config.get('architecture') != ARCH[arch][0] or config.get('os') != 'linux':
        raise ImageError('no_build_for_this_phone')
    blobs = cache / 'blobs'
    cache.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=cache, prefix='.merge-'))
    opened = []
    try:
        for number, layer in enumerate(layers):
            blob = registry.blob(layer['digest'], layer['size'], blobs / layer['digest'].split(':', 1)[1])
            plain = blob
            if layer['mediaType'] in GZIP_LAYERS:
                plain = work / ('layer-%d.tar' % number)
                try:
                    with gzip.open(blob, 'rb') as source, open(plain, 'wb') as out:
                        shutil.copyfileobj(source, out, 1 << 20)
                except (OSError, EOFError) as exc:
                    raise ImageError('layer_unreadable') from exc
            try:
                opened.append(tarfile.open(plain, 'r:'))
            except (tarfile.TarError, OSError) as exc:
                raise ImageError('layer_unreadable') from exc
        try:
            final = select_members(opened)
            temp = work / 'flat.tar'
            files, size = write_flat(opened, final, temp, max_flat)
        except (tarfile.TarError, OSError, EOFError) as exc:
            raise ImageError('layer_unreadable') from exc
        for handle in opened:
            handle.close()
        opened = []
        os.replace(temp, tar_path)
        meta = {'image': image, 'arch': arch, 'digest': digest, 'config': image_config(config), 'bytes': size, 'files': files,
                'bytes_on_disk': tar_path.stat().st_size}
        meta_path.write_text(json.dumps(meta, indent=1) + '\n', encoding='utf-8')
        return dict(meta, tar=tar_path)
    finally:
        for handle in opened:
            handle.close()
        shutil.rmtree(work, ignore_errors=True)
        # The compressed layers are only needed while merging.
        shutil.rmtree(blobs, ignore_errors=True)
