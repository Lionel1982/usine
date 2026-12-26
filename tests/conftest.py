import socket

import pytest


@pytest.fixture(autouse=True)
def _no_real_studio(monkeypatch, tmp_path):
    """Tests never look at the real ComfyUI of the machine (it may be generating on the owner's PC), nor at the real marker
    « ComfyUI travaille pour l'usine » (15/12: a video running on the PC made the loop tests wait for the GPU)."""
    monkeypatch.setenv("USINE_HOST__YIELD_TO_STUDIO", "false")
    monkeypatch.setenv("USINE_WEBSEARCH__ENABLED", "false")
    monkeypatch.setenv("USINE_LLM__STRUCTURE", "false")  # the model reading a project's structure is tested in test_structure.py
    monkeypatch.setenv("USINE_MEDIA_BUSY", str(tmp_path / "usine_media_en_cours.json"))


@pytest.fixture(autouse=True)
def _no_real_model_server(monkeypatch):
    """Tests never reach the real Ollama or ComfyUI (16/12: a model loaded by a test run stayed on the card for half an
    hour while a video was being made, and the video stalled)."""
    real = socket.socket.connect

    def connect(sock, address):
        if isinstance(address, tuple) and len(address) >= 2 and address[1] in (11434, 8188):
            raise ConnectionRefusedError(f"a test tried to reach the real model server on port {address[1]}")
        return real(sock, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
