"""18/12 (the owner, vague 16 « hyper longue »): a prompt left in ComfyUI by a step cut by a restart is dropped before the next one is sent."""

from usine.builtins import comfy


class Fake(comfy.Comfy):
    def __init__(self, queue):
        self.queue, self.posted, self.url = queue, [], "http://comfy.test"

    def _get(self, path, timeout=10):
        return self.queue

    def _post(self, path, body, timeout=60):
        self.posted.append((path, body))
        return {}


def _item(pid, client):
    return [1, pid, {}, {"client_id": client}, []]


def test_orphans_of_the_factory_are_dropped_and_others_left(monkeypatch):
    calls = []
    monkeypatch.setattr(comfy.urllib.request, "urlopen", lambda req, timeout=10: calls.append(req.full_url))
    c = Fake({"queue_running": [_item("old", "usine")], "queue_pending": [_item("p1", "usine"), _item("studio", "studio-app")]})
    assert c.drop_orphans() == 2
    assert c.posted == [("/queue", {"delete": ["p1"]})] and calls and calls[0].endswith("/interrupt")


def test_nothing_of_ours_means_nothing_touched(monkeypatch):
    monkeypatch.setattr(comfy.urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no interrupt")))
    c = Fake({"queue_running": [_item("s", "studio-app")], "queue_pending": []})
    assert c.drop_orphans() == 0 and c.posted == []
