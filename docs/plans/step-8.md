# Step 8: screens

Too big for one step, so it is two, each with its own branch and merge:

- **8a, reading:** sign-in, permissions, the audit log, the issue list and the issue page. Branch `step-8a-screens-read`, from `main` once step 7 is merged.
- **8b, changing:** resolve and ignore, apps, keys, alert rules, alert history and the audit viewer. Branch `step-8b-screens-change`, from `main` once 8a is merged.

I'll check the branch and HEAD before each commit. Tests come first in every phase (RED, then GREEN), with one commit per phase and each phase under 20 minutes. If a phase runs over, I commit the part that passes and split the rest. Nothing is pushed. **After each phase I stop with a 3-line summary (what was built, test count, anything open) and wait for you.**

I planned this myself, without subagents. I checked it against `CLAUDE.md`, `docs/build-plan.md`, `docs/design/system-design.md` (sections 1 to 5, 7 and 9), the step 3 to 7 plans, `docs/decisions/team-questions.md`, the READMEs in `contract/` and `tracker/`, and the code in `tracker/`. I also read the Omni Sentry App's sign-in, templates and styles, and changed nothing there. I tested the screens role's grants on a throwaway Postgres 18.7; findings marked **(tested)** come from that.

## 1. Context

Reports are stored, counted and alerted on, but nobody can see them without a database login. Apps and keys can only be made from code. Step 8 adds the web pages.

When this step is done:

- staff sign in through Identity, and there is no other way in;
- every page and action is refused unless a role allows it;
- nothing is shown and nothing changes unless its audit row is stored;
- text from a report is always shown as plain text;
- no report text reaches a URL, a log or the browser's cache;
- the pages work with a keyboard and a screen reader (WCAG 2.2 AA);
- coverage stays at 80% or more.

## 2. What the code changes about the design

| # | Found | Effect here |
|---|---|---|
| F1 | **`errors.keys.create_key` can't run as the screens role (tested).** It uses the ORM's `create`, which names columns screens may not write, such as `created_at`. The same goes for creating an app, a rule or an audit row. | Every write is parameterised raw SQL on the granted columns, as in the receiver. `create_key` is rewritten that way (8b, phase 3a). |
| F2 | Reading `AppKey` through the ORM is refused unless `key_hash` is deferred (tested). | Key queries name their columns. |
| F3 | An audit row needs an actor, or the trigger refuses it. A failed sign-in has none. | A fixed actor, `anonymous`, for sign-in failures only (section 5.4). |
| F4 | `audit_log` has no column for *what* changed, and after `secure_database` only the admin can add one. A rule keeps only its latest values. | A rule change writes its new numbers into the `action` text, in a fixed format, and an app change its on/off value (D7). |
| F5 | Resolving stores who and when, but a regression clears both. `alert_rules` has `updated_at`; `issues` and `apps` have no version column. | The checks for two people editing at once compare the values each person saw (section 5.7). |
| F6 | "Who" columns hold the Identity subject, an opaque ID. There is no user table. | Names come from the newest audit row with that subject. No user table is added. |
| F7 | Screens can't delete a rule (tested), and step 6 lets an app's own rule replace the general one even when disabled. | An app's own rule is permanent: it can be turned off, but the app never goes back to the general rule. The page says so before one is added. |
| F8 | `alert_log` doesn't record *why* an alert was suppressed. Since step 6's D6, one more reason is possible: a regression whose issue was announced as new at or after its return. | The page lists the possible reasons and doesn't guess. |
| F9 | **Nobody can delete a report on purpose.** Only cleanup can, when it expires. | If a patient's name shows up in a report, the screens can't remove it. That needs a written process, run by an admin (section 8). |
| F10 | `gunicorn.conf.py` is tuned for the receiver: 1,024-byte request lines and 2,048-byte headers. | Too small for a sign-in callback or a browser's cookies. The screens get their own file, sharing its log filter through a module of its own (5.9). |
| F11 | Django's session table holds live session IDs in plain form. The readonly role "reads everything". | Only screens gets access to that table, not readonly. This is **the first change to the privilege map since step 3**. |
| F12 | The system design calls Identity's protocol unknown. **The Omni Sentry App already signs in with OpenID Connect** (authorization code with PKCE and a client secret) and reads a `tier` claim with values `super_admin`, `admin`, `manager` and `member`. | The adapter is OIDC. IT still has to confirm it for this app. |
| F13 | That app's development login is one environment variable, allowed only when `DEBUG` is on, which is another environment variable. | Too weak here. This plan has no login bypass at all (D5). |
| F14 | The design wants a 15-minute idle limit, but Identity may sign the same person straight back in without asking for anything. | The limit may protect less than it seems. Raised with IT and compliance. |

## 3. Decisions I need from you

**All accepted on 2026-12-22**, with review changes to 5.1, 5.3, 5.4, 5.7 and section 8. The second review's changes are in too. Three of them changed accepted text, and you approved each: the session warning is a dialog that takes focus (5.6), app changes store their on/off value in `action` (D7), and a person with no role is recorded under their own name (5.4).

| # | Decision | Recommendation |
|---|---|---|
| D1 | **Where the screens live** | **This repo, as their own ECS service.** System design section 1 proposes one codebase with two entry points, section 7 lists the screens as a service, and step 3's D3 already accepted "step 8 adds the screens". Only the *receiver's* placement is still open with the team. The Sentry App also fits badly: it has no database, uses HTMX and carries the Sentry SDK. It can link to these pages later. |
| D2 | **Split** | 8a and 8b, as above. After 8a, staff can sign in and read. |
| D3 | **Code layout** | One new Django app, `tracker/screens/`, with no models. `guard.py` (permission and audit), `roles.py`, `identity.py` (the adapter), `sessions.py`, `queries.py` (reads), `store.py` (every write), `views/`, `templates/`, `static/`. Entry point: `config/settings/screens.py`, `config/urls_screens.py`, `config/wsgi_screens.py`, `gunicorn_screens.py`. |
| D4 | **Order of work** | The design says sign-in is built last in step 8, because Identity was unknown. I build it last in **8a**, so that 8a is usable. Until then, tests create sessions directly. |
| D5 | **Development login** | **No bypass in the tracker.** To sign in locally, you run a small fake Identity server from `dev/`, outside `tracker/` and outside the image. Its page has one button per role. The tracker uses the same OIDC code everywhere (section 5.2). |
| D6 | **Roles** | From Identity's claim, through a required setting, `SCREENS_ROLE_MAP`. Nothing is stored in the tracker, so there is no role page. With no map, the service refuses to start. |
| D7 | **Audit detail for rules** | `action` holds a fixed code, then the new numbers: `rule.update enabled=false multiplier=5.00 min=20 cooldown=6`. An app change does the same: `app.update active=false name=same`, or `name=changed`, never the typed name. All of it is chosen by staff, never report data. The alternative is an admin-run change to add a column. |
| D8 | **Who sees alert history** | Viewer, Developer and Admin. The design puts it with the rules, for Admin only, but a developer needs to know an alert didn't arrive. Rules stay Admin only. |
| D9 | **JavaScript** | One small file of our own, which warns before a session ends (WCAG 2.2.1 needs a warning) and copies a new key. Everything else works without it. |
| D10 | **Look** | One dark theme with the Sentry App's colours, corrected where they fail contrast (section 5.6). |
| D11 | **Apps** | Admins can add an app, change its display name and turn it off. The design doesn't list this, but keys need an app and the grants already exist. An app's name can never change. |
| D12 | **Connections** | 2 workers × 2 threads, with no persistent connections: at most 4 per task, not the 8 that step 6 assumed (section 5.9). |
| D13 | **New pins** | Runtime: `PyJWT[crypto]` and `requests` for sign-in, and `whitenoise` for static files; the Sentry App uses all three. Development: `playwright` and an axe-core wrapper for the browser checks. Exact versions are checked when installing. |
| D14 | **New migration and grants** | Django's session table, with read, insert, update and delete for screens only. Approving this approves the grant. |

## 4. Open questions, and how the code stays neutral

None block building. The first six block opening the screens in production.

| Question | Who | How step 8 handles it |
|---|---|---|
| Register this app with Identity: client, callback and sign-out addresses, for staging and production | IT | `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`. Any missing: no start |
| Which tiers get which role? There is no tier for "developer" or "auditor" | Team, compliance | `SCREENS_ROLE_MAP`. My suggestion: `super_admin` → Admin and Auditor, `admin` → Developer. `OIDC_ROLE_CLAIM` picks another claim if Identity can send groups |
| Are `sub` (stable, never reused) and `name` always sent? Does `tier` need the `email` scope? | IT | We ask for `openid profile` only. A missing name falls back to the subject. A missing subject is refused |
| After the idle limit, must the person type their password again? Is MFA enforced? | Compliance, IT | `OIDC_MAX_AGE_SECONDS`, empty by default. If set, it is sent and the token's `auth_time` is checked |
| Someone loses access at Identity: how fast must they lose it here? | Compliance | At most 8 hours, the session maximum. Faster needs a sign-out call from Identity |
| **A patient's name is found in a report: who is told, and who removes it?** (F9) | Compliance | The page says to tell the compliance owner. Step 9 writes the removal process (section 8). There is no delete button |
| Session limits | Compliance | `SCREENS_IDLE_MINUTES` (15, from 5 to 30) and `SCREENS_SESSION_HOURS` (8, from 1 to 12) |
| Client IP in the audit log | Compliance | Left empty. The value must come from a trusted proxy header, which step 10 defines |
| Internal network only, or public behind Identity | IT | No code depends on it. I recommend internal |

## 5. Design

### 5.1 Pages and permissions

| Permission | Viewer | Developer | Admin | Auditor |
|---|---|---|---|---|
| `issues.view` | yes | yes | yes | yes |
| `apps.view`, `alerts.view` | yes | yes | yes | |
| `issues.change` | | yes | yes | |
| `apps.manage` (apps and keys), `rules.manage` | | | yes | |
| `audit.view` | | | | yes |

A person with two roles has both sets. Admins don't see the audit log unless they are also Auditors, as designed.

| Page | Address | Permission | Purpose and contents | Actions |
|---|---|---|---|---|
| Issue list | `/issues/` | `issues.view` | What is broken now. Filters: app, environment, status, last seen. Default: production, unresolved, 7 days | Open |
| Issue | `/issues/<id>/` | `issues.view` | One error: facts, hourly chart, its alerts, recent events with frames | Resolve, ignore, reopen (`issues.change`) |
| Apps | `/apps/` | `apps.view` | Every app, its unresolved count and its last report | Add (`apps.manage`) |
| App | `/apps/<id>/` | `apps.view` | Issue totals, the three counters and what each means, keys by prefix | Edit, add key, revoke (`apps.manage`) |
| New key | `/apps/<id>/keys/new/` | `apps.manage` | Choose the environment, then see the key once | Create |
| Revoke key | `/keys/<id>/revoke/` | `apps.manage` | What will stop, and whether another key is live | Revoke |
| Alerts | `/alerts/` | `alerts.view` | What was sent, held back or failed | Open the issue |
| Alert rules | `/alerts/rules/`, `/alerts/rules/<id>/`, `/alerts/rules/new/` | `rules.manage` | Each rule and where it applies | Edit, turn on or off, add one for an app |
| Audit log | `/audit/` | `audit.view` | Who saw or changed what | Search |

`/` redirects to the issue list. `/sign-in/`, its callback, `/signed-out/` and `/healthz` need no permission. `/sign-out/` and `/session/extend/` need only a session. `/session/left/` gives the seconds left (5.6). It needs no permission, and without a session cookie it answers 0 without reading the database.

**An ID in an address has no leading zero.** `/issues/000123/` is an unknown address, so a view of issue 123 is always recorded, and found, as `123`.

**States**

| Page | Empty | Error or partial |
|---|---|---|
| Issue list | "No issues match these filters", with a link to clear them. With no apps at all: "No app is set up yet" | Unknown filter value: the default is used, with a note. The bad value isn't repeated |
| Issue | "No stored events. They were deleted after the retention period. The count still includes them" | Hourly counts behind: "Counts are behind. Some recent reports aren't in this chart yet". Check too slow: "Couldn't check whether these counts are complete" (section 5.10). Issue gone: 404, "This issue isn't here. Old issues are deleted after the retention period" |
| Apps, App | "No apps yet"; "No keys yet, so this app can't report" | A counter above 0 says what to check |
| New key, Revoke key | Not applicable | "A key was added since you opened this page"; "Already revoked by … at …" |
| Alerts | "No alerts match" | Oldest waiting alert over 10 minutes old: "An alert has been waiting since 10:31" at the top. Others may still be going out |
| Alert rules | "No rules, so no alerts are raised" | Each bad field has its own message, with the allowed range (5.7); what was typed is kept |
| Audit log | "Nothing matches in this period" | Search too slow: "Choose a shorter period" |

On every page:

- **No permission:** 403, "You don't have access to this page", with the person's role and a link back to what they can see. It doesn't say whether the item exists. Buttons a person can't use aren't shown, but the server decides.
- **Not signed in, opening a page:** redirect to sign-in, then back to the page they wanted.
- **Not signed in, sending a form** (no session, or an expired one): never a redirect, because `form-action 'self'` can block one that ends at Identity. The answer is a plain 403 page, "You've been signed out. Nothing was saved", with a sign-in link. It repeats nothing that was typed.
- **Database or audit log unavailable:** 503, "Nothing was shown or changed", with the request ID. This page is fixed text and needs no database.
- **Loading** doesn't apply: pages arrive complete. They never refresh themselves, which would keep an abandoned session alive.

**Issue list**

```
Omni Error Tracker   Issues  Apps  Alerts                   Sample User (Developer)  [Sign out]
-----------------------------------------------------------------------------------------------
Issues
App [All     v]  Environment [production v]  Status [Unresolved v]  Last seen [7 days v] [Apply]

Error                              App          Last 24 h   All time*   First seen   Last seen
records.lookup.RecordNotFound      sample-app          42       1,204   12 Dec       5 min ago
  ! Unresolved, came back 20 Dec
ValueError                         sample-app           0           3   21 Dec       1 day ago
  ! Unresolved

* Every report ever counted, including ones deleted since.                          [Next 50 >]
```

**Issue**

```
< Issues
records.lookup.RecordNotFound                            [Resolve]  [Ignore]
! Unresolved, came back 20 Dec 2026 14:02 UTC

App sample-app      First seen 12 Dec 2026 09:14 UTC      All-time count 1,204
Env production      Last seen  22 Dec 2026 10:31 UTC      (includes deleted reports)

Reports per hour, last 7 days                                      > Show as a table
  [bar chart]

Alerts: New issue, sent 12 Dec 09:15.  Came back, may have been sent 20 Dec 14:03.

(i) Names inside code can't be removed automatically. If you see patient information here,
    don't copy it. Tell the compliance owner and give them this page's address.

Recent events
v 22 Dec 10:31:07 UTC   /patients/<id>/   Scrubbed on arrival
    records/lookup.py          find_record    line 88     app code
    records/views.py           detail         line 41     app code
      > 14 library frames
> 22 Dec 10:12:55 UTC   /patients/<id>/                                     [Older 10 >]
```

**App**

```
Sample app (sample-app)   On                                                    [Edit]
Unresolved 4    Resolved 31    Ignored 2     Last report: production 5 min ago

Reports scrubbed on arrival   3    A catcher is leaking or out of date. Check its version.
Reports refused as invalid    0
Reports for the wrong app     0

Keys                                                                            [Add key]
oek_Ab3dE9xQ...   production   Live       added 12 Dec by Sample User           [Revoke]
oek_7hYw2LmN...   production   Revoked 20 Dec by Sample User
```

### 5.2 Sign-in

**One adapter.** `identity.py` has three functions, and nothing else knows about OIDC: `start()` gives the address to send the person to and the values to remember; `finish()` turns the callback into a person (subject, name, claim values) or a failure; `sign_out_url()` gives Identity's own sign-out page.

1. `/sign-in/` creates a state, a nonce and a PKCE verifier, and keeps them with the wanted page in a signed cookie for 10 minutes. **Each attempt has its own cookie, named after its state**, so two alert links opened while signed out both work. Only the newest 5 are kept, so they can't outgrow the header limit. The cookie follows the session cookie's rule (5.3), `__Host-` included, so another Omni site can't plant one. **An anonymous visitor writes nothing to the database.**
2. Identity sends the person back. The state is checked, the code is swapped for a token, and the token's signature, issuer, audience, expiry and nonce are checked. The accepted algorithms are a fixed list. A subject over 255 characters is refused; a longer name is cut to 255, so its audit row always fits. Calls to Identity, the one for its keys included, follow no redirects, time out after 5 seconds to connect and 10 to read, and **never run inside a database transaction**. We fetch the keys with `requests`, not PyJWT's own key client, which as far as I know follows redirects and has a single timeout. *To be confirmed when installing `PyJWT` and `requests`.*
3. The claim is mapped to roles. With none, sign-in is refused and no session is made. The token was verified, so the row names that person, with role `none`.
4. The session, with its CSRF secret, and its audit row are stored in one transaction, with a new session ID.
5. The person goes to the page they wanted. It must be a path of ours that accepts GET. Its query is dropped.

The callback address is built from `SCREENS_BASE_URL`, never from the `Host` header.

**Behind a load balancer.** If TLS ends before gunicorn, Django sees plain HTTP and would refuse every form, because the browser's `Origin` says `https://`. So `CSRF_TRUSTED_ORIGINS` and `ALLOWED_HOSTS` both come from `SCREENS_BASE_URL`, and nothing depends on a forwarded header. Forms then work wherever TLS ends.

**Sign-out** is a POST that deletes the session and shows a page of ours, with a link to Identity's sign-out. It can't redirect straight there: the browser's `form-action` rule would block it.

**The development login can't be turned on in staging or production,** because there is nothing to turn on:

| Barrier | Test |
|---|---|
| The tracker has no code that signs in without a verified token | Only the callback may call `start_session`, and only `sessions.py` may write a session; a test searches the source for others, direct writes to the session or its table included |
| The fake Identity server lives in `dev/` and isn't in the image | A test reads what the Dockerfile copies; the end-to-end test looks inside the built image |
| `OIDC_ISSUER` must be HTTPS, unless it, `SCREENS_BASE_URL` **and** the database are all on loopback | Settings tests for every mix. The real image is started with a loopback issuer and must exit |
| `DEBUG` is fixed to false in code | Every settings module in the image is started with `DEBUG`, `DJANGO_DEBUG` and `DEV_LOGIN` all true; a page still redirects to sign-in |

Whoever can change production's settings could still point it at another HTTPS issuer. That is control of the deployment, which step 10 limits.

### 5.3 Sessions

- Stored in the database. They hold the subject, name, claim values, start time and last activity. No tokens are kept.
- Cookie: `HttpOnly`, `Secure`, `SameSite=Lax` and no domain, so other Omni sites never receive it. Off loopback, its name starts `__Host-`, so they can't plant one either. `Lax`, because the link in an alert email must work for someone already signed in.
- Both limits are checked on the server. Activity is written at most once a minute, except by "Stay signed in", which always writes it.
- Roles are worked out on every request from the stored claim, so a new `SCREENS_ROLE_MAP` applies at once.
- An expired session is refused at once, but its row stays for 24 hours, so that a person coming back can be recorded (5.4). Each sign-in deletes the rows older than that. No job is needed, and the cleanup role gets nothing new.
- So our own two limits decide what is expired. `sessions.py` works out Django's expiry date from the start time: the 8-hour maximum plus 24 hours, because Django won't load a session past it. It never moves. The cookie is a browser-session cookie with no expiry date, through Django's own setting, because a fixed expiry set on the session would give the cookie one too. The browser therefore still sends it after our limits.
- The CSRF secret lives in the session and is made with it at sign-in, so there is no second cookie, and two first pages can't make two secrets. **A page without a session holds no CSRF token.**

**Only `sessions.py` writes the session table**, always in the same transaction as the request's audit row, if it has one. It keeps Django's table and format, but our own middleware takes the place of Django's, which saves the session after the view, outside that transaction. The cookie is set or cleared only after the commit.

- **The activity time is written last, just before the commit,** so a slow page never holds the session's row while it is built. It is a plain `UPDATE ... WHERE session_key = %s`. If the session was deleted meanwhile, by a sign-out in another tab, it changes no row. That isn't an error: the page or change goes ahead, and the next request is asked to sign in.
- An expired session is removed with `DELETE ... WHERE session_key = %s`. The `auth.expired` row is written only if that deleted a row.

### 5.4 The guard and the audit log

Every page goes through one guard, which takes its permission and its audit action when the address is declared.

1. Find the person from the session. None, or expired: a GET goes to sign-in, and a POST gets the "signed out" page (5.1). **This is a middleware placed before Django's CSRF one**, because that one runs before any view, and its secret went with the session; otherwise the person would see a CSRF error instead. Pages that need no session skip this step, and so does `/session/left/`. A bad CSRF token goes to our own failure page, which writes the `denied` row, or gives 503 if it can't.
2. Open one transaction, with `atomic(durable=True)`, so it can't be nested in another by mistake. Check that the database role is screens. Set the audit actor.
3. Check the permission. If refused, write a `denied` row, commit and answer 403.
4. Write the audit row, read the data, **build the whole page**, write the activity time (5.3), and commit. Only then is anything sent.

A change does the same, with the change and its row in one transaction, and then redirects to the page. The page is built afterwards, so an issue's lock is held only for a moment. That matters, because the receiver waits for the same lock.

**If the audit write fails, or the commit does, the transaction rolls back and the answer is 503. Nothing is shown and nothing changes.** At sign-in, that means no session.

**A caught database error mustn't lose the audit row.** After any failed statement, Postgres turns the whole transaction's `COMMIT` into a rollback without an error. So:

- a statement whose error we catch runs in its own nested `transaction.atomic()`, a savepoint: the audit search, the "counts are behind" check, and adding an app or a rule that may be a duplicate;
- just before the commit, the guard checks that the connection isn't in a failed transaction. If it is, the answer is 503.

Middleware refuses any view that didn't come through the guard, so a forgotten check gives an error, not an open page.

| Recorded | `action` | `object_type`, `object_id` |
|---|---|---|
| Each page | `issue.list`, `issue.view`, `app.list`, `app.view`, `alert.list`, `rule.list`, `rule.view`, `key.create_form`, `key.revoke_form`, `audit.view` | The item's ID. For the issue list, its filters: `app=3 env=production status=unresolved` |
| Each change | `issue.resolve`, `issue.ignore`, `issue.reopen`, `app.create`, `app.update …`, `key.create`, `key.revoke`, `rule.create …`, `rule.update …` | The item's ID |
| Audit search, each page of it | `audit.search` | Which fields were searched, never what was typed |
| Sign-in and out | `auth.sign_in`, `auth.sign_out`, `auth.expired` | None |
| Refusals | The same action, with outcome `denied` | The ID asked for |
| An item that doesn't exist | `issue.missing` and so on | The ID asked for, or `out-of-range` |

- **One row per request.** A form with errors, or a change refused because someone else got there first, only shows the page again, so it is recorded as a view.
- **IDs too large for the database** (over 9,223,372,036,854,775,807) are items that don't exist: 404, never 503. The guard checks the digits as text, before any number or query is made from them. The row, `denied` ones included, says `out-of-range` instead of the number, so it always fits its 100 characters. In a filter or paging link, such an ID is an unknown value and the default is used. In a form it is an error or a mismatch. A wanted page with such an ID isn't kept for after sign-in.
- **Failed sign-ins.** Until the token is verified, the actor is `anonymous` ("Not signed in", role `none`), and the adapter refuses a real subject with that name. **Once it is verified, the actor is that person**, with role `none` if they have no role. Only a callback with a valid sign-in cookie is recorded. A plain visit without a session is a redirect, not a refusal, and isn't recorded.
- **The cookie doesn't stop a determined stranger.** Anyone can open `/sign-in/`, get a valid one and replay the callback with it for 10 minutes. Each try adds a row that is kept for 6 years, and a made-up code makes us call Identity, which can hold one of only 8 threads for up to 15 seconds. The design wants failed sign-ins recorded, so the answer is a per-IP limit on `/sign-in/` **and the callback**, in place before the screens open (step 10).
- **Expired sessions.** `auth.expired` means "someone used a session after it ended". It is recorded, as `denied` and with that person as the actor, for the first request within 24 hours of the 8-hour maximum, whichever limit was passed. That request deletes the session, and only the one that deletes it writes the row, so two tabs give one row. **An abandoned tab isn't use:** neither `/session/left/` nor `/signed-out/` deletes a session or writes this row. **A session nobody comes back to gets no row** when a later sign-in deletes it: nobody did anything, and a row would carry the time of the deletion, not of the expiry. The person's last recorded action is already in the log.
- **Not recorded:** expired sessions deleted at sign-in, `/healthz`, static files, starting a sign-in, "stay signed in", the "seconds left" address, unknown addresses, and wrong methods (405).

### 5.5 Untrusted text and patient data

**Showing text.** Django escapes everything. `safe`, `mark_safe`, `autoescape off`, `format_html`, inline styles and inline scripts are banned, and a test searches for them. Report text (error type, task, route and frames) appears only between tags, never in an attribute, a link, an ID or a page title. Values that staff typed, times and statuses may also appear in form fields, escaped. Browsers keep titles in their history, so a title is "Issue 123", or "Issue resolved - Issue 123" after a form. Each value is wrapped in `<bdi>`, so right-to-left characters can't reorder the text around it.

**Headers on every page**

```
Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self';
    connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none';
    require-trusted-types-for 'script'
Cache-Control: no-store
Referrer-Policy: same-origin
X-Content-Type-Options: nosniff
Cross-Origin-Opener-Policy: same-origin
Strict-Transport-Security: max-age=31536000    (when SCREENS_BASE_URL is HTTPS)
```

Signing out also sends `Clear-Site-Data: "cache", "storage"`. It leaves out `"cookies"`, which would sign the person out of other Omni sites on the same domain. Only the CSS and JavaScript files may be cached. Their names hold a hash of their contents, so a deploy never leaves an old script in a browser's cache. `whitenoise` serves only what `collectstatic` has gathered, so the image build runs it. *To be confirmed when installing `whitenoise`.*

**URLs and logs**

- Addresses hold only IDs, fixed words and, for paging, a time. The app filter is an ID. After a change, the redirect's address holds a fixed result word such as `done=resolved`; an unknown one is ignored.
- The audit search is a POST, so names never enter an address. There is no search by error text: the design doesn't ask for one, and it would need the same care.
- A paging link holds the last row's time, to the microsecond, and its ID: `last_seen` for issues, `received_at` for events, `created_at` for alerts. With the ID alone, an issue that got a report meanwhile would be the newest, and "Next 50" would show page 1 again. The row itself needn't exist any more. A time that isn't one is an unknown value.
- The audit search shows 50 rows a page, newest first. Its "Next 50" is a form that carries the search and the last row's ID, because what was typed can't go in a link.
- One log line per request: status, route *name*, latency, request ID. Never the path, query, person or any stored value. Database errors use step 4's `describe`. Django's own loggers are dropped, as in the receiver.
- Identity's callback puts a one-use code in the address. We don't log it. Step 10 must keep the load balancer from logging queries.
- The script stores nothing in the browser.

**Known gaps, in plain words.** Every issue page carries the note in the wireframe. A placeholder is explained where it appears: `<redacted>` reads "removed because it looked unsafe". A scrubbed event says "Scrubbed on arrival".

### 5.6 Look and accessibility

**Direction:** a tool that people scan several times a day. Dense rows, one accent colour, no cards inside cards, no decoration and no animation. **One idea carries it: app code stands out and library code recedes,** because the first question is always "which of our lines broke?".

- System fonts at 14px, monospace for code, right-aligned figures of equal width. An 8px spacing scale, halved inside tables.
- Every colour is a CSS variable. The Sentry App's palette, with four fixes, measured on its three backgrounds:

| Use | Sentry App | Here |
|---|---|---|
| Button text on the accent colour | white, **2.6:1, fails** | `#111217`, 7.2:1 |
| Quiet text | `#8e8e9e`, 4.8 to 5.8 | `#a3a3b3`, 6.2 to 7.5 |
| Grey status text | `#6e7681`, **3.3 to 4.1, fails** | Uses quiet text |
| Borders of inputs and buttons | `#2c3038`, **at most 1.4, fails** | `#7a8190`, 3.9 to 4.8 |

- Status is always a word with a symbol, never colour alone.
- Times are UTC and say so. A relative time also has the full time, as text.
- The chart is an SVG drawn on the server with a one-sentence summary, and the same numbers are in a table below it. The SVG has `role="img"` and is labelled by that summary, or a screen reader may read nothing, or 168 shapes.

| WCAG 2.2 | How |
|---|---|
| Structure (1.3.1, 2.4.1, 2.4.6) | One `h1`, landmarks, a skip link, real tables with header scopes, `lang` |
| Contrast (1.4.3, 1.4.11) | 4.5:1 for text, 3:1 for controls and focus. A test works it out from the CSS |
| Zoom (1.4.10) | Works at 320px wide. Only tables and frames may scroll sideways, never the page. `overflow-wrap: anywhere` outside tables, because an error type can be 200 characters with no space |
| Keyboard (2.1.1, 2.4.3, 2.4.7, 2.4.11) | Links, buttons, `<details>`, forms and scroll areas only. Each scroll area is a named region with `tabindex="0"`, so its right-hand side can be reached. "Revoke" buttons carry the key's prefix as hidden text, so they don't all sound the same. A 2px focus outline, never hidden behind the header |
| Time limits (2.2.1) | A dialog 2 minutes before the idle limit, with focus on "Stay signed in" (below). The 8-hour limit can't be extended; I treat it as essential for security, and compliance should agree |
| Target size (2.5.8) | At least 24px |
| Errors (3.3.1, 3.3.3) | A summary at the top that links to each field; each message says how to fix it. Each field with an error has `aria-invalid`, and `aria-describedby` pointing to its message |
| Status messages (4.1.3) | A result that is already on the page when it loads usually isn't announced. So after any form, a 409 included, focus goes to the message or the error summary, through `autofocus`, and the page title starts with the result |

**The session warning.** Another tab may have kept the session alive, so the script never trusts its own clock alone. Each page carries the seconds left to both limits, worked out on the server. `/session/left/` returns the same two numbers, or 0 for a session that has ended or is gone. **It doesn't count as activity, isn't audited, and never deletes a session or writes `auth.expired`.** Otherwise every abandoned tab would record that someone used a session after it ended.

| When | What the script does |
|---|---|
| 2 minutes before the idle limit | Asks for the seconds left. If another tab was active, it waits again. Otherwise it opens the dialog |
| The tab becomes visible again | Asks again, and closes the dialog if it is no longer needed |
| "Stay signed in", **or Esc**, which means the same | Sends `/session/extend/` in the background, so nothing typed is lost. The dialog closes when the server says yes, and focus goes back to where it was. If the request fails, the dialog stays, says so, and can be tried again |
| At either limit | Asks once more. If the session is over, or **the address can't be reached**, it treats the session as over |
| **The address can't be reached before the end** | The dialog opens, or stays on screen. The page isn't cleared early |

"Can't be reached" means no proper answer within 5 seconds: a network error, a 503 or anything unexpected.

- **The dialog** is a native `<dialog>`, opened as modal, with a name and the button focused. If someone is typing when it opens, the worst they can do is stay signed in. A browser may close a dialog by itself on a second Esc; the script opens it again if the session wasn't extended.
- **At the end,** the script first clears the page and its title, so nothing stays on an unattended screen even if the server is down. Then it goes to `/signed-out/` with `location.replace`, which gives a new title, focus and a sign-in link.
- The 8-hour limit gets no dialog, because it can't be extended.
- Without JavaScript, the server still refuses the next click, but the old page stays visible.

### 5.7 Two people at once

Each form carries what the person saw. The server locks the row, compares, and changes nothing if they differ.

| Item | Compared |
|---|---|
| Issue | Status, `resolved_at` and `regressed_at`. So an issue that was resolved **and came back** since the page was opened isn't resolved again unseen |
| Rule | `updated_at` |
| App | Display name and on/off |
| New rule | Step 6's unique index: "This app already has a rule of this kind". The insert has its own savepoint (5.4), and so does a new app's |
| New key | The newest key ID for that app and environment, with the app's row locked `FOR NO KEY UPDATE` |
| Revoke | With the app's row locked first, counts the live keys, then updates only a live key; otherwise shows who revoked it and when. So two admins can't revoke the last two keys at once without the box |

**An app's row is always locked with `FOR NO KEY UPDATE`**, for a new key, a revoked key and an edit. A plain `FOR UPDATE` would block new issues for that app, because storing one checks that its app exists. The weaker lock still makes two admins wait for each other. Only a scrubbed report waits too, because it raises the app's counter, and the lock is held only for a moment.

**An issue's row is locked the same way**, with `FOR NO KEY UPDATE`, as the receiver does: a plain `FOR UPDATE` would wait for the rollup, and hold it up.

The answer to a mismatch is 409: the current page, with "Sample User changed this at 10:31. Nothing was saved." If a new report reopened the issue, nobody did it, so the text is "This issue came back since you opened the page. Nothing was saved." For a rule, what was typed stays beside the new values, and the form carries the new `updated_at`, or every retry would fail again. A lock that can't be had within 2 seconds gives 503, "Busy, try again".

**Limits on a rule's fields,** checked on the server. The database only asks for more than 0, and a huge cooldown would silence alerts for years.

| Field | Allowed |
|---|---|
| Cooldown | 1 to 720 hours, whole |
| Multiplier | Above 1 and up to 100, with at most 2 decimals |
| Minimum events | 1 to 100,000, whole |

### 5.8 App keys

- **Create.** The key appears once, in the answer to the POST, with "Copy it now. It can't be shown again", and where it goes (`OMNI_ERROR_KEY`). It isn't put in the session to survive a redirect, because that would store it in plain form. It is plain text on the page, not an input that a browser might remember. A "Copy key" button copies it and says so in a `role="status"` area. Without JavaScript the button isn't shown.
- **Refresh or double-click.** The new-key check in 5.7 catches both: "A key was already created. If you didn't copy it, revoke it and create another."
- **Never stored or logged.** Only the HMAC and the 8-character prefix are stored. No log line, error page or audit row holds the key or its hash.
- **Revoke.** A page of its own names the prefix, app and environment, and how many other keys are live. For the last live key, a box must be ticked: "Reports from sample-app in production will be refused." It says the key can keep working for 30 seconds by default, and 60 at most, because of the receiver's cache.
- **Rotation.** The page gives the safe order: create, deploy, check that reports arrive, revoke. It says plainly that the tracker doesn't know which key an app is using.

### 5.9 Database limits

**Open transactions.** Set on every screens connection:

| Limit | Value | Why |
|---|---|---|
| `transaction_timeout` | 10 s | The limit step 6 relies on: its audit export waits 1 hour |
| `statement_timeout` | 5 s | A slow search can't hold a thread |
| `lock_timeout` | 2 s | Below the receiver's 3-second statement timeout |
| `idle_in_transaction_session_timeout` | 5 s | A stuck worker can't hold an issue's lock |

`connect_timeout` and the TCP options are the receiver's, from step 6's shared settings.

**gunicorn.** `gunicorn.conf.py` can't be imported by name, so its log filter moves to `config/gunicorn_logging.py`, which both files use. The screens start with `gunicorn -c gunicorn_screens.py`; without `-c`, gunicorn reads the receiver's file. *To be confirmed when installing: gunicorn reads its settings file before it puts the app's folder on Python's path, so check that the shared module is found, for both services.*

**Connection budget.** With no persistent connections, an idle screens task holds none.

| Service | Steady | All services deploying at once |
|---|---|---|
| Receiver, scaled out: 6 tasks × 8 | 48 | 96 |
| **Screens: 2 tasks × 4** (step 6 assumed 8) | **8** | **16** |
| `jobs` and `cleanup` workers | 3 | 6 |
| Migration, `secure_database`, people, monitoring | 6 | 6 |
| **Total** | **65** (was 73) | **124** (was 140) |

With 2 receiver tasks it is 33 steady and 60 deploying, inside Postgres's default of 97. Step 6's advice for step 10 stands: `max_connections` of 200, one service deployed at a time. I add one: a limit of 20 connections on the screens role, so a fault here can't starve the receiver.

### 5.10 What earlier plans left for this step

| From | What | Where |
|---|---|---|
| Step 6, F6 | `event_count` is a lifetime count | "All time", with a note that it includes deleted reports |
| Step 6, D4 | Rules per app and environment | Rule pages, with F7's warning. The new-issue rule shows no cooldown, since it alerts once ever |
| Step 6 | Limit on open transactions | 5.9 |
| Step 6 | Connection budget | 5.9 |
| Step 6 | The rollup may be behind or stopped | The "Counts are behind" notice, below |
| Step 7 | Serve `/issues/<id>/` | The alert link works through sign-in |
| Step 7 | Failed and held alerts | The labels below |

**"Counts are behind"** shows when, for any hour in the chart, this issue has more stored events over 10 minutes old than its hourly count includes. It compares events with counts, so it needs no migration or new grant. A quiet hour stores no count, so the newest hour stored can't tell a quiet issue from a stopped rollup. This can: if nothing is missing from this issue's chart, there is no notice, even with the rollup stopped.

It counts all of the issue's events over 7 days, which can be 12 million for a very busy issue. So it gets 1 second, in its own savepoint (5.4), and the normal limit is put back afterwards. If it runs out, the page opens with "Couldn't check whether these counts are complete".

| `status` | `sent_at` | Shown as |
|---|---|---|
| `pending` | empty, or set: the last attempt | Waiting to send. The mail server may have refused it, and it will be tried again. For a new issue, it may also be the hourly limit |
| `sent` | set | Sent: accepted by the mail server. That doesn't prove it reached the inbox |
| `failed` | empty | Not sent |
| `failed` | set, under 6 minutes ago | Sending, or may have been sent |
| `failed` | set | **May have been sent. Check the inbox** |
| `suppressed` | | Held back: cooldown, hourly limit, the issue was already announced as new after it came back, or it was closed or deleted first |

There is no "send again" button: step 7 promises that no alert is sent twice. Turning a rule off doesn't stop alerts already waiting, and the page says so.

## 6. Skill advice: used and rejected

All five are installed. They are advice only: `CLAUDE.md`, the system design and the earlier plans win.

| Skill | Used | Rejected, and why |
|---|---|---|
| **frontend-design-direction** | Purpose, audience, tone and one memorable idea first. A state table for every page. No nested cards. Checks on the rendered pages | Its evidence file and checker script: our tests are the record. UIZZE research: an outside service. "Real or generated images": nothing here needs one |
| **design-system** | Scan the existing styles first, then colours and spacing as CSS variables. Its list of generic looks to avoid | Researching three competitor sites. `DESIGN.md`, a tokens JSON and a preview page: you asked for no mockups, and the CSS is the one source |
| **accessibility** | Native elements first; 4.5:1 and 3:1; 24px targets; live areas; errors that say how to fix them | Custom dialogs with scripted focus traps: confirmations are pages, and the one dialog, the session warning, is native. `aria-label` on ordinary buttons: visible text is better. The mobile advice |
| **django-security** | HTTPS settings, `HttpOnly` and `Secure` cookies, CSRF, denial by default, parameterised SQL, nothing marked safe | A user model, passwords and hashers: Identity only. 7-day cached sessions: 15 minutes, in the database. `'unsafe-inline'`, CDNs and `https:` images in its CSP. `X-XSS-Protection`: obsolete. HSTS for subdomains with preload: affects every Omni site, so IT decides. Its request logging: shows paths. DRF, uploads and throttles: no API here |
| **healthcare-phi-compliance** | Classify, limit, audit. Nothing sensitive in URLs, logs, errors or browser storage. Session timeout. Audit reads as well as writes | Row-level security: the database sees one screens role, and grants already limit it. UUIDs in addresses: the ID isn't about a patient, and sign-in protects the page (as in step 7). Before-and-after values in the audit log: no column (D7) |

**On rate limits.** My standing rules ask for one on every endpoint. The screens have none in code. Sign-in and its callback are the only pages of use to a stranger, and a per-IP limit on both belongs at the load balancer (step 10), before the screens open.

## 7. Phases

In each phase: write the tests and watch them fail; implement; run the tracker suite (coverage at least 80%), the root suite and `ruff`; then commit. Page tests run as `tracker_screens`.

- **Page tests get the screens' settings from a fixture.** The suite runs on the receiver's settings, which have no middleware, and `test_receiver_settings.py` checks that. The fixture reads `config.settings.screens` and applies its middleware, addresses, templates and session settings for one test.
- **Audit and session tests really commit** (marked "commits"), in a scratch database, as in step 6's phase 8. A normal test is one long transaction: a forgotten actor would be left over from the test before, and commit failures or two tabs can't be tested at all. Audit rows can't be deleted, so these tests count rows by request ID.

### 8a: reading

**Phase 0: the plan.** Recheck section 10 and note any differences here. Commit: `docs: recheck step 8 plan against step 7`.

**Phase 1a: settings**
- Tests: each bad or missing value is refused, naming the variable and never the value: a partial OIDC setup, an unknown role in the map, an empty map, limits out of range, plain HTTP off loopback, a path in `SCREENS_BASE_URL`, and every mix of loopback and not (5.2). The receiver, jobs and beat start without any of them.
  - `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS` are exactly what `SCREENS_BASE_URL` gives;
  - the screens refuse to start without `KEY_HASH_SECRET`, with the receiver's checks on it. Step 6's phase 1c takes it out of the shared settings, and the screens need it to make keys.
- Commit: `feat: add settings for the screens`.

**Phase 1b: entry point and headers**
- Add `--cov=screens` to `tracker/pytest.ini`, and check that `screens` is in the coverage report. Without it, the 80% gate doesn't measure the new code.
- Tests:
  - `/healthz` answers without a database, a session or a known host name;
  - every kind of answer (200, 302, 403, 404, 405, 503, static) has exactly the expected headers. `Strict-Transport-Security` is sent when `SCREENS_BASE_URL` is HTTPS, even over plain HTTP, and not otherwise;
  - 404 and 503 need no database and repeat nothing from the request;
  - each static file's name holds a hash of its contents, and only those files may be cached.
- Commit: `feat: add the screens entry point with strict headers`.

**Phase 1c: logging and gunicorn**
- The log filter moves to `config/gunicorn_logging.py` (5.9).
- Tests:
  - the receiver's gunicorn tests pass unchanged;
  - started with `-c gunicorn_screens.py`, gunicorn uses the screens' limits, not the receiver's;
  - the log line matches exactly, with values planted in the path, query, headers and form absent;
  - gunicorn accepts a 4 KB request line and 8 KB of cookies, and its log filter still holds.
- Commit: `feat: log fixed lines from the screens`.

**Phase 2: session table and grants**
- `django.contrib.sessions` goes in the **base** settings, because `manage.py` migrates with those. A new migration, `access/0002`, depends on `sessions/0001` and `access/0001` and makes the grant. `0001_grants` isn't edited: it would grant on a table that doesn't exist yet.
- Three existing tests learn about the table: the exact grants map, its readonly entry, which says "every table", and the undo order and table count in `test_migrations_and_data.py`.
- Tests:
  - **`manage.py migrate` with the base settings creates the table and its grant**;
  - the privilege map holds the new table for screens only, and readonly and the other roles are refused;
  - migrations run forward and back;
  - `secure_database` still passes.
- Commit: `feat: store staff sessions, readable by the screens role only`.

**Phase 3a: database limits**
- Tests:
  - all four limits are set on a real screens connection, and each one ends what it should;
  - another role is refused (`WrongRole`).
- Commit: `feat: limit how long a screens transaction can last`.

**Phase 3b: the audit write**
- Tests (commits):
  - an audit row holds the right actor, action, object and request ID; without an actor it is refused;
  - every action code fits its column at its longest.
- Commit: `feat: write audit rows as the screens role`.

**Phase 4a: roles and the guard**
- Tests:
  - **every address in the URL configuration has a permission and an audit action, or is on a short written list of public ones. A new page with neither fails this test**;
  - a view added without the guard is refused when called;
  - the whole table of role × address × method, with nobody and a person with no role included. An address missing from the table fails;
  - two roles give both sets.
- Commit: `feat: refuse every page a role doesn't allow`.

**Phase 4b1: audit or nothing**
- Tests (commits), with real Postgres refusals rather than mocks:
  - each view and each refusal writes exactly one row;
  - **if the audit row is refused, the answer is 503 and holds none of the page**, and a change is undone;
  - the same when the commit fails;
  - a refusal whose row can't be written gives 503.
- By hand, once: remove the line that sets the actor, and these tests must fail.
- Commit: `feat: show nothing without an audit row`.

**Phase 4b2: caught database errors**
- Tests (commits), with test-only views:
  - **a view that swallows a database error gives 503**, and nothing of its page;
  - a view that catches one in its own savepoint shows its page, and a second connection finds its audit row;
  - the guard refuses to run inside another transaction.
- Commit: `feat: keep the audit row when a statement fails`.

**Phase 4b3: IDs in addresses**
- Tests:
  - **for every address with an ID, listed from the URL configuration so that new ones join by themselves: the largest valid ID, one more, and 5,000 digits each give 404 and one row that fits** (403 without permission), for GET and POST. The same values in the filter, paging and form fields never give 503;
  - `000123`, and 200 zeros followed by a 1, both give 404 as unknown addresses, with no row.
- Commit: `feat: treat impossible IDs as missing items`.

**Phase 4c1: session limits**
- Tests (commits):
  - just inside and just past both limits;
  - coming back after either limit gives one `auth.expired` row with the right person, also from two tabs at once, and also when someone else signed in meanwhile;
  - **if the `auth.expired` row is refused, the answer is 503, and both the session row and the cookie are still there**;
  - a sign-in deletes sessions past the 24 hours without a row, and leaves newer ones;
  - an expired session never opens a page, even though its row is still there;
  - Django's expiry date is the start time plus both periods, and doesn't move when the activity is written. The cookie has no expiry date;
  - changing the role map changes access on the next request.
- Commit: `feat: end idle and old sessions`.

**Phase 4c2: two tabs and the activity time**
- Tests (commits), on two connections, with a test-only page that can be held while it is built, and a session whose activity is due to be written:
  - **a slow page is held in one tab, and a normal page in another tab answers at once and stores its activity. The slow page then finishes normally**;
  - **a sign-out while a change is held: the change is stored with its row and redirects normally**, the session stays deleted, and the next request goes to sign-in;
  - the same for a slow page: it is shown, with no error;
  - a request that is rolled back stores no activity;
  - nothing but `sessions.py` writes the table, checked by watching the statements of every address.
- Commit: `feat: store session activity last, without holding other tabs`.

**Phase 4c3: CSRF and the "signed out" page**
- Every test here uses `Client(enforce_csrf_checks=True)`, because Django's test client turns the check off by default.
- Tests:
  - **a POST with no session, an unknown one or an expired one gets the "signed out" page: 403, no `Location` header, nothing changed and nothing typed repeated.** Tested for every address that takes a POST, with and without a CSRF token;
  - a POST with a live session but no CSRF token is refused and recorded, and gives 503 if the row can't be written;
  - **over plain HTTP with an HTTPS `SCREENS_BASE_URL`, a form with that address as its `Origin` works, and one with another `Origin` gets 403**;
  - two first pages opened at once, then a form sent from each: both work;
  - no public page holds a CSRF token or leaves a session row.
- Commit: `feat: check the session before the CSRF token`.

**Phase 5: base page and styles**
- Tests:
  - each colour pair meets its ratio, worked out from the CSS;
  - each page has one `h1`, a unique title, a language, landmarks, a skip link, and a label for every field;
  - each scroll area is a named region with `tabindex="0"`;
  - no template has an outside address, an inline style, an inline script or a banned filter.
- Commit: `feat: add the base page and styles`.

**Phase 6a: issue list**
- Tests:
  - each filter alone and together, the defaults, and an unknown value;
  - paging neither skips nor repeats when times are equal;
  - **the last issue on the page gets a new report before "Next 50" is followed: page 2 is still page 2.** The same when that issue was deleted;
  - a bad time or ID in a paging link shows the first page, never 503;
  - "All time" shows `event_count`, and "Last 24 h" comes from the hourly counts;
  - both empty states;
  - the number of queries doesn't grow with the rows.
- Commit: `feat: add the issue list`.

**Phase 6b: issue page**
- Tests:
  - facts, events and frames in order, with library frames folded;
  - an event with no frames, no route or 50 frames; an issue with no events left;
  - placeholders and scrubbed events are explained, and the known-gap note is there;
  - "came back" shows after a regression;
  - a missing issue gives 404 and one row;
  - "Older 10" works when the last event shown was deleted meanwhile.
- Commit: `feat: add the issue page`.

**Phase 6c: chart**
- Tests:
  - bars match the counts, quiet hours show as 0, and the table has the same numbers;
  - the SVG has `role="img"`, and its name is the summary.
- Commit: `feat: show an issue's hourly counts`.

**Phase 6d: "Counts are behind"**
- Tests:
  - **the notice appears when an event just over 10 minutes old isn't in its hour's count, and not at just under**;
  - it also appears for a missing hour in the middle of the chart, and for an hour that was only half counted;
  - it doesn't appear for a quiet issue, even when no count has been stored for days, or for another issue's missing events;
  - **when the check runs out of time, the page still opens, with "Couldn't check whether these counts are complete" and its audit row** (commits). The statements after it have the normal limit again.
- Commit: `feat: say when an issue's counts are behind`.

**Phase 6e: the issue's alerts**
- Tests: each alert label in 5.10, with the 6-minute boundary, and **a `pending` alert with a `sent_at` shows as "Waiting to send"**.
- Commit: `feat: show an issue's alerts`.

**Phase 7: hostile text**
- Tests:
  - **every text and `jsonb` column in the database, listed from the catalogue, frames included, is filled with script tags, broken attributes, template code and right-to-left characters. Every page shows them as plain text.** A column no page shows must be on a written list. 8b's pages join this test as they are built;
  - columns whose database rules refuse such text are shown to refuse it;
  - no report text (error type, task, route, frames) appears in an attribute, address or title. A hostile function name in a frame shows as plain text;
  - values that staff typed may appear in form fields, escaped. 8b's app form adds its own test;
  - every `fake_phi/receiver` fixture that is stored gives clean pages. The known gap has its own test.
- Commit: `test: show hostile stored text as plain text`.

Phase 8 is split with numbers here, 8.1 to 8.3, because 8a and 8b already name the two halves.

**Phase 8.1: the fake Identity server and a good sign-in**
- The server in `dev/`, with real keys and signatures and one button per role. The adapter's `start()` and `finish()`.
- Tests: a good sign-in, and the address `start()` gives.
- To be confirmed when installing `PyJWT` and `requests`: that keys fetched with `requests` can be handed to PyJWT.
- Commit: `feat: add the Identity adapter`.

**Phase 8.2: refused tokens**
- Tests:
  - refused: wrong state, nonce, issuer, audience, algorithm (`none` and HMAC included) or signature; an expired token; a missing subject; the subject `anonymous`; a subject of 256 characters;
  - a name of 300 characters is cut to 255, and one of 255 isn't;
  - no failure text holds a token, code, name or address.
- Commit: `feat: refuse every token that isn't exactly right`.

**Phase 8.3: Identity misbehaves**
- Tests, for the token address **and the address of its keys**:
  - down, slow, redirecting or answering nonsense. A redirect is never followed;
  - Identity changing its keys.
- Commit: `feat: survive a failing Identity server`.

**Phase 9a: signing in**
- Tests (commits):
  - **the link from step 7's own email code leads through sign-in to that issue**;
  - a wanted page elsewhere, unknown or without GET is ignored;
  - if the audit row fails at sign-in, there is no session and no cookie;
  - no transaction is open during a call to Identity.
- Commit: `feat: sign in through Identity`.

**Phase 9b: refused and parallel sign-ins**
- Tests (commits):
  - no role: refused, no session, and **one row with that person's subject and name and role `none`**;
  - a sign-in that fails before the token is verified is one `anonymous` row, and a callback without our cookie is none;
  - **two alert links opened while signed out: both sign-ins work, and no failure is recorded.** A sixth attempt drops the oldest cookie;
  - the sign-in cookie has the session cookie's flags and `__Host-` prefix.
- Commit: `feat: record who was refused at sign-in`.

**Phase 9c: signing out**
- Tests (commits):
  - sign-out needs POST, deletes the session and sends the clearing header, without `"cookies"`;
  - if its audit row fails, the person is still signed in;
  - `/signed-out/` opened with an expired session's cookie writes no row and deletes nothing.
- Commit: `feat: sign out of the tracker`.

**Phase 10: no way around sign-in**
- Tests: the first, second and fourth barriers in 5.2. Phase 1a covers the third. The first also finds a planted view that writes a session directly, without `start_session`.
- Commit: `test: prove there is no development login to turn on`.

**Phase 11a: axe on the reading pages**
- Here and not only in 8b, because fixes are cheaper now. Run on request with `-m browser`, as the load test is. They fail, never skip, if the browser is missing.
- axe's WCAG 2.2 rules are named explicitly, because its target-size check is off by default. To be confirmed when installing `playwright` and the axe wrapper.
- Tests, in a real browser, for every page and state of 8a, **with values of the longest allowed length**:
  - axe-core finds no WCAG 2.2 A or AA problem, at full width and at 320px, with every `<details>` opened, because axe skips hidden content;
  - no content security policy error in the console.
- Commit: `test: check the reading pages with axe`.

**Phase 11b: small screens and the keyboard**
- Tests, on the same pages, states and long values:
  - **at 320px the page itself doesn't scroll sideways**, and with text at 200% nothing is cut off;
  - each scroll area can be reached and scrolled with the keyboard.
- Commit: `test: check the reading pages on small screens and by keyboard`.

**Phase 12: live run and docs**
- Tests, with gunicorn logged in as `tracker_screens`:
  - sign in, read an issue and sign out over real sockets;
  - the log holds only fixed lines;
  - an idle server holds no database connection, and a busy one never more than 4;
  - database down gives 503, and recovers;
  - reading an issue during a storm on it doesn't make the receiver answer 503.
- A screens section in `tracker/README.md`, with notes from the build here.
- Commit: `test: run the screens live as their own role`.

### 8b: changing

**Phase 0:** recheck this plan against 8a. Commit: `docs: recheck step 8b plan against step 8a`.

**Phase 1a: resolve, ignore and reopen**
- Tests:
  - each change from each status, with one row and the right fields set or cleared;
  - **after a change, the page title starts with the result, and the message has `autofocus`.** An unknown result word in the address shows nothing.
- Commit: `feat: resolve, ignore and reopen issues`.

**Phase 1b: two people on one issue**
- Tests (commits):
  - **two people at once, on two connections: one wins, and the other is told who and when**, with the focus and title of 5.6;
  - an issue that was resolved and came back since the page was opened isn't resolved, and the text says it came back, not that a person changed it;
  - racing the receiver loses no report and doesn't deadlock;
  - the lock is released before the page is built;
  - a lock held elsewhere gives "Busy" in about 2 seconds.
- Commit: `feat: tell people when an issue changed under them`.

**Phase 2a: see and add apps**
- Tests:
  - totals and counters, with their explanations;
  - each field with an error, here and in every later form, has `aria-invalid`, and `aria-describedby` names its message;
  - names follow the contract's pattern, and a duplicate is explained **on the form, not with a 503**, and leaves its audit row (commits).
- Commit: `feat: add the app pages`.

**Phase 2b: edit an app and turn it off**
- Tests:
  - turning an app off makes the receiver answer 401 once its cache expires, and the page warns first;
  - **turning it off stores exactly `app.update active=false name=same`**; a new display name gives `name=changed`, and the name itself is in no audit row;
  - a hostile display name survives editing unchanged, escaped in its field;
  - two people editing at once.
- Commit: `feat: edit apps and turn them off`.

**Phase 3a: create a key**
- Tests:
  - **`create_key` works as `tracker_screens`** (F1), and its existing tests pass unchanged;
  - the key works against the real receiver;
  - **the key and its hash are in no table (the hash only in its column), log, audit row, session, address or later page**, also when the insert fails;
  - in the browser (`-m browser`): "Copy key" works with the keyboard and says so, and isn't shown without JavaScript.
- Commit: `feat: create app keys, shown once`.

**Phase 3b: two key requests at once**
- Tests (commits):
  - a refresh, a double-click and two admins at once each create one key;
  - **while a key's transaction is held open with the app locked, the real receiver stores a report that creates a new issue for that app, and answers 202.** The same for an app edit.
- Commit: `feat: create one key per request without blocking reports`.

**Phase 3c: revoke a key**
- Tests:
  - the receiver refuses the key within its cache time;
  - the last live key needs the box, checked on the server;
  - **two admins revoke the last two live keys, a different one each, without the box, on two overlapping connections: exactly one succeeds** (commits);
  - revoking twice, or two admins on the same key, changes nothing the second time and says who did it;
  - a revoked key can't come back;
  - each "Revoke" button's name holds its key's prefix.
- Commit: `feat: revoke app keys safely`.

**Phase 4a: edit alert rules**
- The migration's three default rules are there from the start, so a test for a second rule adds one for an app, and the "No rules" page is tested after deleting all three. Tests that commit use step 6's rules fixture.
- Tests:
  - the page lists the three default rules, changed by `system`;
  - **each field at both ends of its range in 5.7 and just past them, sent straight to the server:** cooldown 0, 1, 720 and 721; multiplier 1, 1.01, 100 and 100.01; minimum events 0, 1, 100,000 and 100,001;
  - each change stores its new numbers in the audit row (D7), and the row fits.
- Commit: `feat: edit alert rules`.

**Phase 4b: an app's own rule, and two people**
- Tests:
  - two people at once: the second sees both versions, and **sending the form again from that page works**;
  - a duplicate is explained on the form and leaves its audit row (commits), and F7's warning shows before an app's own rule is added;
  - **step 6's jobs use a rule changed here** on their next run.
- Commit: `feat: add alert rules for one app`.

**Phase 5: alert history**
- Tests:
  - every label, filter and empty state;
  - an alert whose issue was deleted;
  - paging, as in 8a's phase 6a;
  - the "waiting since" notice at just under and over 10 minutes, with the right time, also when a newer alert has been sent.
- Commit: `feat: show sent, held and failed alerts`.

**Phase 6a: search the audit log**
- Tests:
  - each search field alone and together; `%` and `_` are ordinary characters;
  - a period is required, 7 days by default and 366 at most;
  - **nothing typed appears in an address, a log line or an audit row**;
  - searching writes one row, which the next search shows;
  - Admin alone is refused.
- Commit: `feat: add the audit log viewer`.

**Phase 6b: long and slow searches**
- Tests:
  - "Next 50" is a form, keeps the search, neither skips nor repeats a row, and writes a row of its own;
  - **a slow search ends at the limit, with advice, and a second connection then finds its `audit.search` row** (commits).
- Commit: `feat: page the audit log and record slow searches`.

**Phase 7a: seconds left and "Stay signed in"**
- Tests (commits):
  - `/session/left/` gives the right seconds to both limits, and 0 for no session, an unknown one or an expired one;
  - **asking it after the session ended writes no row and deletes nothing**, and asking while it is alive doesn't count as activity;
  - "Stay signed in" needs a session and a CSRF token, resets the idle limit and never the 8 hours, and **is stored even when activity was written seconds ago**.
- Commit: `feat: tell a page how long its session has left`.

Phases 7b and 7c run in a real browser (`-m browser`). The page's clock is moved by the test, and so is the stored activity, so nobody waits 15 minutes.

**Phase 7b: the warning dialog**
- Tests:
  - the script has no storage, no HTML building and no outside address;
  - the dialog opens 2 minutes before the limit, with a name and with focus on its button, also from deep in a long list. After "Stay signed in", focus is back where it was, and text typed in a form is still there;
  - **Esc does the same as the button: the session is extended on the server and the dialog closes**;
  - if "Stay signed in" fails, the dialog stays and says so, and a second try works. The same after a second Esc.
- Commit: `feat: warn before a session ends`.

**Phase 7c: two tabs, and the end**
- Tests:
  - **activity in tab B leaves a half-filled form in tab A alone**: no dialog, no lost text;
  - at the end the page is gone, and the title is that of `/signed-out/`. An abandoned tab writes no audit row, and its session row is still there;
  - **the "seconds left" address can't be reached at the end** (refused, 503, and no answer for 5 seconds): the page and its title are cleared;
  - **it can't be reached before the end: the dialog stays on screen, and the page isn't cleared.** Once it answers again, "Stay signed in" works;
  - at the 8-hour limit the page ends with no dialog.
- Commit: `feat: clear the page when its session is over`.

**Phase 8.1: axe and small screens on every page**
- Tests: 8a's phases 11a and 11b, for every page and state of 8b as well, the open dialog included. An injected script doesn't run.
- Commit: `test: check the changing pages with axe and on small screens`.

**Phase 8.2: keyboard and focus**
- Tests:
  - each main task works with the keyboard alone, in a sensible order, with visible focus;
  - **after a form with errors, a success and a 409, focus is on the message or the summary, and the title starts with the result**.
- Commit: `test: check every main task by keyboard`.

**Phase 8.3: forms after the session ended**
- Tests:
  - **a form sent after the session ended**, by signing out in another tab and by expiry (with JavaScript off, so the old page is still there): the "signed out" page appears, nothing changed, the console has no `form-action` error, and its link leads through Identity;
  - after sign-out, Back shows no report.
- Commit: `test: check signed-out forms in a real browser`.

**Phase 9a1: the image**
- The Dockerfile runs `collectstatic` (5.5). To be confirmed when installing `whitenoise`: that this works at build time without real secrets or a database.
- Add `screens` to `e2e/compose.yaml`, behind **a small TLS proxy with plain HTTP to gunicorn**. `SCREENS_BASE_URL` is the proxy's HTTPS address.
- Tests:
  - **the CSS and script addresses found in a page both give 200**;
  - the image has no fake Identity server, and won't start with a loopback issuer.
- Commit: `test: run the screens image behind a TLS proxy`.

**Phase 9a2: in the end-to-end stack**
- Add a fake Identity server with TLS.
- Tests:
  - an error in the sample app becomes an email whose link opens the issue after sign-in;
  - a key made on the screens works in the sample app. **Its form is sent through the proxy with the `Origin` a browser sends**.
- Commit: `test: run the screens in the end-to-end stack`.

**Phase 9a3: the scan covers the screens**
- Tests: the scan covers the new containers' logs, the session table and every page's HTML, and finds nothing. A planted value is found in each.
- Commit: `test: scan the screens for fake PHI`.

**Phase 9b: docs**
- `tracker/README.md`, the section 8 changes, and notes from the build here.
- **By hand, with you:** one pass through each main task with a screen reader (NVDA on Windows), noted here. Automated checks can't replace it.
- Commit: `docs: document the step 8 screens`.

If a phase needs a grant or migration beyond D14, I stop and ask.

## 8. Changes to other documents

Listed here only. Made in 8b's phase 9b, once you approve.

| Document | Change |
|---|---|
| `system-design.md` 2 | The session table; no user table (F6) |
| `system-design.md` 3, and step 6's table | The connection budget in 5.9 |
| `system-design.md` 5, pages | Apps can be added and turned off (D11); alert history for Viewer and Developer (D8) |
| `system-design.md` 5, roles | Roles come from the claim; Admin has no role assignment (D6) |
| `system-design.md` 5, audit | What isn't recorded, the `anonymous` actor, the actor for a person with no role, and rule and app values in `action` |
| `system-design.md` 7 and 9 | Identity uses OIDC, once IT confirms; the new questions in section 4 |
| `system-design.md` 7, local stack | Step 5's note that there are no screens yet (its C5) is removed: the stack has them from 8b's phase 9a1 |
| `docs/build-plan.md` | Step 8 becomes 8a and 8b |
| `e2e/README.md` | Step 6 wrote that the two audit tables are still empty. From 8b's phase 9a2, sign-ins and page views fill `audit_log`, so the scan is evidence about it. `audit_exports` is still empty |
| Step 5's Dockerfile | Gains `collectstatic` in 8b's phase 9a1. The step 5 plan itself doesn't change |
| Step 9 | Compliance decides on F14 and the 8-hour limit |
| Step 9 | **A written process for removing a report that holds a patient's name (F9)**, run by an admin in the database and recorded. It says who approves it, the exact steps, where else a copy may be (the alert email, backups), and what the record holds: who, when, why and which IDs, never the text. No delete button |
| Step 10 | The OIDC settings go to the screens only. No query strings in load balancer logs. A per-IP limit on `/sign-in/` and its callback, in place before the screens open. Where TLS ends for the screens; forms work either way. A 20-connection limit on the screens role. The trusted header for client IPs |

## 9. Risks

| Risk | Mitigation |
|---|---|
| IT's answers differ from what the Sentry App does | One adapter; its tests describe the behaviour, so only `identity.py` changes |
| No tier fits "developer" or "auditor", so too many people get too much | An explicit map with no default. Compliance sees it before production |
| A patient's name is visible in a report | Known gap: sign-in, roles, audit, the note on the page. Removal follows step 9's written process |
| The audit log is down, so nobody can see errors | Accepted: the design requires it. Alert emails still go out |
| Someone keeps a page open or takes a screenshot | Outside our control. The page is cleared when the session ends, even if the server can't be reached |
| A database dump holds live session IDs | They work for at most 8 hours, only screens can read them, and backups are encrypted (step 10) |
| Strangers fill the audit log through failed sign-ins | Only callbacks with our signed cookie count, but anyone can get one. The per-IP limit on `/sign-in/` and the callback, before the screens open, is what stops it (step 10) |
| Screens hold an issue's lock and reports get 503 | Pages are built after the lock is released; a 5-second idle limit; a live test |
| A pooler such as PgBouncer drops the connection limits | The limits are read back in a test. If one is added, set them on the role instead |
| axe passes a page that is still hard to use | The keyboard tests and the screen reader pass |

## 10. Assumes from steps 5, 6 and 7

None of these is finished: step 5 has its plan and phase 1, and steps 6 and 7 are plans only. Section 10 was rechecked against the committed `step-7.md` (`9654dd4`). Recheck all three before building.

**Step 5**
- One image holds all of `tracker/`, and nothing from the repo root's `dev/`. Its Dockerfile doesn't run `collectstatic`; 8b's phase 9a1 adds it.
- `e2e/compose.yaml` has TLS for Postgres, and a CA the fake Identity server can use.
- The scan lists tables and containers by itself, so the session table is covered.
- The e2e harness makes keys with `create_key`, so 8b's rewrite must keep its signature.

**Step 6**
- `config/database.py` has `describe`, the role check and the timeout. The TCP options are in a shared settings file.
- The rule migration made rules unique per scope and added three defaults, with `updated_by` set to `system`.
- The rollup runs every 5 minutes, so an event 10 minutes old should be counted. "Counts are behind" depends on that.
- An app's own rule replaces the general one, even when disabled (F7).
- `KEY_HASH_SECRET` is no longer in the shared settings (phase 1c). If that was dropped while building, the screens get it anyway.
- A fixture puts the three default rules back for committing tests (phase 4b).
- The audit export waits 1 hour, far beyond our 10-second limit.

**Step 7**
- `SCREENS_BASE_URL` exists, with its checks, which refuse a path. The screens use the same variable, and the link is `/issues/<id>/`.
- Over the hourly cap, a new-issue alert stays `pending` for up to 24 hours. Regressions and spikes become `suppressed`. A refused alert also stays `pending` until its next try. So "An alert has been waiting since" can also mean a busy hour or a refusal.
- `failed` with a `sent_at` means "may have been sent", and the send job's hard limit is 330 seconds, which gives our 6 minutes.
- A `pending` alert may have a `sent_at`: the time of its last attempt.
- `sent` means that the mail server accepted the email, not that it arrived.
- With no mail server set, alerts stay `pending` and never expire. Our "waiting since" notice will show, which is right.
- The end-to-end stack has step 6's `development` alert rule and step 7's fake mail server, which 8b's phase 9a2 needs.

The recheck found four mismatches, now fixed: the two alert labels in 5.10, the waiting notice in 5.1, and a path in `SCREENS_BASE_URL`, which step 7's check now refuses. The step 7 review then changed the labels for waiting and sent alerts, and the "Sending" time from 3 to 6 minutes.

## 11. Verification

```
docker compose up -d --wait postgres redis
uv pip install --python .venv/bin/python -r requirements-dev.txt
.venv/bin/pytest                               # contract + catcher, unchanged
(cd tracker && ../.venv/bin/pytest)            # includes the live screens; coverage >= 80%
(cd tracker && ../.venv/bin/pytest -m browser --no-cov)    # from 8a, phase 11a
(cd tracker && ../.venv/bin/python manage.py makemigrations --check --dry-run)
(cd e2e && ../.venv/bin/pytest)
```

By hand: start the fake Identity server and the screens. Sign in as each role. Open an issue from an alert link, resolve it in two windows, then create and revoke a key, using only the keyboard.

8a is done when:

- the tracker and root suites, and the browser checks, pass three times in a row, with coverage of at least 80%;
- the only new grant is the session table's (D14);
- its phases are local commits on `step-8a-screens-read`, with nothing pushed.

8b is done when:

- all four suites, browser checks included, pass three times in a row;
- the screen reader pass is noted here;
- no grant or migration was added beyond D14;
- its phases are local commits on `step-8b-screens-change`, with nothing pushed.
