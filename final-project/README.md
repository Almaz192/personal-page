# MercyMed Staff CMS (COM360 Final Project)

A toggleable Staff CMS side panel for our team's MercyMed website (Team 6, https://mercymed-website.vercel.app). The left side of `cms.html` shows the team's real English pages with their own top menu. Staff move between pages with that menu or the page buttons (Home, Doctors, Services, Contact, International, About) and edit **five sections** where they appear:

1. **Opening Hours** (the hours in the contact block on the Home, Contact and International pages): edit, add or remove rows. Fake times like `27:00` are blocked.
2. **Team Cards** (the whole team on the Doctors page and Home page, and the same people on the About and International pages): edit, add or remove doctors and staff.
3. **Services** (the service cards on the Home page and the Services page): name, price in som (optional, must be a positive whole number), description and photo.
4. **FAQ** (the "Good to know" questions on the Home and International pages): question and answer.
5. **Announcements** (a new block under the first section): title, message, start date and optional end date (`YYYY-MM-DD`). Only current ones show on the public site.

Two ways to edit:

- **Direct Edit (0 AI tokens):** click any cool-blue dashed box (dashed = editable, hover = Edit, solid = selected) and use the form in the side panel.
- **Ask AI in Plain English:** the Antigravity SDK (`model="gemini-3.5-flash-lite"`) proposes a change. You see a **Preview** first, then **Approve & Save** or **Discard**. Nothing is saved before you approve.
  - Why not `gemini-2.5-flash` (the model in FuMing's starter prompt)? Google no longer gives it to new API keys: it answers "404 … no longer available to new users" and suggests `gemini-3.5-flash-lite`. So `app.py` uses `gemini-3.5-flash-lite`, the lightest free model. The model name is one line in `app.py` (`MODEL_NAME`).

The Python server checks every change again. It blocks fake times, fake dates (`2026-02-30`), negative prices, empty required fields, and text with HTML tags like `<script>` or `javascript:` links. Editing one section never changes another section.

## Files

| File | What it does |
|------|--------------|
| `cms.html` | The CMS page and side panel (HTML from Lessons 1–11 + one script for the buttons) |
| `cms.css` | All CMS styles: Flexbox, box model, colors, fonts, `:hover`, `@media`, `border-radius`, `overflow-y` |
| `app.py` | Python server: serves the team site, REST endpoints, validation, offline parser, Antigravity SDK, Supabase storage |
| `requirements.txt` | Python package for the Antigravity SDK |
| `cms_data.json` | Created automatically when running locally (not pushed to GitHub) |

**The team site, untouched:** `index.html`, `en/`, `ru/`, `ky/`, `admin/`, `assets/`, `images/`, `fonts/`, `favicon.svg`, `robots.txt` and the sitemaps are the team's MercyMed website exactly as it is built from the team repo (https://github.com/Almaz192/mercymed-website, commit `b546eef`, `npm run build`, the same pages Vercel shows). The team site is made with Astro, so these built HTML/CSS/JS files are the site itself. I did not change any of them.

How the CMS connects to the team site:

- `app.py` sends the team site's files as they are. Only when a visitor opens an **English** page (`/en/...`), it fills the saved CMS content into a copy of that page before sending it (each section on the pages listed above). The files on disk never change. The Russian and Kyrgyz pages stay as the team made them.
- The left side of `cms.html` asks `app.py` (`POST /api/site-preview`) for the open English page (its top menu and main part) with the current content, or with the AI proposal while it waits for approval, and shows it with the site's own CSS. Editable items get cool-blue dashed borders; clicking one opens it in the side panel. A link to another English page opens that page in the preview, and picking a section's tab opens the page where that section lives.
- Links on the site do nothing inside the preview, so staff stay in the CMS. **Open live site** opens the public page.

## Run on your computer

```bash
cd personal-page/final-project
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
python -m pip install -r requirements.txt
```

**Offline mode** (no API key, 0 tokens, saves to `cms_data.json`):

```bash
python app.py --offline
```

Open http://127.0.0.1:8000/cms.html (the CMS) and http://127.0.0.1:8000/en/ (the public English site with the saved content)

**Live AI mode** (needs a free key from https://aistudio.google.com/apikey):

```bash
export GEMINI_API_KEY="paste-key-here"     # Windows: set GEMINI_API_KEY=paste-key-here
python app.py
```

Offline commands you can type in the Ask AI box:

- `Change Saturday hours to 09:00-15:00` / `Close Sunday` / `Set Monday hours to 27:00-18:00` (blocked)
- `Add Aida Sultanova, Pediatrician, Speaks Kyrgyz, Russian` / `Remove Madison Smith`
- `Add service Audiometry, 800, Hearing test` / `Set Ultrasound price to 1500` / `Set Ultrasound price to -500` (blocked) / `Remove service Audiometry`
- `Add FAQ Do you accept walk-ins? Yes, during opening hours.` / `Remove FAQ walk-ins`
- `Post announcement Holiday hours: Closed on January 1 on 2026-12-28 until 2027-01-02` / `Remove announcement holiday`

## Supabase database (keeps edits after Render sleeps)

1. Sign in at https://supabase.com with GitHub and create a free project.
2. Open **SQL Editor**, paste this and click **Run**:

```sql
create table if not exists cms_state (
  id text primary key,
  data jsonb not null
);
-- Lock the table so only the server (with the secret key) can read and write it
alter table cms_state enable row level security;
```

3. In **Project Settings → API**, copy the **Project URL** and the **secret / service_role key**. This key is used only on the server (Render) and never in `cms.html`.
4. Add them as environment variables (on Render, or in your terminal to test):

```bash
export SUPABASE_URL="https://your-project.supabase.co"
export SUPABASE_KEY="paste-secret-key-here"
```

How saving works in `app.py`:

- If `SUPABASE_URL` and `SUPABASE_KEY` are set, the whole CMS is saved as one row in `cms_state` with `id = 'mercymed'` (column `data` holds the JSON).
- If they are missing, or you run `python app.py --offline`, it falls back to the local `cms_data.json`.
- A local `cms_data.json` copy is always written too. If Supabase can't be reached, the CMS keeps working with that file.

The side panel footer shows where data is saved.

## Deploy on Render.com (free)

1. Push to GitHub (`main` branch). `.gitignore` keeps `.env`, `.venv/` and `cms_data.json` out.
2. Render → **+ New → Web Service** → pick the `personal-page` repo.
3. Settings:
   - Language: **Python 3**
   - Branch: `main`
   - Root Directory: `final-project`
   - Build Command: `pip install -r requirements.txt`
   - Start Command: `python app.py`
   - Instance type: **Free ($0/month)**
4. **Environment Variables:** `GEMINI_API_KEY`, `SUPABASE_URL`, `SUPABASE_KEY`.
5. Deploy, then open `https://<your-app>.onrender.com/cms.html` for the CMS and `https://<your-app>.onrender.com/en/` for the site.

The server binds to `0.0.0.0` and reads the `PORT` that Render gives it.

## Never commit

`GEMINI_API_KEY`, `SUPABASE_KEY`, `.env`, `.venv/`. Keys live only in environment variables.
