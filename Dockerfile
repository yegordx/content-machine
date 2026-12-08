# One image for every part of the machine. The project folder is mounted into /app by docker-compose.yml, so editing
# knowledge/, Characters/ or the code needs only a restart, not a rebuild.
FROM python:3.14-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONUTF8=1 PIP_NO_CACHE_DIR=1

# CPU-only torch (the vectors run on CPU by default; see knowledge/settings.yaml → vectors.device).
RUN pip install torch --index-url https://download.pytorch.org/whl/cpu

COPY pyproject.toml ./
RUN python -c "import tomllib; p = tomllib.load(open('pyproject.toml', 'rb'))['project']; \
deps = p['dependencies'] + [d for g in ('media', 'ml', 'dev') for d in p['optional-dependencies'][g]]; \
open('/tmp/req.txt', 'w').write('\n'.join(deps))" \
    && pip install -r /tmp/req.txt

COPY . .
