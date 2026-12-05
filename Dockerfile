# One artifact for every target: ECS Fargate, App Runner, EKS, or `docker run`.
# No build step and no configuration baked in: everything comes from the
# environment (see deploy/aws.md).
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /srv

# Installed as a package so the runtime image keeps no build leftovers.
COPY pyproject.toml ./
COPY app ./app
RUN pip install --no-cache-dir .

# Shipped so this same image can apply the schema as a one-off task; the
# running API process never migrates itself.
COPY migrations ./migrations

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app
USER 10001

EXPOSE 8000

# Bind every interface: the container's loopback is not reachable from the
# load balancer, so 127.0.0.1 here would fail every health check.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
