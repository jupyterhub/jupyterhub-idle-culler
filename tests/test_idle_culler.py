import asyncio
import json
import os
import sys
from datetime import timedelta
from subprocess import check_output
from unittest import mock

import pytest
from tornado.log import app_log

from jupyterhub_idle_culler import IdleCuller, utcnow


async def test_alive(hub_url, hub, admin_request):
    # just test that the hub itself is alive
    info = await admin_request("/info")
    print(info)


async def count_active_users(admin_request):
    users = await admin_request("/users")
    active_users = 0
    for user in users:
        if any(s["ready"] for s in user["servers"].values()):
            active_users += 1
    return active_users


def cull_arbiter_function(inactive, inactive_limit, server):
    return True


async def async_cull_arbiter_function(inactive, inactive_limit, server):
    return False


async def test_cull_idle(cull_idle, start_users, admin_request):
    assert await count_active_users(admin_request) == 0
    await start_users(3)
    assert await count_active_users(admin_request) == 3
    await cull_idle(inactive_limit=300, logger=app_log)
    # no change
    assert await count_active_users(admin_request) == 3

    # time travel into the future, everyone should be culled
    with mock.patch(
        "jupyterhub_idle_culler.utcnow", lambda: utcnow() + timedelta(seconds=600)
    ):
        await cull_idle(inactive_limit=300, logger=app_log)
    assert await count_active_users(admin_request) == 0


async def test_custom_cull_arbiter(cull_idle, start_users, admin_request):
    assert await count_active_users(admin_request) == 0
    await start_users(3)
    assert await count_active_users(admin_request) == 3
    await cull_idle(
        inactive_limit=300, logger=app_log, cull_arbiter=cull_arbiter_function
    )
    # time has not passed but the cull arbiter function returns true
    # so, everyone culled
    assert await count_active_users(admin_request) == 0


async def test_async_custom_cull_arbiter(cull_idle, start_users, admin_request):
    assert await count_active_users(admin_request) == 0
    await start_users(3)
    assert await count_active_users(admin_request) == 3
    # test an async arbiter that just returns false to verify that no changes are made
    await cull_idle(
        inactive_limit=300, logger=app_log, cull_arbiter=async_cull_arbiter_function
    )
    assert await count_active_users(admin_request) == 3


def test_help():
    help_text = check_output([sys.executable, "-m", "jupyterhub_idle_culler", "--help"])
    assert b"--run-once" in help_text


async def test_run_once(hub_url, cull_token, start_users, admin_request):
    await start_users(2)
    command = [
        sys.executable,
        "-m",
        "jupyterhub_idle_culler",
        "--run-once",
        "--timeout=0",
        "--api-page-size=1",
        f"--url={hub_url}/hub/api",
    ]
    env = {**os.environ, "JUPYTERHUB_API_TOKEN": cull_token}
    await asyncio.to_thread(check_output, command, env=env, timeout=30)
    assert await count_active_users(admin_request) == 0
    # An empty user list should also let the process exit.
    await asyncio.to_thread(check_output, command, env=env, timeout=30)


@pytest.mark.parametrize("args", [[], ["--run-once"]])
def test_schedule(monkeypatch, args):
    monkeypatch.setenv("JUPYTERHUB_API_TOKEN", "test-token")
    app = IdleCuller(config_file="", cull_every=60)
    app.parse_command_line(args)
    with (
        mock.patch("jupyterhub_idle_culler.IOLoop") as io_loop,
        mock.patch("jupyterhub_idle_culler.PeriodicCallback") as periodic,
    ):
        app.start()
    loop = io_loop.current.return_value
    if args:
        loop.run_sync.assert_called_once()
        periodic.assert_not_called()
        loop.add_callback.assert_not_called()
        loop.start.assert_not_called()
        return
    loop.run_sync.assert_not_called()
    loop.add_callback.assert_called_once()
    periodic.assert_called_once_with(loop.add_callback.call_args.args[0], 60000)
    periodic.return_value.start.assert_called_once()
    loop.start.assert_called_once()


async def test_run_once_finishes_other_servers_after_error(cull_idle):
    def server(name):
        return {"name": name, "url": "/", "last_activity": utcnow().isoformat()}

    users = [
        {"name": "alice", "servers": {"": server(""), "lab": server("lab")}},
        {"name": "bob", "servers": {"": server("")}},
    ]
    finished = []

    async def fetch(req):
        if req.method == "GET":
            return mock.Mock(body=json.dumps(users).encode())
        if req.url.endswith("/alice/server"):
            raise RuntimeError("stop failed")
        await asyncio.sleep(0)
        finished.append(req.url.split("/users/")[1])
        return mock.Mock(code=204)

    with mock.patch("jupyterhub_idle_culler.AsyncHTTPClient") as client:
        client.return_value.fetch = fetch
        with pytest.raises(RuntimeError, match="stop failed"):
            await cull_idle(inactive_limit=0, logger=app_log, raise_on_error=True)
    assert finished == ["alice/servers/lab", "bob/server"]
