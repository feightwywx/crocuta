FROM python:3.12-slim
WORKDIR /task
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --from=node:22-bookworm-slim /usr/local/bin/node /usr/local/bin/node
COPY --from=node:22-bookworm-slim /usr/local/lib/node_modules/corepack /usr/local/lib/node_modules/corepack
RUN ln -s /usr/local/lib/node_modules/corepack/dist/corepack.js /usr/local/bin/corepack && mkdir /output
COPY crocuta ./crocuta
ENTRYPOINT ["python", "-m", "crocuta.build_blog"]
