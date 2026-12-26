# EV news teller

Collects electric vehicle news from the outlets in `feeds.json`, merges the same story from several outlets, sorts stories by topic, and builds one web page with search, topic filters and a "Read the news" button. Each story shows a short extract from the outlet's own feed and links to the original. It uses no paid service.

## Run it on your computer

1. Install Python 3.9 or newer from https://www.python.org/downloads/. On Windows, tick "Add python.exe to PATH" in the installer.
2. Unzip this folder.
3. On Windows, double-click `start-windows.bat`. On Mac or Linux, open a terminal in the folder and run `python3 news.py --open --watch`.

The page opens in your browser and is collected again every 20 minutes for as long as that window stays open.

## Put it online, updating by itself

This uses GitHub's free hosting. On the free plan the repository must be public, so anyone can see the code and the page.

1. Create a free account at https://github.com and a new **public** repository.
2. Upload everything in this folder, including the hidden `.github` folder, to the `main` branch.
3. In the repository, open **Settings > Pages** and set **Source** to **GitHub Actions**.
4. Open the **Actions** tab, choose **Update news**, and press **Run workflow**. The address of your page appears in the finished run.

It then updates about every 20 minutes. GitHub can delay scheduled runs, and it pauses them after 60 days without a change to the repository. The Actions tab has a button to turn them on again.

## Change what it covers

- **Outlets:** add or remove lines in `feeds.json`. Add `"only_ev": true` for an outlet that also covers other subjects.
- **Topics:** edit the word lists under `TOPICS` at the top of `news.py`.
- **How long stories stay:** change `KEEP_HOURS` in `news.py`.
