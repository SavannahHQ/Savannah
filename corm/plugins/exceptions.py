class AuthenticationFailed(Exception):
    """A service no longer accepts the sign-in a source was connected with.

    The message is fixed text plus the HTTP status, never a token, a header or the
    service's own answer, so it can be stored and shown to managers.
    """

    def __init__(self, reason="The service refused the sign-in", status_code=None):
        self.reason = reason
        self.status_code = status_code
        super().__init__(self.message)

    @property
    def message(self):
        if self.status_code:
            return f"{self.reason} (HTTP {self.status_code})"
        return self.reason


class AuthCheckInconclusive(Exception):
    """A sign-in check could not tell whether the service accepts the sign-in.

    The reason is fixed text, safe to store and show, like AuthenticationFailed's.
    """

    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)
