# The web app: the Vite production build, served by nginx, which also proxies the API so the
# browser talks to one origin. Build from the repository root:
#   docker build -f docs/deployment/docker/web.Dockerfile -t t2s-web:<tag> .
# One build runs in every environment: the app reads its runtime config from the API at
# start-up (VITE_RUNTIME_CONFIG_URL, the API's ROUTE_CONFIG behind the proxy).

FROM node:22-alpine AS build
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
ARG VITE_RUNTIME_CONFIG_URL=/api/v1/config
ENV VITE_RUNTIME_CONFIG_URL=${VITE_RUNTIME_CONFIG_URL}
RUN npm run build

FROM nginx:1.29-alpine
COPY docs/deployment/docker/nginx.conf /etc/nginx/templates/default.conf.template
COPY --from=build /web/dist /usr/share/nginx/html
# API_UPSTREAM (host:port of the API, e.g. t2s-api:8080) is filled in at container start
ENV API_UPSTREAM=t2s-api:8080 API_BASE_PATH=/api
EXPOSE 80
