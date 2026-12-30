# Deploying the platform in stages

Each stage is its own pull request on GitHub, built on the one before. Deploy them in order, one at a time, and
live with each for a few days before the next. A new area stays **off** after deploying until an owner switches it
on under **Clients → Areas on this server**, so deploying never changes what clients or the team see by itself.

| Stage | What it adds | Area switch |
|---|---|---|
| 0 | Agencies and clients, multi-site clients (PR #6) | none |
| 1 | Areas, team access per area, client bar, marketing plans, checklists per area, month close-out, Stripe billing | none (SEO and Local stay on) |
| 2 | Data Rocket: first-party tracker in the WordPress plugin, consent, visitors joined to contacts | Data |
| 3 | Lead Rocket: CRM (contacts, timeline, pipeline, Today) and call tracking (Twilio) | CRM |
| 4 | Query Rocket additions: AIEO gap report and score, agent-readiness checks and test runs | none (inside SEO) |
| 5 | Data Rocket hub: one daily metrics store fed by every area (SEO, website, CRM, calls, AIEO), client dashboard with trends and "where results came from", CSV export | Data (already on) |
| 6 | Local Rocket: Google Business Profile, reviews, listings (writes GBP numbers into the hub) | Local (already on) |
| 7 | Copy Rocket: content calendar and schedule, commitments and reminders, templates, AI drafts, lead magnets | Content |
| 8 | Mail Rocket: block email builder (MJML), SES sending domains, campaigns, automations (writes email numbers into the hub) | Email |
| 9 | Post Rocket: GBP, Facebook, Instagram and LinkedIn publishing from the calendar (writes social numbers into the hub) | Social |
| 10 | Success Rocket: client health, snapshots, touchpoints, client requests | Client success |

## Deploying one stage

On GitHub, merge the stage's pull request. Then on the Query Rocket server:

```bash
ssh jared@192.241.179.18                 # log in to the server
cd ~/query-rocket                        # go to the app folder
git pull                                 # download the merged code
docker compose up -d --build             # rebuild and restart (takes a few minutes)
docker compose exec web python manage.py migrate          # add the new database tables
docker compose exec web python manage.py collectstatic --noinput   # publish the new styles
docker compose exec web python manage.py test core billing data crm aieo localrocket content mailrocket   # should end with "OK"
docker compose restart worker beat       # restart the background jobs on the new code
```

What to expect: `migrate` lists each change followed by `OK`. The tests take about a minute. If anything says
`FAILED` or `Error`, stop and send me the last 30 lines; the site keeps running on the new code, and nothing is
billed or sent without you pressing a button.

Then, for stages with an area switch, sign in as an owner, open **Clients**, tick the area under
**Areas on this server**, and save. Tick it on the clients whose plan includes it, and on the team members who
should see it (**Settings → Team → Edit**).

## Before stage 1 specifically

1. Merge and deploy PR #6 first (stage 0), and check the dashboard groups clients correctly.
2. After stage 1: **Settings → Team → Edit Tristan → Areas: SEO only → Save.**
3. **Billing → Prices & setup**: paste Stripe **test** keys first, set your clients' prices and the agencies' billing emails.
4. At the end of a month, close out each client's checklist, then create drafts on **Billing**, check them in Stripe,
   and send. Switch to live Stripe keys once a test month looks right.

## Stage 2 specifically (Data)

1. Upload the new plugin (`wordpress-plugin/query-rocket-connector.zip`, version 1.4.0) on each client site: **Plugins → Add New → Upload Plugin → Replace current**. Settings and the connection key are kept.
2. Open the site's **WordPress** tab in Query Rocket and press **Test connection**, so Query Rocket sees the new version.
3. Switch **Data** on under **Clients → Areas on this server**, tick it on the client's **Plan**, then **Data → Setup → Turn on collection**.
4. Visit the client's site on your phone (not logged in), tap the phone number, then check **Data → Overview** a minute later.

## Stage 3 specifically (CRM and calls)

1. Switch **CRM** on under **Clients → Areas on this server**, tick it on the client's **Plan**, and give the people who answer leads CRM access.
2. **CRM → Setup**: connect Twilio, set the ring-to and website numbers, buy numbers. Update the plugin settings by pressing **Save** once on **Data → Setup** if numbers don't swap within a minute.
3. Call the Search number from your phone: you should hear the recording notice, the business phone should ring, and the call should appear under **Calls** and as a lead on **Today**.
4. Register each client for business texting (A2P 10DLC) in Twilio before ticking **Texting is registered**.

## Stage 5 specifically (Data hub)

After deploying, fill in history once (it reads what's already stored, so it's quick):

```bash
docker compose exec web python manage.py rollup_metrics --days 365
```

After that it runs every morning at 6:20 for the last three days (late Google and phone data gets picked up).

## Stage 6 specifically (Local)

1. In Google Cloud (the project with your Query Rocket OAuth client), enable the **My Business Account Management**, **My Business Business Information**, **Business Profile Performance** and **Google My Business** APIs, then request Business Profile API access (Google's form; approval can take a few days).
2. Add the scope `https://www.googleapis.com/auth/business.manage` to the OAuth consent screen.
3. In Query Rocket: a client's **Local → Google profile → Connect with Google**, then link the profile.

## Stage 7 specifically (Content)

1. The new requirement `reportlab` installs during `docker compose up -d --build`.
2. Switch **Content** on under **Clients → Areas on this server**, tick it on client plans, and give writers Content access.
3. Upload plugin 1.5.0 on sites where you want **Send to WordPress as a draft**.
4. Add each client's planning meeting under **Content → Meetings**.

## Stage 8 specifically (Email)

1. New requirements `mjml` and `boto3` install during the rebuild.
2. In AWS: create an IAM user with SES permissions only, and in SES create a **configuration set** named `query-rocket` with an event destination to an **SNS topic** (events: delivery, bounce, complaint, open, click). Subscribe `https://<your hub>/e/ses/events/` to that topic over HTTPS; Query Rocket confirms the subscription itself.
3. Request SES production access (out of the sandbox) once the first domain is verified.
4. Upload plugin 1.5.0 if you haven't, so website forms with an opt-in checkbox add subscribers.
5. Switch **Email** on under **Clients → Areas on this server**, tick it on client plans, and give the right people Email access.

## Stage 9 specifically (Social)

1. **Meta:** at developers.facebook.com create a Business app, add **Facebook Login for Business** and **Instagram Graph API**, and set the redirect URI `https://<your hub>/social/callback/meta/`. Posting to clients' pages needs App Review for `pages_manage_posts`, `pages_read_engagement`, `instagram_basic` and `instagram_content_publish` (plus Business Verification). Until approved it works for people with a role on the app, which is fine for testing with your own page.
2. **LinkedIn:** at linkedin.com/developers create an app tied to the GearBoost company page, add **Sign In with LinkedIn using OpenID Connect** and **Share on LinkedIn** (personal posts work right away), and request **Community Management API** for company pages. Redirect URI `https://<your hub>/social/callback/linkedin/`.
3. Put `META_APP_ID`, `META_APP_SECRET`, `LINKEDIN_CLIENT_ID`, `LINKEDIN_CLIENT_SECRET` in `.env` (or in Settings), then rebuild.
4. Switch **Social** on under **Clients → Areas on this server**, tick it on client plans, and connect each client's accounts under **Social → Accounts**.

## Stage 10 specifically (Client success)

1. Switch **Client success** on under **Clients → Areas on this server**. It's on for every client at once (it's how we look after clients, not something they buy), so there's nothing to tick on client plans.
2. Under **Settings → Team**, give whoever looks after clients the **Client success** area. Someone with only that area sees Client success and nothing else.
3. On each client's **Client success** page, set who looks after them and how often to check in. Log the last conversation you had so the clock starts.
4. The morning email (7:40) needs the mail server set up under Settings → Email.

## Stage 11 specifically (separate apps, editors, reports, client access)

1. New Python requirements (`nh3`, `css-inline`, `Pillow`) install during `docker compose up -d --build`. The editor's JavaScript is already built into `core/static/core/js/qr-editor.js`; Node is only needed to change it (`cd frontend && npm ci && npm run build`).
2. Upload the Query Rocket Connector plugin **1.6.0** to every client WordPress site. It adds the media library (images stay in WordPress) and full blog drafts (slug, excerpt, categories, tags, featured image, SEO title, description and keyword).
3. Optional: set `SES_RATE` in `.env` to your Amazon SES maximum send rate (default 10 a second).
4. Sign in: owners land on **Rocket HQ** (the scorecard; press *Set targets*). Everyone else lands in their first app. Each app has its own menu, colour and all-clients page; the switcher is the logo at the top left.
5. Social posts now live in **Post Rocket** (calendar and composer). Existing social and Google posts move there automatically.
6. To give a business owner their own login: **Lead Rocket → a client → Setup → Access for the client**. They only ever see their own leads, follow-ups, calls and the monthly reports you've sent them.
7. New-lead alerts (email and text to the business) are set per client under **Lead Rocket → Setup → Alerts**.
8. Review requests are never automatic. **Local Rocket → a client → Review requests** lists won jobs not asked yet; a marketer presses Email or Text, or the business does it from its own login. To show Google reviews on the client's website, tick *Show Google reviews*, then put `[query_rocket_reviews]` on any page (needs plugin 1.6.0).
9. Monthly client reports: **Data Rocket → a client → Client reports**. Choose sections, numbers and who gets it. A draft for last month is made at 6:20 on the day you set; it waits there until someone adds a note and presses Send. Celery beat must be running for drafts (it already runs the other schedules).

## Stage 12 specifically (forms, chat, booking, follow-ups, listings, briefs)

1. Upload the Query Rocket Connector plugin **1.7.0** to client WordPress sites. It adds the site script (forms, chat, booking), the `[query_rocket_form id="…"]` and `[query_rocket_booking]` shortcodes, and the business-details schema for Listings. Sites without WordPress paste the snippet from **Lead Rocket → a client → On the website**.
2. Celery beat now also runs follow-ups every minute and booking reminders every 10 minutes (nothing to set up beyond beat running).
3. Automations are all **off** until someone with settings access turns each one on. Text steps need the client's registered texting; email steps need a Mail Rocket sending domain (or the agency mail in Settings → Email).
4. Email auto-replies, and replies that stop follow-ups, need a **replies domain** (optional but recommended):
   - In Amazon SES (same region as sending), verify a subdomain such as `replies.gearboostmarketing.com` and add its MX record: `10 inbound-smtp.<region>.amazonaws.com`.
   - Create an SNS topic, subscribe `https://<your domain>/crm/ses/inbound/` to it (it confirms itself).
   - Add an SES receipt rule for that subdomain with one action: **SNS**, that topic, encoding **UTF-8**.
   - Put the subdomain in **Settings → Email → Replies domain**.
5. Copy Rocket briefs search Google through **Serper.dev** (about $1 per 1,000 searches): add the key in **Settings → Google Maps & search**. Without a key, writers paste the top results' links instead.
6. Listings: fill in **Local Rocket → a client → Listings → The right details** once, add the links to each directory listing, then press **Check all listings**. *Send to Google* needs the Google profile linked; *Send to website* needs plugin 1.7.0.

## Ubersuggest (rankings, keyword ideas, AI visibility)

1. Deploy as usual and run migrations. Restart **worker** and **beat**: beat checks for new numbers at 5:25 every morning.
2. Open **SEO → Ubersuggest** (or the link in Settings), press **Connect Ubersuggest** and sign in with the agency's account.
   `DOMAIN` in `.env` must be the address you open Query Rocket at, because Ubersuggest sends you back there.
3. Sites with the same address as an Ubersuggest project are matched by themselves. For the rest, open the site's **Keywords** tab and pick one.
4. Query Rocket only reads. Add or remove keywords, towns and competitors in Ubersuggest itself.
5. It uses the plan's normal limits. Each new keyword idea search uses one daily search; the same search is free again for a day.
6. Links from other sites are read once a week per site. **Links** hides link-farm spam and says how much it hid.
7. On a page, **Compare** reads the three sites above it in Google. It opens each page once and skips sites whose robots.txt says no.

## The new layout (one app, January 2027)

1. One menu for everything: SEO, Local and reviews, Leads, Data and reports. The separate Rocket names are gone from the menu.
2. **Content, Social, Email, Client success and Billing are put away.** Their pages are out of the menu and their scheduled jobs
   (scheduled posts, scheduled emails, content reminders, the success email) don't run. Nothing is deleted. To bring them back, add
   `SHOW_RETIRED_AREAS=true` to `.env` and run `docker compose up -d`. Billing stays reachable at its old address.
3. **Clients and plans**: tick **This is us** on GearBoost, so its leads show under *Leads → Our own sales*, apart from clients' leads.
4. **Leads → Contacts** is the contact book. Exports are written to the security log with who took them.

## Technical fixes (plugin 1.9.0)

1. Deploy as usual and run migrations (`core` 0035).
2. Update **Query Rocket Connector** to 1.9.0 on each client site. Sites on 1.8.0 see it on the WordPress Plugins screen
   (press *Check again* under Dashboard → Updates if it isn't there yet). Older ones need the zip uploaded once.
3. **Fixes** lists only changes that can be approved. **Fixes → Need to fix** has steps for everything else.
4. New fixes: main headings, files over http, broken structured data, sitemap entries, llms.txt, blocked AI crawlers, missing
   canonicals, and showing a hidden page again. The page itself is never edited, so *Roll back* undoes each one cleanly.
5. Main heading, AI crawler and "Show on Google" changes are never approved in bulk or by autopilot.

## If a stage misbehaves

Switch its area off under **Clients → Areas on this server**. That hides it everywhere without losing data. For
anything worse, go back to the previous version:

```bash
cd ~/query-rocket
docker compose exec web python manage.py migrate core 0030   # undo the new database columns first
docker compose exec web python manage.py migrate crm 0003
git log --oneline -5           # find the commit before the merge
git checkout <that-commit>     # go back to it
docker compose up -d --build
```

Undo the database first, while the new code is still running: older code can't save pages while the new columns are there.
This drops only what the update added (Ubersuggest numbers, contact tags, the export log).
