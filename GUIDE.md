# Your link-in-bio page: how it works and how to put it online

## The moving parts (what each file does)

| File | What it is |
|---|---|
| `index.html` | The page itself. The top part, marked **EDIT THIS SECTION**, holds your title, tagline, bio and links. Below it is a **DATA** block the robot keeps up to date (latest video, follower counts, your banner and icon). |
| `scripts/update_stats.py` | The "robot". It reads your YouTube channel's public feed for the newest upload, grabs your current banner and icon, and reads the follower numbers for YouTube, YouTube Plays, Kick and Twitch. If a site blocks it, the old value is kept. |
| `.github/workflows/update-stats.yml` | The alarm clock. It tells GitHub to run the robot every 3 hours, for free, and gives you a **Run workflow** button to update instantly. |
| `manual_counts.json` | Your override. Type a number here for any platform and it always wins over the robot. |

**Latest YouTube video:** the page shows the newest upload's thumbnail with a play button. On the live site it plays right on the page; opened from your computer it opens YouTube instead (YouTube refuses to play embedded videos from a file on your computer). The robot swaps in your newest video every 3 hours.

## Putting it online for free (GitHub Pages, about 10 minutes)

1. Make a free account at github.com.
2. Click **+** (top right) → **New repository**. Name it e.g. `twinbladez`, set it to **Public**, tick **Add a README**, then **Create repository**.
3. Click **Add file → Upload files** and drag in `index.html`, `manual_counts.json` and the `scripts` folder. Click **Commit changes**.
4. The `.github` folder is hidden on most computers, so add it by hand: **Add file → Create new file**, type the name `.github/workflows/update-stats.yml` (the slashes make the folders), paste in the contents of that file, and **Commit changes**.
5. Go to **Settings → Pages**. Under "Branch" choose **main** and **/ (root)**, then **Save**. After a minute your page is live at `https://YOUR-USERNAME.github.io/twinbladez/`.
6. Go to the **Actions** tab → **Update latest video and follower counts** → **Run workflow**. Open the run to see a line per platform: `OK` means it read the number, `FAIL` means that site blocked it and the old number was kept.

If step 6 says it can't push, go to **Settings → Actions → General → Workflow permissions**, pick **Read and write**, and save.

## Editing later
Open `index.html` on GitHub, click the pencil icon, change the EDIT section, click **Commit changes**. The live page updates within a minute.
