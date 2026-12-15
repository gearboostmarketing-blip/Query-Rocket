# Query Rocket — The Complete Guide

Everything you need to deploy Query Rocket, connect your first client, and run it week to week. Read Parts 1 and 2 before deploy day; Part 3 is the step-by-step you follow on the day.

---

## Part 1 — What you have

### The files

| File | What it is |
|---|---|
| `query-rocket.zip` | The whole hub: dashboard, crawler, AI fix engine, Google sync, autopilot, tests, Docker setup. Also contains the plugin, the Claude skill, and this guide. |
| `query-rocket-connector.zip` | The WordPress plugin you upload to each client site. |
| `gearboost-seo-writing.zip` | The Claude skill for writing titles and descriptions by hand in Claude. Optional. |
| `seo_writing_guide.md` | How Query Rocket writes. Read it once; it's your agency's SEO voice. |

### How the pieces fit

- **The hub** runs on its own DigitalOcean droplet at an address like `hub.gearboostmarketing.com`. It crawls sites, pulls Google data, writes and reviews fixes with AI, and shows you everything in the dashboard.
- **The plugin** runs on each client's WordPress site (on Cloudways, as they are now). It only acts when the hub sends a signed, approved change, and it logs every change so it can be undone.
- **Google** (Search Console and GA4) is read-only. Query Rocket never changes anything in Google.
- **Anthropic's API** does the AI work. You pay per use (roughly $1 to $3 per site per month once running).

### What happens automatically once it's running

| When | What |
|---|---|
| Nightly, 2:15 a.m. | Recrawls any site not crawled in the last 7 days, then runs autopilot where it's on |
| Every hour | Sends approved fixes that were waiting, retries anything stuck |
| Daily, 5 a.m. | Pulls Search Console and GA4 data |
| Daily, 6 a.m. | Checks results on fixes applied 31+ days ago; rolls back autopilot titles/descriptions that hurt clicks |
| Monday, 7 a.m. | Emails the weekly report |

---

## Part 2 — Before deploy week (about an hour, spread out)

Doing these ahead of time means deploy day is just following steps.

### 1. Decide the hub's address

Pick a subdomain you control, e.g. `hub.gearboostmarketing.com`. You'll point it at the server on deploy day.

### 2. Get an Anthropic API key and set a spending limit

1. Go to **console.anthropic.com** and sign in or create an account.
2. Add a payment method under **Billing**, and buy a small amount of credit (e.g. $20) to start.
3. Set a **monthly spend limit** (e.g. $50) so a mistake can never surprise you.
4. Under **API Keys**, create a key named "Query Rocket" and save it somewhere safe (a password manager). You'll paste it into the server's settings.

### 3. Put the code in a private GitHub repository

The server downloads the code from GitHub, and updates later come the same way.

1. Create a free account at **github.com** if you don't have one.
2. Click **New repository**. Name it `query-rocket`. Choose **Private**. Don't add a README. Create it.
3. Unzip `query-rocket.zip` on your computer. You get a folder called `query-rocket`.
4. Upload the code. Easiest way: install **GitHub Desktop**, choose **File → Add local repository**, pick the `query-rocket` folder, let it create the repository, then **Publish** to the private repo you made.
   Command-line alternative, run inside the `query-rocket` folder:
   ```bash
   git init
   git add .
   git commit -m "Query Rocket v1"
   git branch -M main
   git remote add origin https://github.com/YOUR_GITHUB_USERNAME/query-rocket.git
   git push -u origin main
   ```
5. Check on github.com that you see folders like `core`, `queryrocket`, `wordpress-plugin`, and that there is **no** `.env` file (there shouldn't be; it's excluded on purpose).

### 4. Choose your first test client

Pick one client site you know well, on WordPress with Rank Math, ideally not your most sensitive client. You'll run Query Rocket there for two weeks before adding others. If it's built with Oxygen, even better: that's the part most worth testing.

### 5. Optional: email for the Monday report

If you want the weekly email from day one, have SMTP details ready (Google Workspace, Mailgun, or Postmark all work). You can skip this and add it later.

### 6. Read the writing guide

Open `seo_writing_guide.md` and change anything that doesn't sound like GearBoost. Every AI fix follows it. If you change it, commit the change to GitHub before deploy day.

---

## Part 3 — Deploy day (about 2 to 3 hours the first time)

Follow these in order. Commands go in your computer's terminal (Terminal on Mac, Windows Terminal or PowerShell on Windows) unless it says you're on the server. Copy and paste them exactly, replacing anything in CAPITALS or `yourdomain` with your own values.

If anything errors, stop and send me the exact message or a screenshot.

### Step 1 — Create an SSH key on your computer (skip if you have one)

```bash
ssh-keygen -t ed25519 -C "jared-laptop"
```

Press Enter to accept the default location and set a passphrase. Then show the public key so you can copy it:

```bash
cat ~/.ssh/id_ed25519.pub
```

---

### Step 2 — Create the droplet

In DigitalOcean: **Create → Droplets**.

| Setting | Choose |
|---|---|
| Region | New York or whichever is closest to most clients |
| Image | Ubuntu 24.04 LTS |
| Size | Basic, Regular, **2 vCPU / 4 GB RAM** (around $24/month) |
| Authentication | SSH Key → add the public key from Step 1 |
| Backups | Turn on weekly backups (adds about 20% to the price, worth it) |
| Monitoring | Turn on (free) |
| Hostname | `query-rocket-hub` |

Why 4 GB: the crawler runs a real browser (Playwright), and together with the database and AI job workers, 2 GB gets tight. You can resize up later in a few clicks if needed.

Copy the droplet's **IP address** once it's created.

---

### Step 3 — Point your subdomain at the droplet

Wherever your domain's DNS is managed (Cloudflare, your registrar, or DigitalOcean), add:

| Type | Name | Value |
|---|---|---|
| A | `hub` | your droplet IP |

If you use Cloudflare, set it to **DNS only (grey cloud)** for now, so HTTPS certificates can be issued in Step 9. You can switch the proxy on later.

DNS can take a few minutes to update. Check it with:

```bash
ping hub.yourdomain.com
```

---

### Step 4 — First login and create your own user

```bash
ssh root@YOUR_DROPLET_IP
```

Update the system and create a non-root user:

```bash
apt update && apt upgrade -y
adduser jared
usermod -aG sudo jared
rsync --archive --chown=jared:jared ~/.ssh /home/jared
```

Open a **second terminal window** and confirm you can log in as the new user before going further:

```bash
ssh jared@YOUR_DROPLET_IP
```

From here on, always log in as `jared`, not root.

---

### Step 5 — Lock down the server

**Firewall** (only SSH, HTTP, and HTTPS allowed in):

```bash
sudo ufw allow OpenSSH
sudo ufw allow 80
sudo ufw allow 443
sudo ufw enable
```

**Disable root login and password login.** Open the SSH config:

```bash
sudo nano /etc/ssh/sshd_config
```

Find and set these lines (remove any `#` at the start):

```
PermitRootLogin no
PasswordAuthentication no
```

Save (Ctrl+O, Enter, Ctrl+X) and restart SSH:

```bash
sudo systemctl restart ssh
```

**Block repeated login attempts and turn on automatic security updates:**

```bash
sudo apt install -y fail2ban unattended-upgrades
sudo dpkg-reconfigure -plow unattended-upgrades
```

Choose **Yes** when asked.

**Add swap memory** (a safety net if the crawler spikes memory):

```bash
sudo fallocate -l 2G /swapfile
sudo chmod 600 /swapfile
sudo mkswap /swapfile
sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

---

### Step 6 — Install Docker

```bash
sudo apt install -y ca-certificates curl git
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo usermod -aG docker jared
```

Log out and back in so the Docker permission takes effect, then check:

```bash
docker --version
docker compose version
```

---

### Step 7 — Get the code onto the server

Create a key that lets the server read (but not change) your private repository:

```bash
ssh-keygen -t ed25519 -C "query-rocket-droplet" -f ~/.ssh/github_deploy
cat ~/.ssh/github_deploy.pub
```

In GitHub: open the Query Rocket repo → **Settings → Deploy keys → Add deploy key**. Paste the key, name it "DigitalOcean hub", and leave **Allow write access** unchecked.

Tell the server to use that key for GitHub:

```bash
cat >> ~/.ssh/config << 'EOF'
Host github.com
  IdentityFile ~/.ssh/github_deploy
  IdentitiesOnly yes
EOF
```

Clone the repo (replace with your GitHub username):

```bash
cd ~
git clone git@github.com:YOUR_GITHUB_USERNAME/query-rocket.git
cd query-rocket
```

---

### Step 8 — Set up Google access (Search Console + GA4)

This is done once in the Google Cloud Console, using the Google account that has access to your clients' properties.

1. Go to **console.cloud.google.com** and create a project called **Query Rocket**.
2. Under **APIs & Services → Library**, enable:
   - Google Search Console API
   - Google Analytics Data API
   - Google Analytics Admin API (lets the hub list your GA4 properties)
3. Under **OAuth consent screen**:
   - User type: **Internal** if you use Google Workspace, otherwise **External**.
   - App name: Query Rocket. Add your email as support and developer contact.
   - If External, add your own Google account as a test user, then **publish the app to production**. Apps left in "Testing" mode lose their Google connection every 7 days. For your own use, you'll see an "unverified app" warning when you sign in; click **Advanced → Continue**.
4. Under **Credentials → Create credentials → OAuth client ID**:
   - Type: Web application.
   - Authorized redirect URI: `https://hub.yourdomain.com/google/callback/` (the exact path will be confirmed in the build).
5. Copy the **Client ID** and **Client secret** for the next step.

---

### Step 9 — Configure and launch

Create the settings file from the template in the repo:

```bash
cp .env.example .env
nano .env
```

Generate strong random values for the secret key and database password:

```bash
openssl rand -base64 48
```

Run it twice and use one for each. Fill in `.env`:

```
DOMAIN=hub.yourdomain.com
DJANGO_SECRET_KEY=paste-first-random-value
DJANGO_DEBUG=False
DJANGO_ALLOWED_HOSTS=hub.yourdomain.com

POSTGRES_DB=queryrocket
POSTGRES_USER=queryrocket
POSTGRES_PASSWORD=paste-second-random-value

REDIS_URL=redis://redis:6379/0

ANTHROPIC_API_KEY=your-anthropic-key
GOOGLE_CLIENT_ID=from-step-8
GOOGLE_CLIENT_SECRET=from-step-8

AUTOPILOT_PAUSED=False
REPORT_EMAIL_TO=you@gearboostmarketing.com
DEFAULT_FROM_EMAIL=Query Rocket <reports@yourdomain.com>
EMAIL_HOST=smtp.example.com
EMAIL_PORT=587
EMAIL_HOST_USER=
EMAIL_HOST_PASSWORD=
EMAIL_USE_TLS=True
```

The email lines are for the Monday report. Any SMTP service works (Google Workspace, Mailgun, Postmark). Leave `EMAIL_HOST` blank to skip email for now.

Lock the file so only you can read it:

```bash
chmod 600 .env
```

Build and start everything:

```bash
docker compose up -d --build
```

The first build takes several minutes because it installs the browser for the crawler. Then set up the database and your login:

```bash
docker compose exec web python manage.py migrate
docker compose exec web python manage.py collectstatic --noinput
docker compose exec web python manage.py createsuperuser
```

Then run the built-in tests. All 84 should pass in a few seconds; if any fail, send me the output before going further:

```bash
docker compose exec web python manage.py test core
```

Visit **https://hub.yourdomain.com**. Caddy (the web server in the stack) gets the HTTPS certificate automatically the first time the site is reached. Log in with the account you just created.

---

### Step 10 — Connect Google

In Query Rocket, open **Google data → Connect a Google account** and sign in with the account that can see your clients' Search Console and GA4. Then, on each site, click **Connect Google data** and pick its properties. The first sync pulls about four months of history.

---

### Step 11 — Install the plugin on each client site

For each client site:

1. In WordPress: **Plugins → Add New → Upload Plugin**, choose `query-rocket-connector.zip`, install, and activate.
2. Open **Settings → Query Rocket** and copy the connection key.
3. In Query Rocket, open the site, click **Connect WordPress**, paste the key, and connect.

Cloudways note: the plugin clears Breeze and Varnish after each change automatically. If a site sits behind Cloudflare with a strict firewall rule, allow `/wp-json/query-rocket/` for the hub's IP address.

Start with one site. Approve fixes by hand for a couple of weeks before turning on autopilot anywhere.

---

### Step 12 — Nightly database backups

Droplet backups are weekly. Add a nightly database backup so you never lose more than a day of fix history:

```bash
mkdir -p ~/backups
nano ~/backup.sh
```

Paste:

```bash
#!/bin/bash
cd ~/query-rocket
docker compose exec -T db pg_dump -U queryrocket queryrocket | gzip > ~/backups/qr-$(date +%F).sql.gz
find ~/backups -name "qr-*.sql.gz" -mtime +14 -delete
```

Make it run every night at 3 a.m. server time:

```bash
chmod +x ~/backup.sh
crontab -e
```

Add this line at the bottom:

```
0 3 * * * /home/jared/backup.sh
```

Optional but recommended later: copy these backups off the server to DigitalOcean Spaces, so a lost droplet doesn't take the backups with it.

---

### Emergency stop

To halt autopilot on every site at once, set `AUTOPILOT_PAUSED=True` in `.env`, then:

```bash
docker compose up -d
```

Every applied change can still be rolled back from the fix queue.

---

### Updating after new code is pushed

Every time we finish a phase or fix something:

```bash
cd ~/query-rocket
git pull
docker compose up -d --build
docker compose exec web python manage.py migrate
docker compose exec web python manage.py collectstatic --noinput
docker compose restart worker beat
```

The last line makes sure the scheduler picks up new scheduled jobs (like the weekly index check).

---

### Everyday commands

| Task | Command |
|---|---|
| See what's running | `docker compose ps` |
| Watch the live logs | `docker compose logs -f` |
| Logs for just the AI/crawl workers | `docker compose logs -f worker` |
| Restart everything | `docker compose restart` |
| Stop everything | `docker compose down` |
| Check disk space | `df -h` |
| Check memory | `free -h` |

---

### Troubleshooting

**Site won't load / no HTTPS.** Check DNS points to the droplet (`ping hub.yourdomain.com`), ports 80 and 443 are open (`sudo ufw status`), and Cloudflare proxy is off during first setup. Then check `docker compose logs caddy`.

**"Bad Request (400)".** The domain in `DJANGO_ALLOWED_HOSTS` doesn't exactly match the address you visited.

**Crawls fail or the server freezes.** Usually memory. Check `free -h`. Lower the number of crawler workers in `.env` or resize the droplet to 8 GB in DigitalOcean (Power off → Resize → Power on).

**Google connection stops working after a week.** The OAuth app is still in Testing mode. Publish it to production (Step 8, point 3) and reconnect.

**Locked out of SSH.** Use the **Recovery Console** in the DigitalOcean droplet page, which works even without SSH.

---

### Security notes

- Never publish the database or Redis ports in `docker-compose.yml`. Docker can open ports that bypass the firewall, so only Caddy should expose 80 and 443.
- Never commit `.env` to GitHub. The repo's `.gitignore` will exclude it.
- The WordPress plugin connects with its own per-site token, so the hub never stores client WordPress passwords.
- If a token or key is ever exposed, rotate it: the Anthropic key in the Anthropic console, Google credentials in Cloud Console, and plugin tokens from the hub dashboard.

---

### Reference: how the pieces fit

The build will include these files in the repo. They're shown here so you know what's running.

**docker-compose.yml (simplified)**

```yaml
services:
  caddy:
    image: caddy:2
    ports: ["80:80", "443:443"]
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile
      - caddy_data:/data
    depends_on: [web]
    restart: unless-stopped

  web:
    build: .
    command: gunicorn queryrocket.wsgi:application --bind 0.0.0.0:8000 --workers 3
    env_file: .env
    depends_on: [db, redis]
    restart: unless-stopped

  worker:
    build: .
    command: celery -A queryrocket worker --concurrency 2 --loglevel info
    env_file: .env
    depends_on: [db, redis]
    restart: unless-stopped

  beat:
    build: .
    command: celery -A queryrocket beat --loglevel info
    env_file: .env
    depends_on: [db, redis]
    restart: unless-stopped

  db:
    image: postgres:16
    env_file: .env
    volumes: [pg_data:/var/lib/postgresql/data]
    restart: unless-stopped

  redis:
    image: redis:7
    restart: unless-stopped

volumes:
  pg_data:
  caddy_data:
```

**Caddyfile**

```
hub.yourdomain.com {
    reverse_proxy web:8000
}
```

| Service | Job |
|---|---|
| caddy | Web server, handles HTTPS certificates automatically |
| web | The Django dashboard and the API the WordPress plugin talks to |
| worker | Runs crawls, AI fix proposals, reviews, and Google data pulls in the background |
| beat | The scheduler: nightly crawls, 5 a.m. Google sync, 6 a.m. result checks, Monday 7 a.m. report |
| db | PostgreSQL, stores sites, pages, fixes, approvals, rollback history |
| redis | The job queue between web, beat, and worker |


---

## Part 4 — Your first client, start to finish

### 1. Add the site

1. Log in at `https://hub.yourdomain.com`.
2. On **Client sites**, enter the client name, the homepage URL exactly as it appears in the browser (https, with or without www, whichever the site actually uses), and a page limit (500 is fine for most). Click **Add and crawl**.
3. The site page shows a progress bar. Most small sites finish in 2 to 10 minutes.

### 2. Confirm the business profile

On the site page, the purple **What Query Rocket understood** card shows the business name, type, phone, address, hours, services, and areas the AI found.

1. Click **Review and confirm**.
2. Correct anything wrong. Check the phone and address carefully; they go into schema.
3. Uncheck **Serves customers locally** for online-only businesses.
4. Click **Save and confirm**. From now on, crawls never overwrite it.

### 3. Read the issues

**What needs attention** lists problems grouped by type, worst first. Red is critical, orange is a warning, purple is a notice. Click any group to see every page affected and the Google or Rank Math rule behind it. Click a page to see how it looks in Google, with pixel-width bars for the title and description.

### 4. Connect Google data

1. Click **Connect Google data** on the site page (the first time, it asks you to sign in with Google).
2. Pick the site's Search Console property and GA4 property. Click **Save and sync**.
3. Within a few minutes, **Search performance** shows clicks, impressions, position, organic sessions, and key events, plus **Closest wins**: searches the site ranks 5 to 20 for.

#### Agencies, clients and sites

Query Rocket keeps three levels, all worked from one dashboard:

- **Agency**: who the work is for. GearBoost Marketing for your own clients, and a partner agency (like Cache Copy & SEO) for white-label work. Both are created when you update; add more on the **Clients** page.
- **Client**: the business. It has one SEO plan, one monthly checklist and one monthly report, all kept on its **main site**.
- **Site**: one WordPress install. Each site is crawled, fixed, connected to its own plugin and put on autopilot on its own.

Every site already in Query Rocket becomes its own client when you update. Open **Clients** in the sidebar to put each client under its agency.

#### A client with more than one site (a main site and a shop)

Some clients run two WordPress sites, like `godscountrymaples.com` and `shop.godscountrymaples.com`:

1. **Add the second site.** On the dashboard, type the client's name in **Client** when adding it (for a site that's already added, set **Client** at the bottom of its **Google data** page). On the **Clients** page, pick the **Main site**.
2. **Install the plugin on both sites.** Each has its own connection key on its **WordPress** page, because fixes are written to one install at a time.
3. **Google.** Both sites can use the same properties. A Search Console domain property (`sc-domain:godscountrymaples.com`) covers the shop too, and one GA4 property can track both. Query Rocket splits the numbers by address, so each site gets only its own pages and nothing is counted twice.
4. **One plan, checklist and report.** Change the SEO plan on either site or on the Clients page and both follow. The checklist lives on the main site and shows both sites' tasks, each tagged with its address. Business-wide tasks (local, off-page, content, reporting) appear once. The monthly report combines both sites' numbers and fixes and goes to the main site's report emails.
5. **Map pack and AI visibility.** These track the business listing, so set them up once, on the main site.
6. **Results.** In the **Site** menu, pick the client to see both sites together, or an agency to see all its clients. CSV exports follow the same choice.
7. **Links between the two sites.** A fix that links one site to the other is checked against the other site's last crawl, so a dead shop page is caught before it goes live.

### 5. Connect WordPress

1. On the client's WordPress: **Plugins → Add New → Upload Plugin**, upload `query-rocket-connector.zip`, **Activate**.
2. Go to **Settings → Query Rocket** and copy the connection key.
3. In Query Rocket, click **Connect WordPress** on the site page, paste the key, click **Connect**.
4. It should say **Connected** and show Rank Math (or Yoast). It then reads each page's SEO fields in the background.

If it fails, see Troubleshooting in Part 7.

### 6. Generate your first fixes

1. Click **Fixes**, then **Find new fixes**. The AI writes up to 40 fixes, each checked by code and reviewed by a second AI. Give it a few minutes.
2. Each fix card shows **Now** and **Change to**, why, the rule it follows, how many checks it passed, and the reviewer's verdict.

### 7. Review fixes like an editor

For the first two weeks, review every fix yourself. This is also how you teach autopilot what to trust.

- **Approve** if you'd happily put it on the client's site today.
- **Edit** if it's close. Your edit is rechecked; if it fails a check (too wide, duplicate), you'll see why.
- **Reject** if it's wrong, bland, or not better than what's there.
- The **Rejected** tab shows fixes the checks or reviewer blocked, with the reason. You can approve one anyway if you disagree, as long as it passes the safety checks.

Approved fixes go to WordPress right away. Watch them move to **Approved and live**:
- **Live and verified** means Query Rocket loaded the real page and saw the change.
- **Applied, not verified** after a few hours means something on the page (theme, builder, cache) is overriding it. Check the page; roll back if needed.
- **Failed** shows the reason, e.g. someone edited that field by hand since the crawl, so Query Rocket refused to overwrite them.

### 8. Check the live site

After your first few fixes, open the client's pages in a private browser window, view the page source, and confirm the title and description changed. Check that nothing looks different to visitors (titles and descriptions don't change the visible page).

### 9. Roll back if you need to

Any live fix has a **Roll back** button. The previous value returns immediately. The client's WordPress also keeps its own log under **Settings → Query Rocket**.

### 10. Indexing and speed

Each site's **Overview** has an **In Google** panel:

- **Indexing:** once a week, Query Rocket asks Search Console about each page that should be in Google (up to 150 pages a run, inside Google's 2,000 a day). Pages that aren't indexed show up as issues with Google's reason, like "Crawled, currently not indexed". **Check indexing now** asks again straight away.
- **Mobile speed:** once a month, the homepage and the pages with the most search clicks (8 per site) go through Google's PageSpeed Insights. You see the score, whether real visitors find it fast, and the biggest wins. **Test speed now** runs it again.

PageSpeed works without a key, but it's rate limited. For a higher limit, create a free PageSpeed Insights API key in Google Cloud and add it in **Settings**, or as `PAGESPEED_API_KEY=` in `.env`.

### 11. New fix types (plugin 1.3)

- **Internal link:** for orphan pages, pages Google hasn't found yet, and service pages with few links. Query Rocket picks a related page, and the AI chooses words that are *already on it* to turn into the link. No text is added or reworded.
- **Link through a redirect:** links that hop through a redirect get pointed straight at the final page. Worked out by code, so it runs even with AI off.
- **301 redirect:** missing pages that still get links or clicks are redirected to the closest live page. The redirect only fires while the address is still "not found", so a real page always wins.
- **Canonical:** a canonical pointing at a broken, redirecting, or noindex page is set back to the page itself.

These need the **Query Rocket Connector 1.3.0** plugin. Upload the new `query-rocket-connector.zip` over the old one (Plugins → Add New → Upload). The connection stays. The WordPress screen in Query Rocket shows **Update to 1.3.0** until it's done. Internal links, 301s and canonicals always wait for your approval; links through a redirect can join autopilot once you've approved 10.

### 13. Monthly checklists and plans

Each client has an SEO plan (Essentials, Growth or Authority), set on their **Checklist** tab. Their monthly list holds that plan's tasks; Growth includes Essentials, Authority includes both. Every task links to where it's done (a Query Rocket screen, the live site, or the right Search Console report). Tasks Query Rocket can confirm show **Looks done**, and tick themselves on autopilot sites. Ranking tasks show **Ready to review** with the short list on **Rankings to review**. Edit tasks and plans under **Checklists → Edit the checklist**.

### 13a. Areas, team access and marketing plans

Query Rocket is split into **areas**: SEO and Local today, with Data, CRM, Content, Email, Social and Client success coming. Three switches decide who sees an area:

1. **On this server.** Owners turn an area on under **Clients → Areas on this server**, after it's deployed.
2. **In the client's plan.** Each client's **Plan** page ticks the areas they pay for.
3. **In the person's access.** **Settings → Team → Edit** ticks which areas each person can open. Owners see everything. Only owners change this. Example: give Tristan SEO only, and Local (and anything new) never appears for him, even by typing the address.

On a client's pages, the bar at the top shows the client, a site picker (for clients with several sites), the area tabs, then that area's own tabs.

**Marketing plans.** **Clients → Marketing plans** holds plans you reuse, like "Local Starter" or "Growth + Social". Each has its areas, SEO tier, a suggested price, and **what it delivers**: "Facebook posts, 3 a week", "Monthly planning meeting, 1 a month". Pick one when adding a site for a new client, or apply it on the client's **Plan** page (top of any client page). The client gets its own copy you can tailor. Changing the plan template later doesn't change clients already on it. A plan price fills in a directly billed client's price only when none is set yet.

**Every area has its own monthly checklist** (its **Checklist** tab). Plan commitments sit at the top of the right area's checklist each month ("Facebook posts: 12 this month"), assigned to whoever usually does them. Edit standing tasks per area under **Checklists → Edit the checklist**.

**Closing out a month.** At the bottom of a client's checklist, **Close out December** marks the month finished. A month is only billed once it's closed out **and** at least 75% of its tasks (every area, every site) are done.

### 13b. Billing (owners only)

**Operator → Billing.** Stripe does the charging; Query Rocket works out the amounts.

- **Your own clients** pay the monthly price you set under **Prices & setup**, plus $35 for each site after the first.
- **Partner agencies** (Cache Copy & SEO) get one invoice for all their clients at wholesale: Essentials $75, Growth $85, Authority $120, plus $35 per extra site. Rates are editable.
- **Billed after the work.** Billing opens on last month. A client is only billed for a month that's closed out with 75%+ done. Wholesale clients that aren't ready are listed as held and left off the agency's invoice (no override). For your own clients, **Bill anyway** lets one through, and it's recorded.
- **Create drafts → review → Send.** Drafts appear in Stripe first. **Send** has Stripe email the payer a link to pay. Paid, failed and voided update on their own. A client can only be invoiced once per month, even if a button is pressed twice.

**Setting up Stripe** (once): in Stripe, **Developers → API keys**, copy the secret key (start with the test key, `sk_test_…`). In **Developers → Webhooks**, add the endpoint shown on **Prices & setup** and pick the invoice events listed there, then copy its signing secret (`whsec_…`). Paste both into **Prices & setup → Stripe**. Test mode shows a yellow banner on the Billing page.

### 13b-1. Local: Google Business Profile and reviews

Each client's **Local** area has **Map pack**, **Reviews**, **Google profile** and a **Checklist**.

- **Google profile:** press **Connect with Google** once with an account that manages the client's profile, and allow "manage your business listings". Then **Find the client's profile** and **Link** it. Query Rocket pulls 90 days of views (Maps and Search), calls, direction requests and website clicks, plus every review, and refreshes each morning. The numbers also feed the Data dashboard. Google has to approve Business Profile API access for your Google Cloud project once (a short form in their docs); until then Google answers with a quota of 0.
- **Reviews:** **Needs a reply** lists every unanswered review. **Draft with AI** writes a short reply in the owner's voice; low ratings get an apology and an invitation to call. Edit it, then **Post reply** puts it on Google. Nothing posts by itself.
- **Asking for reviews:** on a won lead in the CRM, **Ask for a Google review** sends the review link by email or text (text needs registered texting). Each customer is only asked once.

### 13b-2. AIEO and agent readiness (SEO → AIEO)

**AIEO** means getting the business named and cited when people ask ChatGPT, Perplexity, Gemini and Claude. Each client's main site has an **AIEO** tab next to AI visibility:

- **AIEO score** (0–100) from the latest AI visibility scan: named in answers (half), site cited (30%), named early (20%), with the previous score beside it.
- **What to do next:** after every scan, Query Rocket turns what it found into actions:
  - the sources AI trusted instead ("Get Joe's Auto onto yelp.com"),
  - wrong facts it repeats,
  - questions where the business is never named ("Answer on the site: …"),
  - AI search engines blocked by robots.txt,
  - Bing Places and Apple Business Connect listings.

  **Add to checklist** puts one on this month's SEO checklist; **Not for us** hides it. Repeats make an action stronger instead of duplicating it.
- **Sources AI trusted instead** and **Named instead** show where competitors win.
- **Can AI agents use the site?** **Check now** reads the homepage, contact page and main service or product pages for what AI agents need:
  - AI search engines allowed,
  - business schema,
  - phone, hours and prices as text,
  - labelled form fields and email/phone autocomplete,
  - no CAPTCHA puzzles on simple enquiries,
  - real buttons,
  - llms.txt.

  Each miss says how to fix it.
- **Agent test runs:** add jobs a customer's AI agent might try ("Request a quote for a 12×16 deck", "Add a half gallon of syrup to the cart"), then **Run them**. An AI agent tries each on the live site in a hidden browser and reports done, or exactly where it got stuck, with every step. It never sends anything: when it presses send, Query Rocket stops it and counts that as success. It never leaves the client's own sites. Uses the Anthropic key; roughly a few cents per job.

### 13b-3. Content calendar (Copy Rocket)

**Calendar** (left menu for everyone with Content, and each client's Content tab) shows every piece of content and every client meeting for the month.

- **Commitments fill themselves in.** A client's plan saying "Facebook posts, 3 a week" puts three Facebook slots in each week (Mon/Wed/Fri), assigned to whoever usually does them. "Blog posts, 2 a month" spaces two through the month. "Google Business Profile posts" become profile posts; emails become emails. Meetings and checklist work (like review replies) stay off the calendar. Slots are made for this month and next. If a commitment shrinks, unstarted slots go; anything already written stays.
- **This month's plan** at the top shows each commitment delivered vs promised. When every slot of a commitment is Approved or Published, its task on the monthly checklist ticks itself.
- **Drag** an item to another day to move it. **Mine** filters to yours. Late items have a red outline.
- **Writing:** open an item, pick a **framework** (comparison, cost guide, best-of, how-to, signs you need, local guide, FAQ page, service page, case study, seasonal, Google profile update or offer, social tip, customer win, LinkedIn insight, newsletter, promo email, checklist or guide lead magnet) and press **Draft with AI**. It writes in the client's voice from their profile and the plan's notes, and marks anything it can't know as [ADD: …] for you to fill. Then set the status: To write → Drafting → Ready for review → Approved → Published.
- **Blog posts and pages:** **Send to WordPress as a draft** creates (or updates) a draft post on the client's site. Review and publish it in WordPress. Needs plugin 1.5.0.
- **Lead magnets:** write it (use `- [ ]` for checklist boxes), then **Make the PDF link**. The link serves a clean, branded PDF of the approved text. Put it in the signup form's thank-you message or the welcome email.
- **Meetings:** each client's **Meetings** tab sets recurring meetings (weekly, every 2 weeks, monthly on the same weekday like "first Tuesday", quarterly) and who attends.
- **Monday email:** everyone gets their week: late items, what's due, and their meetings.

### 13b-4. Email (Mail Rocket)

Each client's **Email** area sends from the client's own domain through Amazon SES. Clients never touch AWS.

**Setup (once per client, Email → Setup):**
1. An owner connects Amazon SES once for all clients (an IAM key that can only use SES; new SES accounts start in the sandbox until AWS grants production access).
2. Add the business's **postal address**. US law requires it in every marketing email.
3. **Add a domain**, ideally a subdomain like `mail.godscountrymaples.com`. Put the three DKIM records and the DMARC record shown into the domain's DNS, then press **Check** until it says Verified (DNS can take an hour). Set the From name, the address before the @, and an optional reply-to.

**Who's on the list (Subscribers):** only people who said yes. They join from website forms that have an opt-in checkbox, or from forms named for a newsletter, signup or lead magnet. You can also add people (or import a CSV) by hand after confirming they asked. Unsubscribed, bounced and spam-complaint addresses are never emailed again and never re-added. Never import bought lists.

**Campaigns:** **New campaign**, then build it from blocks (heading, text, button, image, two columns, divider, space) with a live preview. Text takes **bold**, *italic*, [links](https://…) and `{{first_name|there}}`. Pick who it goes to (everyone, customers, leads not yet customers, quiet 90+ days, or a tag), **Send me a test**, then **Schedule** or **Send now** (people who can change settings only). Every email gets the address, an unsubscribe link and one-click unsubscribe for Gmail and Yahoo. Opens, clicks, bounces and spam marks come back from SES. **Stop** halts a send midway without re-sending anyone.

**Automations:** emails that send themselves when someone subscribes (optionally only from a named form, e.g. the winter checklist), orders online, or has a lead won, with a wait in days before each email. Good first ones: a welcome series that delivers the lead magnet PDF link; thanks plus a review ask a day after a job; a "time for your next service" email months after an order.

**Safety:** if more than 5% of the last 1,000 emails bounce, or more than 0.1% are marked as spam, the client's sending pauses itself with the reason. Clean the list, then **Unpause** on Setup. Email numbers (sent, opened, clicked, unsubscribes, new subscribers) feed the Data dashboard.

### 13b-5. Social (Post Rocket)

Post Rocket publishes the client's **approved** social and Google profile posts from the content calendar. Nothing is ever posted that a person didn't approve.

**Connect (Social → Accounts, staff):** **Facebook and Instagram** signs in with Meta as someone who manages the client's page, then you tick which pages (and the linked Instagram professional accounts) belong to this client. **LinkedIn** works the same for a personal profile and any company pages you admin. The client's **Google Business Profile** shows up here by itself once it's linked under Local. Sign-ins are stored encrypted. LinkedIn sign-ins last about 60 days; the page shows when to reconnect.

**Posting:** write the post on the calendar as usual and approve it. On the approved post a **Publish** panel appears: tick the accounts, pick the time, add an image link (Instagram needs one) and an optional link, then **Schedule**. Every 5 minutes due posts go out; formatting is turned into plain text. A post is marked Done (and ticks its checklist line) once every account has it.

**Posts tab:** everything scheduled, published (with a link to the live post) or failed (with the reason). A failed post retries itself up to 3 times; after that press **Try again** once it's fixed. Posts per platform feed the Data dashboard.

### 13b-6. Client success (Success Rocket)

**Client success** in the left menu lists every client, the ones needing attention first, with a health score out of 100 and the reason behind it. Use it to answer "how's my account going?" on the spot.

**Health** starts at 100 and drops for things a person can fix: the month's checklist behind where it should be by today, planned posts or pieces past due, no conversation in longer than the client's check-in rhythm (30 days by default), a worried client at the last check-in, client requests running late, last month not closed out or its payment failing, and a sharp drop in leads, calls or Google clicks. 75 and up is Healthy, 50 to 74 Watch, under 50 At risk. **Needs you today** at the top lists check-ins due, late requests and worried clients.

**A client's page:** what's pulling the score down, this month's progress per area against where it should be, results for the last 30 days against the 30 before, recent conversations and open requests, and (staff) who looks after them, how often to check in and what they want out of it in their words.

**Conversations:** log every call, meeting, email, text or visit with a line on what was said, how they seemed and the next step. A *note* is for the record and doesn't count as talking to them. **Requests** are things the client asked for: pick the area and it goes onto that area's checklist this month, so it's done with the month's work and counts toward close-out. Ticking it on the checklist marks the request done. Saying no needs a reason, so you can tell them.

**Share an update:** makes a read-only link (no login) showing this month's work done, their plan's pieces delivered, results, what's coming up and their requests, with an optional note from you. It never shows the health score, billing or your notes. Links stop working after 90 days or when you turn them off; you can see how often each was opened.

**Morning email:** at 7:40 whoever looks after a client gets one email listing their clients with a check-in due, late requests or an at-risk score. Owners get it for clients nobody is assigned to. No email on days nothing needs anyone.

**A future hire:** give them only the Client success area. They see every client's health, can log conversations, add requests and share updates, but can't open SEO, CRM or the other areas, and only staff can change who looks after a client.

### 13c. Data (first-party visitor data)

Data shows each client's own website traffic and leads, collected by the Query Rocket Connector plugin (1.4.0 or newer) on the client's own domain. It stays with that client and is never shared.

**Turn it on:** owners switch on **Data** under **Clients → Areas on this server**, tick Data on the client's **Plan**, and give team members Data access if they need it. Then open the client's **Data → Setup** and press **Turn on collection** for each site. Choose how consent is asked:
- **Notice** (default): visits are measured, with a small "This site measures visits" bar offering **No thanks**.
- **Ask first**: visitors stay anonymous until they press **Yes**.
- **No banner**: the site already has its own consent tool (it sets `window.qrConsent = false` to opt someone out).

Logged-in editors are never counted. Browsers that send Global Privacy Control are marked "don't share".

**Dashboard** (Data's first tab) is the one place every number lands, gathered every morning per client:
- Google search clicks and impressions, organic visits and conversions (GA4).
- Website visitors and actions, and online sales.
- Calls and missed calls.
- New leads, jobs won, won value, typical reply time.
- AIEO score.

Each tile shows the change against the period before and a small trend line. **Where results came from** lines up visits, site actions, calls, leads and won value by channel (Search, AI answers, Paid, Social, Email, Other sites, Direct, Google Business Profile, Print). **CSV** downloads every number. **Refresh** recalculates the last 35 days right away. Local, Social and Email numbers join the same dashboard as those areas are built.

**What's measured:** page visits and where they came from (Search, AI answers like ChatGPT and Perplexity, social, email, paid, other sites), taps on the phone number, email and directions, forms sent, and WooCommerce orders (reported by the shop itself, so amounts can't be faked).

**People:** when a visitor sends a form or places an order, they become a person, and their earlier visits on any of the client's sites join them. Open a person to see their whole journey. **Export** downloads their data. **Erase** deletes them and their activity (use it when someone asks to be forgotten). Emails and phones are stored encrypted. Activity older than 25 months is deleted automatically.

Add a line to the client's privacy policy: the site measures visits and form submissions to improve its marketing, and people can ask to have their data erased.

### 13d. CRM and calls (Lead Rocket)

The CRM fills itself. Forms and orders (from Data) and calls and texts (from tracking numbers) become **leads** without anyone typing. Each person has one open lead at a time.

- **Today** (left menu, and each client's CRM tab) lists what needs someone now. New leads waiting for a reply come first, with a timer that turns yellow at 5 minutes and red at 15. Then follow-ups that are due, quotes that have gone quiet for 3+ days, and tasks due today. **Mine** filters to yours.
- **A lead** opens with a **Briefing**: what they asked, where they found the business, which pages they read, and their calls. Underneath are **Log it** (called, texted, emailed, note), **Stage** (New → Contacted → Quoted → Won/Lost, with value and lost reason), **Next step** with a date and owner, **Tasks**, call recordings, and one timeline of everything. Logging a call, text or email on a new lead marks it answered and moves it to Contacted.
- **Pipeline** shows leads by stage, leads and wins this month, won value, typical reply time, and **won value by where the customer first came from**. That last number belongs in every report.
- **Add a lead** (Pipeline) for walk-ins and referrals.

**Call tracking** (CRM → Setup; owners buy numbers):
1. Connect Twilio once: Account SID and Auth Token from the Twilio Console (stored encrypted).
2. Set the phone calls ring, and the number printed on the website.
3. **Find numbers** by area code and **Buy** one per source you want to track: Search, AI answers, Paid search, Social, Email, Other sites, Direct, plus Google Business Profile and Print for listings and signs. Twilio bills about $1.15 a month per number plus minutes.
4. Website visitors automatically see the number for where they came from (the plugin swaps the printed number). Put the GBP number on the Google Business Profile, and the Print number on signs and trucks.

Calls play the recording notice, ring the business, and record. Pennsylvania and several other states require everyone on the call to know, so keep the message. Missed callers can leave a voicemail. **Text missed callers** only sends once the client is registered for business texting (A2P 10DLC) in Twilio. Tick **Texting is registered** after Twilio approves it, or texts get blocked.

### 14. Monthly client reports

On the 1st, Query Rocket drafts last month's report for every client (GearBoost-branded): Google visits and searches, what you did (fixes and ticked tasks), site health, Maps and AI answers for Authority clients, and next steps. Open **Reports**, pick the client, read the preview, adjust the summary, click **It looks right, approve**, then **Send to the client**. Add the client's email on the same page first. Replies and a copy go to the report address in Settings.

### 16. Master setup (owners only)

Keys and connections live under **Operator → Master setup**: the setup checklist, then AI, Google sign-in, Email, Maps and AI engines. Only owners see it. Pick AI models from the dropdowns (each says what it's good for and its cost; **Default** uses the server's `.env`, **Other model name…** takes any name). Everyday **Settings** keeps crawling, autopilot and the team.

### 15. Inviting and removing people

**Settings → Team → Invite a person.** Enter their email (and name). They get an email with a link to pick their own username and password; the link works once, for 7 days. If email isn't set up, Query Rocket shows the link with a **Copy** button so you can text it. **Resend** sends a fresh link (the old one stops working); **Cancel** kills it.

**Edit** (next to each person) changes their name, email, or whether they can change settings; **Remove from team** is in there too. **Remove** stops someone logging in but keeps their name on past work. Removed people sit under **Removed people**: **Restore** gives them their old login back; **Delete for good** erases the account after you type their username (their name drops off past fixes, tasks and reports). Only owners can change an owner's account.

### 12. Fix it yourself

Broken links, redirects and links don't have to wait for the AI. On a site's **Fixes** page, open **Fix it yourself**, choose what to fix, and pick the page from the list (start typing an address). Issues that can be fixed this way also have a **Fix it yourself** link that fills the form in for you.

Code still checks your change, then it goes straight to the site. Fixes you write yourself don't count toward autopilot. When editing a waiting fix for a link or redirect, the box also suggests the site's pages as you type.

---

## Part 5 — Your weekly routine (15 to 30 minutes)

1. **Monday:** read the weekly email. It shows fixes applied, rollbacks, results, what's waiting, and critical issues per site.
2. **Open the Fix queue** (left menu). The badge shows how many are waiting. Work through each site.
3. **Check "Applied, not verified"** fixes on the Approved tab. These usually point to a theme, builder, or cache issue on that site.
4. **Look at Closest wins** on your main clients. Those searches are where new content or page improvements pay off fastest.
5. **Glance at critical issues.** Broken links and pages returning errors often come from site edits by clients or other plugins.

Monthly: check your Anthropic Console usage against the spending limit, and your DigitalOcean backups.

---

## Part 6 — Rolling out autopilot safely

Autopilot is off for every site until you turn it on, and each fix type unlocks only after you've shown it's trustworthy.

**Unlock rules (across all your sites):**
- Image alt text, focus keywords, schema, and filling in *missing* titles and descriptions unlock at **10 approved at 90% or better**. Edits count against the score.
- Rewriting *existing* titles and descriptions unlocks at **20 approved at 95%**, and is a separate checkbox.
- Homepages, pinned pages, and broken links **always** wait for you.

**Suggested rollout:**
1. **Weeks 1 to 2:** approve by hand on your test client only. Aim for at least 10 image alt fixes and a handful of titles and descriptions.
2. **Week 3:** add 2 or 3 more clients. Keep approving by hand.
3. **Week 4:** on your test client, open **Autopilot**, turn it on for image alt text only, keep "Roll back automatically" checked.
4. **After a month of results:** add more fix types and more sites as the **Hurt results** column stays at zero.
5. **Rewriting existing titles** last, and only on sites where the 28-day results have been positive.

**Pinning pages:** to protect a page forever (a client's favorite landing page, a legal page), go to `https://hub.yourdomain.com/admin/`, open **Pages**, filter by site, tick **Pinned**, and save.

### Oxygen page builder edits

On Oxygen sites, alt text and links often live inside Oxygen's own data. To let Query Rocket edit them:

1. Approve at least 10 image alt fixes at 90%+ (anywhere).
2. On the client's WordPress: **Settings → Query Rocket → Allow Query Rocket to edit image alt text and links inside Oxygen page builder data**, then Save.
3. In Query Rocket: the site's **Connect WordPress** screen, click **Test connection**, then tick **Allow Query Rocket to edit Oxygen page data** and Save.

Test this first on an OXpress-built page you don't mind breaking. Approve one alt fix, check the page in Oxygen and on the live site, then try **Roll back** and confirm the page returns exactly to how it was. If Query Rocket says it can't find builder data on an Oxygen page, tell me the meta key OXpress writes to and it's a one-line addition.

---

## Part 7 — Troubleshooting

### Deploying

| Problem | Fix |
|---|---|
| `Permission denied (publickey)` when logging in | You're using a different computer or key. Use the droplet's **Recovery Console** in DigitalOcean, or add your key to `/home/jared/.ssh/authorized_keys`. |
| `permission denied` running docker | Log out and back in after Step 6 so the docker group applies. |
| Build fails partway | Run `docker compose up -d --build` again; network hiccups during the browser download are common. If it fails the same way twice, send me the last 30 lines. |
| Site won't load / no padlock | DNS not pointing at the droplet yet, Cloudflare proxy on (turn it grey), or ports closed. Check `ping hub.yourdomain.com`, `sudo ufw status`, `docker compose logs caddy`. |
| "Bad Request (400)" | `DJANGO_ALLOWED_HOSTS` in `.env` doesn't exactly match your address. Fix it, then `docker compose up -d`. |
| "Server Error (500)" | Run `docker compose logs web --tail 50` and send me the output. |
| Locked out of the dashboard after wrong passwords | Wait 15 minutes. It's the login protection. |

### Crawling

| Problem | Fix |
|---|---|
| Crawl fails: "Couldn't load any pages" | Site down, or a firewall blocking the hub. Whitelist the droplet's IP in Cloudways/Cloudflare/Wordfence. Your old data is kept. |
| Very few pages found | Check the homepage URL is the final address (https, www or not). No sitemap and few links also limits discovery. |
| Business profile looks wrong | Correct and confirm it on the profile screen. It won't be overwritten again. |
| "AI is off" banner | `ANTHROPIC_API_KEY` missing in `.env`. Add it, then `docker compose up -d`. |

### Google

| Problem | Fix |
|---|---|
| Sign-in error "redirect_uri_mismatch" | The redirect URI in Google Cloud must be exactly `https://hub.yourdomain.com/google/callback/` (with the slash). |
| Connection stops after 7 days | Your Google OAuth app is still in Testing. Publish it to production (deploy Step 8) and reconnect. |
| Property not in the list | That Google account can't see it. Get added as a user in the client's Search Console / GA4, then reload. |
| No data yet | Search Console data lags 2 to 3 days; brand-new properties may have none. |
| Connected Google but nothing synced | On **Google**, click **Match unlinked sites**. Sites Query Rocket can't match show "Problem" with the reason: usually the Google account you connected isn't a user on that site's Search Console or GA4. Add it in Google, or click the site and pick the properties by hand. |

### Settings, Setup, and Account pages

- **Setup** (left menu, until everything's done) checks each step live: worker, AI, Google, email, plugin and Google data on every site, and confirmed profiles. Each open step links straight to where you fix it.
- **Settings** (owners only) changes the AI key and models, Google sign-in, the weekly email and its SMTP server, crawl and fix limits, and the autopilot emergency stop, without touching `.env`. A blank field uses `.env`. Keys and passwords are stored encrypted. **Test AI** and **Send me a test** check them right away. **Team** adds and removes logins; fixes record who approved them. Team members without settings access can see everything, run crawls, and approve fixes, but only owners can connect WordPress or Google, turn autopilot on or off, or remove a site.
- **Account** (your name, bottom left) changes your name, email, and password, and turns the Monday report on or off for you.

### Learning (owners only)

Query Rocket learns from you. Every edit (it keeps what the AI first wrote), every rejection (add a few words on why: it's optional and the fastest way to teach it), every override, and every 28-day result is evidence. Every Sunday night, or when you click **Look for new lessons**, it turns patterns into suggested lessons, like "Put the town before the service."

- A lesson changes nothing until you click **Use this lesson**. You can reword it first.
- Lessons in use are given to both the AI writer and the AI reviewer, and every fix records which lessons it followed.
- The page reports whether it's working: approved-as-written rate by month and by fix type, each lesson's rate with it vs. before, 28-day click results, and the most common rejection reasons. Turn off any lesson that isn't helping.

### Map pack coverage and AI visibility (each site's page)

**Map pack.** Add a Google Maps API key in Settings (Google Cloud: enable **Places API (New)**, create a key, restrict it to that API). On a site, tap **Map pack**, then **Find it on Google** and pick the listing. Add 1 to 5 keywords without the town ("brake repair"). Each scan searches Google from every dot on the grid (7×7 = 49 searches) using Google's free ID-only search, so it costs nothing. You get % of the area in the top 3, average rank, a color map, last month for comparison, and the businesses in the map pack instead. It's Google's own place ranking, labeled as an estimate: the Maps app also weighs each person's history and shows ads. **Local strength** under the map scores what Query Rocket can see (listing, reviews, schema, phone, town in titles, service and town pages) and says what to fix.

**AI visibility.** Add engine keys in Settings: OpenAI (ChatGPT), Perplexity, Gemini. Claude uses your Anthropic key. On a site, tap **AI visibility**, then **Write questions for me**, remove any that don't fit, and **Scan now**. Each question is asked of each engine 2 times (Settings changes this) with live web search. You get how often the business is mentioned, its website cited, its position, how it's described, wrong facts, who's named instead, and which sources the AI trusted instead. Expect a few dollars of API usage per site per scan.

Both run monthly on their own (3:40 a.m. check), and any time with the scan buttons.

### Results (left menu)

One place for every Query Rocket number, laid out like a GA4 exploration. Pick a site (or all sites) and a date range, and leave
**Compare with previous period** on to see the change. Ranges end 3 days ago because Search Console data runs behind.

- **Overview:** clicks, impressions, CTR, average position, organic sessions, and key events, with change vs the period before.
  Tap any number to chart it. The dashed line is the previous period; triangles mark days fixes went live.
- **Pages:** every page's search and GA4 numbers, with its change and how many fixes were applied. Filter by address or page type.
- **Searches:** the searches each page shows up for (last 28 days). Filter positions 5 to 20 for the best opportunities.
- **Fixes:** every fix with its 28-day result. Net effect = the page's change minus the whole site's, so seasonal swings cancel out.
  Switch **Show** to totals by fix type, site, who decided, outcome, or month.
- **Map pack** and **AI visibility:** every scan over time, with the change since the last one.

Tap any column heading to sort. **Export CSV** downloads exactly what's on screen (all rows, not just the first 500), and opens in Excel or Google Sheets. The page address keeps your filters, so you can bookmark a view.

### On your phone

Query Rocket works on a phone: a bottom bar for Sites, Fixes, and Google, and a menu with every client.
To get it as an app icon:

- **iPhone (Safari):** open your hub address, log in, tap **Share**, then **Add to Home Screen**.
- **Android (Chrome):** open your hub address, log in, tap the **⋮** menu, then **Install app** (or **Add to Home screen**).

It opens full screen like an app. It always shows live data, so it needs an internet connection.

### WordPress connection and fixes

| Problem | Fix |
|---|---|
| "Plugin endpoint not found" | Plugin not activated, or a security plugin blocks the REST API. Allow `/wp-json/query-rocket/`. |
| "Bad signature" | The key was regenerated or mistyped. Copy it again from Settings → Query Rocket. |
| "Request expired" | The client server's clock is off. Ask Cloudways support to sync time (NTP). |
| "The site redirects to…" | Update the site's homepage URL in Query Rocket (via `/admin/`, Sites) to the address it names. |
| Fix failed: field changed on the site | Someone edited that field by hand. Recrawl, and Query Rocket will propose again based on the new value. |
| Applied but not verified | A theme, page builder, or other SEO plugin is overriding Rank Math's output, or a CDN cache hasn't cleared. Check the live page source. |
| Link fix: "This page is built with Oxygen" | The link lives in Oxygen's builder data. Turn on page builder edits on both sides (Part 6), or fix it in Oxygen. |
| Red "AI problem" bar on the Fixes page | It says what's wrong: low Anthropic credit, a bad key, or a retired model name. Fix that, then click **Find new fixes**. |
| Link fix: "isn't in this page's editable content" | The link lives in a menu, footer, widget, or Oxygen data. Fix it by hand, or enable Oxygen edits (Part 6). |
| Crawl fails with "Couldn't load any pages" (403, blocked, timed out) | A firewall, Cloudflare, or security plugin is blocking the hub's crawler. Install Connector 1.2 or newer and connect it: crawls then run from inside the site. On the site's WordPress connection screen, **How crawls run** shows which way the last crawl went. |
| "This site couldn't load its own page" | The site can't reach itself. Usually the host blocks loopback requests; ask Cloudways support to allow the server to request its own domain. |

### Anything else

Send me: what you clicked, what you expected, the exact message, and if possible the output of `docker compose logs --tail 50`.

---

## Part 8 — Keeping it healthy

### Costs to expect

| Item | Monthly |
|---|---|
| DigitalOcean droplet (2 vCPU, 4 GB) + backups | about $29 |
| Anthropic API, 10 client sites | about $15 to $25 first month, then $5 to $15 |
| Google APIs | free |

Lower `FIX_MAX_PER_RUN` in `.env` if AI costs ever creep up.

### Safety switches

- **Stop all autopilot now:** set `AUTOPILOT_PAUSED=True` in `.env`, then `docker compose up -d`.
- **Protect a page:** pin it in `/admin/`.
- **Undo a change:** Roll back in the fix queue.
- **Disconnect a site:** deactivate the plugin on that site. Titles, descriptions, and focus keywords already written stay in Rank Math; alt text overrides and schema added by the plugin go away with it.

### Updating Query Rocket

When I send you an updated version: replace the files in your `query-rocket` folder, commit and push to GitHub, then on the server:

```bash
cd ~/query-rocket
git pull
docker compose up -d --build
docker compose exec web python manage.py migrate
docker compose exec web python manage.py test core billing data crm aieo localrocket content mailrocket
```

The last command runs the built-in tests (about a minute). If they all pass, the update is good. If the plugin changed, upload the new `query-rocket-connector.zip` on each client site (WordPress replaces the old version and keeps its settings).

### Things never to do

- Never commit `.env` to GitHub or share it. It holds your keys.
- Never change `DJANGO_SECRET_KEY` after launch. Stored Google sign-ins and plugin keys are encrypted with it and would need to be reconnected.
- Never publish the database or Redis ports in `docker-compose.yml`.

---

## Deploy week checklist

**Before deploy day**
- [ ] Hub address chosen
- [ ] Anthropic API key created, credit added, spend limit set
- [ ] Code in a private GitHub repo (no `.env` in it)
- [ ] First test client chosen
- [ ] Writing guide read and adjusted

**Deploy day**
- [ ] Droplet created, DNS pointing at it
- [ ] Server locked down, Docker installed
- [ ] Code cloned, `.env` filled in
- [ ] Google Cloud project, APIs enabled, OAuth client created and published
- [ ] Hub running at `https://hub.yourdomain.com`, you can log in
- [ ] `docker compose exec web python manage.py test core` passes
- [ ] Backups scheduled

**First client**
- [ ] Site added and crawled
- [ ] Business profile confirmed
- [ ] Google data connected and showing
- [ ] Plugin installed and connected
- [ ] First fixes reviewed; a few approved and verified on the live site
- [ ] One rollback tested

