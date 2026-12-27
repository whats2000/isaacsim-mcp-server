# MIT License
#
# Copyright (c) 2023-2025 omni-mcp
# Copyright (c) 2026 whats2000
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""Newton must not build its model before the stage has anything to simulate.

execute_script primes physics before running the script, so scene -> script ->
cube -> step built the model on a lone ground plane. 6.0.1 then left the cube
frozen; 6.1 and later reject such a model ("rigid bodies but no joints") and
latch NewtonStage._init_failed, which disables stepping until a STOP.
"""

import contextlib
import sys
import types

import pytest

RB, ART = "RigidBodyAPI", "ArticulationRootAPI"


class _Prim:
    def __init__(self, path, *apis):
        self.path, self.apis = path, apis

    def GetPath(self):
        return self.path

    def GetTypeName(self):
        return "Xform"

    def HasAPI(self, api):
        return api in self.apis

    def GetAppliedSchemas(self):
        return list(self.apis)


FLOOR = _Prim("/World/groundPlane")
CUBE = _Prim("/World/Cube", RB)


@pytest.fixture
def make(monkeypatch):
    def _make(engine, prims):
        calls = []

        class SM:
            get_active_physics_engine = classmethod(lambda cls: engine)
            get_physics_dt = classmethod(lambda cls: 1 / 60)
            setup_simulation = classmethod(lambda cls, dt=None, device=None: None)
            initialize_physics = classmethod(lambda cls: calls.append("prime"))

        monkeypatch.setitem(
            sys.modules, "isaacsim.core.simulation_manager", types.SimpleNamespace(SimulationManager=SM)
        )
        monkeypatch.setattr(
            sys.modules["pxr"],
            "UsdPhysics",
            types.SimpleNamespace(RigidBodyAPI=RB, ArticulationRootAPI=ART),
            raising=False,
        )
        timeline = types.SimpleNamespace(get_timeline_interface=lambda: types.SimpleNamespace(is_playing=lambda: False))
        monkeypatch.setitem(sys.modules, "omni.timeline", timeline)
        monkeypatch.setattr(sys.modules["omni"], "timeline", timeline, raising=False)

        from isaac_sim_mcp_extension.adapters.v6 import IsaacAdapterV6

        adapter = IsaacAdapterV6()
        monkeypatch.setattr(
            adapter, "get_stage", lambda: types.SimpleNamespace(Traverse=lambda: list(prims)), raising=False
        )
        return adapter, calls

    return _make


def test_newton_is_not_primed_on_a_stage_with_only_a_floor(make):
    adapter, calls = make("newton", [FLOOR])
    adapter._ensure_physics_world()
    assert calls == []


@pytest.mark.parametrize("prim", [CUBE, _Prim("/World/Arm", ART)])
def test_newton_is_primed_once_there_is_something_to_simulate(make, prim):
    adapter, calls = make("newton", [FLOOR, prim])
    adapter._ensure_physics_world()
    assert calls == ["prime"]


def test_physx_is_still_primed_on_an_empty_stage(make):
    """PhysX needs it: priming after the first robot corrupts its GPU pipeline."""
    adapter, calls = make("physx", [FLOOR])
    adapter._ensure_physics_world()
    assert calls == ["prime"]


class _NewtonStage:
    def __init__(self, fails=False):
        self.initialized, self._init_failed, self.fails, self.builds = False, True, fails, 0

    def initialize_newton(self, device):
        if self._init_failed:  # upstream returns early while latched
            return
        self.builds += 1
        self.initialized, self._init_failed = not self.fails, self.fails


def _latched(monkeypatch, adapter, fails=False):
    stage = _NewtonStage(fails)
    monkeypatch.setattr(adapter, "_newton_model_bodies", lambda: (stage, None))
    return stage


def test_a_failed_newton_is_rebuilt_once_a_body_exists(make, monkeypatch):
    adapter, _ = make("newton", [FLOOR, CUBE])
    stage = _latched(monkeypatch, adapter)
    assert adapter._refresh_newton_model_if_stale() is True
    assert stage.builds == 1 and stage.initialized


def test_a_failed_newton_is_left_alone_while_nothing_can_be_built(make, monkeypatch):
    adapter, _ = make("newton", [FLOOR])
    stage = _latched(monkeypatch, adapter)
    assert adapter._refresh_newton_model_if_stale() is False
    assert stage.builds == 0


def test_a_rebuild_that_fails_again_is_not_reported_as_a_rebuild(make, monkeypatch):
    adapter, _ = make("newton", [FLOOR, CUBE])
    stage = _latched(monkeypatch, adapter, fails=True)
    assert adapter._refresh_newton_model_if_stale() is False
    assert stage._init_failed


@pytest.fixture
def step(make, monkeypatch):
    """Run v6.step on Newton and return the ordered calls it made."""

    def _step(rebuilt, direct, prims=(FLOOR, CUBE), failed=False):
        adapter, _ = make("newton", prims)
        stage = types.SimpleNamespace(_init_failed=failed)
        monkeypatch.setattr(adapter, "_newton_model_bodies", lambda: (stage, None))
        log = []
        timeline = types.SimpleNamespace(
            is_playing=lambda: False,
            play=lambda: log.append("play"),
            pause=lambda: log.append("pause"),
            commit=lambda: log.append("commit"),
        )
        monkeypatch.setattr(sys.modules["omni.timeline"], "get_timeline_interface", lambda: timeline)
        app = types.SimpleNamespace(get_app=lambda: types.SimpleNamespace(update=lambda: log.append("update")))
        monkeypatch.setitem(sys.modules, "omni.kit.app", app)
        monkeypatch.setattr(sys.modules["omni.kit"], "app", app, raising=False)
        monkeypatch.setattr(adapter, "_arm_reset_point", lambda: None)
        monkeypatch.setattr(adapter, "_graphs_suspended", lambda: contextlib.nullcontext([]))
        monkeypatch.setattr(adapter, "_refresh_newton_model_if_stale", lambda: rebuilt)
        monkeypatch.setattr(adapter, "_newton_step_direct", lambda n: log.append("solve") or direct)
        monkeypatch.setattr(adapter, "_refresh_stale_physics_view", lambda: log.append("view") or True)
        adapter.step(num_steps=1)
        return log

    return _step


def test_the_physics_view_is_rebuilt_with_the_model_and_before_stepping(step):
    """Without it the solver moved the cube to z=3.73 while step reported 5.0.

    Rebuilding the view resets the model, so doing it after the solve threw the
    stepped frames away: the first step after a rebuild always read the spawn pose.
    """
    assert step(rebuilt=True, direct=True) == ["view", "solve"]


def test_the_physics_view_is_kept_when_the_model_is(step):
    assert "view" not in step(rebuilt=False, direct=True)


def test_the_pumped_fallback_is_paused_when_it_returns(step):
    """pause() alone lands a tick later, so on 6.2 the next step was refused as running."""
    assert step(rebuilt=False, direct=False)[-2:] == ["pause", "commit"]


def test_a_scene_newton_cannot_build_is_an_error_not_a_step(step):
    """6.1+ no longer raise by themselves, so step answered success for a frozen scene."""
    with pytest.raises(RuntimeError, match="Newton could not build"):
        step(rebuilt=False, direct=False, failed=True)


def test_stepping_an_empty_stage_is_not_an_error(step):
    assert "update" in step(rebuilt=False, direct=False, prims=(FLOOR,), failed=True)


def _priming_raises_while_latched(monkeypatch, stage, primed):
    def initialize_physics():
        if stage._init_failed:
            raise Exception("Failed to create simulation view with backend 'newton'")
        primed.append("primed")

    sm = sys.modules["isaacsim.core.simulation_manager"].SimulationManager
    monkeypatch.setattr(sm, "initialize_physics", initialize_physics)


def test_priming_recovers_a_scene_that_became_buildable(make, monkeypatch):
    """6.0.1 raises from priming, before step's own retry: clear_scene did not help."""
    adapter, _ = make("newton", [FLOOR, CUBE])
    stage, primed = _latched(monkeypatch, adapter), []
    _priming_raises_while_latched(monkeypatch, stage, primed)
    adapter._ensure_physics_world()
    assert primed == ["primed"] and stage.builds == 1


def test_priming_says_so_when_the_scene_cannot_be_built(make, monkeypatch):
    adapter, _ = make("newton", [FLOOR, CUBE])
    stage = _latched(monkeypatch, adapter, fails=True)
    _priming_raises_while_latched(monkeypatch, stage, [])
    with pytest.raises(RuntimeError, match="Newton could not build"):
        adapter._ensure_physics_world()


def test_any_other_priming_failure_is_raised_unchanged(make, monkeypatch):
    adapter, _ = make("physx", [FLOOR, CUBE])
    _priming_raises_while_latched(monkeypatch, _NewtonStage(), [])
    with pytest.raises(Exception, match="Failed to create simulation view"):
        adapter._ensure_physics_world()
