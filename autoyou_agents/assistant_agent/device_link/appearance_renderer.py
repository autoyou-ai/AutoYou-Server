#!/usr/bin/env python3
"""Draw the device's face from the AutoYou Assistant's own web renderer.

    python -m autoyou_agents.assistant_agent.device_link.appearance_renderer
    python -m autoyou_agents.assistant_agent.device_link.appearance_renderer --skin neon_cyber
    python -m autoyou_agents.assistant_agent.device_link.appearance_renderer --skin my.ayskin.json
    python -m autoyou_agents.assistant_agent.device_link.appearance_renderer --skin active
    python -m autoyou_agents.assistant_agent.device_link.appearance_renderer --check

The robot, its joints and its states come from
``assistant_agent/website/frontend``; nothing is redrawn here. A headless browser
runs that renderer on a controlled clock and each state is saved as an animated
GIF in the chosen output directory. The device service supplies its own temporary
output directory when it prepares an over-the-air update.

Needs Playwright and Pillow (``pip install playwright pillow``) with Microsoft
Edge or Google Chrome installed.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import re
import sys
import tempfile
from pathlib import Path

SERVER = Path(__file__).resolve().parents[3]
OUTPUT = Path.cwd() / "assistant-speaker-assets"
SIZE = 240
# Portrait keeps the face prominent while allowing space for the hands. Full
# includes the feet; world uses the Assistant renderer's original scene view.
VIEWS = {"portrait": "-70 -65 540 540", "full": "-115 -80 630 630", "world": "0 0 400 540"}
PREFIX = {"portrait": "", "full": "f_", "world": "w_"}
DEFAULT_WORLD = {
    "enabled": True, "sky": "#142449", "ground": "#244a51", "robot_size": 54,
    "objects": [
        {"id": "sun", "shape": "sun", "x": 78, "y": 20, "size": 12, "color": "#ffd56a"},
        {"id": "tree", "shape": "tree", "x": 18, "y": 67, "size": 20, "color": "#57b894"},
    ],
}
BACKGROUND = ("radial-gradient(circle at 50% 46%, {halo}55, transparent 62%),"
              "linear-gradient(180deg, #070b1a, #0e1836)")

# name: (assistant phase, seconds drawn, frames per second, warm-up seconds, extra
# state). A clip plays forwards then backwards, so it loops without a jump;
# "once" clips are drawn to loop as they are.
CLIPS = {
    "idle": ("waiting", 3.0, 8, 3.0, {"emote": 5}),
    "listening": ("command", 1.6, 10, 1.5, {}),
    "thinking": ("thinking", 1.5, 10, 1.5, {}),
    "speaking": ("speaking", 1.8, 10, 1.5, {}),
    "happy": ("waiting", 2.4, 10, 0.4, {"emote": 1, "eyes": "happy", "once": True}),
    "sleepy": ("off", 2.5, 6, 5.0, {"emote": 0}),  # no idle gestures while asleep
    "error": ("error", 1.2, 8, 1.5, {}),
}

# Runs before the renderer: time only moves when a frame is asked for, and the
# random glances and blinks repeat from run to run.
CLOCK = """
(() => {
  let now = 1000, next = 1;
  const frames = new Map(), timers = new Map();
  performance.now = () => now;
  window.requestAnimationFrame = fn => { frames.set(next, fn); return next++; };
  window.cancelAnimationFrame = id => frames.delete(id);
  window.setTimeout = (fn, ms) => { timers.set(next, {fn, at: now + (ms || 0)}); return next++; };
  window.clearTimeout = id => timers.delete(id);
  let seed = 7;
  Math.random = () => { seed = (seed * 16807) % 2147483647; return (seed - 1) / 2147483646; };
  window.__step = ms => {
    now += ms;
    for (const [id, timer] of [...timers]) if (timer.at <= now) { timers.delete(id); timer.fn(); }
    for (const [id, fn] of [...frames]) { frames.delete(id); fn(now); }
  };
})();
"""


def frontend(source: Path) -> dict:
    files = {name: (source / name).read_text(encoding="utf-8") for name in ("index.html", "assets/app.js")}
    robot = re.search(r'<section class="robot-zone".*?</section>', files["index.html"], re.S)
    if robot is None:
        raise SystemExit(f"No robot found in {source / 'index.html'}")
    return {"robot": robot.group(), "script": files["assets/app.js"]}


def load_skin(choice: str) -> dict:
    """A validated skin pack, using the server's own rules."""
    sys.path.insert(0, str(SERVER))
    try:
        from shared import assistant_skin
    finally:
        sys.path.remove(str(SERVER))
    if choice == "active":
        return assistant_skin.get_active_skin()
    if choice in assistant_skin.PRESET_SKINS:
        return assistant_skin.validate_skin(assistant_skin.PRESET_SKINS[choice])
    if choice in ("classic", ""):
        return assistant_skin.validate_skin(assistant_skin.DEFAULT_SKIN)
    path = Path(choice)
    if not path.is_file():
        raise SystemExit(f"Unknown skin {choice!r}. Presets: {', '.join(assistant_skin.PRESET_SKINS)}")
    document = json.loads(path.read_text(encoding="utf-8"))
    return assistant_skin.validate_skin(document.get("skin", document))


def fingerprint(parts: dict, skin: dict, *, compact: bool = False) -> str:
    """Changes when the renderer, the look or the clip list does."""
    settings = json.dumps({"skin": skin, "clips": CLIPS, "views": VIEWS, "world": DEFAULT_WORLD,
                           "size": SIZE, "background": BACKGROUND, "compact": compact,
                           "renderer_version": 2},
                          sort_keys=True)
    digest = hashlib.sha256()
    digest.update(Path(__file__).read_bytes().replace(b"\r\n", b"\n"))
    for text in (parts["robot"], parts["script"], settings):
        digest.update(text.replace("\r\n", "\n").encode("utf-8"))
    return digest.hexdigest()


def page_html(parts: dict, skin: dict) -> str:
    halo = skin.get("palette", {}).get("halo_color", "#4c75ff")[:7]
    style = (f"html,body{{margin:0;width:{SIZE}px;height:{SIZE}px;overflow:hidden;"
             f"background:{BACKGROUND.format(halo=halo)}}}"
             ".halo{display:none}.robot-zone,.robot-button{display:block;margin:0;padding:0;border:0;"
             f"background:none;width:{SIZE}px;height:{SIZE}px}}"
             ".robot-zone{position:relative;overflow:hidden}.robot-button{position:relative;z-index:1}"
             ".assistant-world{position:absolute;inset:0;width:100%;height:100%}"
             ".world-on .robot-button{position:absolute;left:0;bottom:12%;width:0;height:0}"
             "#robot{width:100%;height:100%;display:block}")
    return ('<!doctype html><html lang="en" data-native-assistant="1"><head><meta charset="utf-8">'
            f"<style>{style}</style><script>{CLOCK}</script></head><body>{parts['robot']}"
            f"<script>{parts['script']}</script></body></html>")


def sound(clip: str, t: float) -> dict:
    """Believable voice levels for the clips that react to sound."""
    if clip == "listening":
        return {"mic": 0.45 + 0.35 * abs(math.sin(t * 5.3)) * abs(math.sin(t * 1.7 + 0.6)), "speech": 0}
    if clip == "speaking":
        syllable = abs(math.sin(t * 9.0)) * (0.55 + 0.45 * abs(math.sin(t * 2.3 + 1.0)))
        return {"mic": 0, "speech": min(1.0, 0.12 + syllable)}
    return {"mic": 0, "speech": 0}


def capture(browser, parts: dict, skin: dict, clip: str, view: str = "portrait", *, factory: bool = False):
    from PIL import Image

    phase, seconds, rate, warm_up, extra = CLIPS[clip]
    page = browser.new_page(viewport={"width": SIZE, "height": SIZE}, device_scale_factor=1)
    page.route("http://**/*", lambda route: route.abort())
    page.route("https://**/*", lambda route: route.abort())
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    with tempfile.TemporaryDirectory() as folder:
        document = Path(folder) / "robot.html"
        document.write_text(page_html(parts, skin), encoding="utf-8")
        page.goto(document.as_uri())
        look = json.loads(json.dumps(skin))
        if view == "world" and factory and not (look.get("world") or {}).get("enabled"):
            look["world"] = DEFAULT_WORLD
        elif view != "world":
            look.pop("world", None)
        if extra.get("eyes"):
            look.setdefault("emotes", {})["eye_style"] = extra["eyes"]
        page.evaluate("""([skin, phase]) => {
            document.getElementById('robot').setAttribute('viewBox', '%s');
            window.AutoYouAssistantRenderer.update({skin, phase, visible: true});
        }""" % VIEWS[view], [look, phase])

        def advance(duration: float, t: float) -> None:
            state = {"phase": phase, **sound(clip, t)}
            if "emote" in extra:
                state["emote"] = extra["emote"]
            page.evaluate("state => window.AutoYouAssistantRenderer.update(state)", state)
            for _ in range(3):  # the renderer caps one frame at 1/15 s
                page.evaluate("ms => window.__step(ms)", duration * 1000 / 3)

        elapsed = 0.0
        while elapsed < warm_up:
            advance(0.1, elapsed)
            elapsed += 0.1
        frames = []
        for index in range(round(seconds * rate)):
            advance(1 / rate, elapsed + index / rate)
            frames.append(Image.open(io.BytesIO(page.screenshot())).convert("RGB"))
    page.close()
    if errors:
        raise SystemExit(f"The renderer failed while drawing {clip}: {errors[0]}")
    return frames, round(1000 / rate)


def save_gif(frames: list, delay_ms: int, target: Path, colors: int = 128) -> None:
    from PIL import Image

    # One palette for the whole clip, no dithering: unchanged areas stay
    # identical between frames, which keeps the file small and still.
    sample = frames[:: max(1, len(frames) // 6)]
    sheet = Image.new("RGB", (SIZE * len(sample), SIZE))
    for index, frame in enumerate(sample):
        sheet.paste(frame, (SIZE * index, 0))
    palette = sheet.quantize(colors=colors, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    mapped = [frame.quantize(palette=palette, dither=Image.Dither.NONE) for frame in frames]
    mapped[0].save(target, save_all=True, append_images=mapped[1:], duration=delay_ms, loop=0, optimize=True,
                   disposal=1)


def main(*, default_output: Path = OUTPUT) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--skin", help="classic (default), a preset id, active, or a .ayskin.json file")
    parser.add_argument("--source", type=Path, default=SERVER / "autoyou_agents" / "assistant_agent" / "website" /
                        "frontend", help="the Assistant website's frontend folder")
    parser.add_argument("--check", action="store_true", help="exit 1 if the clips no longer match their sources")
    parser.add_argument("--only", help="render one clip, e.g. idle")
    parser.add_argument("--view", choices=tuple(VIEWS), help="render one view only")
    parser.add_argument("--output", type=Path, default=default_output, help="output directory")
    parser.add_argument("--compact", action="store_true", help="smaller clips for over-the-air updates")
    options = parser.parse_args()

    output = options.output
    manifest_path = output / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    parts = frontend(options.source)
    # Without --skin, keep the look the clips were last drawn with.
    skin = load_skin(options.skin) if options.skin else manifest.get("skin") or load_skin("classic")
    stamp = fingerprint(parts, skin, compact=options.compact)
    if options.check:
        current = manifest.get("fingerprint") == stamp and all(
            (output / f"{PREFIX[view]}{clip}.gif").is_file() for view in VIEWS for clip in CLIPS)
        print("The robot clips are up to date." if current else "Render the clips again to update them.")
        return 0 if current else 1

    from playwright.sync_api import sync_playwright

    output.mkdir(parents=True, exist_ok=True)
    total = 0
    with sync_playwright() as playwright:
        browser = None
        for channel in ("msedge", "chrome", None):
            try:
                browser = playwright.chromium.launch(**({"channel": channel} if channel else {}))
                break
            except Exception:  # noqa: BLE001 - try another installed browser
                continue
        if browser is None:
            raise RuntimeError("Install a Chromium browser for speaker appearance sync.")
        for view in VIEWS:
            if options.view and view != options.view:
                continue
            for clip in CLIPS:
                if options.only and clip != options.only:
                    continue
                frames, delay = capture(browser, parts, skin, clip, view, factory=not options.compact)
                if not CLIPS[clip][4].get("once"):
                    frames = frames + frames[-2:0:-1]
                target = output / f"{PREFIX[view]}{clip}.gif"
                # A smaller palette usually fits both slots without halving the
                # animation frame rate. Complex worlds are reduced only if needed.
                save_gif(frames, delay, target, colors=32 if options.compact else 128)
                total += target.stat().st_size
                print(f"{view:8s} {clip:10s} {len(frames):3d} frames  {target.stat().st_size / 1024:7.0f} KB")
        browser.close()
    if not options.only and not options.view:
        manifest_path.write_text(json.dumps({"fingerprint": stamp, "skin": skin}, indent=1) + "\n",
                                 encoding="utf-8", newline="\n")
    print(f"total {total / 1024:.0f} KB in {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
