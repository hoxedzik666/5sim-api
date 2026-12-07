"""Read-only mirror of `waf/lua/waf/deception.lua` PROFILES for the Deception page preview.

`fake-passwd` is deliberately absent (owner decision D8: the LFI decoy is the plain 404
`file-not-found`; `fake_passwd` stays false and is not offered in the panel). Bodies are shown as
escaped source text, never rendered. Keep in step with the Lua module when profiles change.
"""

from __future__ import annotations

_HEAD = '<!doctype html><html lang="en"><head><meta charset="utf-8"><title>'

PROFILES: dict[str, dict[str, object]] = {
    "sql-stable": {"status": 200, "type": "text/html", "tarpit": (0, 300),
                   "body": _HEAD + 'Search</title></head><body><main><h1>Search</h1><p>No results found.</p>'
                   '<p class="meta">Request {{hex8}}</p></main></body></html>'},
    "echo-escaped": {"status": 200, "type": "text/html", "tarpit": (0, 300),
                     "body": _HEAD + 'Search</title></head><body><main><h1>Search</h1><p>Results for &quot;{{input}}&quot;'
                     '</p><p>No results found.</p><p class="meta">Request {{hex8}}</p></main></body></html>'},
    "file-not-found": {"status": 404, "type": "text/html", "tarpit": (0, 300),
                       "body": _HEAD + '404 Not Found</title></head><body><h1>Not Found</h1>'
                       '<p>The requested URL {{path}} was not found on this server.</p></body></html>'},
    "generic-200": {"status": 200, "type": "text/html", "tarpit": (0, 800),
                    "body": _HEAD + 'OK</title></head><body><p>OK</p><!-- {{hex8}} --></body></html>'},
    "honeypot-env": {"status": 200, "type": "text/plain", "tarpit": (500, 3000),
                     "body": "APP_ENV=production\nAPP_DEBUG=false\nAPP_KEY=base64:{{canary_secret}}\n"
                     "DB_CONNECTION=pgsql\nDB_HOST=192.0.2.10\nDB_PORT=5432\nDB_DATABASE=app\nDB_USERNAME=app\n"
                     "DB_PASSWORD={{canary_pw}}\nREDIS_HOST=192.0.2.11\nMAIL_HOST=smtp.mail.invalid\n"
                     "AWS_ACCESS_KEY_ID={{canary_key}}\nAWS_SECRET_ACCESS_KEY={{canary_secret_2}}\n"
                     "AWS_DEFAULT_REGION=eu-central-1\n"},
    "honeypot-git": {"status": 200, "type": "text/plain", "tarpit": (500, 3000),
                     "body": "[core]\n\trepositoryformatversion = 0\n\tfilemode = true\n\tbare = false\n"
                     '[remote "origin"]\n\turl = git@git.app.invalid:{{canary_user}}/site.git\n'
                     "\tfetch = +refs/heads/*:refs/remotes/origin/*\n"},
    "honeypot-wp-login": {"status": 200, "type": "text/html", "tarpit": (500, 3000),
                          "body": _HEAD + 'Log In</title></head><body class="login"><div id="login"><h1>Log In</h1>'
                          '<form name="loginform" method="post">…<input type="hidden" name="_wpnonce" '
                          'value="{{canary_secret}}">…</form></div></body></html>'},
    "soft-200": {"status": 200, "type": "text/html", "tarpit": (0, 600),
                 "body": _HEAD + '{{word}} {{word_2}}</title></head><body><main><h1>{{word}} {{word_2}}</h1>'
                 '<p>{{word_3}} {{word_4}} {{word_5}}, page {{num}}.</p><p>Updated {{num_2}} days ago.</p>'
                 '<p class="meta">{{hex8}}</p></main></body></html>'},
    "no-redirect": {"status": 200, "type": "text/html", "tarpit": (0, 300),
                    "body": _HEAD + 'Page not available</title></head><body><h1>Page not available</h1>'
                    '<p>The page you requested is not available.</p></body></html>'},
    "llm-canned": {"status": 200, "type": "application/json", "tarpit": (200, 1200),
                   "body": '{"id":"msg_{{hex8}}","object":"chat.completion","role":"assistant",'
                   '"content":"I\'m sorry, but I can\'t help with that request."}'},
    "cheap-429": {"status": 429, "type": "text/plain", "tarpit": (0, 0), "body": "Too Many Requests\n"},
}
