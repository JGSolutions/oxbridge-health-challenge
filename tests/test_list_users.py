from app.main import app


def test_openapi_does_not_publish_generic_users_routes():
    assert "/users" not in app.openapi()["paths"]
    assert "/users/{user_id}" not in app.openapi()["paths"]
