# Deploying Night Watch, step by step

Total time: about 15 minutes. No paid account is needed. Do it in this order.

## 1. (Optional) Get a free Gemini API key (2 minutes)

The service needs **no key**: its built-in parser translates the desk's rules by itself. A free
Google Gemini key is an optional backup for unusual wordings the parser can't read.

1. Go to https://aistudio.google.com and sign in with a Google account.
2. Click **Get API key → Create API key** and copy it. It is free and needs no card.
3. Keep it private: don't commit it and don't paste it into chat. You'll paste it into Render in step 3.

Skip this step if you don't want it; everything else works the same.

## 2. Put the code on GitHub (5 minutes)

The rulebook asks for a **new** repository created after the problem was revealed.

**With git (recommended):**
```bash
unzip night-watch.zip && cd night-watch
git init && git add . && git commit -m "Night Watch rule engine"
# create an empty repository named night-watch on https://github.com/new (no README), then:
git branch -M main
git remote add origin https://github.com/<your-username>/night-watch.git
git push -u origin main
```

**Without git:** create the repository on https://github.com/new, click **uploading an existing file**,
drag in *all* files and folders from the unzipped folder (keep the `app/` and `tests/` folders), and
commit.

Make the repository public (or share it with the organisers) as the rulebook requires.

## 3. Deploy on Render (10 minutes)

1. Go to https://render.com and click **Get Started**. Sign up **with GitHub**, so Render can see your
   repository. A free account needs no card for a free web service.
2. In the dashboard click **New + → Web Service**, choose **Build and deploy from a Git repository**,
   and pick your `night-watch` repository (click *Configure account* if it isn't listed and give Render
   access to it).
3. Fill in:
   * **Name:** `night-watch` (your URL becomes `https://night-watch-xxxx.onrender.com`)
   * **Region:** Singapore (closest to Bangladesh)
   * **Branch:** `main`
   * **Runtime / Language:** Python 3
   * **Build Command:** `pip install -r requirements.txt`
   * **Start Command:** `uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1`
   * **Instance Type:** Free
4. Under **Environment Variables** add:
   * `PYTHON_VERSION` = `3.12.8`
   * `GEMINI_API_KEY` = your key from step 1 (only if you made one)
5. Click **Create Web Service** and wait for the log to say *Your service is live*.
6. Check it: open `https://<your-service>.onrender.com/health` in a browser. You must see
   `{"status":"ok"}`.

## 4. Smoke test the live URL (optional, 1 minute)

From the unzipped folder on your computer:
```bash
pip install httpx
python tests/replay.py https://<your-service>.onrender.com tests/night0.json
```
It should print `7/7 deliveries fully correct`.

## 5. Submit before 10:00 PM

* Base URL: `https://<your-service>.onrender.com` (no trailing slash)
* GitHub repository link and the commit hash (`git rev-parse HEAD`, or the commit id on GitHub)
* Explanation video (used only for ties)

## Keep it up for the evaluation window

The grader tests from 10 December 10:00 PM to 12 December 10:00 PM, and the rulebook says the
deployment must stay **unchanged** until 14 December 10:00 PM: don't push new commits after submitting
(Render redeploys on every push to `main`).

Render's free tier sleeps after 15 idle minutes. The service pings itself every 10 minutes to stay
awake (it reads Render's `RENDER_EXTERNAL_URL`). As a second safety net you can add a free monitor on
https://uptimerobot.com that requests `/health` every 5 minutes.
