# WAF gateway image. Build from the repository root:
#   docker build -f waf/docker/Dockerfile -t waf-gateway .
# The tag is pinned; check https://hub.docker.com/r/openresty/openresty/tags before bumping it.
ARG OPENRESTY_IMAGE=openresty/openresty:1.27.1.2-alpine

# Stage 1: unit tests with the image's own LuaJIT - a failing test fails the build.
FROM ${OPENRESTY_IMAGE} AS test
COPY waf /src/waf
RUN /usr/local/openresty/luajit/bin/luajit /src/waf/tests/run.lua \
 && touch /tmp/tests-passed

# Stage 2: runtime.
FROM ${OPENRESTY_IMAGE} AS runtime
COPY --from=test /tmp/tests-passed /etc/openresty/waf/.tests-passed
COPY waf/lua /etc/openresty/waf/lua
COPY waf/rules /etc/openresty/waf/rules
COPY waf/conf/realip.conf waf/conf/waf.conf /etc/openresty/waf/conf/
COPY waf/conf/nginx.conf /usr/local/openresty/nginx/conf/nginx.conf
USER nobody
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
  CMD wget -q -O /dev/null http://127.0.0.1:8080/waf-health || exit 1
CMD ["openresty", "-g", "daemon off;"]
