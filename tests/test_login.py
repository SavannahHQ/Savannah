import pytest

from django.urls import reverse
from django.views.debug import SafeExceptionReporterFilter

pytestmark = pytest.mark.django_db


def test_login_form_signs_owner_in(client, acme):
    """Submitting the login form with the right password opens the owner's dashboard."""
    response = client.post(
        reverse("login"),
        {"action": "login", "username": acme.owner.username, "password": acme.password},
        follow=True,
    )

    assert response.wsgi_request.user == acme.owner
    assert response.redirect_chain[-1][0] == reverse(
        "dashboard", kwargs={"community_id": acme.community.pk}
    )
    assert response.status_code == 200


def test_login_form_rejects_wrong_password(client, acme):
    """A wrong password shows the form again and leaves the visitor signed out."""
    response = client.post(
        reverse("login"),
        {
            "action": "login",
            "username": acme.owner.username,
            "password": "not-the-password",
        },
    )

    assert response.status_code == 200
    assert not response.wsgi_request.user.is_authenticated
    assert response.context["login_form"].errors


def test_login_form_rejects_unknown_user(client, acme):
    """An unknown username leaves the visitor signed out."""
    response = client.post(
        reverse("login"),
        {"action": "login", "username": "nobody", "password": acme.password},
    )

    assert not response.wsgi_request.user.is_authenticated


@pytest.mark.parametrize(
    "url, hidden",
    [
        (reverse("login"), ["password", "password1", "password2"]),
        (
            reverse("reset_password", kwargs={"request_key": "unknown"}),
            ["new_password1", "new_password2"],
        ),
        (
            reverse("manager_accept", kwargs={"community_id": 0}),
            ["password", "password1", "password2"],
        ),
        (
            reverse("manager_password", kwargs={"community_id": 0}),
            ["old_password", "new_password1", "new_password2"],
        ),
        (reverse("discourse_auth"), ["auth_secret"]),
    ],
)
def test_secrets_are_left_out_of_error_reports(client, url, hidden):
    """The views that receive passwords and keys have Django hide them in error reports."""
    posted = {name: f"secret-{name}" for name in hidden}

    response = client.post(url, {"action": "login", "username": "ada", **posted})

    reported = SafeExceptionReporterFilter().get_post_parameters(response.wsgi_request)
    for name in hidden:
        assert reported[name] == SafeExceptionReporterFilter.cleansed_substitute
    assert reported["username"] == "ada"
