"""20/12 (interactive, repeated 7+ times): a blocker about the LOOK of a production that also contains code
used to redo the code every time, never the mismatched picture. redo_steps now regenerates the asset(s) the
feedback actually names when the feedback is about the look, not the logic."""

import pytest

from usine import followup, review
from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus


@pytest.fixture
def u(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    app = build(load())
    yield app
    app.close()


def succeeded(ticket_id, title, capability, **params):
    t = Task(ticket_id=ticket_id, title=title, capability=capability, params=params, status=TaskStatus.SUCCEEDED)
    return t


@pytest.mark.parametrize(
    "asked",
    [
        "The cat sprite does not match the game's art direction: wrong palette.",
        "L'image de la sorcière est incohérente avec la direction artistique du jeu.",
    ],
)
def test_visual_feedback_on_an_embedded_image_redoes_the_image_not_the_code(u, asked):
    t = u.engine.create_ticket("Point and click")
    gen = succeeded(t.id, "write it", "software.generate", project="app")
    cat = succeeded(t.id, "Cat sprite", "media.image", save_as="app/assets/cat", prompt="a pixel-art cat", count=1)
    u.store.put(gen)
    u.store.put(cat)

    steps = review.redo_steps(u.store, t.id, [gen.id], asked)

    caps = [s["capability"] for s in steps]
    assert caps == ["media.image", "software.test"]
    assert steps[0]["params"]["save_as"] == "app/assets/cat"
    assert steps[0]["params"]["prompt"] == "a pixel-art cat"  # the original prompt is kept
    assert steps[0]["params"]["feedback"] == asked
    assert steps[1]["depends_on"] == [steps[0]["id"]]


def test_code_feedback_on_the_same_ticket_still_redoes_the_code(u):
    """A blocker about behaviour, not looks, must not be redirected to the picture."""
    t = u.engine.create_ticket("Point and click")
    gen = succeeded(t.id, "write it", "software.generate", project="app")
    cat = succeeded(t.id, "Cat sprite", "media.image", save_as="app/assets/cat", prompt="a pixel-art cat")
    u.store.put(gen)
    u.store.put(cat)

    steps = review.redo_steps(u.store, t.id, [gen.id], "Clicking the door does not open the next room.")

    assert [s["capability"] for s in steps] == ["software.change", "software.test"]


def test_a_named_asset_is_redone_alone_among_several(u):
    t = u.engine.create_ticket("Point and click")
    gen = succeeded(t.id, "write it", "software.generate", project="app")
    cat = succeeded(t.id, "Cat sprite", "media.image", save_as="app/assets/cat", prompt="a cat")
    door = succeeded(t.id, "Door sprite", "media.image", save_as="app/assets/door", prompt="a door")
    for x in (gen, cat, door):
        u.store.put(x)

    steps = review.redo_steps(u.store, t.id, [gen.id], "The cat picture does not fit the art direction.")

    image_steps = [s for s in steps if s["capability"] == "media.image"]
    assert len(image_steps) == 1 and image_steps[0]["params"]["save_as"] == "app/assets/cat"


def test_a_vague_visual_complaint_redoes_every_embedded_image(u):
    t = u.engine.create_ticket("Point and click")
    gen = succeeded(t.id, "write it", "software.generate", project="app")
    cat = succeeded(t.id, "Cat sprite", "media.image", save_as="app/assets/cat", prompt="a cat")
    door = succeeded(t.id, "Door sprite", "media.image", save_as="app/assets/door", prompt="a door")
    for x in (gen, cat, door):
        u.store.put(x)

    steps = review.redo_steps(u.store, t.id, [gen.id], "The art direction is not respected across the pictures.")

    image_steps = {s["params"]["save_as"] for s in steps if s["capability"] == "media.image"}
    assert image_steps == {"app/assets/cat", "app/assets/door"}


def test_a_picture_not_embedded_in_the_project_does_not_trigger_the_image_branch(u):
    """media.image without params.save_as under app/ (a standalone picture request) keeps today's behaviour."""
    t = u.engine.create_ticket("Point and click")
    gen = succeeded(t.id, "write it", "software.generate", project="app")
    free = succeeded(t.id, "A poster", "media.image", count=1)  # no save_as: not part of the project
    u.store.put(gen)
    u.store.put(free)

    steps = review.redo_steps(u.store, t.id, [gen.id], "The picture does not match the art direction.")

    assert [s["capability"] for s in steps] == ["software.change", "software.test"]


def test_visual_feedback_helper():
    assert review._visual_feedback("the sprite's palette is inconsistent with the art direction")
    assert review._visual_feedback("l'image ne correspond pas à la direction artistique")
    assert not review._visual_feedback("the save button does not persist progress")


def test_visual_feedback_on_a_followed_up_version_finds_the_earlier_versions_image(u):
    """20/12: review.start (a fresh review on an already-delivered ticket) always runs inside a brand new version
    ticket (followup.start), which carries the picture FILES forward as plain artifact copies but never the
    media.image task that made them. Without _inherited_image_tasks, the new ticket's own task list has no
    embedded image at all and a visual blocker always fell back to rewriting the code -- on every such review."""
    old = u.engine.create_ticket("Point and click v1")
    gen = succeeded(old.id, "write it", "software.generate", project="app")
    cat = succeeded(old.id, "Cat sprite", "media.image", save_as="app/assets/cat", prompt="a pixel-art cat")
    u.store.put(gen)
    u.store.put(cat)

    new = u.engine.create_ticket("v2 : Point and click")
    u.store.meta_set(followup.KEY, {new.id: {"of": old.id, "root": old.id, "version": 2}})
    u.artifacts.put_bytes("app/assets/cat.png", b"png", ticket_id=new.id, kind="image", mime="image/png")
    gen2 = succeeded(new.id, "write it again", "software.generate", project="app")
    u.store.put(gen2)

    steps = review.redo_steps(u.store, new.id, [gen2.id], "The cat sprite does not match the art direction.")

    caps = [s["capability"] for s in steps]
    assert caps == ["media.image", "software.test"]
    assert steps[0]["params"]["save_as"] == "app/assets/cat"
    assert steps[0]["params"]["prompt"] == "a pixel-art cat"
