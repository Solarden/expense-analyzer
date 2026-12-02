"""Guard: a state-changing request from another origin is refused before it reaches a route.

SameSite=Lax lets a POST from a sibling subdomain carry the session cookie, so the Origin
check is what stops a page on such a host from posting into the app.
"""

import pytest
from fastapi import status
from fastapi.testclient import TestClient

from expense_analyzer.main import SECURITY_HEADERS

OWN = "http://testserver"
OTHER = "https://sibling.example.com"


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": OWN},
        {"Origin": OWN.upper()},
        {"Referer": f"{OWN}/dashboard"},
        {},
    ],
    ids=["own-origin", "own-origin-upper-case", "own-referer", "no-origin-no-referer"],
)
def test_a_same_origin_or_non_browser_post_goes_through(
    client: TestClient, headers: dict[str, str]
) -> None:
    response = client.post("/logout", headers=headers, follow_redirects=False)

    assert response.status_code == status.HTTP_303_SEE_OTHER


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": OTHER},
        {"Origin": "null"},
        {"Origin": "http://testserver:8443"},
        {"Referer": f"{OTHER}/page"},
        {"Origin": OTHER, "Referer": f"{OWN}/dashboard"},
    ],
    ids=["other-origin", "opaque-origin", "other-port", "other-referer", "origin-wins"],
)
@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_a_cross_origin_write_is_refused(
    client: TestClient, method: str, headers: dict[str, str]
) -> None:
    response = client.request(method, "/logout", headers=headers, follow_redirects=False)

    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert {name: response.headers.get(name) for name in SECURITY_HEADERS} == SECURITY_HEADERS


def test_a_cross_origin_read_is_not_refused(client: TestClient) -> None:
    response = client.get("/login", headers={"Origin": OTHER})

    assert response.status_code == status.HTTP_200_OK
