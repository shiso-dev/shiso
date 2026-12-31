import json
import re
from pathlib import Path

import pytest
from django.test import Client

from base.accounts.models import Grant, Role, User
from base.tests.mfa_helpers import add_totp
from base.tracking import track
from shiso.middleware import CSP

pytestmark = pytest.mark.django_db


@pytest.fixture
def signed_in(client):
    user = User.objects.create_user("web-person", first_name="Sam", last_name="Operator")
    client.force_login(user)
    return client, user


def test_anonymous_deep_link_requires_sign_in(client):
    response = client.get("/environments")
    assert response.status_code == 302
    assert response["Location"] == "/accounts/login/?next=/environments"


def test_shell_has_escaped_start_data_authority_csrf_and_is_not_stored(signed_in):
    client, user = signed_in
    add_totp(user)  # everyone has two-step sign-in, or only the set-up answers
    user.first_name = '</script><script>alert("x")</script>&'
    user.save()
    track(user, None)
    response = client.get("/environments/12")
    assert response.status_code == 200
    # Back after signing out must not bring the page back from memory
    assert response["Cache-Control"] == "no-store"
    html = response.content.decode()
    match = re.search(r'<script id="start-data" type="application/json">(.*?)</script>', html)
    assert match
    raw = match.group(1)
    assert "<script>" not in raw
    data = json.loads(raw)
    assert data["user"] == {
        "id": user.pk,
        "username": user.username,
        "display_name": user.get_full_name(),
        "role_name": "No active role",
    }
    assert data["authority"]["user_id"] == user.pk
    assert "navigation_role" not in data["authority"]
    assert data["navigation"] == client.get("/api/v1/navigation?version=2").json()
    assert data["authority"]["is_administrator"] is False
    assert len(data["csrf_token"]) == 64
    assert "csrftoken" in response.cookies
    assert data["server_time"].endswith("+00:00")


def test_missing_build_is_a_useful_plain_text_503(signed_in, settings):
    settings.TEMPLATES = [
        {"BACKEND": "django.template.backends.django.DjangoTemplates", "DIRS": [], "APP_DIRS": True}
    ]
    add_totp(signed_in[1])
    response = signed_in[0].get("/")
    assert response.status_code == 503
    assert response["Content-Type"].startswith("text/plain")
    assert response.content == b"The web app is not built: run npm run build in web/"


@pytest.mark.parametrize(
    "path,status,content_type",
    [
        ("/api/v1/no-such", 404, "text/html; charset=utf-8"),
        ("/agent/v1/no-such", 400, "application/json"),
    ],
)
def test_api_fallback_keeps_its_original_response(path, status, content_type, settings):
    settings.DEBUG = False
    response = Client().get(path)
    assert (response.status_code, response["Content-Type"]) == (status, content_type)


@pytest.mark.parametrize(
    "path",
    [
        "/accounts/no-such",
        "/static/no-such",
        "/setup/invalid",
        "/invite/invalid",
        "/account-ready-extra",
        "/healthz-extra",
        "/readyz-extra",
    ],
)
def test_reserved_prefixes_are_never_shell_routes(client, path):
    assert client.get(path).status_code == 404


def test_csp_on_shell_and_login(signed_in):
    assert signed_in[0].get("/")["Content-Security-Policy"] == CSP
    assert Client().get("/accounts/login/")["Content-Security-Policy"] == CSP


def test_static_cache_headers_without_collectstatic(client, settings):
    settings.DEBUG = False
    asset = next((Path(__file__).resolve().parents[2] / "web/dist/assets").glob("*.js"))
    response = client.get(f"/static/web/assets/{asset.name}")
    assert response.status_code == 200
    assert response["Cache-Control"] == "public, max-age=31536000, immutable"
    response.close()
    response = client.get("/static/tokens/tokens.css")
    assert response.status_code == 200
    assert "immutable" not in response["Cache-Control"]
    response.close()


@pytest.mark.parametrize(
    "path,content_type",
    [
        ("/favicon.ico", "image/"),
        ("/favicon.svg", "image/svg+xml"),
        ("/apple-touch-icon.png", "image/png"),
        ("/site.webmanifest", "application/manifest+json"),
        ("/icon-192.png", "image/png"),
        ("/shiso-wordmark.svg", "image/svg+xml"),
    ],
)
def test_brand_files_are_served_at_the_root_before_sign_in(path, content_type):
    response = Client().get(path)
    assert response.status_code == 200
    assert response["Content-Type"].startswith(content_type)
    response.close()


def test_administrator_without_mfa_cannot_reach_any_shell_path(signed_in):
    client, user = signed_in
    Grant.objects.create(user=user, role=Role.objects.get(key="administrator"))
    for path in ("/", "/environments/12", "/no/such/page"):
        response = client.get(path)
        assert (response.status_code, response["Location"]) == (302, "/accounts/2fa/totp/activate/")
