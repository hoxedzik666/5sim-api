# XMR-SHOPS landing (static)

Plain HTML/CSS/vanilla JS. No build, no CDN, no external fonts; works from `file://`.

```
index.html        no-JS language chooser (+ tiny redirect by navigator.language), noindex
en/index.html     English page
pl/index.html     Polish page (same section IDs as EN)
css/landing.css   tokens + styles
js/landing.js     one-time link demo (progressive enhancement)
img/              cropped WebP screenshots (Polish UI) + favicon.svg
```

Preview: open `index.html` in a browser, or `python3 -m http.server -d .landing 8000`.

Placeholders to fill before publishing:
- `[YOUR CONTACT / INSTALL LINK]` / `[TWÓJ KONTAKT / LINK DO INSTALACJI]` in `#start` and the hero
  "Install (link coming soon)" box (both are non-link elements on purpose).
- `<meta name="robots" content="noindex">` in all three pages: remove once a real contact exists.
- `rel="canonical"` is relative; set absolute canonical, hreflang and `og:image` URLs for the real domain.

Screenshots come from the Polish panel; the EN captions say so. Do not add the "link ready" screen
(raw token) or the product-form shot with the typo in the product name.
Content source: `.xmr-shops-presentation/xmr-shops-v1.0.md`. Keep section IDs identical in both language pages.
