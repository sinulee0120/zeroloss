"""02 2-12 ``POST /v1/says`` (GAP-302): this PC's Deployer and Agent Desktop have news for the
user; the node takes it to the Controller. It stood only in logs nobody opens (CLAUDE.md:
"모든 예외는 사용자에게 보여준다")."""

from __future__ import annotations

import http.client
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agent.deployer.agent_link import AgentLink, ServiceControl
from core.events.bus import Event
from core.node import Node

NEWS = {"who": "Deployer", "code": "ZL-SYS-005", "level": "warn", "text": "snap: refused"}


@pytest.fixture
def node(tmp_path: Path) -> Iterator[tuple[Node, list[Event]]]:
    n = Node(tmp_path, "agent", host="127.0.0.1", port=0, local_port=0)
    said: list[Event] = []
    n.bus.subscribe(said.append)
    n.local.start()
    yield n, said
    n.local.stop()


def _post(node: Node, params: Any) -> Any:
    conn = http.client.HTTPConnection("127.0.0.1", node.local.port, timeout=5)
    conn.request("POST", "/v1/says", json.dumps({"params": params}))
    out = json.loads(conn.getresponse().read())
    conn.close()
    return out


def test_the_news_goes_to_the_controller_with_the_nodes_own(node: Any) -> None:
    n, said = node
    link = AgentLink(ServiceControl(), 1, local_port=n.local.port)
    over = {"code": "ZL-INFO", "level": "info", "text": "ok", "clears": ["ZL-SYS-005"]}
    assert link.tell({**NEWS, "clears": []}) and link.tell({**NEWS, **over})
    assert [(e.code, e.level, e.text) for e in said] == [
        ("ZL-SYS-005", "warn", "snap: refused"), ("ZL-INFO", "info", "ok")]  # fmt: skip
    assert said[0].data == {"from": "Deployer"} and said[1].data["clears"] == ["ZL-SYS-005"]


def test_it_never_takes_the_nodes_own_warning_away(node: Any) -> None:
    n, said = node
    n._not_awake = "Could not keep this PC awake during the test: refused"
    _post(n, {**NEWS, "code": "ZL-INFO", "level": "info", "clears": ["ZL-SYS-005"]})
    assert (said[-1].code, said[-1].text) == ("ZL-SYS-005", n._not_awake)


@pytest.mark.parametrize("bad", [
    {}, {**NEWS, "code": "x"}, {**NEWS, "level": "loud"}, {**NEWS, "text": " "},
    {**NEWS, "clears": "ZL-SYS-005"},
])  # fmt: skip
def test_only_news_that_can_be_shown(node: Any, bad: dict[str, Any]) -> None:
    n, said = node
    assert _post(n, bad)["error"]["code"] == "ZL-DSC-012" and said == []


def test_a_node_that_does_not_answer_gets_it_later() -> None:
    assert not AgentLink(ServiceControl(), 1).tell(NEWS)  # no local port known
    assert not AgentLink(ServiceControl(), 1, local_port=1).tell(NEWS)
