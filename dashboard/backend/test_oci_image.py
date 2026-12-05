import gzip
import hashlib
import io
import json
import tarfile
import tempfile
import unittest
import urllib.error
from pathlib import Path

import oci_image as oi


def layer(entries, compress=True):
    """A layer tar from [(name, kind, payload)], kind in f(ile) d(ir) s(ymlink) h(ardlink) c(har device)."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode='w', format=tarfile.PAX_FORMAT) as tar:
        for name, kind, payload in entries:
            info = tarfile.TarInfo(name)
            info.mtime = 1700000000.5        # fractional time makes Python write an extended header, as registries' layers have
            if kind == 'd':
                info.type, info.mode = tarfile.DIRTYPE, 0o555
                tar.addfile(info)
            elif kind == 's':
                info.type, info.linkname = tarfile.SYMTYPE, payload
                tar.addfile(info)
            elif kind == 'h':
                info.type, info.linkname = tarfile.LNKTYPE, payload
                tar.addfile(info)
            elif kind == 'c':
                info.type = tarfile.CHRTYPE
                tar.addfile(info)
            else:
                info.size, info.mode = len(payload), 0o444
                tar.addfile(info, io.BytesIO(payload))
    data = raw.getvalue()
    return gzip.compress(data) if compress else data


def digest(data):
    return 'sha256:' + hashlib.sha256(data).hexdigest()


class Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class FakeRegistry:
    """A registry with one multi-platform image, token auth and blobs behind a redirect host."""

    def __init__(self, layers, config=None, arch='arm64', variant=None, single=False, gzip_type=True):
        self.token_given = 0
        self.requests = []
        self.blobs = {digest(b): b for b in layers}
        config = config or {'architecture': arch, 'os': 'linux', 'config': {'Env': ['PATH=/bin', 'A=b=c', 'bad'], 'Cmd': ['/bin/app', '-x'],
                                                                           'Entrypoint': None, 'WorkingDir': '/srv', 'ExposedPorts': {'8080/tcp': {}, 'x/udp': {}}}}
        raw_config = json.dumps(config).encode()
        self.blobs[digest(raw_config)] = raw_config
        media = 'application/vnd.docker.image.rootfs.diff.tar.gzip' if gzip_type else 'application/vnd.oci.image.layer.v1.tar'
        manifest = {'schemaVersion': 2, 'mediaType': oi.MANIFEST_TYPES[1], 'config': {'digest': digest(raw_config), 'size': len(raw_config)},
                    'layers': [{'mediaType': media, 'digest': digest(b), 'size': len(b)} for b in layers]}
        self.manifest = json.dumps(manifest).encode()
        platform = {'os': 'linux', 'architecture': arch}
        if variant:
            platform['variant'] = variant
        index = {'schemaVersion': 2, 'mediaType': oi.INDEX_TYPES[0], 'manifests': [
            {'digest': 'sha256:' + '0' * 64, 'platform': {'os': 'linux', 'architecture': 'amd64'}},
            {'digest': digest(self.manifest), 'platform': platform},
            {'digest': 'sha256:' + '1' * 64, 'platform': {'os': 'unknown', 'architecture': 'unknown'}}]}
        self.index = self.manifest if single else json.dumps(index).encode()

    def __call__(self, request, timeout):
        url = request.full_url
        self.requests.append((url, dict(request.header_items())))
        if url.startswith('https://auth.example/token'):
            self.token_given += 1
            return Answer(json.dumps({'token': 'T'}).encode())
        if request.get_header('Authorization') != 'Bearer T':
            raise urllib.error.HTTPError(url, 401, 'Unauthorized', {'WWW-Authenticate': 'Bearer realm="https://auth.example/token",service="reg",scope="repository:library/demo:pull"'}, None)
        if url.endswith('/manifests/1.0'):
            return Answer(self.index)
        if '/manifests/sha256:' in url:
            if url.rsplit('/', 1)[1] != digest(self.manifest):
                raise urllib.error.HTTPError(url, 404, 'Not Found', {}, None)
            return Answer(self.manifest)
        if '/blobs/' in url:
            blob = self.blobs.get(url.rsplit('/', 1)[1])
            if blob is None:
                raise urllib.error.HTTPError(url, 404, 'Not Found', {}, None)
            return Answer(blob)
        raise urllib.error.HTTPError(url, 404, 'Not Found', {}, None)


def names(path):
    with tarfile.open(path) as tar:
        return {m.name: m for m in tar.getmembers()}, any(m.pax_headers for m in tar.getmembers())


class References(unittest.TestCase):
    def test_names_resolve_like_docker_does(self):
        self.assertEqual(oi.parse_reference('alpine'), ('registry-1.docker.io', 'library/alpine', 'latest'))
        self.assertEqual(oi.parse_reference('redis:7-alpine'), ('registry-1.docker.io', 'library/redis', '7-alpine'))
        self.assertEqual(oi.parse_reference('nginxinc/nginx-unprivileged:alpine'), ('registry-1.docker.io', 'nginxinc/nginx-unprivileged', 'alpine'))
        self.assertEqual(oi.parse_reference('docker.io/library/alpine:3.20'), ('registry-1.docker.io', 'library/alpine', '3.20'))
        self.assertEqual(oi.parse_reference('ghcr.io/open-webui/open-webui:main'), ('ghcr.io', 'open-webui/open-webui', 'main'))
        self.assertEqual(oi.parse_reference('localhost:5000/x/y'), ('localhost:5000', 'x/y', 'latest'))
        pinned = 'alpine@sha256:' + 'a' * 64
        self.assertEqual(oi.parse_reference(pinned), ('registry-1.docker.io', 'library/alpine', 'sha256:' + 'a' * 64))

    def test_bad_names_are_refused(self):
        for bad in ('', None, 'a b', '../x', 'x//y', 'Upper/Case', 'x@sha256:short', 'x;rm -rf', 'x' * 300):
            with self.assertRaises(oi.ImageError, msg=repr(bad)):
                oi.parse_reference(bad)

    def test_clean_path(self):
        self.assertEqual(oi.clean_path('./usr/bin/x'), 'usr/bin/x')
        self.assertEqual(oi.clean_path('/etc//passwd'), 'etc/passwd')
        self.assertIsNone(oi.clean_path('a/../../etc'))
        self.assertIsNone(oi.clean_path('./'))


class Fetch(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.cache = Path(self.dir.name) / 'images'

    def tearDown(self):
        self.dir.cleanup()

    def test_layers_are_merged_with_deletions_copies_and_without_device_nodes(self):
        base = layer([('bin', 'd', None), ('bin/tool', 'f', b'v1'), ('bin/alias', 'h', 'bin/tool'), ('bin/sh', 's', '/bin/tool'),
                      ('dev/null', 'c', None), ('etc', 'd', None), ('etc/old.conf', 'f', b'old'), ('var', 'd', None), ('var/cache', 'd', None),
                      ('var/cache/a', 'f', b'a'), ('opt', 'd', None), ('opt/x', 'f', b'x'), ('../escape', 'f', b'no')])
        top = layer([('bin/tool', 'f', b'v2-newer'), ('etc/.wh.old.conf', 'f', b''), ('etc/new.conf', 'f', b'new'),
                     ('var/cache/.wh..wh..opq', 'f', b''), ('var/cache/b', 'f', b'b'), ('opt', 'f', b'now a file')])
        registry = FakeRegistry([base, top])
        got = oi.fetch('demo:1.0', 'aarch64', self.cache, opener=registry)
        members, extended = names(got['tar'])
        self.assertFalse(extended)                                             # old phone-side tar programs stumble over extended headers
        self.assertEqual(set(members), {'bin', 'bin/tool', 'bin/alias', 'bin/sh', 'etc', 'etc/new.conf', 'var', 'var/cache', 'var/cache/b', 'opt'})
        with tarfile.open(got['tar']) as tar:
            self.assertEqual(tar.extractfile('bin/tool').read(), b'v2-newer')
            self.assertEqual(tar.extractfile('bin/alias').read(), b'v1')       # the copy of what the link pointed at in its own layer
            self.assertEqual(tar.extractfile('opt').read(), b'now a file')
        self.assertTrue(members['bin/alias'].isreg())
        self.assertEqual(members['bin/sh'].linkname, '/bin/tool')
        self.assertTrue(all(float(m.mtime).is_integer() for m in members.values()))
        self.assertEqual(members['bin'].mode & 0o700, 0o700)                   # the phone's user must be able to write and delete
        self.assertEqual(members['bin/tool'].mode & 0o600, 0o600)
        self.assertEqual(got['config'], {'entrypoint': [], 'cmd': ['/bin/app', '-x'], 'env': {'PATH': '/bin', 'A': 'b=c'}, 'workdir': '/srv', 'ports': [8080], 'user': ''})
        self.assertEqual((got['files'], got['arch'], got['image']), (6, 'aarch64', 'demo:1.0'))
        self.assertEqual(registry.token_given, 1)
        self.assertFalse((self.cache / 'blobs').exists())
        self.assertEqual([p.name for p in self.cache.iterdir() if p.name.startswith('.')], [])

    def test_second_call_uses_the_cache_and_refresh_asks_again(self):
        registry = FakeRegistry([layer([('a', 'f', b'1')])])
        first = oi.fetch('demo:1.0', 'aarch64', self.cache, opener=registry)
        asked = len(registry.requests)
        again = oi.fetch('demo:1.0', 'aarch64', self.cache, opener=registry)
        self.assertEqual(len(registry.requests), asked)
        self.assertEqual((again['digest'], again['tar']), (first['digest'], first['tar']))
        oi.fetch('demo:1.0', 'aarch64', self.cache, opener=registry, refresh=True)
        self.assertGreater(len(registry.requests), asked)

    def test_thirty_two_bit_phone_gets_the_v7_build_and_a_wrong_build_is_refused(self):
        registry = FakeRegistry([layer([('a', 'f', b'1')])], arch='arm', variant='v7')
        self.assertEqual(oi.fetch('demo:1.0', 'arm', self.cache, opener=registry)['arch'], 'arm')
        with self.assertRaises(oi.ImageError) as caught:
            oi.fetch('demo:1.0', 'aarch64', self.cache, opener=registry)
        self.assertEqual(str(caught.exception), 'no_build_for_this_phone')
        single = FakeRegistry([layer([('a', 'f', b'1')])], arch='amd64', single=True)
        with self.assertRaises(oi.ImageError) as caught:
            oi.fetch('demo:1.0', 'aarch64', self.cache, opener=single)
        self.assertEqual(str(caught.exception), 'no_build_for_this_phone')

    def test_single_platform_manifest_and_uncompressed_layer(self):
        registry = FakeRegistry([layer([('a', 'f', b'1')], compress=False)], single=True, gzip_type=False)
        got = oi.fetch('demo:1.0', 'aarch64', self.cache, opener=registry)
        self.assertEqual(set(names(got['tar'])[0]), {'a'})

    def test_damaged_layer_too_large_and_missing_image(self):
        good = layer([('a', 'f', b'1')])
        registry = FakeRegistry([good])
        registry.blobs[digest(good)] = good[:-1] + bytes([good[-1] ^ 1])
        with self.assertRaises(oi.ImageError) as caught:
            oi.fetch('demo:1.0', 'aarch64', self.cache, opener=registry)
        self.assertEqual(str(caught.exception), 'layer_checksum_mismatch')
        with self.assertRaises(oi.ImageError) as caught:
            oi.fetch('demo:1.0', 'aarch64', self.cache, opener=FakeRegistry([good]), max_compressed=10)
        self.assertEqual(str(caught.exception), 'image_too_large')
        with self.assertRaises(oi.ImageError) as caught:
            oi.fetch('demo:1.0', 'aarch64', self.cache, opener=FakeRegistry([layer([('a', 'f', b'x' * 100)])]), max_flat=10)
        self.assertEqual(str(caught.exception), 'image_too_large')
        with self.assertRaises(oi.ImageError) as caught:
            oi.fetch('demo:2.0', 'aarch64', self.cache, opener=registry)
        self.assertEqual(str(caught.exception), 'image_not_found')
        self.assertEqual([p.name for p in self.cache.iterdir() if p.name.startswith('.')], [])

    def test_unreachable_registry(self):
        def down(request, timeout):
            raise OSError('no route')
        with self.assertRaises(oi.ImageError) as caught:
            oi.fetch('demo:1.0', 'aarch64', self.cache, opener=down)
        self.assertEqual(str(caught.exception), 'registry_unreachable')


class Redirects(unittest.TestCase):
    def test_token_is_not_sent_to_another_host(self):
        import urllib.request
        handler = oi._KeepAuthAtHome()
        request = urllib.request.Request('https://registry.example/v2/x/blobs/sha256:aa', headers={'Authorization': 'Bearer T', 'Accept': 'x'})
        moved = handler.redirect_request(request, None, 307, 'Temporary Redirect', {}, 'https://cdn.example/blob?sig=1')
        self.assertNotIn('Authorization', dict(moved.header_items()))
        same = handler.redirect_request(request, None, 307, 'Temporary Redirect', {}, 'https://registry.example/other')
        self.assertEqual(dict(same.header_items()).get('Authorization'), 'Bearer T')


if __name__ == '__main__':
    unittest.main()
