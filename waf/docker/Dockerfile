# WAF gateway image (WAF v2 pipeline). Build from the repository root:
#   docker build -f waf/docker/Dockerfile -t waf-gateway .
# Digest-pinned 2026-12-12 (tag kept for readability); check
# https://hub.docker.com/r/openresty/openresty/tags before bumping (update tag + digest together).
ARG OPENRESTY_IMAGE=openresty/openresty:1.27.1.2-alpine@sha256:761047d688bb91fe4eb42c42a05c794c54f274ee769ad54802b2c06247e8c38c

# Stage 1: checks with the image's own LuaJIT, libcrypto and nginx - any failure fails the build.
#  1. Lua unit tests.
#  2. Ed25519 must load and verify (waf.ed25519 looks for /usr/local/openresty/openssl3/lib/libcrypto.so.3
#     first; the alpine image builds OpenSSL 3 under /usr/local/openresty/openssl3). Without it no
#     signed config snapshot could ever be accepted (contract section 5).
#  3. `openresty -t` plus a real start/stop on the runtime layout, once with the image config and once
#     with the infra/gateway overlay. `-t` alone skips init_by_lua (lua-nginx-module does not run it
#     when testing), so the start is what validates the ruleset, apps.json, keys.list, min_serial,
#     WAF_MODE and every regex: a broken one makes the start exit 1. Upstream host names are not
#     resolvable at build time, so this stage points them at 127.0.0.1. The overlay start also fails
#     the build when ngx.upstream (which the adapter uses to refuse unknown upstream names) is missing.
#  4. Fixture replay inside OpenResty (run_fixtures.lua via fixtures-test.conf): attacks.json,
#     attacks.openresty.json (when present) and benign.json through waf.core with ngx.re, in every mode.
#     The offline runner skips `regex` rules; here they run, and any mismatch, skipped rule or PCRE
#     error fails the build. `resty` is not used: it needs perl, which the alpine image does not ship.
FROM ${OPENRESTY_IMAGE} AS test
COPY waf /src/waf
COPY waf/lua /etc/openresty/waf/lua
COPY waf/rules /etc/openresty/waf/rules
COPY waf/keys /etc/openresty/waf/keys
COPY waf/apps/apps.example.json /etc/openresty/waf/apps/apps.json
COPY waf/conf/realip.conf waf/conf/waf.conf waf/conf/public.conf /etc/openresty/waf/conf/
COPY waf/conf/nginx.conf /usr/local/openresty/nginx/conf/nginx.conf
COPY infra/gateway /src/infra-gateway
# keys.list = the key ids of the *.pub files (the adapter reads this manifest; no listing at runtime).
RUN cd /etc/openresty/waf/keys \
 && : > keys.list \
 && for f in *.pub; do if [ -e "$f" ]; then echo "${f%.pub}" >> keys.list; fi; done
RUN /usr/local/openresty/luajit/bin/luajit /src/waf/tests/run.lua \
 && /usr/local/openresty/luajit/bin/luajit /src/waf/docker/check_ed25519.lua /src/waf \
 && sed -i 's/server shop:5000;/server 127.0.0.1:5000;/' /etc/openresty/waf/conf/waf.conf \
 && openresty -t \
 && openresty -g "daemon on;" && sleep 1 && openresty -s stop && sleep 1 \
 && mkdir -p /etc/openresty/infra \
 && cp -R /src/infra-gateway/. /etc/openresty/infra/ \
 && cp /etc/openresty/infra/waf.conf /etc/openresty/infra/realip.conf /etc/openresty/waf/conf/ \
 && sed -i 's/server shop:5000;/server 127.0.0.1:5000;/' /etc/openresty/infra/upstreams.conf \
 && openresty -t \
 && openresty -g "daemon on;" 2>/tmp/infra-start.log && sleep 1 && openresty -s stop && sleep 1 \
 && cat /tmp/infra-start.log \
 && if grep -q 'ngx.upstream unavailable' /tmp/infra-start.log; then echo "ngx.upstream missing" >&2; exit 1; fi
# Check 4 (exit 0 pass, 1 mismatch, 2 bad input; `timeout` stops a harness that never exits). The marker
# the runtime stage copies is written only after every check passed.
RUN timeout 120 openresty -c /src/waf/docker/fixtures-test.conf \
 && touch /tmp/tests-passed

# Stage 2: runtime.
FROM ${OPENRESTY_IMAGE} AS runtime
COPY --from=test /tmp/tests-passed /etc/openresty/waf/.tests-passed
COPY waf/lua /etc/openresty/waf/lua
COPY waf/rules /etc/openresty/waf/rules
# Ed25519 PUBLIC keys (<key_id>.pub) and min_serial (contract section 5). Never a signing key.
COPY waf/keys /etc/openresty/waf/keys
# keys.list = the key ids of the *.pub files (the adapter reads this manifest; no listing at runtime).
RUN cd /etc/openresty/waf/keys \
 && : > keys.list \
 && for f in *.pub; do if [ -e "$f" ]; then echo "${f%.pub}" >> keys.list; fi; done
# Default app registry; infra v2 mounts the owner's apps.json over this file (read-only).
COPY waf/apps/apps.example.json /etc/openresty/waf/apps/apps.json
COPY waf/conf/realip.conf waf/conf/waf.conf waf/conf/public.conf /etc/openresty/waf/conf/
COPY waf/conf/nginx.conf /usr/local/openresty/nginx/conf/nginx.conf
# Ensure nobody (the runtime user) can read all WAF data files; COPY may not preserve other-read.
RUN chmod -R o+rX /etc/openresty/waf/rules /etc/openresty/waf/lua /etc/openresty/waf/apps \
    /etc/openresty/waf/keys /etc/openresty/waf/conf \
    /usr/local/openresty/nginx/conf/nginx.conf
USER nobody
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
  CMD wget -q -O /dev/null http://127.0.0.1:8080/waf-health || exit 1
CMD ["openresty", "-g", "daemon off;"]
