# Security design: authentication and authorization

This describes how Luminary decides who may do what. It covers v1 (shared
passwords), and Keycloak single sign-on (OIDC), which replaces them when enabled. Code: `api/src/app/auth.py`,
`api/src/app/routers/auth.py`, `web/src/auth.jsx`.

## Goals and non-goals

- Anyone who can reach the app may **browse** (gallery, viewer, search chat) as a
  *guest*, or must sign in first, depending on deployment.
- Only an **admin** can change anything (tags, individuals, groups, trips, homes,
  rotation, delete/purge) or reach the Manage page, including its read-only data and
  every background job (sync, refreshes, cancel).
- Enforced **twice**: the GUI hides what a role may not use, and the API refuses it.
  The API is the authority; the GUI is convenience only.
- Per-user accounts come from Keycloak (below); roles are Keycloak groups. Not done:
  per-photo permissions, an audit log of who did what.
- Unchanged and independent: the photos backend is never written to
  (see CLAUDE.md "Hard invariant"). Authorization does not relax that for anyone.

## Album tokens (remote displays)

`GET /api/remote/album/image` is the one `public` route that is still guarded: the handler
requires `Authorization: Bearer <album token>` (a query-string token is ignored, since URLs
end up in logs). A token belongs to one album, never becomes a `Principal`, and opens nothing
else, so a leaked token can only show random still images from that album. Unknown tokens get
`401`; ten failures a minute get `429` (a throttle separate from login's, so guessing tokens
can't lock the admin out). Tokens are stored in plaintext so an admin can view and edit them;
revoke one by deleting it. Put the API behind TLS: a bearer token is only as private as the
connection.

## Roles

| Role | Can |
|---|---|
| `guest` | Read photos, thumbnails, originals, sidebar trees (individuals, tags, trips, dates, locations), photo details, **chat/search** |
| `editor` | Everything a guest can, plus correcting face tagging: tag/untag a face to an *existing* individual, read an individual's tagged faces and face crops, and the Faces page; and creating, editing and deleting **albums** and adding photos to them (`/albums` writes). No creating/renaming/deleting individuals or groups, nothing else that changes data |
| `admin` | Everything an editor can, plus every other mutation and the Manage page |

**Photo notes** are the one thing a guest can write, and only an SSO guest: add a note, and
edit or delete their own. Anonymous guests and the shared guest password can't be told apart,
so they only read notes. Editors and admins can change any note. The rule is in `notes.py`.

Roles are ordered guest < editor < admin; a policy level means "this role or above".

## Deployment configuration

All of it is environment, read by the API at call time. The browser cannot set or
override any of it.

| Variable | Default | Helm default | Meaning |
|---|---|---|---|
| `LUMINARY_AUTH_MODE` | follows `LUMINARY_AUTH_ENABLED` | `""` (follows it) | `off` (every request is admin: local development), `password` (shared passwords) or `oidc` (Keycloak SSO; the passwords are ignored and not even passed to the pod). An unknown value stops startup. |
| `LUMINARY_AUTH_ENABLED` | `false` | `true` | Older switch, used only when `LUMINARY_AUTH_MODE` is unset: off = `off`, on = `password`. |
| `LUMINARY_GUEST_MODE_ENABLED` | `false` | `true` | On: a visitor with no session is an anonymous guest, no login needed. Off: a session is required for anything. |
| `LUMINARY_GUEST_HOSTS` | empty (all) | `guestHosts` | Comma-separated hostnames, without ports, on which guest mode applies. A request naming any other host must sign in. The name is read from `X-Luminary-Host`, else `X-Forwarded-Host`, else `Host`; every value must be listed. It is only as trustworthy as the edge proxy, which must overwrite `X-Luminary-Host` (a public listener with a fixed value). The OIDC redirect URI uses the same name when `LUMINARY_PUBLIC_URL` is unset. The custom header exists because k3s's Traefik replaces `X-Forwarded-Host`. |
| `LUMINARY_ADMIN_PASSWORD` | none | Secret | The v1 admin credential. Required when auth is on. |
| `LUMINARY_GUEST_PASSWORD` | none | Secret (optional key) | A password that signs in as guest. Optional. |
| `LUMINARY_EDITOR_PASSWORD` | none | Secret (optional key `editorPassword`) | A password that signs in as editor. Optional; must differ from the admin and guest passwords (startup fails otherwise). |
| `LUMINARY_SESSION_SECRET` | none | Secret | HMAC key for session cookies. Required when auth is on. |
| `LUMINARY_SESSION_TTL_HOURS` | `12` | | Session lifetime. |
| `LUMINARY_PUBLIC_URL` | derived | `publicUrl` | The URL users reach the app at, with any path prefix, e.g. `https://evolved.home.glroland.com/luminary`. Builds the OIDC redirect URI. Unset: from `X-Forwarded-Host/-Proto/-Prefix`. |
| `LUMINARY_OIDC_ISSUER` | none | `oidc.issuer` | oidc mode: the realm URL, `https://<host>/sso/realms/<realm>`. Must be `https` (except localhost). Required. |
| `LUMINARY_OIDC_CLIENT_ID` | none | `oidc.clientId` | oidc mode: the Keycloak client id. Required. |
| `LUMINARY_OIDC_CLIENT_SECRET` | none | Secret key `oidcClientSecret` | oidc mode: the client's secret. Required. |
| `LUMINARY_OIDC_SCOPES` | `openid profile` | `oidc.scopes` | Scopes requested. |
| `LUMINARY_OIDC_GROUPS_CLAIM` | `groups` | `oidc.groupsClaim` | ID-token claim listing the user's groups. |
| `LUMINARY_OIDC_ADMIN_GROUP` / `_EDITOR_GROUP` / `_GUEST_GROUP` | `/luminary-admins` / `/luminary-editors` / `/luminary-guests` | `oidc.adminGroup` etc. | Group (exact string in the claim) granting each role. Must all differ. |
| `LUMINARY_SESSION_COOKIE_SECURE` | `auto` | | `true`/`false`/`auto` (Secure when the request arrived over HTTPS, per `X-Forwarded-Proto`). |

Startup **fails** (the pod crash-loops visibly rather than running open) when auth is
on and the session secret is empty or shorter than 16 characters; in `password` mode
when the admin password is empty or the guest/editor/admin passwords collide; in `oidc`
mode when the issuer, client id or client secret is missing, the issuer is not `https`,
or two roles share a group.

### Who gets in

| auth | guest mode | Result |
|---|---|---|
| off | n/a | Everyone is admin. |
| on | on | No session: anonymous guest. Signing in with the admin password: admin. The guest password also works (stays guest). |
| on | off | No session: `401` on everything but the session/login endpoints, and the GUI shows only a login screen. Admin password: admin. Guest password: guest. Anything else: `401`, no session issued. |

In `oidc` mode "admin password" and the others do not exist: `POST /api/auth/login` is `404`
and the sign-in is a Keycloak user, whose role is the highest of their groups. Guest mode
keeps its meaning (on: anonymous visitors browse as guests and may sign in for more; off:
everyone must sign in). A Keycloak user in none of the three groups is refused (`403`
page), not made a guest.

## Sessions

- `POST /api/auth/login {password}` checks the admin password, then the guest password,
  and issues a cookie. `POST /api/auth/logout` clears it. `GET /api/auth/session`
  reports `{auth_enabled, guest_mode, authenticated, role, display_name, methods, signed_in}`
  (`methods`: `["password"]`, `["oidc"]` or `[]`; `signed_in`: a real login, not an anonymous
  guest) and is always public.
- The cookie `luminary_session` is `base64url(json).hmac-sha256` over
  `{sub, role, provider, iat, exp}`, signed with `LUMINARY_SESSION_SECRET`. The role
  is inside the signed payload, so it cannot be changed without the secret. It is
  stateless (no server store), which fits the single-replica deployment.
- Flags: `HttpOnly` (script can't read it), `SameSite=Strict`, `Secure` over HTTPS,
  `Path` = the public mount prefix (`X-Forwarded-Prefix`, e.g. `/luminary`, so it is
  not sent to other apps on the host) or `/`, `Max-Age` = TTL.
- A cookie is used rather than an `Authorization` header because photos, thumbnails
  and video are loaded by `<img>`/`<video>` elements, which can't add headers.
- Revocation: rotate `LUMINARY_SESSION_SECRET` (signs everyone out). Changing a
  password alone does not end existing sessions until they expire.
- Password checks use `hmac.compare_digest` on SHA-256 digests (constant time, no
  length leak) and always evaluate both passwords. Failed logins are throttled
  (10 failures per rolling minute, then `429`), process-wide. This also slows guessing
  but means an attacker can briefly block logins, which is accepted; guests browsing
  anonymously are unaffected.
- Passwords are never logged, never returned, and live only in Secrets/env.

## Enforcement (API)

One table in `auth.py`, `ROUTE_POLICY`, maps every `(method, path)` to a level:

- `public`: `/health`, `/auth/*`
- `user`: any principal, guest included
- `editor`: editor or admin (face tagging: `POST`/`DELETE /faces/{id}/tag`, `GET /individuals/{id}/faces`, `GET /faces/{id}/thumbnail`; and album management: `POST /albums`, `PATCH`/`DELETE /albums/{id}`, `POST /albums/{id}/photos/add|remove`, `GET /albums/{id}/manual-photos`). Album reads are `user`. Albums are a view over existing data and never change tags, individuals or photos, which is why they are open to editors
- `admin`: admin only. This includes album remote-access tokens (`/albums/{id}/tokens`): they are credentials, so even editors can't see or mint them

A single app-level dependency (`enforce_policy`) looks the matched route up in the
table before the handler runs:

- It **fails closed**: a route absent from the table is refused (`403`) even for an
  admin. Adding an endpoint without deciding its policy cannot silently expose it.
- A test enumerates `app.routes` and asserts the table and the app agree exactly, and
  that every non-GET route is `admin` except an explicit allowlist (login, logout, chat, face
  tag/untag).
- `401` means "no valid session"; `403` means "signed in, not allowed".
- A few handlers narrow further inside the route (e.g. `GET /trips?status=dismissed` is
  Manage data, so it needs admin even though the active list is guest-readable).

Read data that only Manage uses (per-individual faces and rejections, face/rejection
thumbnails, homes, dismissed trips, jobs and every job's status, duplicate/tag CSV
exports) is `admin`. The sidebar needs a few reads that used to share endpoints with
Manage; those got guest-safe equivalents (e.g. `GET /individuals/{id}/photos` returns
photo ids only).

### Chat and the LLM

Chat is the one POST guests may use, and it runs tools on the server, so the LLM is
**not** trusted to decide who may do what:

- The principal comes from the session cookie, resolved by the route, and is carried
  on the chat turn. It never comes from the message, history, `search_list` or tool
  arguments, so a prompt cannot raise it.
- Every tool declares a required role in `chat._TOOL_ROLES`. A tool missing from that
  table is refused. The tools offered to the model are filtered to the role, and the
  role is checked again when a call is executed, because a model can name a tool that
  was never offered. A refused call returns "not permitted" text to the model, runs
  nothing, and is logged.
- Today every tool is read-only (searches, list names, list stats, truncate the
  in-memory list, locate an object in the open photo) so all are `guest`. Tools call
  `storage` directly, not the HTTP routes, which is why the check lives in the chat
  layer. A future tool that mutates must be declared `admin`; a test asserts the two
  tables cover the same names.
- With the chat model unconfigured or tools off nothing changes.

## Enforcement (GUI)

`web/src/auth.jsx` loads `GET /api/auth/session` on startup and exposes
`{role, isAdmin, canSignIn, methods, signedIn, login, loginWithSso, logout}`. In `oidc`
mode the login screen and dialog show one "Sign in with SSO" button (a full-page
redirect through the API) instead of the password box, the header shows the user's name,
and "Sign out" goes through the API to end the Keycloak session too.

- Auth off: behaves as admin, no sign-in control shown.
- Guest (and auth on): no Manage link, no sync/refresh control, no tag/face/trip/
  rotate/delete controls, no jobs polling. The view cannot be set to "manage" for a
  non-admin. A header control offers "Sign in" (editors and admins see "Sign out").
- Editor: as a guest, plus face tagging in the viewer and a "Faces" button (header,
  upper right) for the Faces page (remove a face's tag, or open photos with unmatched
  faces to tag them). Nothing there creates, renames, deletes or groups individuals.
  Editors also get the album controls: "Add to album…" in the gallery's right-click
  menu (which, for them, has no tag or trip entries) the Albums page (remove hand-picked photos) and the album header's editor.
- Auth on, guest mode off, not signed in: only the login screen renders.
- A `401` from any call returns the app to the session check/login; a `403` shows
  "admin only".
- These are usability guards only. Nothing relies on them for safety.

## Transport and browser considerations

- `SameSite=Strict` plus same-origin access (nginx proxies `/api/` on the one origin)
  means a cross-site page can neither send the cookie nor read responses. CSRF tokens
  are therefore not used. CORS credentials are allowed only when `LUMINARY_CORS_ORIGINS`
  names explicit origins, never with `*`.
- TLS terminates at the OpenShift route. Over HTTP (local dev) the cookie is not
  `Secure`.
- Responses to authentication failures are uniform (`Invalid password`), without
  saying which password was close.

## Threats considered

| Threat | Mitigation |
|---|---|
| Guest calls a mutating endpoint directly | Route policy, fail closed |
| New endpoint shipped unprotected | Fail-closed table plus coverage test |
| Cookie forged or role edited | HMAC with a secret the client never sees |
| Prompt injection makes chat "edit" something | Tools are read-only and role-checked server-side; role not model-controlled |
| Password guessing | Throttle, constant-time compare, long deployer-chosen secret |
| Credentials leak via logs/images | Only in Secrets/env, never logged; `HttpOnly` cookie |
| CSRF | `SameSite=Strict`, no wildcard credentialed CORS |
| Misconfigured open deployment | Startup refuses empty password or secret when auth is on |

Known v1 limits: shared passwords (no individual identity), stateless sessions can't
be revoked individually, and the login throttle is per process (the app is single
replica anyway).

## Single sign-on (Keycloak / OIDC)

`LUMINARY_AUTH_MODE=oidc`. Code: `api/src/app/oidc.py`, the `/api/auth/oidc/*` routes in
`routers/auth.py`. The rest of the system still only knows
`Principal(subject, display_name, role, provider)`; OIDC just produces one with
`provider: "oidc"` and the same signed session cookie, so route policy, chat tool roles
and the GUI's role checks are unchanged.

### Flow

1. `GET /api/auth/oidc/login?return_to=/path` makes `state`, `nonce` and a PKCE verifier,
   seals them with the return path into a 10-minute signed cookie (`luminary_oidc`,
   `HttpOnly`, `SameSite=Lax` because the callback is a cross-site redirect from the IdP),
   and redirects to Keycloak's authorization endpoint (found via discovery).
2. `GET /api/auth/oidc/callback` checks `state` against that cookie, exchanges the code
   (with the client secret and the PKCE verifier), then validates the ID token: signature
   against the realm's JWKS (RS/ES/PS algorithms only), `iss`, `aud` (and `azp` when there
   are several audiences), `exp`/`iat`, and `nonce`. The user's groups claim is mapped to
   the highest role it grants; none = `403`. It then sets the session cookie and redirects
   to `return_to`.
3. `GET /api/auth/oidc/logout` clears the session and redirects to Keycloak's end-session
   endpoint (client id + post-logout redirect only; no `id_token_hint` is kept).

**Changing a password**: the header's "Change password" (signed-in SSO users only) goes to
`GET /api/auth/oidc/change-password`, the login flow plus `kc_action=UPDATE_PASSWORD`, so
Keycloak shows its own form and Luminary never sees a password. The callback adds
`?password=updated|failed` to `return_to` from `kc_action_status` (nothing when cancelled).
It needs the realm's *Update Password* required action enabled (Authentication, Required
actions; on by default). Accounts whose password lives elsewhere (read-only LDAP, an
outside identity provider) must change it there. The iOS app has no such control.

`return_to` must be a local absolute path (no scheme, host, `//` or backslash), else the
app's home page is used, so the login route is not an open redirect. The redirect URI is
`<public url>/api/auth/oidc/callback`, with the public URL from `LUMINARY_PUBLIC_URL` or the
forwarded headers (a malformed forwarded host is refused). Tokens never reach the browser;
no refresh token is used. A role change in Keycloak takes effect at the next sign-in or when
the cookie expires (`LUMINARY_SESSION_TTL_HOURS`); to cut someone off sooner rotate
`LUMINARY_SESSION_SECRET` (signs everyone out).

### Keycloak setup (do this once, in the realm)

1. **Groups**: create `luminary-admins`, `luminary-editors`, `luminary-guests` (top level,
   so the claim values are `/luminary-admins` etc.; change the `*_GROUP` settings if you
   nest them) and add users to them.
2. **Client** (Clients, Create): type OpenID Connect, client id e.g. `luminary`.
   *Client authentication* **on** (confidential), *Standard flow* **on**, direct access
   grants/implicit/service accounts **off**.
   - Valid redirect URIs: `https://evolved.home.glroland.com/luminary/api/auth/oidc/callback`
     (add `http://localhost:5173/api/auth/oidc/callback` for local dev against Keycloak).
   - Valid post logout redirect URIs: `https://evolved.home.glroland.com/luminary/`
   - Web origins: leave empty (the browser never calls Keycloak with this client).
   - Credentials tab: copy the client secret into `deploy/create-secrets.sh`.
   - Advanced: *Proof Key for Code Exchange method* = `S256` (the app always sends it).
3. **Groups claim**: Client scopes, `luminary-dedicated`, Add mapper, *Group Membership*:
   token claim name `groups`, **Full group path on**, **Add to ID token on**. (The app reads
   the ID token, not the access token or userinfo.)
4. Helm: `api.env.auth.mode=oidc`, `api.env.auth.oidc.issuer=https://evolved.home.glroland.com/sso/realms/<realm>`,
   `api.env.auth.oidc.clientId=luminary`, and `publicUrl` (set in `values-k3s.yaml`).
   `helm template` fails, naming the missing value, if the issuer or client id is empty.

### Local development without Keycloak

Leave `LUMINARY_AUTH_MODE` unset or use `off` (every request is admin) or `password` with
`LUMINARY_ADMIN_PASSWORD`/`LUMINARY_SESSION_SECRET` (see the README). The Makefile's
`run-api` passes through whatever `LUMINARY_*` variables you set.
