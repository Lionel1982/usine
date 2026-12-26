"""16/12: a request of a person goes before the code factory on the graphics card."""

import threading
import time

from usine import host


def test_a_special_request_passes_before_the_code_factory(tmp_path):
    order = []

    def use(name):
        with host._take_card():
            order.append(name)

    with host._card:  # someone generates
        code = threading.Thread(target=use, args=("code",), name="ticket-loop")
        host.want_card(0)
        special = threading.Thread(target=use, args=("special",), name="worker")
        special.start()
        while not host._special_first():
            time.sleep(0.01)
        code.start()  # asks after, and would otherwise race for the lock
        time.sleep(0.1)
    special.join(10)
    code.join(10)
    assert order == ["special", "code"]


def test_a_held_back_step_reserves_the_next_turn():
    host.want_card(30)
    assert host._special_first()
    host._special_wanted_until = 0.0
    assert not host._special_first()
