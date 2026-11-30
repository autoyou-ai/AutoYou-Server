"""Voice-device controls adapt to the capabilities a device actually reports."""

import json
from pathlib import Path
import shutil
import subprocess

import pytest


SCRIPT = r"""
import { readFileSync } from 'node:fs';
const source = readFileSync(process.argv[1], 'utf8');
const section = (start, end) => source.slice(source.indexOf(start), source.indexOf(end, source.indexOf(start)));
const badge = (text) => `<b>${text}</b>`;
const button = (text) => `<button>${text}</button>`;
const escape = (text) => String(text ?? '');
const range = (_device, _setting, label) => `<label>${label}</label>`;
const deviceView = new Function('badge', 'button', 'escapeHtml', 'speakerRange', 'speakerState',
    section('    function speakerWakeNote(', '    function speakerPendingMarkup(') + '\nreturn speakerDeviceMarkup;')(
    badge, button, escape, range, () => ({text: {}}));
const common = {device_id: 'synthetic-device', name: 'Test room', enabled: true, online: true,
    controllable: true, kind: 'autoyou', wake_supported: false};
const wake = {phrase: 'Test word', on_device: true};
const screenless = deviceView({...common, status: {display: false, volume: 40}}, true, wake, {});
const integrated = deviceView({...common, controllable: false, capabilities: {
    controls: false, announce: false, restart: false, firmware_update: false},
    status: {volume: 40}}, true, wake, {});
const screen = deviceView({...common, status: {display: true, volume: 40, brightness: 60,
    robot_view: 'portrait', robot_full: true, robot_world: true}, appearance_revision: 'abc'},
    true, wake, {state: 'ready', revision: 'abc'});
console.log(JSON.stringify({screenless, integrated, screen}));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_device_controls_follow_reported_capabilities():
    asset = Path(__file__).resolve().parents[3] / "assets" / "admin-ui.js"
    result = subprocess.run(["node", "--input-type=module", "-e", SCRIPT, str(asset)],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    html = json.loads(result.stdout)
    assert "Volume" in html["screenless"]
    assert "Brightness" not in html["screenless"]
    assert "appearance sync" not in html["screenless"]
    assert "Hi, ESP" not in html["screenless"]
    assert "This device does not provide remote settings" in html["integrated"]
    assert "Announce" not in html["integrated"]
    assert "Restart" not in html["integrated"]
    assert "Update firmware" not in html["integrated"]
    assert "appearance sync" not in html["integrated"]
    assert "Announce" in html["screen"] and "Restart" in html["screen"]
    assert "Brightness" in html["screen"]
    assert "Full body" in html["screen"] and "World" in html["screen"]
    assert "Appearance is synced" in html["screen"]
