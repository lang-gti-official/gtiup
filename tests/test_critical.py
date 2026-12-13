#!/usr/bin/env python3
"""Independent black-box safety tests. See README.md; never uses the real GTIUP_HOME."""
import argparse
import concurrent.futures
import hashlib
import http.server
import io
import json
import os
from pathlib import Path
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest

BINARY = None
PLATFORM = {('Darwin', 'arm64'): 'darwin-arm64', ('Linux', 'x86_64'): 'linux-x64'}.get((platform.system(), platform.machine()))
BUILD = 'a' * 40
COMPATIBILITY = 'c' * 64


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return json.dumps(value).encode()


def tool(label, status=0):
    # The fixture/oracle executes in the host Python, not through the GTI compiler.
    return (f'#!{sys.executable}\nimport json,sys\n'
            f'print(json.dumps({{"tool": {label!r}, "args": sys.argv[1:]}}))\n'
            f'sys.exit({status})\n').encode()


def archive(members):
    """(name, bytes, mode) or (name, link target, symlink/hardlink/fifo)."""
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode='w:gz', format=tarfile.USTAR_FORMAT) as tar:
        for name, content, mode in members:
            entry = tarfile.TarInfo(name)
            entry.mtime = 0
            if isinstance(mode, str):
                entry.type = {'symlink': tarfile.SYMTYPE, 'hardlink': tarfile.LNKTYPE, 'fifo': tarfile.FIFOTYPE}[mode]
                entry.linkname = content
                tar.addfile(entry)
            else:
                entry.mode, entry.size = mode, len(content)
                tar.addfile(entry, io.BytesIO(content))
    return stream.getvalue()


class Server:
    def __init__(self):
        self.routes, self.requests = {}, []
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                owner.requests.append(self.path)
                response = owner.routes.get(self.path, (404, b'Unexpected test request'))
                status, body, *headers = response
                self.send_response(status)
                for key, value in (headers[0] if headers else {}).items():
                    self.send_header(key, value)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def log_message(self, *args):
                pass

        self.http = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.http.daemon_threads = True
        self.thread = threading.Thread(target=self.http.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True)
        self.thread.start()
        self.url = f'http://127.0.0.1:{self.http.server_port}'

    def close(self):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join(timeout=2)

    def put(self, path, body, status=200):
        self.routes[path] = (status, encoded(body) if isinstance(body, (dict, list)) else body)


class CriticalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='gtiup-critical-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / 'manager'
        self.work = self.root / 'work'
        self.work.mkdir()
        self.server = Server()
        self.addCleanup(self.server.close)
        # Whitelist environment: no real overrides, proxy credentials, HOME or shell startup files.
        self.env = {'HOME': str(self.root / 'user'), 'GTIUP_HOME': str(self.home),
                    'GTIUP_TEST_SERVER': self.server.url, 'PATH': '/usr/bin:/bin:/usr/sbin:/sbin',
                    'TMPDIR': str(self.root), 'NO_COLOR': '1', 'LC_ALL': 'C'}
        (self.root / 'user').mkdir()
        # Prove this executable honors the test hook before any network-capable command.
        check = subprocess.run([str(BINARY), '--version'], env={**self.env, 'GTIUP_TEST_SERVER': 'https://example.invalid'},
                               cwd=self.work, capture_output=True, text=True, timeout=15)
        self.assertEqual(check.returncode, 1, 'Use a GTIUP_TESTING build; refusing network tests without the hook')
        self.assertIn('test server must be loopback', check.stderr)

    def command(self, *args, code=0, binary=None, cwd=None, env=None, timeout=20):
        result = subprocess.run([str(binary or BINARY), *map(str, args)], cwd=cwd or self.work,
                                env={**self.env, **(env or {})}, capture_output=True, text=True, timeout=timeout)
        self.assertEqual(result.returncode, code, f'{args}\nstdout: {result.stdout}\nstderr: {result.stderr}')
        return result

    def settings(self):
        return json.loads((self.home / 'settings.json').read_text())

    def state_bytes(self):
        path = self.home / 'settings.json'
        return path.read_bytes() if path.exists() else None

    def no_staging(self):
        self.assertEqual(list(self.home.rglob('.gtiup-*')), [], 'temporary staging leaked')

    def prefix(self, name='local', status=0):
        root = self.root / name
        (root / 'bin').mkdir(parents=True)
        for name in ('gti', 'gti_lsp'):
            path = root / 'bin' / name
            path.write_bytes(tool(root.name + '/' + name, status))
            path.chmod(0o755)
        return root

    def bootstrap(self):
        self.command('self-install', '--default-toolchain', 'none')
        self.installed = self.home / 'bin/gtiup'
        return self.installed

    def members(self, build=BUILD, version='1.2.3'):
        return [('bin/gti', tool('compiler'), 0o755), ('bin/gti_lsp', tool('lsp'), 0o755),
                ('share/gti/VERSION', (version + '\n').encode(), 0o644),
                ('share/gti/BUILD_ID', (build + '\n').encode(), 0o644),
                ('share/gti/LSP_SOURCE', (build + '\n').encode(), 0o644),
                ('share/gti/LSP_COMPATIBILITY.json', encoded({'schema': 1, 'compatibility': COMPATIBILITY}), 0o644)]

    def release(self, members=None, tag='nightly', build=BUILD, version='1.2.3'):
        asset = f'gti-{tag}-{PLATFORM}.tar.gz'
        blob = archive(self.members(build, version) if members is None else members)
        base = f'/downloads/{tag}/'
        self.server.put('/status', {'schema': 1, 'stable': [version], 'yanked': [], 'withdrawn': []})
        self.server.put(f'/api/releases/tags/{tag}', {'tag_name': tag, 'draft': False, 'prerelease': tag in ('nightly', 'tip') or '-beta.' in tag})
        self.server.put(base + asset, blob)
        self.server.put(base + asset + '.sha256', f'{digest(blob)}  {asset}\n'.encode())
        self.server.put(base + 'BUILD_ID', (build + '\n').encode())
        return base, asset, blob

    def installed_prefix(self, channel='nightly'):
        return self.home / 'toolchains' / self.settings()['toolchains'][channel]['directory']

    def test_bootstrap_records_exact_binary_and_relative_proxies(self):
        installed = self.bootstrap()
        self.assertEqual(installed.read_bytes(), BINARY.read_bytes())
        self.assertTrue(os.access(installed, os.X_OK))
        record = json.loads((self.home / 'manager.json').read_text())
        self.assertEqual(record['schema'], 1)
        self.assertEqual(record['sha256'], digest(BINARY.read_bytes()))
        version = self.command('--version').stdout.strip().removeprefix('gtiup ')
        self.assertEqual(record['version'], version)
        for name in ('gti', 'gti_lsp'):
            self.assertEqual(os.readlink(self.home / 'bin' / name), 'gtiup')
        self.assertIsNone(self.state_bytes())
        self.command('self-install', '--default-toolchain', 'none', binary=installed)
        self.no_staging()

    def test_bootstrap_preserves_unowned_file_and_symlink(self):
        for kind in ('file', 'symlink'):
            with self.subTest(kind=kind):
                home = self.root / kind
                (home / 'bin').mkdir(parents=True)
                sentinel = self.root / (kind + '-sentinel')
                sentinel.write_bytes(b'untouched')
                path = home / 'bin/gti'
                if kind == 'file':
                    path.write_bytes(b'untouched')
                else:
                    path.symlink_to(sentinel)
                result = self.command('self-install', '--default-toolchain', 'none', env={'GTIUP_HOME': str(home)}, code=1)
                self.assertIn('refusing to overwrite', result.stderr)
                self.assertEqual(path.read_bytes(), b'untouched')
                self.assertEqual(sentinel.read_bytes(), b'untouched')
                self.assertFalse((home / 'bin/gtiup').exists())

    def test_link_proxy_preserves_arguments_exit_status_and_external_prefix(self):
        installed = self.bootstrap()
        prefix = self.prefix(status=23)
        self.command('link', 'dev', prefix)
        self.command('default', 'dev')
        self.assertEqual(self.settings()['toolchains']['dev']['linked'], str(prefix))
        arguments = ['', 'with space', '$(touch SHOULD_NOT_EXIST)', '; echo nope', 'café', '--flag=x']
        result = self.command('run', 'dev', 'gti', *arguments, code=23)
        self.assertEqual(json.loads(result.stdout), {'tool': 'local/gti', 'args': arguments})
        proxy = self.home / 'bin/gti'
        result = self.command('+dev', *arguments, binary=proxy, code=23)
        self.assertEqual(json.loads(result.stdout)['args'], arguments)
        self.assertFalse((self.work / 'SHOULD_NOT_EXIST').exists())
        self.command('uninstall', 'dev', code=1)
        self.command('unlink', 'dev', code=1)  # default must first be changed
        self.command('link', 'alternate', prefix)
        self.command('default', 'alternate')
        self.command('unlink', 'dev')
        self.command('gc')
        self.assertEqual((prefix / 'bin/gti').read_bytes(), tool('local/gti', 23))
        self.assertNotIn('dev', self.settings()['toolchains'])

    def test_link_rejects_reserved_missing_and_escaping_tools(self):
        good = self.prefix()
        for name in ('nightly', 'stable', 'preview', 'none', '../escape', 'v1.2.3'):
            with self.subTest(name=name):
                self.command('link', name, good, code=1)
                self.assertIsNone(self.state_bytes())
        self.command('link', 'missing', self.root / 'absent', code=1)
        (good / 'bin/gti').unlink()
        outside = self.root / 'outside'
        outside.write_bytes(tool('escape'))
        outside.chmod(0o755)
        (good / 'bin/gti').symlink_to(outside)
        self.command('link', 'escape', good, code=1)
        self.assertIsNone(self.state_bytes())
        self.assertEqual(outside.read_bytes(), tool('escape'))

    def test_selection_precedence_and_invalid_project_config(self):
        for name in ('default', 'project', 'env', 'explicit'):
            self.command('link', name, self.prefix(name))
        self.command('default', 'default')
        self.assertIn('/default/bin/gti', self.command('which', 'gti').stdout)
        config = self.work / 'gti-toolchain.toml'
        config.write_text('[toolchain]\nchannel = "project"\n')
        child = self.work / 'child'
        child.mkdir()
        self.assertIn('/project/bin/gti', self.command('which', 'gti', cwd=child).stdout)
        self.assertIn('/env/bin/gti', self.command('which', 'gti', cwd=child, env={'GTIUP_TOOLCHAIN': 'env'}).stdout)
        result = self.command('run', 'explicit', 'gti', cwd=child, env={'GTIUP_TOOLCHAIN': 'env'})
        self.assertEqual(json.loads(result.stdout)['tool'], 'explicit/gti')
        old = self.state_bytes()
        for text in ('[toolchain]\nchannel = 7\n', '[toolchain]\nchannel="project"\nunknown=true\n', 'unknown=true\n[toolchain]\nchannel="project"\n'):
            with self.subTest(config=text):
                config.write_text(text)
                self.command('which', 'gti', code=1, cwd=child)
                self.assertEqual(self.state_bytes(), old)

    def test_short_store_names_never_reuse_unvouched_directories(self):
        _, _, blob = self.release()
        self.command('install', 'nightly')
        orphan = self.installed_prefix()
        settings = self.settings(); del settings['toolchains']['nightly']
        (self.home / 'settings.json').write_text(json.dumps(settings))
        self.command('install', 'nightly')
        self.assertEqual(self.settings()['toolchains']['nightly']['directory'], 'nightly-' + digest(blob)[:6])
        self.command('gc')
        self.assertFalse(orphan.exists())
        self.assertTrue(self.installed_prefix().is_dir())

    def test_install_and_idempotent_update_verify_disk_independently(self):
        base, asset, blob = self.release()
        self.command('default', 'nightly')
        record = self.settings()['toolchains']['nightly']
        self.assertEqual(record, {'directory': 'nightly-' + digest(blob)[:5], 'tag': 'nightly', 'identity': BUILD,
                                  'version': '1.2.3', 'sha256': digest(blob)})
        self.assertEqual(self.settings()['default'], 'nightly')
        prefix = self.installed_prefix()
        for name, content, mode in self.members():
            self.assertEqual((prefix / name).read_bytes(), content)
            self.assertEqual(stat.S_IMODE((prefix / name).stat().st_mode), mode)
        before = self.state_bytes()
        self.server.requests.clear()
        self.command('update', 'nightly')
        self.assertNotIn(base + asset, self.server.requests)
        self.assertEqual(self.state_bytes(), before)
        self.assertEqual(json.loads(self.command('run', 'nightly', 'gti', 'hello').stdout)['args'], ['hello'])
        self.no_staging()

    def test_checksum_and_download_failures_preserve_active_toolchain(self):
        self.release()
        self.command('default', 'nightly')
        before, prefix = self.state_bytes(), self.installed_prefix()
        for fault in ('digest', 'filename', 'extra-token', 'http-error', 'truncated-gzip', 'build-id'):
            with self.subTest(fault=fault):
                base, asset, blob = self.release(build='b' * 40)
                checksum = base + asset + '.sha256'
                if fault == 'digest': self.server.put(checksum, f'{"0" * 64}  {asset}\n'.encode())
                if fault == 'filename': self.server.put(checksum, f'{digest(blob)}  other.tar.gz\n'.encode())
                if fault == 'extra-token': self.server.put(checksum, f'{digest(blob)}  {asset} extra\n'.encode())
                if fault == 'http-error': self.server.put(base + asset, b'unavailable', 503)
                if fault == 'truncated-gzip':
                    damaged = blob[:len(blob) // 2]
                    self.server.put(base + asset, damaged)
                    self.server.put(checksum, f'{digest(damaged)}  {asset}\n'.encode())
                if fault == 'build-id': self.server.put(base + 'BUILD_ID', b'c' * 40 + b'\n')
                self.command('update', 'nightly', code=1)
                self.assertEqual(self.state_bytes(), before)
                self.assertEqual((prefix / 'bin/gti').read_bytes(), tool('compiler'))
                self.no_staging()

    def test_hostile_archives_never_activate_or_escape(self):
        sentinel = self.root / 'sentinel'
        sentinel.write_bytes(b'keep')
        cases = {
            'parent': [('../escape', b'bad', 0o644)],
            'absolute': [(str(sentinel), b'bad', 0o644)],
            'symlink-parent': [('escape', '..', 'symlink'), ('escape/pwn', b'bad', 0o644)],
            'symlink-absolute': [('escape', str(self.root), 'symlink')],
            'hardlink': [('hard', str(sentinel), 'hardlink')],
            'fifo': [('pipe', '', 'fifo')],
            'duplicate': [('bin/gti', b'replacement', 0o755)],
            'symlink-tool': [('bin/gti', '../../outside', 'symlink')],
        }
        for name, bad in cases.items():
            with self.subTest(attack=name):
                members = self.members()
                if name == 'symlink-tool':
                    members = [m for m in members if m[0] != 'bin/gti']
                self.release(members + bad)
                self.command('install', 'nightly', code=1)
                self.assertIsNone(self.state_bytes())
                self.assertEqual(sentinel.read_bytes(), b'keep')
                self.assertFalse((self.home / 'toolchains/escape').exists())
                self.assertEqual(list((self.home / 'toolchains').iterdir()), [])
                self.no_staging()

    def test_invalid_toolchain_contents_do_not_activate(self):
        for fault in ('missing-lsp', 'not-executable', 'invalid-version', 'missing-build-id'):
            with self.subTest(fault=fault):
                members = self.members()
                if fault == 'missing-lsp': members = [m for m in members if m[0] != 'bin/gti_lsp']
                if fault == 'not-executable': members[0] = ('bin/gti', tool('compiler'), 0o644)
                if fault == 'invalid-version': members[2] = ('share/gti/VERSION', b'not-a-version\n', 0o644)
                if fault == 'missing-build-id': members = [m for m in members if m[0] != 'share/gti/BUILD_ID']
                self.release(members)
                self.command('install', 'nightly', code=1)
                self.assertIsNone(self.state_bytes())
                self.no_staging()

    def test_release_metadata_yanked_and_identity_rejections(self):
        for fault in ('draft', 'tag', 'stage', 'yanked', 'unpublished'):
            with self.subTest(fault=fault):
                self.release(tag='v1.2.3')
                metadata = {'draft': False, 'tag_name': 'v1.2.3', 'prerelease': False}
                if fault == 'draft': metadata['draft'] = True
                if fault == 'tag': metadata['tag_name'] = 'v1.2.4'
                if fault == 'stage': metadata['prerelease'] = True
                self.server.put('/api/releases/tags/v1.2.3', metadata)
                if fault == 'yanked': self.server.put('/status', {'schema': 1, 'stable': ['1.2.3'], 'yanked': [{'version': '1.2.3'}], 'withdrawn': []})
                if fault == 'unpublished': self.server.put('/status', {'schema': 1, 'stable': [], 'yanked': [], 'withdrawn': []})
                self.command('install', '1.2.3', code=1)
                self.assertIsNone(self.state_bytes())
        self.release(tag='v1.2.3')
        self.command('install', '1.2.3')
        self.assertEqual(self.settings()['toolchains']['v1.2.3']['version'], '1.2.3')

    def test_error_conversion_preserves_plain_and_contextual_messages(self):
        # Python owns these expected strings; no GTI-generated assertion/oracle.
        result = self.command('install', 'preview', code=1)
        self.assertEqual(result.stderr,
                         'gtiup: the preview channel is retired and no longer published; '
                         'use nightly instead (gtiup install nightly). An installed preview '
                         'keeps working until you uninstall it\n')
        blocked_home = self.root / 'blocked-home'
        blocked_home.write_text('preserve this file')
        prefix = self.prefix()
        environment = {'GTIUP_HOME': str(blocked_home)}
        plain = self.command('link', 'dev', prefix, env=environment, code=1)
        self.assertEqual(plain.stderr, 'gtiup: cannot create manager directory\n')
        contextual = self.command('install', 'nightly', env=environment, code=1)
        self.assertEqual(contextual.stderr,
                         'gtiup: Checking nightly release...\n'
                         'gtiup: cannot lock manager: cannot create manager directory\n')
        self.assertEqual(blocked_home.read_text(), 'preserve this file')
        self.assertIsNone(self.state_bytes())
        self.no_staging()

    def test_corrupt_settings_fail_without_rewriting(self):
        self.home.mkdir()
        path = self.home / 'settings.json'
        for text in ('{', '[]', '{"schema":2,"default":null,"toolchains":{}}', '{"schema":1,"default":null,"toolchains":{"x":{"linked":7}}}'):
            with self.subTest(text=text):
                path.write_text(text)
                self.command('list', code=1)
                self.assertEqual(path.read_text(), text)

    def test_managed_selection_rejects_traversal_and_store_symlinks(self):
        outside = self.prefix('outside')
        self.home.mkdir()
        store = self.home / 'toolchains'
        store.mkdir()
        linked = store / ('nightly-' + 'f' * 64)
        linked.symlink_to(outside, target_is_directory=True)
        for directory in ('../../outside', str(outside), linked.name):
            with self.subTest(directory=directory):
                state = {'schema': 1, 'default': 'nightly', 'toolchains': {
                    'nightly': {'directory': directory, 'tag': 'nightly', 'identity': BUILD}}}
                (self.home / 'settings.json').write_bytes(encoded(state))
                before = self.state_bytes()
                self.command('which', 'gti', code=1)
                self.command('run', 'nightly', 'gti', code=1)
                self.assertEqual(self.state_bytes(), before)
                self.assertEqual((outside / 'bin/gti').read_bytes(), tool('outside/gti'))

    def test_stable_selects_numeric_highest_version(self):
        self.release(tag='v1.9.0', version='1.9.0')
        self.release(tag='v1.10.0', version='1.10.0')
        self.server.put('/status', {'schema': 1, 'stable': ['1.10.0', '1.9.0'],
                                    'yanked': [], 'withdrawn': []})
        self.command('install', 'stable')
        record = self.settings()['toolchains']['stable']
        self.assertEqual(record['tag'], 'v1.10.0')
        self.assertEqual(record['version'], '1.10.0')
        self.assertNotIn('/api/releases/tags/v1.9.0', self.server.requests)

    def source_repo(self):
        # Real Git and CMake, with a tiny package and no network access.
        # Only the file transport is allowed even if URL rewriting fails.
        repo = self.root / 'source fixture'
        repo.mkdir()
        self.env.update(PATH=os.environ['PATH'], GIT_ALLOW_PROTOCOL='file',
                        GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_COUNT='1',
                        GIT_CONFIG_KEY_0=f'url.{repo.as_uri()}.insteadOf',
                        GIT_CONFIG_VALUE_0='https://github.com/lang-gti-official/gti.git')

        def git(*args):
            return subprocess.check_output(['git', '-C', repo, *args],
                                           env=self.env, text=True).strip()

        git('init', '-q', '-b', 'dev/next')
        git('config', 'user.name', 'Fixture')
        git('config', 'user.email', 'fixture@example.invalid')
        (repo / 'CMakeLists.txt').write_text('''cmake_minimum_required(VERSION 3.20)
project(fixture NONE)
foreach(tool IN ITEMS gti gti_lsp)
  add_custom_target(${tool})
  install(PROGRAMS ${tool} DESTINATION bin COMPONENT gti_toolchain)
endforeach()
add_custom_target(gti_tree_sitter)
install(FILES VERSION DESTINATION share/gti COMPONENT gti_toolchain)
install(FILES VERSION DESTINATION share/gti/stdlib RENAME prelude.gti COMPONENT gti_toolchain)
install(FILES VERSION DESTINATION share/gti/parser RENAME gti.so COMPONENT gti_toolchain)
install(FILES VERSION DESTINATION lib RENAME libgti_runtime.a COMPONENT gti_toolchain)
''')

        def commit(version, broken=False):
            (repo / 'VERSION').write_text(version + '\n')
            for tool_name in ('gti', 'gti_lsp'):
                label = 'wrong' if broken and tool_name == 'gti_lsp' else tool_name
                (repo / tool_name).write_text(f'#!/bin/sh\necho "{label} {version}"\n')
            git('add', '.')
            git('commit', '-qm', version)
            git('update-ref', 'refs/pull/996/head', 'HEAD')
            return git('rev-parse', 'HEAD')

        return commit

    def test_source_progress_and_verbose_update(self):
        commit = self.source_repo()
        script = self.root / 'source fixture' / 'CMakeLists.txt'
        with script.open('a') as f:
            f.write('message(STATUS "fixture stdout")\nmessage("fixture stderr")\n')
        commit('1.2.3')
        quiet = self.command('install', 'testpr', '--pr', '996')
        self.assertIn('Installed testpr', quiet.stdout)
        for stage in ('Fetching source', 'Checking out revision', 'Configuring GTI',
                      'Compiling GTI', 'Installing toolchain'):
            self.assertRegex(quiet.stderr, rf'gtiup: {stage}\.\.\. \d+s\n')
            self.assertEqual(quiet.stderr.count(stage), 1)
        self.assertIn('runs code from this revision', quiet.stderr)
        self.assertIn('Verifying toolchain', quiet.stderr)
        self.assertNotIn('fixture', quiet.stdout + quiet.stderr)
        self.assertNotIn('HEAD is now', quiet.stderr)
        commit('1.2.4')
        verbose = self.command('update', '--verbose', 'testpr')
        self.assertIn('fixture stdout', verbose.stdout)
        self.assertIn('fixture stderr', verbose.stderr)
        self.assertNotIn('Compiling GTI...', verbose.stderr)

        before = self.state_bytes()
        with script.open('a') as f:
            f.write('string(REPEAT "x" 200000 noise)\nmessage(STATUS "discard me ${noise}")\n'
                    'message(FATAL_ERROR "fixture configure failure")\n')
        commit('1.2.5')
        failure = self.command('update', 'testpr', code=1)
        self.assertIn('Configuring GTI failed', failure.stderr)
        self.assertIn('fixture configure failure', failure.stderr)
        self.assertIn('--verbose', failure.stderr)
        self.assertNotIn('discard me', failure.stderr)
        self.assertLess(len(failure.stderr), 5000)
        self.assertEqual(self.state_bytes(), before)
        self.no_staging()

    def test_source_terminal_timer(self):
        commit = self.source_repo()
        with (self.root / 'source fixture' / 'CMakeLists.txt').open('a') as f:
            f.write('execute_process(COMMAND "${CMAKE_COMMAND}" -E sleep 1.3)\n')
        commit('1.2.3')
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        result = subprocess.run([BINARY, 'install', 'dev', '--branch', 'dev/next'],
                                cwd=self.work, env=self.env, stdout=subprocess.PIPE,
                                stderr=slave, timeout=30)
        os.set_blocking(master, False)
        output = bytearray()
        while True:
            try:
                chunk = os.read(master, 8192)
            except BlockingIOError:
                break
            if not chunk:
                break
            output.extend(chunk)
        self.assertEqual(result.returncode, 0, output)
        self.assertRegex(output, rb'Configuring GTI\.\.\. 0s\rgtiup: Configuring GTI\.\.\. [1-9]\d*s')
        self.assertIn(b'Installed dev', result.stdout)

    def test_bulk_delete_empty_and_link_only(self):
        for option in ('--all', '--all-except-channels'):
            self.assertIn('No matching', self.command('delete', option).stdout)
            self.assertIsNone(self.state_bytes())
        external = self.prefix()
        self.command('link', 'local', external)
        self.command('default', 'local')
        self.command('delete', '--all')
        self.assertIsNone(self.settings()['default'])
        self.assertEqual(self.settings()['toolchains'], {})
        self.assertTrue((external / 'bin/gti').is_file())

    def test_bulk_delete_except_channels(self):
        self.release(tag='tip')
        self.command('default', 'tip')
        self.release(tag='v1.2.3')
        self.command('install', '1.2.3')
        kept = self.installed_prefix('tip')
        pinned = self.installed_prefix('v1.2.3')
        external = self.prefix()
        self.command('link', 'dev', external)
        state = self.settings()
        records = state['toolchains']
        # A versioned selection can share an install with a channel.
        records['stable'] = records['v1.2.3']
        for name in ('beta', 'nightly', 'preview'):
            records[name] = records['tip']
        (self.home / 'settings.json').write_bytes(encoded(state))
        before = self.state_bytes()
        preview = self.command('delete', '--all-except-channels', '--dry-run').stdout
        self.assertIn('Would unregister v1.2.3', preview)
        self.assertIn('Would unlink dev', preview)
        self.assertNotIn('Would delete', preview)
        self.assertEqual(self.state_bytes(), before)
        self.command('delete', '--all-except-channels')
        self.assertEqual(set(self.settings()['toolchains']), {'tip', 'nightly', 'beta', 'stable', 'preview'})
        self.assertEqual(self.settings()['default'], 'tip')
        self.assertTrue(kept.is_dir() and pinned.is_dir())
        self.assertTrue((external / 'bin/gti').is_file())
        self.assertIn('No matching', self.command('delete', '--all-except-channels').stdout)
        self.command('delete', '--all')
        self.assertFalse(kept.exists() or pinned.exists())
        self.assertEqual(self.settings()['toolchains'], {})
        self.assertIsNone(self.settings()['default'])
        self.assertIn('No matching', self.command('delete', '--all').stdout)

    def test_bulk_delete_shared_source_and_default(self):
        installed = self.bootstrap()
        commit = self.source_repo()
        sha = commit('1.2.3')
        self.command('install', 'pr996', '--pr', '996')
        self.command('install', 'pinned', '--commit', sha)
        self.command('default', 'pr996')
        shared = self.installed_prefix('pinned')
        before = self.state_bytes()
        plan = self.command('delete', '--all', '--dry-run').stdout
        self.assertEqual(plan.count('Would delete ' + shared.name), 1)
        self.assertIn('Would clear default', plan)
        self.assertEqual(self.state_bytes(), before)
        self.assertTrue(shared.is_dir())
        self.command('delete', '--all-except-channels')
        self.assertFalse(shared.exists())
        self.assertTrue(installed.is_file())
        self.assertEqual(self.settings()['toolchains'], {})
        self.assertIsNone(self.settings()['default'])

    def test_bulk_delete_protects_links_and_unrelated_files(self):
        self.release()
        self.command('default', 'nightly')
        directory = self.installed_prefix()
        self.command('link', 'local', directory)
        unrelated = directory.parent / ('tip-' + 'a' * 64)
        unrelated.mkdir()
        self.command('delete', '--all')
        self.assertEqual(self.settings()['toolchains'], {})
        self.assertTrue((directory / 'bin/gti').is_file())
        self.assertTrue(unrelated.is_dir())

    def test_bulk_delete_rejects_ambiguous_arguments_and_unsafe_store(self):
        self.release()
        self.command('default', 'nightly')
        prefix = self.installed_prefix()
        before = self.state_bytes()
        for args in [(), ('--all', 'nightly'), ('--all', '--all-except-channels'),
                     ('--all-except-channels', '--all'), ('--all', '--dry-rn'),
                     ('--all', '--dry-run', 'nightly'), ('--dry-run',), ('--al',)]:
            self.command('delete', *args, code=1)
            self.assertEqual(self.state_bytes(), before)
            self.assertTrue(prefix.is_dir())
        outside = self.root / 'outside'
        prefix.parent.rename(outside)
        prefix.parent.symlink_to(outside, target_is_directory=True)
        self.command('delete', '--all', code=1)
        self.assertEqual(self.state_bytes(), before)
        self.assertTrue((outside / prefix.name / 'bin/gti').is_file())

    def test_source_lifecycle(self):
        self.bootstrap()
        commit = self.source_repo()
        first = commit('1.2.3')
        self.command('install', 'pr996', '--pr', '996')
        self.assertIsNone(self.settings()['default'])
        self.command('default', 'pr996')
        self.assertEqual(self.command('--version', binary=self.home / 'bin/gti').stdout, 'gti 1.2.3\n')
        self.server.put('/api/commits/' + first[:9], {'sha': first})
        self.command('install', 'baseline', '--commit', first[:9])
        self.command('install', 'next', '--branch', 'dev/next')
        listed = self.command('list').stdout
        for label in ('PR #996 (default)', 'branch dev/next', 'commit (pinned)', first[:7]):
            self.assertIn(label, listed)
        self.assertIn(first, self.command('list', '--verbose').stdout)
        self.assertEqual(len(list((self.home / 'toolchains').iterdir())), 1)
        self.command('delete', 'pr996', code=1)
        self.command('install', 'next', '--pr', '996', code=1)
        self.command('link', 'next', self.prefix(), code=1)
        self.command('update', 'lsp', 'next', code=1)
        self.command('update', 'baseline')
        second = commit('1.2.4')
        self.command('update', 'pr996')
        self.command('update', 'next')
        records = self.settings()['toolchains']
        self.assertEqual(records['baseline']['identity'], first)
        self.assertEqual(records['next']['identity'], second)
        self.assertEqual(records['pr996']['identity'], second)
        self.assertEqual(self.command('+next', '--version', binary=self.home / 'bin/gti_lsp').stdout, 'gti_lsp 1.2.4\n')
        self.assertEqual(self.command('run', 'baseline', 'gti', '--version').stdout, 'gti 1.2.3\n')
        (self.work / 'gti-toolchain.toml').write_text('[toolchain]\nchannel = "baseline"\n')
        self.assertEqual(self.command('--version', binary=self.home / 'bin/gti').stdout, 'gti 1.2.3\n')
        self.command('default', 'baseline')
        before = self.state_bytes()
        commit('1.2.5', broken=True)
        self.command('update', 'next', code=1)
        self.assertEqual(self.state_bytes(), before)
        self.no_staging()
        shared = self.home / 'toolchains' / records['next']['directory']
        self.command('delete', 'pr996')
        self.assertTrue(shared.is_dir())
        self.command('delete', 'next')
        self.assertFalse(shared.exists())
        self.assertEqual(list(self.settings()['toolchains']), ['baseline'])

    def test_source_prior_revision_collection(self):
        commit = self.source_repo()
        first = commit('1.0.0')
        self.command('install', 'dev', '--branch', 'dev/next')
        target = self.home / 'toolchains' / f'source-{PLATFORM}-{first}'
        second = commit('1.0.1')
        self.command('update', 'dev')
        self.assertTrue(target.is_dir())
        self.command('gc')
        self.assertFalse(target.exists())
        current = self.home / 'toolchains' / f'source-{PLATFORM}-{second}'
        self.assertTrue(current.is_dir())
        self.command('uninstall', 'dev')
        self.assertTrue(current.is_dir())
        self.command('gc')
        self.assertFalse(current.exists())
        self.no_staging()

    def test_source_prefix_must_be_managed(self):
        sha = self.source_repo()('1.0.0')
        outside = self.prefix()
        target = self.home / 'toolchains' / f'source-{PLATFORM}-{sha}'
        target.parent.mkdir(parents=True)
        target.symlink_to(outside, target_is_directory=True)
        self.command('install', 'dev', '--commit', sha, code=1)
        self.command('gc')
        self.assertTrue(target.is_symlink())
        self.assertTrue((outside / 'bin/gti').exists())
        self.assertIsNone(self.state_bytes())
        self.no_staging()

    def test_source_gc_and_link_safety(self):
        commit = self.source_repo()
        sha = commit('1.0.0')
        self.command('install', 'local', '--commit', sha)
        directory = self.home / 'toolchains' / self.settings()['toolchains']['local']['directory']
        self.command('link', 'alias', directory)
        self.command('delete', 'local')
        self.command('gc')
        self.assertTrue(directory.is_dir())
        self.command('delete', 'alias')
        self.assertTrue(directory.is_dir())
        unowned = directory.parent / ('source-' + PLATFORM + '-' + 'f' * 40)
        unowned.mkdir()
        self.command('gc')
        self.assertFalse(directory.exists())
        self.assertTrue(unowned.exists())
        self.no_staging()

    def test_source_invalid_inputs(self):
        self.source_repo()
        self.server.put('/api/commits/abcdef0', {'sha': '1' * 40})
        for args in [('tip', '--pr', '1'), ('x', '--pr', '0'), ('x', '--pr', '1;true'),
                     ('x', '--branch', '../no'), ('x', '--branch', '--all'),
                     ('x', '--commit', 'not-a-sha'), ('x', '--commit', 'abcdef0'),
                     ('x', '--pr', '999'), ('x', '--branch', 'missing')]:
            with self.subTest(args=args):
                self.command('install', *args, code=1)
                self.assertIsNone(self.state_bytes())
                self.no_staging()

    def test_delete_managed_and_linked(self):
        self.release()
        self.command('install', 'nightly')
        target = self.installed_prefix()
        outside = self.prefix()
        self.command('link', 'dev', outside)
        self.assertIn(str(outside), self.command('delete', 'dev').stdout)
        self.assertIn('gtiup link', self.command('delete', 'dev', '--purge', code=1).stderr)
        self.assertTrue((outside / 'bin/gti').exists())
        self.command('delete', 'nightly')
        self.assertFalse(target.exists())
        self.command('delete', 'missing', code=1)

    def test_purge_link(self):
        prefix = self.prefix('user/.local/share/gti/linked/dev/build')
        outside = self.prefix('external')
        (prefix / 'share').mkdir()
        (prefix / 'share/data').symlink_to(outside, target_is_directory=True)
        self.command('link', 'dev', prefix)
        self.command('delete', 'dev', '--purge')
        self.assertFalse(prefix.exists())
        self.assertTrue(prefix.parent.is_dir())
        self.assertTrue((outside / 'bin/gti').exists())
        self.assertNotIn('dev', self.settings()['toolchains'])

    def test_purge_refuses_unsafe_paths_and_shared_prefixes(self):
        prefix = self.prefix('user/.local/share/gti/linked/build')
        alias = prefix.parent / 'alias'
        alias.symlink_to(prefix, target_is_directory=True)
        external = self.prefix('external')
        self.command('link', 'dev', prefix)
        self.command('link', 'alias', alias)
        self.command('link', 'external', external)
        before = self.state_bytes()
        for name in ('dev', 'alias', 'external', '--all', '--all-except-channels'):
            self.command('delete', name, '--purge', code=1)
            self.assertEqual(before, self.state_bytes())
        self.command('unlink', 'alias')
        for extra in ('notes', 'bin/other'):
            path = prefix / extra
            path.write_text('preserve')
            self.command('delete', 'dev', '--purge', code=1)
            self.assertEqual(path.read_text(), 'preserve')
            path.unlink()
        self.command('default', 'dev')
        self.command('delete', 'dev', '--purge', code=1)
        self.assertEqual(self.settings()['default'], 'dev')
        self.assertTrue((prefix / 'bin/gti').exists())

    def test_gc_preview_and_totals(self):
        self.assertIn('Would reclaim 0 bytes', self.command('gc', '--dry-run').stdout)
        self.release()
        self.command('install', 'nightly')
        self.command('delete', 'nightly', '--purge', code=1)
        store = self.home / 'toolchains'
        external = self.prefix('outside')
        total = 0
        for name in ('tip-00000', 'nightly-aaaaa'):
            stale = store / name
            (stale / 'lib').mkdir(parents=True)
            (stale / 'lib/data').write_bytes(os.urandom(16384))
            (stale / 'link').symlink_to(external, target_is_directory=True)
            (stale / 'shared').hardlink_to(external / 'bin/gti')
            total += sum(p.lstat().st_blocks * 512 for p in
                         (stale, stale / 'lib', stale / 'lib/data', stale / 'link'))
        before = self.state_bytes()
        self.command('gc', '--bad', code=1)
        preview = self.command('gc', '--dry-run').stdout
        self.assertIn(f'Would reclaim {total} bytes', preview)
        self.assertEqual(preview.count('Would remove '), 2)
        self.assertEqual(self.state_bytes(), before)
        self.assertTrue(stale.is_dir())
        result = self.command('gc').stdout
        self.assertIn(f'Reclaimed {total} bytes', result)
        self.assertFalse(stale.exists())
        self.assertTrue((external / 'bin/gti').exists())
        self.assertIn('Reclaimed 0 bytes', self.command('gc').stdout)

    def test_gc_only_removes_unreferenced_managed_directories(self):
        self.release()
        self.command('default', 'nightly')
        active = self.installed_prefix()
        store = self.home / 'toolchains'
        stale = store / ('nightly-' + '0' * 64)
        stale.mkdir()
        (stale / 'sentinel').write_text('remove')
        unowned = store / 'my-stuff'
        unowned.mkdir()
        outside = self.prefix('external')
        link = store / ('nightly-' + '1' * 64)
        link.symlink_to(outside, target_is_directory=True)
        self.command('gc')
        self.assertFalse(stale.exists())
        self.assertTrue(active.is_dir())
        self.assertTrue(unowned.is_dir())
        self.assertTrue(link.is_symlink())
        self.assertEqual((outside / 'bin/gti').read_bytes(), tool('external/gti'))
        self.command('uninstall', 'nightly', code=1)

    def test_concurrent_writers_do_not_lose_registrations(self):
        prefixes = [self.prefix(f'local{i}') for i in range(4)]
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(lambda pair: self.command('link', f'dev{pair[0]}', pair[1]), enumerate(prefixes)))
        self.assertEqual(len(results), 4)
        self.assertEqual(set(self.settings()['toolchains']), {f'dev{i}' for i in range(4)})
        self.no_staging()

    def manager_release(self, content=None):
        content = content if content is not None else b'#!/bin/sh\necho "gtiup 9.0.0"\n'
        asset = f'gtiup-{PLATFORM}'
        base = '/manager-downloads/v9.0.0/'
        self.server.put('/manager-api/releases/latest', {'tag_name': 'v9.0.0', 'draft': False, 'prerelease': False})
        self.server.put(base + asset, content)
        self.server.put(base + asset + '.sha256', f'{digest(content)}  {asset}\n'.encode())
        self.server.put(base + asset + '.licenses.txt', b'fixture license\n')
        return base, asset, content

    def test_self_update_rolls_back_each_publication_step(self):
        installed = self.bootstrap()
        license = self.home / 'share/gtiup/licenses.txt'
        license.parent.mkdir(parents=True)
        license.write_bytes(b'original notice\n')
        files = [installed, self.home / 'manager.json', license]
        before = [p.read_bytes() for p in files]
        self.manager_release()
        for step in ('binary', 'metadata', 'licenses'):
            with self.subTest(step=step):
                result = self.command('self', 'update', binary=installed, env={'GTIUP_TEST_UPDATE_FAILURE': step}, code=1)
                self.assertIn('previous manager restored', result.stderr)
                self.assertEqual([p.read_bytes() for p in files], before)
                self.command('--version', binary=installed)
                self.no_staging()

    def test_self_update_success_records_exact_candidate(self):
        installed = self.bootstrap()
        _, _, candidate = self.manager_release()
        self.command('self', 'update', binary=installed)
        self.assertEqual(installed.read_bytes(), candidate)
        record = json.loads((self.home / 'manager.json').read_text())
        self.assertEqual(record, {'schema': 1, 'version': '9.0.0', 'sha256': digest(candidate)})
        self.assertEqual((self.home / 'share/gtiup/licenses.txt').read_bytes(), b'fixture license\n')
        self.assertEqual(self.command('--version', binary=installed).stdout, 'gtiup 9.0.0\n')
        self.no_staging()

    def test_self_update_rejects_bad_candidates_without_replacement(self):
        installed = self.bootstrap()
        before = installed.read_bytes(), (self.home / 'manager.json').read_bytes()
        for fault in ('checksum', 'version', 'failure', 'oversized', 'timeout', 'license'):
            with self.subTest(fault=fault):
                content = {'version': b'#!/bin/sh\necho "gtiup 8.0.0"\n',
                           'failure': b'#!/bin/sh\necho "gtiup 9.0.0"\nexit 7\n',
                           'oversized': b'#!/bin/sh\nprintf "%0300d" 1\n',
                           'timeout': b'#!/bin/sh\nsleep 30\n'}.get(fault)
                base, asset, candidate = self.manager_release(content)
                if fault == 'checksum': self.server.put(base + asset + '.sha256', f'{"0" * 64}  {asset}\n'.encode())
                if fault == 'license': self.server.put(base + asset + '.licenses.txt', b' \n')
                self.command('self', 'update', binary=installed, code=1)
                self.assertEqual((installed.read_bytes(), (self.home / 'manager.json').read_bytes()), before)
                self.no_staging()

    def lsp_release(self, source='b' * 40):
        tag = f'lsp-{COMPATIBILITY}-42'
        asset = f'gti-lsp-{PLATFORM}.tar.gz'
        ident = {'schema': 1, 'kind': 'gti-lsp', 'compatibility': COMPATIBILITY, 'source': source,
                 'run_id': 42, 'attempt': 1, 'platform': PLATFORM}
        blob = archive([('bin/gti_lsp', tool('new-lsp'), 0o755), ('share/gti/LSP_COMPONENT.json', encoded(ident), 0o644)])
        manifest = {k: v for k, v in ident.items() if k != 'platform'}
        manifest['platforms'] = {PLATFORM: {'asset': asset, 'sha256': digest(blob)}}
        self.server.put('/api/releases?per_page=100&page=1', [{'tag_name': tag, 'draft': False, 'prerelease': True, 'target_commitish': source}])
        self.server.put(f'/api/compare/{BUILD}...{source}', {'status': 'ahead'})
        self.server.put(f'/downloads/{tag}/lsp.json', manifest)
        self.server.put(f'/downloads/{tag}/{asset}', blob)
        return tag, manifest

    def test_lsp_update_preserves_compiler_and_publishes_exact_component(self):
        self.release()
        self.command('default', 'nightly')
        old = self.installed_prefix()
        original = (old / 'bin/gti').read_bytes()
        self.lsp_release()
        self.command('update', 'lsp', 'nightly')
        new = self.installed_prefix()
        self.assertNotEqual(old, new)
        self.assertEqual((old / 'bin/gti_lsp').read_bytes(), tool('lsp'))
        self.assertEqual((new / 'bin/gti').read_bytes(), original)
        self.assertEqual((new / 'bin/gti_lsp').read_bytes(), tool('new-lsp'))
        self.assertEqual(self.settings()['toolchains']['nightly']['lsp']['run_id'], 42)
        self.no_staging()

    def test_update_help_distinguishes_channels_and_source_builds(self):
        help_text = self.command('--help').stdout
        self.assertIn('update [-v|--verbose] CHANNEL [lsp]', help_text)
        self.assertIn('update [-v|--verbose] NAME', help_text)
        self.assertIn('gtiup update [-v|--verbose] NAME', self.command('update', code=1).stderr)

    def test_combined_update_installs_tip_then_its_compatible_lsp(self):
        self.release(tag='tip')
        self.lsp_release()
        self.command('update', 'tip', 'lsp')
        prefix = self.installed_prefix('tip')
        self.assertEqual((prefix / 'bin/gti').read_bytes(), tool('compiler'))
        self.assertEqual((prefix / 'bin/gti_lsp').read_bytes(), tool('new-lsp'))
        self.assertEqual(self.settings()['toolchains']['tip']['lsp']['run_id'], 42)
        self.no_staging()

    def test_combined_update_stops_after_failed_compiler_update(self):
        self.command('update', 'tip', 'lsp', code=1)
        self.assertNotIn('/api/releases?per_page=100&page=1', self.server.requests)

    def test_combined_update_keeps_compiler_if_lsp_fails(self):
        self.release(tag='tip')
        tag, manifest = self.lsp_release()
        manifest['platforms'][PLATFORM]['sha256'] = '0' * 64
        self.server.put(f'/downloads/{tag}/lsp.json', manifest)
        self.command('update', 'tip', 'lsp', code=1)
        prefix = self.installed_prefix('tip')
        self.assertEqual((prefix / 'bin/gti').read_bytes(), tool('compiler'))
        self.assertEqual((prefix / 'bin/gti_lsp').read_bytes(), tool('lsp'))
        self.no_staging()

    def test_lsp_mismatch_or_downgrade_preserves_active_toolchain(self):
        self.release()
        self.command('default', 'nightly')
        before = self.state_bytes()
        for fault in ('compatibility', 'identity', 'checksum', 'downgrade'):
            with self.subTest(fault=fault):
                tag, manifest = self.lsp_release()
                if fault == 'compatibility': manifest['compatibility'] = 'd' * 64
                if fault == 'identity': manifest['source'] = 'e' * 40
                if fault == 'checksum': manifest['platforms'][PLATFORM]['sha256'] = '0' * 64
                if fault == 'downgrade': self.server.put(f'/api/compare/{BUILD}...{"b" * 40}', {'status': 'behind'})
                self.server.put(f'/downloads/{tag}/lsp.json', manifest)
                self.command('update', 'lsp', 'nightly', code=1)
                self.assertEqual(self.state_bytes(), before)
                self.no_staging()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', type=Path, required=True, help='Explicit GTIUP_TESTING executable; never searches PATH')
    args, remaining = parser.parse_known_args()
    BINARY = args.binary.resolve(strict=True)
    if not BINARY.is_file() or not os.access(BINARY, os.X_OK):
        parser.error('--binary must be an executable file')
    if PLATFORM is None:
        parser.error('Tests currently support macOS arm64 and Linux x64')
    print(f'Testing {BINARY}\nSHA256 {digest(BINARY.read_bytes())}', flush=True)
    unittest.main(argv=[sys.argv[0], *remaining], verbosity=2)
