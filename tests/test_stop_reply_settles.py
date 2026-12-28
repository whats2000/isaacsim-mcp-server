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

"""stop_simulation must not reply before the scene is back at its spawn state.

timeline.stop() only queues the stop; PhysX restores the poses on the next app
tick. Measured on 5.1.0, 6.0.1 and 6.2.0: still z=-3.32 when the handler
returns, z=2.0 one frame later, 18/18. timeline.commit() does not change that.
"""

import asyncio
import json
import sys
import types

import pytest


@pytest.fixture
def dispatch(monkeypatch):
    """Dispatch one command and return the ordered events it caused."""
    from isaac_sim_mcp_extension.socket_server import SocketServer

    def _run(cmd_type, response=None, tick_error=None):
        events = []

        class App:
            async def next_update_async(self):
                events.append("tick")
                if tick_error:
                    raise tick_error

        class Client:
            def sendall(self, data):
                events.append(json.loads(data)["status"])

        app_mod = types.ModuleType("omni.kit.app")
        app_mod.get_app = App
        engine = types.ModuleType("omni.kit.async_engine")
        engine.run_coroutine = asyncio.run
        kit = types.ModuleType("omni.kit")
        kit.app, kit.async_engine = app_mod, engine
        omni = types.ModuleType("omni")
        omni.kit = kit
        for name, mod in {
            "omni": omni,
            "omni.kit": kit,
            "omni.kit.app": app_mod,
            "omni.kit.async_engine": engine,
        }.items():
            monkeypatch.setitem(sys.modules, name, mod)

        def handler(command):
            events.append("handler")
            return response or {"status": "success"}

        SocketServer("localhost", 0, handler)._dispatch_command(Client(), {"type": cmd_type})
        return events

    return _run


def test_stop_replies_only_after_a_tick(dispatch):
    assert dispatch("simulation.stop") == ["handler", "tick", "success"]


def test_other_commands_do_not_wait(dispatch):
    assert dispatch("simulation.step") == ["handler", "success"]


def test_a_failed_stop_does_not_wait(dispatch):
    assert dispatch("simulation.stop", {"status": "error", "message": "x"}) == ["handler", "error"]


def test_a_failed_wait_is_reported_not_hidden(dispatch):
    """The scene may not be restored, so replying success would be the original bug."""
    assert dispatch("simulation.stop", tick_error=RuntimeError("no frame")) == ["handler", "tick", "error"]
