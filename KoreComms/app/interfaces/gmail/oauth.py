# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Gmail OAuth helpers used by the KoreComms WebUI.
#
# Supports the standard OAuth2 authorisation code flow:
#   1. build_consent_url() -- constructs the Google consent screen URL; redirect the user here.
#   2. exchange_code()     -- trades the returned authorisation code for a refresh token.
#
# Related modules:
#   - app/server.py                      -- /connections/{id}/gmail-authorize and /gmail-callback
#   - app/interfaces/gmail/adapter.py    -- uses the stored refresh token for API polling
#   - app/crypto.py                      -- refresh token is stored encrypted in the database
# MARK: FUNCTIONS
# Function inventory:
# - build_auth_url: Builds auth url for this module.
# - exchange_code: Implements the exchange code operation for this module.
# ====================================================================================================
from __future__ import annotations

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
]


def scopes_for(policy: str) -> list[str]:
    if policy == "trash":
        return ["https://www.googleapis.com/auth/gmail.modify"]
    if policy == "permanent":
        return ["https://mail.google.com/"]
    return SCOPES


def build_auth_url(client_id: str, client_secret: str, redirect_uri: str, state: str, policy: str = "keep") -> str:
    """Return a Google OAuth2 consent URL for Gmail access."""
    from google_auth_oauthlib.flow import Flow  # type: ignore[import-untyped]

    flow = Flow.from_client_config(
        {
            "web": {
                "client_id": client_id,
                "client_secret": client_secret,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
            }
        },
        scopes=scopes_for(policy),
        redirect_uri=redirect_uri,
    )
    auth_url, _ = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="false",
        prompt="consent",
        state=state,
    )
    return auth_url


def exchange_code(client_id: str, client_secret: str, redirect_uri: str, code: str, policy: str = "keep") -> str:
    """Exchange an auth code for a refresh token and return it."""
    from google_auth_oauthlib.flow import Flow  # type: ignore[import-untyped]

    flow = Flow.from_client_config(
        {
            "web": {
                "client_id": client_id,
                "client_secret": client_secret,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
            }
        },
        scopes=scopes_for(policy),
        redirect_uri=redirect_uri,
    )
    flow.fetch_token(code=code)
    return flow.credentials.refresh_token or ""