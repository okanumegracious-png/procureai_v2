# ProcureAI Google customer sign-in and sign-up

ProcureAI customer authentication uses its existing FastAPI session, tenant membership and workspace onboarding system. Google sign-in is an additional identity provider; it does not replace administrator username/password access or email magic links.

## Create a dedicated OAuth client

Create a new Google Cloud OAuth 2.0 Client ID of type **Web application** specifically for ProcureAI customer authentication. Do not reuse ProcureSignal's OAuth client. Do not reuse the Gmail API sending credentials: Gmail delivery continues to use the separate `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET` and `GMAIL_REFRESH_TOKEN` variables.

For the current ProcureAI Railway production URL, add this exact **Authorised redirect URI** to the new OAuth client:

```
https://procureaiv2-production.up.railway.app/api/auth/google/callback
```

If the production hostname changes, update the Google Cloud Console redirect URI and `PROCUREAI_GOOGLE_REDIRECT_URI` together.

Configure the OAuth consent screen with the app name, support email and privacy-policy / terms links. Request only the OpenID Connect scopes `openid`, `email` and `profile`. Publish the consent screen before inviting customers outside the configured test-user list.

## Railway production variables

Add these to the ProcureAI production service:

- `PROCUREAI_GOOGLE_CLIENT_ID` — the dedicated ProcureAI sign-in client ID.
- `PROCUREAI_GOOGLE_CLIENT_SECRET` — the matching client secret.
- `PROCUREAI_GOOGLE_REDIRECT_URI` — `https://procureaiv2-production.up.railway.app/api/auth/google/callback`.

Keep Gmail delivery credentials under their existing `GMAIL_*` names. Never commit client secrets or paste them into chat. Restart / redeploy the ProcureAI service after updating variables.

## Account behavior

- **Google sign-up** requires the company name and creates a new isolated company database, the first administrator membership and the existing 14-day trial.
- **Google sign-in** only opens an existing workspace whose membership email matches Google's verified email. If the account belongs to multiple workspaces, use the existing email magic-link flow to choose the workspace.
- The Google callback verifies the ID-token audience, issuer, expiry, nonce and verified-email claim. The authorization flow uses one-time state and PKCE.
- Google sign-in does not grant administrator access to an unrelated workspace. Existing role checks, tenant isolation, session cookies and CSRF protection remain authoritative.
- The platform administrator's username/password sign-in remains unchanged.

After deployment, test both a new customer registration and a returning customer sign-in using separate Google accounts. Confirm that each new company has its own workspace and that one customer cannot access another company's records.
