from django.http import HttpRequest, HttpResponse

from base.controllers.accounts import SignIn as CoreSignIn
from base.http import route


class SignIn(CoreSignIn):
    @route("accounts/login/", name="account_login")
    def login(self, request: HttpRequest) -> HttpResponse:
        response = super().login(request)
        context = getattr(response, "context_data", None)
        if context is not None:  # the sign-in page, not a redirect after success
            context["signin_extras"] = ["Signed in through the example add-on"]
        return response

    @route("signin-example/status", name="signin-example-status", methods=("GET",))
    def status(self, request: HttpRequest) -> HttpResponse:
        return HttpResponse("example add-on")
