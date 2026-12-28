"""Release selection, stored byte ranges and independent patch authentication."""

import base64
from dataclasses import replace
import hashlib
import json
import plistlib
import sys
import xml.etree.ElementTree as ET
import zipfile

import pytest

from krok_helper.updater.macos_feed import ASSET_NAME, DELTA_ASSET_NAME, DELTA_NS, FEED_NAME, MacDelta, MacFeed, render_feed
from scripts import build_macos_deltas as builder


def release(version, **overrides):
    return {'tag_name': 'v' + version, 'assets': [{'name': ASSET_NAME}, {'name': FEED_NAME}], **overrides}


def test_migration_candidates_use_numeric_four_component_versions():
    releases = [release(f'4.3.{i}') for i in range(30)]
    releases += [release('4.3.29.2'), release('4.3.29.10'), release('4.4.0'),
                 release('3.3.99'), release('4.3.31'), release('4.3.29.11', prerelease=True),
                 release('4.3.29.12', draft=True), release('4.3.29.13', assets=[])]
    selected = builder.select_baselines(releases, '4.3.30')
    assert [r['version'] for r in selected] == ['4.3.29.10', '4.3.29.2', '4.3.29']


@pytest.mark.parametrize('assets', [
    [{'name': ASSET_NAME}],  # Pre-Sparkle and missing-key releases are both manual-only.
    [{'name': FEED_NAME}],
    [{'name': ASSET_NAME}, {'name': 'KaraokeStudio-windows.json'}],
    [],
])
def test_baseline_requires_both_macos_archive_and_signed_appcast(assets):
    history = [release('4.3.1'), release('4.3.2', assets=assets)]
    assert [r['version'] for r in builder.select_baselines(history, '4.3.3')] == ['4.3.1']


def test_manual_only_releases_do_not_consume_migration_slots():
    history = [release(f'4.3.{i}') for i in range(25)]
    history += [release(f'4.3.{i}', assets=[{'name': ASSET_NAME}]) for i in range(25, 50)]
    selected = builder.select_baselines(history, '4.3.50')
    assert [r['version'] for r in selected] == ['4.3.24', '4.3.23', '4.3.22']


def test_first_auto_update_release_keeps_full_feed_without_preparing_deltas(tmp_path, monkeypatch):
    from krok_helper.updater.macos_feed import parse_feed
    from krok_helper.updater.sources import build_download_url
    signature = base64.b64encode(bytes(64)).decode()
    feed = MacFeed('4.3.3', '4.3.3000', 4, signature, build_download_url('github', 'v4.3.3', ASSET_NAME))
    (tmp_path / FEED_NAME).write_bytes(render_feed(feed))
    (tmp_path / DELTA_ASSET_NAME).write_bytes(b'stale container')
    history = tmp_path / 'history.json'
    history.write_text(json.dumps([release('4.3.1', assets=[{'name': ASSET_NAME}]),
                                   release('4.3.2', assets=[{'name': ASSET_NAME}])]))
    monkeypatch.setattr(sys, 'argv', ['build_macos_deltas.py', str(tmp_path / ASSET_NAME), '--sdk-dir', str(tmp_path), '--releases-json', str(history)])
    monkeypatch.setenv('KROK_SPARKLE_PUBLIC_ED_KEY', 'test')
    monkeypatch.setenv('KROK_SPARKLE_PRIVATE_ED_KEY', 'test')
    monkeypatch.setattr(builder, 'read_app_version', lambda: '4.3.3')
    monkeypatch.setattr(builder, 'sign_file', lambda *a: signature)
    monkeypatch.setattr(builder, 'extract', lambda *a: pytest.fail('No baseline should require unpacking'))
    monkeypatch.setattr(builder, 'build_delta', lambda *a, **kw: pytest.fail('Manual-only baselines must not be downloaded'))
    builder.main()
    parsed = parse_feed((tmp_path / FEED_NAME).read_bytes(), tag='v4.3.3', version='4.3.3')
    assert parsed.signature == feed.signature and not parsed.deltas
    assert json.loads(parsed.chain)['hops'] == []
    assert not (tmp_path / DELTA_ASSET_NAME).exists()


def test_container_ranges_preserve_each_independent_signature(tmp_path):
    # cryptography 只是 macOS 增量签名的构建期依赖；缺失时与
    # tests/test_macos_update_signing.py 同口径跳过，而不是把环境缺包当成回归。
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    key = Ed25519PrivateKey.generate()
    patches = []
    for i, size in enumerate((2000, 80000, 3500)):
        path = tmp_path / f'{i}.delta'
        data = bytes([i]) * size
        path.write_bytes(data)
        patches.append((path, MacDelta(f'4.3.{i}', size, base64.b64encode(key.sign(data)).decode(),
                                     sha256=hashlib.sha256(data).hexdigest())))
    container = tmp_path / DELTA_ASSET_NAME
    rows = builder.pack_deltas(container, patches)
    raw = container.read_bytes()
    for (path, _), row in zip(patches, rows):
        segment = raw[row.offset:row.offset + row.length]
        assert segment == path.read_bytes()
        key.public_key().verify(base64.b64decode(row.signature), segment)
    with zipfile.ZipFile(container) as bundle:
        assert all(i.compress_type == zipfile.ZIP_STORED for i in bundle.infolist())
    feed = MacFeed('4.3.3', '4.3.3000', 100, patches[0][1].signature, 'full.zip', rows, len(raw))
    index = ET.fromstring(render_feed(feed)).find(f'./channel/item/{{{DELTA_NS}}}deltas')
    assert len(index) == 3 and int(index.get('length')) == len(raw)
    assert index.get('url').endswith('/v4.3.3/' + DELTA_ASSET_NAME)


def test_missing_keys_remove_stale_container_without_fetching_history(tmp_path, monkeypatch):
    output = tmp_path / DELTA_ASSET_NAME
    output.write_bytes(b'stale')
    (tmp_path / FEED_NAME).write_bytes(b'stale signed index')
    monkeypatch.delenv('KROK_SPARKLE_PUBLIC_ED_KEY', raising=False)
    monkeypatch.delenv('KROK_SPARKLE_PRIVATE_ED_KEY', raising=False)
    monkeypatch.setattr(sys, 'argv', ['build_macos_deltas.py', str(tmp_path / ASSET_NAME), '--sdk-dir', str(tmp_path)])
    monkeypatch.setattr(builder, 'fetch_releases', lambda: pytest.fail('Must not fetch without keys'))
    builder.main()
    assert not output.exists()
    assert not (tmp_path / FEED_NAME).exists()


@pytest.mark.parametrize('reuse_app', [False, True])
def test_only_successfully_verified_patches_enter_index(tmp_path, monkeypatch, reuse_app):
    from krok_helper.updater.sources import build_download_url
    signature = base64.b64encode(bytes(64)).decode()
    feed = MacFeed('4.3.3', '4.3.3000', 4, signature, build_download_url('github', 'v4.3.3', ASSET_NAME))
    (tmp_path / FEED_NAME).write_bytes(render_feed(feed))
    history = tmp_path / 'history.json'
    history.write_text(json.dumps([release('4.3.1'), release('4.3.2')]))
    argv = ['build_macos_deltas.py', str(tmp_path / ASSET_NAME), '--sdk-dir', str(tmp_path), '--releases-json', str(history)]
    target = tmp_path
    if reuse_app:
        target = tmp_path / 'dist/Lin-K Lyrics.app'
        (target / 'Contents').mkdir(parents=True)
        (target / 'Contents/Info.plist').write_bytes(plistlib.dumps({'CFBundleVersion': feed.build_version, 'SUPublicEDKey': 'test'}))
        argv += ['--app', str(target)]
    monkeypatch.setattr(builder, 'previous_chain', lambda *args: None)
    original_inventory = builder.inventory
    original = original_inventory(target) if reuse_app else None
    monkeypatch.setattr(sys, 'argv', argv)
    monkeypatch.setenv('KROK_SPARKLE_PUBLIC_ED_KEY', 'test')
    monkeypatch.setenv('KROK_SPARKLE_PRIVATE_ED_KEY', 'test')
    monkeypatch.setattr(builder, 'read_app_version', lambda: '4.3.3')
    monkeypatch.setattr(builder, 'sign_file', lambda *a: signature)
    extracted = []
    def extract(archive, destination):
        assert not reuse_app, 'The built application must not require archive extraction'
        extracted.append(archive)
        return target
    monkeypatch.setattr(builder, 'extract', extract)
    monkeypatch.setattr(builder, 'inventory', lambda *a: {})
    def build(baseline, **kwargs):
        assert kwargs['target'] == target
        if baseline['version'] == '4.3.2':
            raise ValueError('failed apply verification')
        patch = tmp_path / 'good.delta'
        patch.write_bytes(b'good')
        return patch, MacDelta('4.3.1', 4, signature, sha256=hashlib.sha256(b'good').hexdigest())
    monkeypatch.setattr(builder, 'build_delta', build)
    builder.main()
    index = ET.fromstring((tmp_path / FEED_NAME).read_bytes()).find(f'./channel/item/{{{DELTA_NS}}}deltas')
    assert [e.get('from') for e in index] == ['4.3.1']
    assert extracted == ([] if reuse_app else [tmp_path / ASSET_NAME])
    if reuse_app:
        assert original_inventory(target) == original


@pytest.mark.parametrize('invalid', ['missing', 'not_app', 'version', 'key'])
def test_reused_target_must_match_release_before_generating_patches(tmp_path, monkeypatch, invalid):
    from krok_helper.updater.sources import build_download_url
    signature = base64.b64encode(bytes(64)).decode()
    feed = MacFeed('4.3.3', '4.3.3000', 4, signature, build_download_url('github', 'v4.3.3', ASSET_NAME))
    (tmp_path / FEED_NAME).write_bytes(render_feed(feed))
    target = tmp_path / ('target' if invalid == 'not_app' else 'Lin-K Lyrics.app')
    if invalid != 'missing':
        (target / 'Contents').mkdir(parents=True)
        (target / 'Contents/Info.plist').write_bytes(plistlib.dumps({
            'CFBundleVersion': '4.3.2000' if invalid == 'version' else feed.build_version,
            'SUPublicEDKey': 'other' if invalid == 'key' else 'test',
        }))
    monkeypatch.setattr(sys, 'argv', ['build_macos_deltas.py', str(tmp_path / ASSET_NAME), '--sdk-dir', str(tmp_path), '--app', str(target)])
    monkeypatch.setenv('KROK_SPARKLE_PUBLIC_ED_KEY', 'test')
    monkeypatch.setenv('KROK_SPARKLE_PRIVATE_ED_KEY', 'test')
    monkeypatch.setattr(builder, 'read_app_version', lambda: feed.version)
    monkeypatch.setattr(builder, 'sign_file', lambda *a: signature)
    monkeypatch.setattr(builder, 'fetch_releases', lambda: [release('4.3.2')])
    monkeypatch.setattr(builder, 'extract', lambda *a: pytest.fail('An invalid explicit target must not fall back to extraction'))
    monkeypatch.setattr(builder, 'build_delta', lambda *a, **kw: pytest.fail('Invalid target must be rejected before patch generation'))
    with pytest.raises(ValueError, match='Target application'):
        builder.main()
    assert not (tmp_path / DELTA_ASSET_NAME).exists()


def test_history_failure_removes_stale_delta_index_and_retains_full_update(tmp_path, monkeypatch):
    from krok_helper.updater.macos_feed import parse_feed
    from krok_helper.updater.sources import build_download_url
    signature = base64.b64encode(bytes(64)).decode()
    feed = MacFeed('4.3.3', '4.3.3000', 4, signature, build_download_url('github', 'v4.3.3', ASSET_NAME),
                   (MacDelta('4.3.2', 4, signature, sha256='0' * 64),), 4)
    (tmp_path / FEED_NAME).write_bytes(render_feed(feed))
    (tmp_path / DELTA_ASSET_NAME).write_bytes(b'stale')
    monkeypatch.setattr(sys, 'argv', ['build_macos_deltas.py', str(tmp_path / ASSET_NAME), '--sdk-dir', str(tmp_path)])
    monkeypatch.setenv('KROK_SPARKLE_PUBLIC_ED_KEY', 'test')
    monkeypatch.setenv('KROK_SPARKLE_PRIVATE_ED_KEY', 'test')
    monkeypatch.setattr(builder, 'read_app_version', lambda: '4.3.3')
    monkeypatch.setattr(builder, 'sign_file', lambda *a: signature)
    def fail():
        raise OSError('GitHub unavailable')
    monkeypatch.setattr(builder, 'fetch_releases', fail)
    builder.main()
    parsed = parse_feed((tmp_path / FEED_NAME).read_bytes(), tag='v4.3.3', version='4.3.3')
    assert parsed.signature == signature and not parsed.deltas
    assert json.loads(parsed.chain)['hops'] == []
    assert not (tmp_path / DELTA_ASSET_NAME).exists()


# TODO: Remove the legacy migration cases and keep the signed chain checks.
@pytest.mark.parametrize('minor, counts', [(1, [3, 3, 2, 1]), (2, [2, 2, 1, 1])])
def test_releases_retire_legacy_patches_and_reuse_signed_history(tmp_path, monkeypatch, minor, counts):
    """Read back each published feed as the next CI job and an installed client would."""
    pytest.importorskip('cryptography')
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from krok_helper.updater.macos_chain import verified_chain
    from krok_helper.updater.macos_feed import macos_versions, parse_feed
    from krok_helper.updater.sources import build_download_url

    key = Ed25519PrivateKey.generate()
    public = base64.b64encode(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()
    def sign(path, *_):
        return base64.b64encode(key.sign(path.read_bytes())).decode()
    def signed_feed(version):
        return MacFeed(version, macos_versions(version)[1], 150, sign(archive),
                       build_download_url('github', 'v' + version, ASSET_NAME))
    def historical(version, path):
        item = release(version)
        item['assets'][1].update(browser_download_url=path.as_uri(), digest='sha256:' + builder.sha256(path))
        return item
    def patch(baseline, **options):
        version = baseline['version']
        dst = options['work'] / (version + '.delta')
        dst.write_bytes(version.encode())
        return dst, MacDelta(version, dst.stat().st_size, sign(dst), sha256=builder.sha256(dst))

    archive = tmp_path / ASSET_NAME
    archive.write_bytes(b'distribution')
    app = tmp_path / 'Lin-K Lyrics.app'
    (app / 'Contents').mkdir(parents=True)
    feed_path = tmp_path / FEED_NAME
    feed_path.write_bytes(render_feed(signed_feed('5.1.1')))
    history = [release('5.1.0'), release('5.1.0.1')]
    last = tmp_path / '5.1.1.xml'
    feed_path.rename(last)
    history.append(historical('5.1.1', last))
    monkeypatch.setenv('KROK_SPARKLE_PUBLIC_ED_KEY', public)
    monkeypatch.setenv('KROK_SPARKLE_PRIVATE_ED_KEY', 'unused')
    monkeypatch.setattr(sys, 'argv', ['build_macos_deltas.py', str(archive), '--app', str(app), '--sdk-dir', str(tmp_path)])
    monkeypatch.setattr(builder, 'fetch_releases', lambda: history)
    monkeypatch.setattr(builder, 'sign_file', sign)
    monkeypatch.setattr(builder, 'build_delta', patch)
    versions = [f'5.{minor}.{n}' for n in range(2, 6)]
    for i, version in enumerate(versions):
        monkeypatch.setattr(builder, 'read_app_version', lambda: version)
        feed_path.write_bytes(render_feed(signed_feed(version)))
        (app / 'Contents/Info.plist').write_bytes(plistlib.dumps({
            'CFBundleVersion': macos_versions(version)[1], 'SUPublicEDKey': public}))
        builder.main()
        feed = parse_feed(feed_path.read_bytes(), tag='v' + version, version=version)
        assert len(feed.deltas) == counts[i]
        chain = verified_chain(feed, public)
        assert [step.version for step in chain.hops] == versions[1:i+1]
        expected = ['5.1.1', '5.1.0.1', '5.1.0'][:max(0, counts[0]-i)]
        assert list(chain.legacy) == expected
        adjacent = [versions[i - 1]] if i else []
        assert [r.from_version for r in feed.deltas] == adjacent + expected
        saved = tmp_path / (version + '.xml')
        feed_path.rename(saved)
        history.append(historical(version, saved))
    assert len(chain.plan(macos_versions(versions[0])[1], feed.length)) == 3
    assert len(chain.plan(macos_versions(versions[1])[1], feed.length)) == 2
    assert not chain.plan(macos_versions('5.1.1')[1], feed.length)
    assert not chain.plan(macos_versions(versions[1])[1], sum(h.delta.length for h in chain.hops[1:]))
    with pytest.raises(ValueError):
        verified_chain(replace(feed, chain=feed.chain + ' '), public)
