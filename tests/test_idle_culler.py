import json
import sys
from datetime import timedelta
from subprocess import check_output
from unittest import mock

import pytest
from tornado.log import app_log

from jupyterhub_idle_culler import utcnow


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


@pytest.mark.parametrize(
    "defaults, named, expected",
    [
        (True, False, ["server"]),
        (False, True, ["servers/lab"]),
        (False, False, []),
        (True, True, ["server", "servers/lab"]),
    ],
)
async def test_max_age_respects_server_selection(cull_idle, defaults, named, expected):
    """Only enabled server types should be stopped when active but over max_age."""
    now = utcnow()
    servers = {
        name: {
            "name": name,
            "url": f"/user/alice/{name}",
            "started": (now - timedelta(hours=2)).isoformat(),
            "last_activity": now.isoformat(),
        }
        for name in ("", "lab")
    }
    users = [{"name": "alice", "servers": servers}]
    stopped = []

    async def fetch(req):
        if req.method == "DELETE":
            stopped.append(req.url.split("/users/alice/")[1])
            return mock.Mock(code=204)
        return mock.Mock(body=json.dumps(users).encode())

    with mock.patch("jupyterhub_idle_culler.AsyncHTTPClient") as client:
        client.return_value.fetch = fetch
        await cull_idle(
            inactive_limit=300,
            max_age=3600,
            logger=app_log,
            cull_default_servers=defaults,
            cull_named_servers=named,
        )
    assert sorted(stopped) == expected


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
    check_output([sys.executable, "-m", "jupyterhub_idle_culler", "--help"])
