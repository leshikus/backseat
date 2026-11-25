"""Finding the game in OBS, without a running OBS: the WebSocket client is replaced by a stub."""
from types import SimpleNamespace

import pytest

from backseat.config import Vision
from backseat.vision import ObsSource, window_title


class StubClient:
    def __init__(self, items, settings=None, kind="window_capture"):
        self.items, self.settings, self.kind = items, settings or {}, kind

    def get_current_program_scene(self):
        return SimpleNamespace(current_program_scene_name="Gameplay")

    def get_scene_item_list(self, scene):
        return SimpleNamespace(scene_items=self.items)

    def get_input_settings(self, name):
        return SimpleNamespace(input_settings=self.settings, input_kind=self.kind)


def source_with(client):
    src = ObsSource.__new__(ObsSource)
    import threading
    src.auto, src.width, src.client, src.lock = True, 768, client, threading.Lock()
    src.name = src.detect()
    return src


ITEMS = [
    {"sourceName": "Kibi overlay", "inputKind": "browser_source", "sceneItemEnabled": True},
    {"sourceName": "Webcam", "inputKind": "dshow_input", "sceneItemEnabled": True},
    {"sourceName": "Old capture", "inputKind": "window_capture", "sceneItemEnabled": False},
    {"sourceName": "Game", "inputKind": "window_capture", "sceneItemEnabled": True},
]


def test_detect_skips_overlay_camera_and_hidden_sources():
    assert source_with(StubClient(ITEMS)).name == "Game"


def test_describe_names_the_captured_window():
    client = StubClient(ITEMS, {"window": "SuperTuxKart#3A Race:SDL_app:supertuxkart.exe"})
    assert source_with(client).describe() == "OBS source 'Game', showing the window 'SuperTuxKart: Race'"


def test_describe_fullscreen_game_capture():
    client = StubClient(ITEMS, {"capture_mode": "any_fullscreen"}, kind="game_capture")
    assert "any fullscreen game" in source_with(client).describe()


def test_no_capture_source_is_a_clear_error():
    with pytest.raises(LookupError, match="no visible game, window or display capture"):
        source_with(StubClient(ITEMS[:2]))


def test_window_title_parsing():
    assert window_title("Minecraft 1.21#3A Singleplayer:GLFW30:javaw.exe") == "Minecraft 1.21: Singleplayer"
    assert window_title("") == "(no window chosen)"


def test_auto_falls_back_to_the_monitor_when_obs_is_off(monkeypatch):
    from backseat import vision
    monkeypatch.setattr(vision, "ObsSource", lambda cfg, timeout=5: (_ for _ in ()).throw(ConnectionRefusedError()))
    assert isinstance(vision.make_source(Vision(source="auto")), vision.ScreenSource)
