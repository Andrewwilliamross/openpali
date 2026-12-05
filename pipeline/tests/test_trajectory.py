"""The stage-chaining arithmetic of the rebuild forecast, checked against cases with known answers."""

from types import SimpleNamespace

import numpy as np

from openpali.trajectory import model as m


class Constant:
    def __init__(self, weekly: float) -> None:
        self.weekly = weekly

    def predict_proba(self, x):
        return np.column_stack([np.full(len(x), 1 - self.weekly), np.full(len(x), self.weekly)])


def one_home(stage: int, waited: int):
    return SimpleNamespace(homes=[{}], state=np.array([[stage]]), in_state=np.array([[waited]]))


def step_only():
    jumps = np.zeros((m.TOP, m.TOP + 1))
    for c in range(m.TOP):
        jumps[c, c + 1] = 1.0
    return jumps, [50] * m.TOP, np.ones(m.TOP)


def test_next_stage_follows_the_weekly_chance():
    reach = m.predict(one_home(3, 0), Constant(0.1), step_only(), at=0, plain=True)[0]
    for weeks in (1, 5, 30):
        assert abs(reach[4, weeks] - (1 - 0.9**weeks)) < 1e-5


def test_chances_never_exceed_one_and_later_stages_are_never_likelier():
    reach = m.predict(one_home(1, 4), Constant(0.3), step_only(), at=0, plain=True)[0]
    assert reach.max() <= 1.0 + 1e-6
    assert (np.diff(reach, axis=0) <= 1e-6).all()        # each later stage is no more likely
    assert (np.diff(reach, axis=1) >= -1e-6).all()       # chances only grow with time
    assert (reach[:2, 0] == 1.0).all() and reach[2, 0] == 0.0


def test_a_skipped_stage_counts_as_reached():
    jumps, caps, _ = step_only()
    jumps[3] = 0
    jumps[3, 5] = 1.0                                     # issued homes jump straight to framing
    reach = m.predict(one_home(3, 0), Constant(0.2), (jumps, caps, np.ones(m.TOP)), at=0, plain=True)[0]
    assert np.allclose(reach[4], reach[5])


def test_two_stages_take_the_sum_of_two_waits():
    reach = m.predict(one_home(7, 0), Constant(0.5), step_only(), at=0, plain=True)[0]
    assert abs(reach[9, 2] - 0.25) < 1e-6 and abs(reach[9, 3] - 0.5) < 1e-6
