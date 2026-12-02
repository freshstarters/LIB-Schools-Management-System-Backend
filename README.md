# Liberian School Management System Backend

Django + Django REST Framework backend for the Liberian School Management System.

- `core` serves the general multi-school SMS and shared platform services at `/api/v1/`.
- `demo` serves the customized Gojo School client at `/api/demo/v1/`.

For platform, tenancy, Redis, Celery, and HTTP contract details, see [docs/PLATFORM.md](docs/PLATFORM.md).

## Local Setup

1. Activate the Python virtual environment and install dependencies:

```bash
pip install -r requirements.txt
```

2. Copy `.env.example` to `.env` and fill in the required values (`SECRET_KEY`, `DATABASE_URL`, and any optional service settings):

```bash
cp .env.example .env
```

`DATABASE_URL` must use a `postgres://` or `postgresql://` URL.

## Starting PostgreSQL

### Using the PostgreSQL container (recommended)

If you already created the `gojo-sms-postgres` container (for example after a reboot):

```bash
# With Podman
podman start gojo-sms-postgres

# Or with Docker
docker start gojo-sms-postgres
```

If you are setting up the project for the first time and the container does not exist yet, create it with PostgreSQL 16 (port `5433` avoids colliding with a host PostgreSQL instance on `5432`):

```bash
docker run -d \
  --name gojo-sms-postgres \
  -e POSTGRES_USER=<USER> \
  -e POSTGRES_PASSWORD=<PASSWORD> \
  -e POSTGRES_DB=lib_sms \
  -p 127.0.0.1:5433:5432 \
  postgres:16
```

(Replace `docker` with `podman` if you use Podman, and set `DATABASE_URL=postgresql://<USER>:<PASSWORD>@127.0.0.1:5433/lib_sms` in `.env`.)

### Using a local system PostgreSQL service

If you use a host-installed PostgreSQL service instead of a container:

```bash
sudo systemctl start postgresql
```

### Verify PostgreSQL is reachable

```bash
pg_isready -h 127.0.0.1 -p 5433
python manage.py check --database default
```

## Running the Server

Apply migrations and start the development server on port `7000` (expected by the Gojo School Vite frontend proxy):

```bash
python manage.py migrate
python manage.py runserver 7000
```

To seed the local Gojo School demo staff accounts (requires `DEBUG=true` and `SEED_GOJO_PASSWORD` in `.env`):

```bash
python manage.py seed_gojo_demo
```

## Checks and Tests

```bash
python manage.py check
python manage.py test
```

Running tests creates `test_lib_sms`, so the configured PostgreSQL role needs `CREATEDB`.
