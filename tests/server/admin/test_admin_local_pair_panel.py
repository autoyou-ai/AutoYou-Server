# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
"""Connectivity shows the address and port a phone enters for Local Pair."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ASSET = Path(__file__).resolve().parents[3] / "assets" / "admin-ui.js"

SCRIPT = r"""
import { readFileSync } from 'node:fs';
const [asset, scenario] = process.argv.slice(2);
const source = readFileSync(asset, 'utf8');
const slice = (from, to) => { const s = source.indexOf(from); const e = source.indexOf(to, s); if (s < 0 || e < 0) throw Error('missing ' + from); return source.slice(s, e); };
const code = slice('    function renderLocalPairPanelMarkup()', '    function renderBluetoothPairPanelMarkup()')
    + slice('    function renderCurrentScreen()', '    function renderContextBar()');
const scenarios = {
  lan: { screen: 'connectivity', localPair: { payload: { addresses: ['192.0.2.20', '198.51.100.5'], port: 8001, loopback_only: false }, loading: false, error: '' } },
  loopback: { screen: 'connectivity', bootstrap: { status: { home_network: { bind_host_source: 'config' } } }, localPair: { payload: { addresses: ['192.0.2.20'], port: 8001, loopback_only: true }, loading: false, error: '' } },
  launcher: { screen: 'connectivity', bootstrap: { status: { home_network: { bind_host_source: 'cli' } } }, localPair: { payload: { addresses: ['192.0.2.20'], port: 8001, loopback_only: true }, loading: false, error: '' } },
  failed: { screen: 'connectivity', localPair: { payload: null, loading: false, error: 'Synthetic failure' } },
  overview: { screen: 'overview', localPair: { payload: { addresses: ['192.0.2.20'], port: 8001 }, loading: false, error: '' } },
};
const state = scenarios[scenario];
const escapeHtml = value => String(value).replace(/&/g, '&amp;').replace(/</g, '&lt;');
const panel = (title, _description, body) => '<section><h2>' + title + '</h2>' + body + '</section>';
const getByPath = (object, path, fallback) => { let value = object; for (const key of path.split('.')) { if (value == null || !(key in value)) return fallback; value = value[key]; } return value; };
const render = new Function('state', 'escapeHtml', 'panel', 'getByPath', 'renderCurrentScreenContent', 'renderOverviewAccessPanel', 'renderOverviewMediaPanel',
  code + '\nreturn renderCurrentScreen();');
process.stdout.write(JSON.stringify(render(state, escapeHtml, panel, getByPath, () => '<div class="ayu-screen">SCREEN</div>', () => 'ACCESS', () => 'MEDIA')));
"""


def _render(tmp_path, scenario):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required to render the admin UI")
    script = tmp_path / "render_local_pair.mjs"
    script.write_text(SCRIPT, encoding="utf-8")
    result = subprocess.run([node, str(script), str(ASSET), scenario], capture_output=True, text=True, check=True, timeout=60)
    return json.loads(result.stdout)


def test_connectivity_lists_each_address_with_the_admin_port(tmp_path):
    markup = _render(tmp_path, "lan")
    assert markup.startswith('<div class="ayu-screen">SCREEN')
    assert markup.endswith("</section></div>")
    assert markup.index("Local access & unlock") < markup.index("Local Pair - connect a phone on this network")
    assert "192.0.2.20" in markup and "198.51.100.5" in markup
    assert markup.count("Port 8001") == 2
    assert "(try the first one)" in markup
    assert "Set up your phone" in markup


def test_loopback_server_points_at_the_home_network_control(tmp_path):
    markup = _render(tmp_path, "loopback")
    assert "listening on 127.0.0.1 only" in markup
    assert "Turn on the home network with HTTPS after restart" in markup


def test_launcher_host_asks_for_a_restart_flag_instead(tmp_path):
    markup = _render(tmp_path, "launcher")
    assert "Restart it with <code>--host 0.0.0.0</code>" in markup
    assert "Turn on the home network with HTTPS after restart" not in markup


def test_unavailable_details_are_reported(tmp_path):
    assert "Local Pair details are unavailable right now: Synthetic failure" in _render(tmp_path, "failed")


def test_other_screens_do_not_repeat_the_panel(tmp_path):
    assert "Local Pair" not in _render(tmp_path, "overview")


def test_connectivity_loads_the_local_pair_details():
    source = ASSET.read_text(encoding="utf-8")
    assert 'if (screen === "connectivity") {\n            ensureLocalPairInfo(false);' in source
    assert 'if (state.screen === "connectivity") {\n            ensureLocalPairInfo(true)' in source
    assert "Turn on the home network with HTTPS after restart" in source.split("function renderOverviewAccessPanel()", 1)[1]
