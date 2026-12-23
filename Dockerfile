FROM public.ecr.aws/docker/library/node:22-slim AS web
WORKDIR /build
COPY package.json package-lock.json ./
RUN npm ci
COPY web web
COPY static static
RUN npm run build

FROM public.ecr.aws/lambda/python:3.12
COPY --from=web /usr/local/bin/node /usr/local/bin/node
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && node --version
COPY --from=web /build/lock.mjs ./
COPY --from=web /build/static static
COPY leaktrace.py app.py locator.onnx ./
CMD ["app.handler"]
