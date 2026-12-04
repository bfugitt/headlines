# Headlines

GitHub reads the feeds in `feeds.txt` every 20 minutes, picks stories the same way the desktop news ticker does, adds the weather, and publishes:

- `https://bfugitt.github.io/headlines/`: a plain list, handy for checking from a browser
- `https://bfugitt.github.io/headlines/headlines.json`: the file the Cardputer downloads

## Files

- `feeds.txt`: your feed list, in the same format as the desktop ticker. Edit it right on GitHub, and the next build picks it up.
- `build_headlines.py`: the builder. Its settings at the top are the weather location, °F/°C, world cities, and per-category changes.
- `newsticker.py`: a copy of the desktop ticker. The builder borrows its feed-reading and weather code.
- `.github/workflows/headlines.yml`: the schedule that tells GitHub when to run the builder.

## Good to know

- GitHub's schedule can run a few minutes late when it's busy.
- If a public repo has no activity for 60 days, GitHub pauses its schedule and sends you an email. To restart it, click **Enable workflow** on the Actions tab, or make any edit, such as to `feeds.txt`.
- To rebuild right away: **Actions → Build headlines → Run workflow**.
