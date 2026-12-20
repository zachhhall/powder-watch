# Powder Watch 3D

Live snowfall, forecasts and "how it skis" conditions for Wasatch (Utah) and Cascade (Washington) ski areas, on a 3D terrain map.

## What's in here

| File | What it does |
|---|---|
| `index.html` | The 3D app (static page) |
| `api/snow.py` | Vercel Python function. Fetches live data from Open-Meteo and works out totals, forecasts and snow feel. Cached on Vercel's edge for 5 minutes. |
| `vercel.json` | Routes `/tile/...` to the free AWS elevation tiles and sets the function timeout |
| `requirements.txt` | Empty on purpose: no packages needed |

## Deploy for free (no command line)

1. Go to **github.com**, sign in, click **New repository**, name it `powder-watch`, and click **Create repository**.
2. On the new repo page, click **uploading an existing file**. Drag in everything inside this folder (`index.html`, `vercel.json`, `requirements.txt`, `README.md` and the `api` folder), then click **Commit changes**.
3. Go to **vercel.com**, sign up with your GitHub account (choose the free **Hobby** plan).
4. Click **Add New… → Project**, pick the `powder-watch` repo, and click **Import**.
5. Leave the settings as they are (Framework Preset: **Other**) and click **Deploy**.

After about a minute you get a link like `powder-watch-yourname.vercel.app`. Any later change you commit on GitHub redeploys automatically.

## Deploy with the command line (if you have Node.js)

```
npm i -g vercel
cd powder-watch
vercel --prod
```

## Notes

- Vercel's Hobby plan and Open-Meteo's free API are both for personal, non-commercial use. If you ever make money from the site, Open-Meteo has a paid API key option.
- Snow numbers are weather-model estimates, not the resorts' own measured reports. The "snow feel" rating is a rule-of-thumb estimate from recent temperature, wind and rain.
