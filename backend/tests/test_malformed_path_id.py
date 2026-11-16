"""An id in the path that cannot be an id is a wrong address, not a server fault.

`GET /devices/42` and `GET /racks/42/detail` answered 500: the id is cast to a
UUID by the query, the driver refused the value, and the catch-all turned the
DataError into "Internal Server Error". The fix is one handler for every route,
so these tests pin both halves of it: the caller's mistake becomes a 404, and a
database error that is NOT the caller's mistake stays a 500.
"""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.exc import DBAPIError

from app.main import create_app, malformed_path_id


def _driver_error(message: str) -> DBAPIError:
    return DBAPIError("SELECT 1", {}, Exception(message))


ASYNCPG = ("invalid input for query argument $1: '42' "
           "(invalid UUID '42': length must be between 32..36 characters, got 2)")
POSTGRES = 'invalid input syntax for type uuid: "42"'


def test_the_driver_rejecting_a_path_value_names_the_parameter() -> None:
    assert malformed_path_id(_driver_error(ASYNCPG), {"device_id": "42"}) == "device_id"


def test_the_server_rejecting_a_path_value_names_the_parameter() -> None:
    assert malformed_path_id(_driver_error(POSTGRES), {"rack_id": "42"}) == "rack_id"


def test_a_uuid_error_about_a_value_the_caller_did_not_send_is_ours() -> None:
    # The path is well formed; the bad value came from our own code or data.
    params = {"device_id": "2f9c1b1e-0d1c-4a57-9f55-3c1f1d6f0a11"}
    assert malformed_path_id(_driver_error(ASYNCPG), params) is None


def test_a_database_error_that_is_not_about_a_uuid_is_ours() -> None:
    err = _driver_error("invalid input for query argument $1: '42' (an integer is required)")
    assert malformed_path_id(err, {"device_id": "42"}) is None


def test_an_empty_path_parameter_matches_nothing() -> None:
    assert malformed_path_id(_driver_error(POSTGRES), {"device_id": ""}) is None


def _client() -> TestClient:
    app = create_app()

    @app.get("/_t/things/{thing_id}")
    async def thing(thing_id: str) -> dict:
        raise _driver_error(ASYNCPG.replace("42", thing_id))

    @app.get("/_t/broken/{thing_id}")
    async def broken(thing_id: str) -> dict:
        raise _driver_error("relation \"nope\" does not exist")

    return TestClient(app, raise_server_exceptions=False)


def test_a_malformed_id_is_answered_404_with_the_parameter_named() -> None:
    res = _client().get("/_t/things/42")
    assert res.status_code == 404
    body = res.json()
    assert body["status"] == 404
    assert body["detail"] == "thing_id is not a valid id"
    assert body["instance"] == "/_t/things/42"


def test_any_other_database_error_is_still_a_500() -> None:
    res = _client().get("/_t/broken/42")
    assert res.status_code == 500
    assert res.json()["title"] == "Internal Server Error"
